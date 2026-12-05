"""What only the owner decides about a note: forget it, or relabel it.

**Forget** has two steps, on purpose. ``forget`` hides: the note's id goes on
this machine's list (``state/<machine>/forgotten.json``), which every read path
honours at once and which travels with sync, so it needs no writer to be
reachable. ``purge`` deletes: on the writer, after the owner confirms, the
note and the original it was filed from are removed. A forgotten id stays on
the list afterwards, so the same thing arriving again stays hidden.

**Label** changes how private a note is. A record's label lives with its
original, so a relabel is a new observation of the same bytes; any other note
carries its label in its own frontmatter. A page built from other notes cannot
be labelled below them: relabel what it was built from.
"""

from __future__ import annotations

import datetime as dt
import json
import os
import re
import shutil
import stat
from collections.abc import Mapping, Sequence
from pathlib import Path

from brainkit import bronze, parse_note, sessions
from brainkit.brain import (
    FORGOTTEN_FILENAME,
    FORGOTTEN_SOURCES,
    NOTES_DIRNAME,
    RECORDS_DIRNAME,
    RESERVED_FILENAMES,
    SENSITIVITIES,
    TOPICS_DIRNAME,
    _atomic_write,
    _forgotten_rows,
    _read_list,
    _ref_slug,
    _writer_lock,
    build_index,
    forgotten,
    hidden,
    in_job_window,
    raise_derived,
    refresh_projections,
    released,
    sensitivity_rank,
)
from brainkit.workspace import Workspace


class CurateError(ValueError):
    """What was asked cannot be done to that note."""


def _now() -> str:
    return dt.datetime.now(dt.UTC).isoformat(timespec="seconds")


def _files(ws: Workspace) -> dict[str, Path]:
    """Every note file by id, hidden or not (reads go through the brain; this
    is for the one caller that must see what the brain no longer shows)."""
    notes = ws.bundle / NOTES_DIRNAME
    found: dict[str, Path] = {}
    for path in sorted(notes.rglob("*.md")) if notes.is_dir() else ():
        if path.name in RESERVED_FILENAMES:
            continue
        if any(part.startswith(".") for part in path.relative_to(notes).parts):
            continue
        slug = parse_note(path.read_text(encoding="utf-8")).meta.get("slug")
        found[slug or path.stem] = path
    return found


def resolve(ws: Workspace, ref: str, files: Mapping[str, Path]) -> str:
    """The note id ``ref`` names: an id, or a captured item as ``channel:id``."""
    if ref in files:
        return ref
    channel, colon, external_id = ref.partition(":")
    if colon and bronze.record_slug(channel, external_id) in files:
        return bronze.record_slug(channel, external_id)
    raise CurateError(f"no note {ref!r} in {ws.name}")


