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

from brainkit import Note, bronze, parse_note, sessions
from brainkit.brain import (
    FORGOTTEN_FILENAME,
    FORGOTTEN_SOURCES,
    LABELS,
    NOTES_DIRNAME,
    RECORDS_DIRNAME,
    RESERVED_FILENAMES,
    SENSITIVITIES,
    SOURCES_DIRNAME,
    TOPICS_DIRNAME,
    _alias_map,
    _atomic_write,
    _by_slug,
    _forgotten_rows,
    _read_list,
    _ref_slug,
    _unknown_rank,
    _writer_lock,
    build_index,
    forgotten,
    hidden,
    in_job_window,
    raise_derived,
    refresh_projections,
    released,
    sensitivity_rank,
    use_of,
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
    own = set(hidden(ws.bundle))
    changed: list[str] = []
    touched = False
    for ref in refs:
        for slug in _family(resolve(ws, ref, files), files):
            if (slug in own) == undo:
                rows[slug] = {"at": _now(), "forgotten": not undo, "reason": reason}
                if claims.get(slug):  # what the id was a former id of stays on record
                    rows[slug]["former_of"] = sorted(claims[slug])
                own.symmetric_difference_update({slug})
                changed.append(slug)
            # Its former ids are forgotten with it: a page may still cite it by
            # one, and after a purge nothing else would say that id was this
            # note. The list only ever ADDS a note's name to such an id; the id
            # is forgotten for as long as any note it names is, so an undo has
            # nothing to take back.
            for old in () if undo else _former_ids(files, slug, every=True):
                if slug not in claims.setdefault(old, set()):
                    claims[old].add(slug)
                    rows[old] = _former_row(old, rows.get(old), claims)
                    touched = True
    if changed or touched:
        _save(ws, rows)
    return changed


def _claims(ws: Workspace) -> dict[str, set[str]]:
    """Each id -> the notes the lists say once had it as a former id."""
    return {
        old: set(names)
        for old, (_gone, names) in _forgotten_rows(ws.bundle).items()
        if names
    }


def _former_row(
    old: str, mine: Mapping[str, object] | None, claims: Mapping[str, set[str]]
) -> dict[str, object]:
    """The list row for an id some forgotten note used to have: this machine's
    row for it with the names added. It says nothing new about the note that
    HAS the id: with no row yet, an undated one that any real word outranks."""
    base = dict(mine) if mine else {"at": "", "forgotten": False}
    return {**base, "former_of": sorted(claims[old])}


def _former_ids(
    files: Mapping[str, Path], slug: str, *, every: bool = False
) -> list[str]:
    """The ids a note used to have, except any that another note has now.
    (``every``: those too. The list records them all, because which note has
    an id changes; whoever reads the list decides by who has it THEN.)"""
    meta = parse_note(files[slug].read_text(encoding="utf-8")).meta
    return [
        old
        for old in map(_ref_slug, _read_list(meta.get("aliases", "")))
        if old and old != slug and (every or old not in files)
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
    gone = hidden(ws.bundle)  # the sessions themselves, never an id one once had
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
    if kind == "source" and level == notes / SOURCES_DIRNAME:
        # The copies of the page that were replaced since.
        held = level / ".captures" / path.stem
        return [held] if held.is_dir() else []
    return []


def _keep_private_what_it_fed(
    files: Mapping[str, Path], slug: str, meta: Mapping[str, str]
) -> None:
    """Before a private source of a research run is deleted: the run's pages,
    which were written from it, say "private" in today's word. Once the source
    is gone nothing else records that they rest on it, and an older setup's
    default label would be taken for nobody's decision (`privacy research`)."""
    from brainkit import privacy

    if meta.get("type") != "source" or not privacy.is_private(meta.get("sensitivity")):
        return
    runs = {meta.get("project", ""), *_read_list(meta.get("projects", ""))} - {""}
    line = f'sensitivity: "{privacy.PRIVATE}"\n'
    for other, path in files.items():
        if other == slug or not path.is_file():
            continue  # (itself, or a note this same purge deleted a moment ago)
        text = path.read_text(encoding="utf-8")
        page = parse_note(text).meta
        project = page.get("project", "")
        if (
            page.get("type") in ("topic", "domain", "report")
            and page.get("sensitivity") == privacy.OLD_SETUP_DEFAULT
            and any(run == project or run.startswith(f"{project}/") for run in runs)
            and project
        ):
            head, fence, rest = text.partition("\n---\n")
            head = _LABEL.sub(line, head + "\n", count=1).rstrip("\n")
            _atomic_write(path, f"{head}{fence}{rest}")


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
            claims, mine = _claims(ws), _own(ws)
            late: dict[str, dict[str, object]] = {}
            for old in _former_ids(files, slug, every=True):
                if slug not in claims.setdefault(old, set()):
                    claims[old].add(slug)
                    late[old] = _former_row(old, mine.get(old), claims)
            if late:
                _save(ws, {**_own(ws), **late})
            _keep_private_what_it_fed(files, slug, meta)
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
_USE = re.compile(r"^use(?:_set)?:.*\n", re.MULTILINE)


def label(ws: Workspace, ref: str, level: str, use: str | None = None) -> str:
    """Relabel one note (writer); returns what happened, as a sentence.

    Only the writer does it: its copy of an original is the current one, and a
    mirror relabelling its own, older copy would put old text back on top.
    Pages built from a note that becomes more private are raised with it.

    ``use`` says what may be used from a private note, in the owner's words
    ("" takes the note away; None leaves it as it is). A public note has none.
    """
    if level not in LABELS:
        raise CurateError(f"bad label {level!r}: one of {', '.join(LABELS)}")
    private = level != SENSITIVITIES[0]
    if use and not private:
        raise CurateError("a use note is for a private note: a public one needs none")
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
            said = (
                " ".join((env.use if use is None else use).split()) if private else ""
            )
            if (env.sensitivity, env.use) == (level, said):
                return f"{slug} is already {level}" + (f"; use: {said}" if said else "")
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
                relabel=True,
                use=said,
                gold=env.gold,
                # (A relabel changes the label and the use note, nothing
                # else: what replaced what stays as it is.)
                replaces=env.replaces,
                replaced_by=env.replaced_by,
            )
            report = bronze.normalize(ws)
            if slug not in report.written:
                raise CurateError(
                    f"{slug} could not be filed again now ({'; '.join(report.pending)})"
                )
            return _relabelled(ws, slug, level, report.raised, said)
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
    old = _alias_map(_by_slug(ws.bundle))
    below = [
        source
        # (A remembered source that is back, not forgotten and on file, is an
        # ordinary source again: its own label is the floor.)
        # (A source named by an id it used to have is that source.)
        for source in dict.fromkeys(
            old.get(name, name)
            for name in (
                *map(_ref_slug, _read_list(meta.get("derived_from", ""))),
                *remembered,
            )
        )
        if source in files
        and source not in gone
        and (source not in remembered or source in back)
        and sensitivity_rank(
            parse_note(files[source].read_text(encoding="utf-8")).meta.get(
                "sensitivity"
            )
        )
        > sensitivity_rank(level)
    ]
    # (In a brain with sub-brains, a source it has no note for, under that id
    # or as an old id of one, may be a sub-brain's: nothing here can vouch.)
    known = {*files, *old}
    foreign = [
        source
        for source in map(_ref_slug, _read_list(meta.get("derived_from", "")))
        if source not in known
        and source not in gone
        and _unknown_rank(ws.bundle) > sensitivity_rank(level)
    ]
    if foreign:
        raise CurateError(
            f"{slug} is built from {', '.join(foreign[:5])}, which this brain has "
            "no note for (a sub-brain's?): it stays as private as it is. File "
            "such a page in the brain its sources are in"
        )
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
    if lost and sensitivity_rank(meta.get("sensitivity")) > sensitivity_rank(level):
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
    said = " ".join((use_of(meta) if use is None else use).split())
    said = said if private else ""
    line = f'sensitivity: "{level}"\n'
    if said:
        # (With the mark that it is the owner's: a `use:` line with no such
        # mark beside it is a document's own, and counts for nothing.)
        line += f"use: {json.dumps(said, ensure_ascii=False)}\n"
        line += f'use_set: "{bronze._now()}"\n'
    head, fence, rest = text.partition("\n---\n")
    if not (text.startswith("---\n") and fence):
        raise CurateError(f"{slug} has no frontmatter to label")
    head = _USE.sub("", head + "\n")
    if _LABEL.search(head):
        head = _LABEL.sub(line, head, count=1)
    else:
        head = head.replace("---\n", f"---\n{line}", 1)
    with _writer_lock(ws.bundle):
        _atomic_write(path, f"{head.rstrip(chr(10))}{fence}{rest}")
    return _relabelled(ws, slug, level, use=said)


def gold(ws: Workspace, ref: str, *, undo: bool = False, why: str = "") -> str:
    """Declare one captured original gold: what the owner said is true, in its
    own words (writer). ``undo`` takes that back. Only an original the brain
    keeps can be gold: it is never a page someone or something wrote here."""
    bronze._require_writer(ws, "declaring gold")
    _not_during_a_job(ws)
    files = _files(ws)
    slug = resolve(ws, ref, files)
    meta = parse_note(files[slug].read_text(encoding="utf-8")).meta
    if meta.get("type") != "record":
        raise CurateError(
            f"{slug} is not an original the brain keeps (it is a "
            f"{meta.get('type') or 'page'}): capture what the owner declared, "
            "in their words, with `capture --gold`"
        )
    for item in bronze.items(ws):
        env = item.latest
        if bronze.record_slug(env.channel, env.external_id) != slug:
            continue
        if env.channel != meta.get("channel"):
            continue  # another channel's item that tidies to the same id
        if bool(env.gold) != undo:
            return f"{slug} is {'gold already' if env.gold else 'not gold'}"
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
            sensitivity=env.sensitivity,
            scope_reason=why
            or ("no longer gold" if undo else "declared gold by the owner"),
            # (Declaring gold changes nothing else: the label the item has by
            # now stands, also one set a moment ago. Only taking gold away
            # has to overrule what is held.)
            relabel=undo,
            replaces=env.replaces,
            replaced_by=env.replaced_by,
            use=env.use,
            gold="" if undo else bronze.gold_stamp(ws),
        )
        report = bronze.normalize(ws)
        if slug not in report.written:
            raise CurateError(
                f"{slug} could not be filed again now ({'; '.join(report.pending)})"
            )
        refresh_projections(ws.bundle)
        return f"{slug} is {'no longer gold' if undo else 'gold now'}"
    raise CurateError(f"{slug}: its original is not in raw/")