def _own(ws: Workspace) -> dict[str, dict[str, object]]:
    try:
        rows = json.loads((ws.state / FORGOTTEN_FILENAME).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    if not isinstance(rows, dict):
        return {}
    return {str(k): dict(v) for k, v in rows.items() if isinstance(v, dict)}


def _save(ws: Workspace, rows: Mapping[str, Mapping[str, object]]) -> None:
    path = ws.state / FORGOTTEN_FILENAME
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(f".{path.name}.tmp-{os.getpid()}")
    tmp.write_text(json.dumps(rows, indent=1, sort_keys=True) + "\n", encoding="utf-8")
    os.replace(tmp, path)


def _family(slug: str, files: Mapping[str, Path]) -> list[str]:
    """``slug`` and the notes filed under it: what names it as its ``parent``,
    and, for a research run's topic note, that run's report sections (they
    name the run, in ``project``)."""
    metas = {
        child: parse_note(path.read_text(encoding="utf-8")).meta
        for child, path in files.items()
    }
    parents: dict[str, list[str]] = {}
    for child, meta in metas.items():
        parents.setdefault(meta.get("parent", ""), []).append(child)
    for owner, meta in metas.items():
        run = meta.get("project", "")
        if meta.get("type") == "topic" and run:
            parents.setdefault(owner, []).extend(
                child
                for child, other in metas.items()
                if other.get("type") == "report" and other.get("project") == run
            )
    out, todo = [], [slug]
    while todo:
        current = todo.pop()
        if current not in out:
            out.append(current)
            todo += parents.get(current, [])
    return out


def forget(
    ws: Workspace, refs: Sequence[str], *, reason: str = "", undo: bool = False
) -> list[str]:
    """Hide the notes ``refs`` name (and what is filed under them) from every
    reader, now; ``undo`` brings them back. Returns the ids it changed."""
    files = _files(ws)
    rows = _own(ws)
    claims = _claims(ws)
    # (A note's own row is judged by what is hidden: a note that took the id a
    # forgotten note used to have is not forgotten, and can be.)
    own = hidden(ws.bundle)
    changed: list[str] = []
    touched = False
    for ref in refs:
        for slug in _family(resolve(ws, ref, files), files):
            if (slug in own) == undo:
                rows[slug] = {"at": _now(), "forgotten": not undo, "reason": reason}
                changed.append(slug)
            # Its former ids go with it (and come back with it): a page may
            # still cite it by one, and after a purge nothing else would say
            # that id was this note. Never an id another note has now. (Also
            # for a note forgotten before former ids were recorded.)
            # (And the ids the list itself says were this note's: a note
            # filed again after a purge no longer names them.)
            mine = _former_ids(files, slug)
            listed = [
                o for o, names in claims.items() if slug in names and o not in files
            ]
            for old in dict.fromkeys([*mine, *listed]):
                if old in own:
                    continue  # forgotten in its own right: not this note's to undo
                # An id is held for EVERY forgotten note that had it, and is
                # released when the last of them is undone. (An undo also
                # speaks for the ids this note itself used to have, unless
                # such a one is a forgotten note in its own right.)
                names = claims.get(old, set())
                ours = {slug, *(m for m in mine if m not in own)}
                left = names - ours if undo else names | {slug}
                if left == names:
                    continue
                claims[old] = left
                rows[old] = {
                    "at": _now(),
                    "forgotten": bool(left),
                    "former_of": sorted(left),
                }
                touched = True
    if changed or touched:
        _save(ws, rows)
    return changed


def _claims(ws: Workspace) -> dict[str, set[str]]:
    """Each forgotten former id -> the forgotten notes the list says had it."""
    return {
        old: set(names)
        for old, (gone, names) in _forgotten_rows(ws.bundle).items()
        if gone and names
    }


def _former_ids(files: Mapping[str, Path], slug: str) -> list[str]:
    """The ids a note used to have, except any that another note has now."""
    meta = parse_note(files[slug].read_text(encoding="utf-8")).meta
    return [
        old
        for old in map(_ref_slug, _read_list(meta.get("aliases", "")))
        if old and old not in files
    ]


def waiting(ws: Workspace) -> list[str]:
    """Forgotten notes whose bytes are still here."""
    files = _files(ws)
    return sorted(slug for slug in hidden(ws.bundle) if slug in files)


def _remove_tree(path: Path) -> None:
    """Delete a folder of write-once files."""
    for folder, _dirs, _names in os.walk(path):
        os.chmod(folder, stat.S_IRWXU)
    shutil.rmtree(path)


def _session_files(store: Path, session_id: str) -> list[Path]:
    return [
        found
        for found in (
            store / f"{session_id}.jsonl",
            store / f"{session_id}.json",
            store / session_id,
            *store.glob(f"{session_id}.gen*.jsonl"),
        )
        if found.exists()
    ]


def forget_sessions_here(ws: Workspace, slugs: Sequence[str]) -> int:
    """Delete this machine's own copies of the session transcripts whose
    records were purged (a mirror, after the writer did its part)."""
    store = ws.sessions / ws.machine / sessions.AGENT
    removed = 0
    for sidecar in sorted(store.glob("*.json")) if store.is_dir() else ():
        session_id = sidecar.stem
        if not sessions._ID.match(session_id):
            continue
        if bronze.record_slug(sessions.RECORD_CHANNEL, session_id) not in slugs:
            continue
        for found in _session_files(store, session_id):
            _remove_tree(found) if found.is_dir() else found.unlink()
        removed += 1
    return removed


def sweep_forgotten_sessions(ws: Workspace) -> int:
    """Delete the transcripts this machine may delete (the writer: every copy
    it holds; a mirror: its own) of sessions that were forgotten AND purged
    (forgotten, and their record is gone). A purge reaches only the machine it
    ran on; this is how the others follow, each for itself, before it sends its
    copy anywhere again."""
    gone = forgotten(ws.bundle)
    if not gone:
        return 0
    records = ws.bundle / NOTES_DIRNAME / RECORDS_DIRNAME
    pattern = "*" if ws.is_writer else ws.machine
    removed = 0
    for store in sorted(ws.sessions.glob(f"{pattern}/{sessions.AGENT}")):
        for sidecar in sorted(store.glob("*.json")):
            session_id = sidecar.stem
            slug = bronze.record_slug(sessions.RECORD_CHANNEL, session_id)
            if not sessions._ID.match(session_id) or slug not in gone:
                continue
            if (records / f"{slug}.md").exists():
                continue  # hidden, not purged: its bytes stay for now
            for found in _session_files(store, session_id):
                _remove_tree(found) if found.is_dir() else found.unlink()
            removed += 1
    return removed


def _not_during_a_job(ws: Workspace) -> None:
    """A relabel or a purge writes the brain and ``raw/``; while an agent job's
    agent runs, whatever changes there is undone when it ends."""
    if in_job_window(ws.bundle):
        raise CurateError(
            "an agent job is running in this workspace: try again when it ends"
        )


def _originals(ws: Workspace, path: Path, meta: Mapping[str, str]) -> list[Path]:
    """What a note was filed from, on this machine: found from the note's
    IDENTITY, never from a path written in it (a note is data, and a path in
    one must not decide what gets deleted). And only for the note brainkit
    itself filed from that original: an imported note that merely claims a
    capture's identity is deleted alone."""
    kind, channel = meta.get("type", ""), meta.get("channel", "")
    name = meta.get("external_id", "")
    notes = (ws.bundle / NOTES_DIRNAME).resolve()
    level = path.resolve().parent
    if kind == "record" and level != notes / RECORDS_DIRNAME:
        return []
    if kind == "record" and channel != sessions.RECORD_CHANNEL:
        # The item whose record this file IS, found from raw/ itself (an id
        # is written into a note tidied, and would not always name its item).
        found = [
            item
            for item in bronze.items(ws)
            if bronze.record_slug(item.channel, item.latest.external_id) == path.stem
        ]
        # Two channels can tidy to one slug ("web_pages", "web-pages"): only
        # the item in the note's own channel, and a tie deletes nothing.
        found = [item for item in found if item.channel == channel]
        return [found[0].directory] if len(found) == 1 else []
    if kind == "record" and path.stem != bronze.record_slug(channel, name):
        return []
    if kind == "topic" and level != notes / TOPICS_DIRNAME:
        return []
    if kind == "record" and channel == sessions.RECORD_CHANNEL:
        if not sessions._ID.match(name):
            return []
        # Every copy the writer holds, its own and the ones other machines
        # sent. Each of those machines still has its own until it deletes it
        # (`forget_sessions_here`), and would send it again.
        return [
            found
            for store in sorted(ws.sessions.glob(f"*/{sessions.AGENT}"))
            for found in _session_files(store, name)
        ]
    project = meta.get("project", "")
    if kind == "topic" and project and Path(project).name == project:
        if any(
            other != path
            and parse_note(other.read_text(encoding="utf-8")).meta.get("project")
            == project
            for other in level.glob("*.md")
        ):
            return []  # another topic note is still built from that run
        pack = ws.raw / bronze.RESEARCH_CHANNEL / project
        return [pack] if project not in (".", "..") and pack.is_dir() else []
    return []


def purge(ws: Workspace, only: Sequence[str] = ()) -> list[str]:
    """Delete what was forgotten: each note, and the original a record was
    filed from (writer). ``only`` limits it to the ids the owner was shown and
    confirmed. Returns what was done and what brainkit cannot reach, as
    sentences."""
    bronze._require_writer(ws, "purging")
    _not_during_a_job(ws)
    files = _files(ws)
    done: list[str] = []
    with _writer_lock(ws.bundle):
        for slug in waiting(ws):
            if only and slug not in only:
                continue
            path = files[slug]
            meta = parse_note(path.read_text(encoding="utf-8")).meta
            # Before the file goes: its former ids stay forgotten after it.
            claims, own = _claims(ws), hidden(ws.bundle)
            late = {
                old: {
                    "at": _now(),
                    "forgotten": True,
                    "former_of": sorted({*claims.get(old, ()), slug}),
                }
                for old in _former_ids(files, slug)
                if old not in own and slug not in claims.get(old, ())
            }
            if late:
                _save(ws, {**_own(ws), **late})
            for original in _originals(ws, path, meta):
                _remove_tree(original) if original.is_dir() else original.unlink()
            path.unlink()
            done.append(f"deleted {slug}")
        if done:
            build_index(ws.bundle)
    if done:
        refresh_projections(ws.bundle)
        done.append(
            "not reached: copies in Git history, in other machines' folders "
            "until they sync, in session transcripts, and the file itself if it "
            "is still in a drop/ folder"
        )
    return done


_LABEL = re.compile(r"^sensitivity:.*\n", re.MULTILINE)


def label(ws: Workspace, ref: str, level: str) -> str:
    """Relabel one note (writer); returns what happened, as a sentence.

    Only the writer does it: its copy of an original is the current one, and a
    mirror relabelling its own, older copy would put old text back on top.
    Pages built from a note that becomes more private are raised with it.
    """
    if level not in SENSITIVITIES:
        raise CurateError(f"bad label {level!r}: one of {', '.join(SENSITIVITIES)}")
    bronze._require_writer(ws, "relabelling")
    _not_during_a_job(ws)
    files = _files(ws)
    slug = resolve(ws, ref, files)
    path = files[slug]
    text = path.read_text(encoding="utf-8")
    meta = parse_note(text).meta
    if meta.get("type") == "record":
        for item in bronze.items(ws):
            env = item.latest
            if bronze.record_slug(env.channel, env.external_id) != slug:
                continue
            if env.channel != meta.get("channel"):
                continue  # another channel's item that tidies to the same id
            if env.sensitivity == level:
                return f"{slug} is already {level}"
            bronze.capture(
                ws,
                item.payload.read_bytes(),
                channel=env.channel,
                external_id=env.external_id,
                filename=env.filename,
                revision=env.revision,
                occurred=env.occurred,
                title=env.title,
                link=env.link,
                participants=env.participants,
                sensitivity=level,
                scope_reason=f"relabelled {level} by the owner",
            )
            report = bronze.normalize(ws)
            if slug not in report.written:
                raise CurateError(
                    f"{slug} could not be filed again now ({'; '.join(report.pending)})"
                )
            return _relabelled(ws, slug, level, report.raised)
        raise CurateError(f"{slug}: its original is not in raw/, so it keeps its label")
    # The forgotten notes, and the ids forgotten notes used to have, unless a
    # note on file has such an id now (that is another note).
    gone = hidden(ws.bundle) | (forgotten(ws.bundle) - set(files))
    # (Also the former ids of a forgotten note that is still on file, for a
    # list written before former ids were recorded.)
    gone |= {old for held in gone & set(files) for old in _former_ids(files, held)}
    remembered = list(map(_ref_slug, _read_list(meta.get(FORGOTTEN_SOURCES, ""))))
    undone = released(ws.bundle)
    back = [s for s in remembered if s in undone and s in files]
    below = [
        source
        # (A remembered source that is back, not forgotten and on file, is an
        # ordinary source again: its own label is the floor.)
        for source in (
            *map(_ref_slug, _read_list(meta.get("derived_from", ""))),
            *remembered,
        )
        if source in files
        and source not in gone
        and (source not in remembered or source in back)
        and sensitivity_rank(
            parse_note(files[source].read_text(encoding="utf-8")).meta.get(
                "sensitivity"
            )
        )
        > SENSITIVITIES.index(level)
    ]
    lost = sorted(
        {
            *(
                source
                for source in map(_ref_slug, _read_list(meta.get("derived_from", "")))
                if source in gone
            ),
            # Remembered and still forgotten, or deleted: nothing can vouch.
            *(s for s in remembered if s not in back),
        }
    )
    if lost and sensitivity_rank(meta.get("sensitivity")) > SENSITIVITIES.index(level):
        # What it was built from is forgotten (and maybe deleted): nothing is
        # left to say that the page may be read more widely than it is.
        raise CurateError(
            f"{slug} is built from {', '.join(lost[:5])}, which you asked to "
            "forget: it keeps its label"
        )
    if below:
        raise CurateError(
            f"{slug} is built from {', '.join(below[:5])}, which "
            f"{'is' if len(below) == 1 else 'are'} more private than {level}: "
            "relabel those first"
        )
    line = f'sensitivity: "{level}"\n'
    if _LABEL.search(text.split("\n---\n", 1)[0] + "\n"):
        updated = _LABEL.sub(line, text, count=1)
    elif text.startswith("---\n"):
        updated = text.replace("---\n", f"---\n{line}", 1)
    else:
        raise CurateError(f"{slug} has no frontmatter to label")
    with _writer_lock(ws.bundle):
        _atomic_write(path, updated)
    return _relabelled(ws, slug, level)


def _relabelled(
    ws: Workspace, slug: str, level: str, already: Sequence[str] = ()
) -> str:
    raised = sorted({*already, *raise_derived(ws.bundle)})
    refresh_projections(ws.bundle)
    said = f"{slug} is now {level}"
    if raised:
        said += f"; raised with it, because they are built from it: {', '.join(raised)}"
    return said