def gold_like(ws: Workspace, slug: str, limit: int = 3) -> list[tuple[str, str, str]]:
    """Gold the brain already holds that speaks of what ``slug`` speaks of:
    (id, title, date), the closest first. For the one question "does this
    replace that?"."""
    from brainkit.brain import Corpus, search

    corpus = Corpus(ws.bundle)
    if slug not in corpus.by_slug:
        return []
    note = corpus.by_slug[slug][1]
    words = " ".join(f"{note.title} {note.body}".split()[:40])
    found = []
    for hit in search(ws.bundle, words, limit=20, kind="record", corpus=corpus):
        meta = corpus.by_slug[hit.slug][1].meta
        if hit.slug != slug and meta.get("gold"):
            found.append((hit.slug, hit.title, str(meta.get("occurred") or "")[:10]))
    return found[:limit]


def _relabelled(
    ws: Workspace,
    slug: str,
    level: str,
    already: Sequence[str] = (),
    use: str = "",
) -> str:
    raised = sorted({*already, *raise_derived(ws.bundle)})
    refresh_projections(ws.bundle)
    if slug in raised:
        # It was put back at once: it is built from notes that are more
        # private (a research run's page from that run's sources).
        return (
            f"{slug} stays private: it is built from notes that are. Relabel "
            "those first (for a whole research run: brainkit privacy research)"
        )
    said = f"{slug} is now {level}" + (f"; use: {use}" if use else "")
    if raised:
        said += f"; raised with it, because they are built from it: {', '.join(raised)}"
    return said


_RESEARCH_KINDS = ("source", "report", "topic", "domain", "category", "entity")


def open_research(ws: Workspace, *, dry_run: bool = True) -> dict[str, object]:
    """Make public what research runs brought in from the public web.

    For a brain whose research notes were all filed private by an older
    setup's default, not by anyone's choice. Only a note of a research run
    that still carries that default's word (``restricted``) is looked at: one
    the owner labelled with today's word, or a page that belongs to no run,
    is theirs and stays as it is. Every such archived source is read:
    one that names a private term, sits with a use note or looks like it holds
    a credential stays as it is, and so does every page of a run that still
    has a private source (its summary may speak of it). A source that was not
    fetched from a web address also stays private when it marks itself so
    ("confidential"); in a page that is on the web, those words are part of
    what it says, not a mark on our copy of it.
    Captured records are never touched. Returns the counts and the ids that
    stay private; with ``dry_run`` nothing is written.
    """
    from brainkit import privacy, trust
    from brainkit.brain import _iter_notes, _run_derivations

    bronze._require_writer(ws, "relabelling")
    _not_during_a_job(ws)

    everything = _iter_notes(ws.bundle, with_forgotten=True)
    # A research run is what a topic or a domain page was written for: a page
    # someone imported with a `source` of its own belongs to none.
    runs = {
        note.meta.get("project", "")
        for _path, note in everything
        if note.meta.get("type") in ("topic", "domain")
    } - {""}

    def of_a_run(note: Note) -> bool:
        meta = note.meta
        named = {meta.get("project", ""), *_read_list(meta.get("projects", ""))} - {""}
        # (Every one of them: a page someone imported that a run later cited
        # too is still that someone's page.)
        return bool(named) and named <= runs

    notes = [
        (path, note)
        for path, note in everything
        if note.meta.get("type") in _RESEARCH_KINDS and of_a_run(note)
    ]
    kept: dict[str, str] = {}  # id -> why it stays private
    forgotten = hidden(ws.bundle)
    opened: list[Path] = []
    # (What is private and no run's to open stays so, and so does every page
    # built from it.)
    candidates = {path for path, _note in notes}
    private_now: set[str] = {
        note.meta.get("slug") or path.stem
        for path, note in everything
        if path not in candidates and privacy.is_private(note.meta.get("sensitivity"))
    }
    for path, note in notes:
        slug = note.meta.get("slug") or path.stem
        if note.meta.get("type") != "source":
            continue
        if not privacy.is_private(note.meta.get("sensitivity")):
            continue
        if note.meta.get("sensitivity") != privacy.OLD_SETUP_DEFAULT:
            kept[slug] = "it was labelled by hand"
            private_now.add(slug)
            continue
        if slug in forgotten:
            # (Not opened, and what was written from it stays private too.)
            kept[slug] = "the owner asked to forget it"
            private_now.add(slug)
            continue
        project = str(note.meta.get("content_from") or "")
        if project not in runs:
            # (A page someone imported whose address a run cited too: the
            # text is theirs, not something a run fetched from the web.)
            kept[slug] = "its text was not fetched by a research run"
            private_now.add(slug)
            continue
        pack = ws.raw / bronze.RESEARCH_CHANNEL / project.split("/")[0]
        if (pack / bronze.PRIVATE_PACK).is_file():
            kept[slug] = "its run came from a folder marked private"
            private_now.add(slug)
            continue
        if note.meta.get("derived_from") or note.meta.get(FORGOTTEN_SOURCES):
            # (Someone's own text was merged into it: it is as private as
            # what that was built from, which is not this command's to judge.)
            kept[slug] = "it is built from other notes"
            private_now.add(slug)
            continue
        text = f"{note.title}\n{note.body}"
        on_the_web = str(note.meta.get("url") or "").startswith(("http://", "https://"))
        why = (
            "it has a use note"
            if use_of(note.meta)
            else f'it names "{privacy.named_term(ws, text)}"'
            if privacy.named_term(ws, text)
            else f'it says "{privacy.marker(text)}"'
            if privacy.marker(text) and not on_the_web
            else "it looks like it holds a credential"
            if "secret" in trust.labels(text)
            else ""
        )
        if why:
            kept[slug] = why
            private_now.add(slug)
        else:
            opened.append(path)
    # (Over every note: a page is built from a source this command leaves alone, too.)
    built = _run_derivations(everything)
    # (In the order pages are built from one another: a domain after its topics.)
    for path, note in sorted(
        notes, key=lambda found: _RESEARCH_KINDS.index(found[1].meta["type"])
    ):
        slug = note.meta.get("slug") or path.stem
        if note.meta.get("type") == "source":
            continue
        if not privacy.is_private(note.meta.get("sensitivity")):
            continue
        if use_of(note.meta):
            kept[slug] = "it has a use note"
            private_now.add(slug)
            continue
        if note.meta.get("sensitivity") != privacy.OLD_SETUP_DEFAULT:
            kept[slug] = "it was labelled by hand"
            private_now.add(slug)
            continue
        named = privacy.named_term(ws, note.title, note.body)
        if named:
            kept[slug] = f'it names "{named}"'
            private_now.add(slug)
            continue
        root_run = str(note.meta.get("project") or "").split("/")[0]
        if (
            root_run
            and (
                ws.raw / bronze.RESEARCH_CHANNEL / root_run / bronze.PRIVATE_PACK
            ).is_file()
        ):
            kept[slug] = "its run came from a folder marked private"
            private_now.add(slug)
            continue
        held = [name for name in built.get(slug, ()) if name in private_now]
        if held:
            kept[slug] = f"{len(held)} of the notes it is built from stay private"
            private_now.add(slug)  # (a domain over this topic stays so too)
        else:
            opened.append(path)
    if opened and not dry_run:
        line = 'sensitivity: "public"\n'
        with _writer_lock(ws.bundle):
            for path in opened:
                text = path.read_text(encoding="utf-8")
                head, fence, rest = text.partition("\n---\n")
                head = _LABEL.sub(line, head + "\n", count=1).rstrip("\n")
                _atomic_write(path, f"{head}{fence}{rest}")
            build_index(ws.bundle)
        refresh_projections(ws.bundle)
    return {
        "opened": len(opened),
        "kept": kept,
        "written": bool(opened) and not dry_run,
    }
