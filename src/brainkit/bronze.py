"""Bronze: verbatim captures, and the deterministic step that turns them into notes.

    raw/                              # written by the writer only, write-once
    ├── <channel>/<key>/
    │   ├── <sha12>.<ext>             # a payload exactly as it arrived
    │   ├── <sha12>.meta.json         # its envelope: identity, when, who, sensitivity
    │   └── tombstone.json            # the owner said the item is gone upstream
    └── research/<run>/               # researchkit packs
    inbox/<machine>/<batch>/          # what a machine captured, awaiting the writer
        ├── batch.json                # manifest: every file with its size and sha256
        └── <payload> + <payload>.envelope.json

**One publisher.** Any machine may capture, but only the writer puts bytes
into ``raw/``. A mirror publishes a *batch* into its own inbox; the writer
admits a batch only once every file its manifest lists has arrived intact
(sync copies file by file, so a batch can be seen half-transferred). That
keeps every path single-writer, gives revisions one order, and means a torn
transfer is retried instead of being frozen in place.

**Write-once.** A capture never edits anything: a new revision of an item is a
new payload beside the old one, named by its content hash.

**Normalize** is the silver step and involves no model. It converts the
latest revision of every item to markdown and files it as a ``type: record``
note through the same gate every other write uses, then ingests any research
pack the bundle has not seen. It is a pure function of ``raw/`` plus what the
bundle already holds, so running it twice does nothing.

Deletion upstream is never inferred. An incremental pull lists what changed,
not what exists, so "absent from the last two pulls" proves nothing; an item
is tombstoned only when the owner says so (:func:`tombstone`).
"""

from __future__ import annotations

import dataclasses
import datetime as dt
import hashlib
import html.parser
import json
import os
import re
import shutil
import subprocess
import tempfile
import time
from collections import Counter
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass, field
from email import message_from_bytes, policy
from pathlib import Path

from brainkit import parse_note, privacy, sessions, workspace
from brainkit.brain import (
    LABELS,
    NOTES_DIRNAME,
    RECORDS_DIRNAME,
    SENSITIVITIES,
    _atomic_write,
    _frontmatter,
    _safe_slug,
    _typed_meta,
    build_index,
    hidden,
    in_job_window,
    ingest_notes,
    ingest_research_project,
    outside_job,
    sensitivity_rank,
)
from brainkit.workspace import INBOX_DIRNAME, STATE_DIRNAME, Workspace

ENVELOPE_SCHEMA = "brainkit.capture/1"
BATCH_SCHEMA = "brainkit.batch/1"
RESEARCH_CHANNEL = "research"
RECORDS_NAMESPACE = "records"
TOMBSTONE_FILENAME = "tombstone.json"
BATCH_MANIFEST = "batch.json"
META_SUFFIX = ".meta.json"
ENVELOPE_SUFFIX = ".envelope.json"
# Notes a mirror forwarded for the gate; the forwarding command consumes them.
FORWARDED_PREFIX = "notes-"
PACK_PREFIX = "pack-"
# In a stored pack that came from a folder the owner marked private.
PRIVATE_PACK = ".brainkit-private"

_CHANNEL = re.compile(r"^[a-z0-9][a-z0-9_-]{0,31}$")
_EXT = re.compile(r"^\.[A-Za-z0-9]{1,8}$")
_TEXT_EXTENSIONS = frozenset({"", ".md", ".markdown", ".txt", ".text", ".log"})
_PANDOC_EXTENSIONS = frozenset({".docx", ".odt", ".rtf", ".pptx", ".epub"})
# Plain-text formats that are not prose: kept whole, inside a code fence.
_CODE_EXTENSIONS = frozenset(
    {
        ".py", ".js", ".ts", ".tsx", ".jsx", ".go", ".rs", ".java", ".kt", ".swift",
        ".c", ".h", ".cpp", ".cs", ".rb", ".php", ".sh", ".sql", ".css", ".toml",
        ".yaml", ".yml", ".ini", ".cfg", ".xml", ".csv", ".tsv", ".rst", ".adoc",
    }
)  # fmt: skip
TOMBSTONES_FILE = "tombstones.json"
TOMBSTONE_PREFIX = "tomb-"
# One section per this many minutes of a transcript, so a hit can be cited by
# the moment it was said and a two-hour call is not one undivided wall.
_TRANSCRIPT_SECTION_MINUTES = 5
_RECEIPTS_KEPT = 1000
_FORWARDED_KEPT_SECONDS = 24 * 3600
# What ingest never reads, and what would double a workspace's size for nothing.
_PACK_SKIP = shutil.ignore_patterns("brain", "repos", "__pycache__", ".DS_Store")


class CaptureError(ValueError):
    """A capture was refused: nothing was written."""


@dataclass(frozen=True)
class Envelope:
    """What is known about one captured revision of one upstream item."""

    channel: str
    external_id: str
    sha256: str
    filename: str
    size: int
    captured_at: str
    captured_by: str
    revision: str = ""
    occurred: str = ""
    title: str = ""
    link: str = ""
    participants: tuple[str, ...] = ()
    sensitivity: str = "internal"
    scope_reason: str = ""
    # For a private item: what the owner said may be used from it.
    use: str = ""
    # Set when the owner declared it gold: when, and on which machine.
    gold: str = ""
    # The owner's word that this item takes the place of another (the id of
    # that note), or that another took its place. Both stay; the one that was
    # replaced is labelled so and comes last in a search.
    replaces: str = ""
    replaced_by: str = ""

    def to_json(self) -> dict[str, object]:
        return {
            **({"use": self.use} if self.use else {}),
            **({"gold": self.gold} if self.gold else {}),
            **({"replaces": self.replaces} if self.replaces else {}),
            **({"replaced_by": self.replaced_by} if self.replaced_by else {}),
            "schema": ENVELOPE_SCHEMA,
            "channel": self.channel,
            "external_id": self.external_id,
            "sha256": self.sha256,
            "filename": self.filename,
            "size": self.size,
            "captured_at": self.captured_at,
            "captured_by": self.captured_by,
            "revision": self.revision,
            "occurred": self.occurred,
            "title": self.title,
            "link": self.link,
            "participants": list(self.participants),
            "sensitivity": self.sensitivity,
            "scope_reason": self.scope_reason,
        }


@dataclass(frozen=True)
class Item:
    """One upstream item: every captured revision, oldest first."""

    directory: Path
    revisions: tuple[Envelope, ...]
    tombstone: Mapping[str, object] | None = None

    @property
    def latest(self) -> Envelope:
        return self.revisions[-1]

    @property
    def channel(self) -> str:
        return self.latest.channel

    @property
    def key(self) -> str:
        return self.directory.name

    @property
    def payload(self) -> Path:
        return self.directory / self.latest.filename


def gold_stamp(ws: Workspace) -> str:
    """What is written on an item the owner declares gold: when, and where."""
    return f"{_now()} on {ws.machine}"


def _now() -> str:
    # Microseconds: revisions are ordered by when they were seen, and two can
    # arrive within one second.
    return dt.datetime.now(dt.UTC).isoformat(timespec="microseconds")


def _scratch(parent: Path, name: str) -> Path:
    """A fresh private directory under ``parent`` to build something in before
    it is renamed into place. The ``.…tmp-`` name is what sync and admit skip."""
    parent.mkdir(parents=True, exist_ok=True)
    return Path(tempfile.mkdtemp(prefix=f".{name}.tmp-", dir=parent))


def item_key(external_id: str) -> str:
    """A directory name for an upstream id: readable, and unique by hash."""
    slug = re.sub(r"[^a-z0-9]+", "-", external_id.lower()).strip("-")[:40]
    digest = hashlib.sha1(external_id.encode("utf-8")).hexdigest()[:8]
    return f"{slug}-{digest}" if slug else digest


def record_slug(channel: str, external_id: str) -> str:
    """The id of an item's record note: a function of its identity alone.

    Records are rebuilt from ``raw/``; a slug taken from the title would move
    when the title did and break every ``derived_from`` that names it.
    """
    # As the note gate will write it (it tidies a slug: "web_pages" becomes
    # "web-pages"), so that the id asked for is the id on file.
    return _safe_slug(f"{channel[:10]}-{item_key(external_id)}")


def _text(value: object) -> str:
    return " ".join(str(value).split()) if isinstance(value, str | int | float) else ""


def _strings(value: object) -> tuple[str, ...]:
    if not isinstance(value, list | tuple):
        return ()
    return tuple(text for text in (_text(item) for item in value) if text)


def _iso(text: str) -> str:
    """``text`` when it is an ISO date or date-time, else "" — a free-form
    "last Tuesday" from an agent must not become a note's date."""
    try:
        dt.datetime.fromisoformat(text)
    except ValueError:
        return ""
    return text


def _write_new(path: Path, data: bytes, mode: int = 0o444) -> None:
    """Create ``path`` with ``data``; an existing file is left exactly as it is.

    Bronze names are content-addressed, so a second writer of the same path is
    writing the same bytes. The temp name is what sync excludes.
    """
    if path.exists():
        return
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(f".{path.name}.tmp-{os.getpid()}")
    try:
        tmp.write_bytes(data)
        os.chmod(tmp, mode)
        os.replace(tmp, path)
    finally:
        tmp.unlink(missing_ok=True)


def _json_bytes(value: object) -> bytes:
    return (
        json.dumps(value, ensure_ascii=False, indent=1, sort_keys=True) + "\n"
    ).encode()


def _require_writer(ws: Workspace, what: str) -> None:
    if not workspace.writes(ws):
        clash = workspace.role_conflict(ws.root)
        if clash:
            raise CaptureError(str(clash["text"]))
        raise CaptureError(
            f"{what} runs on the writer ({ws.writer}); this machine is {ws.machine}"
        )


def _envelope(
    ws: Workspace,
    payload: bytes,
    fields: Mapping[str, object],
) -> Envelope:
    """Validate what a caller (or an agent's sidecar) said about a payload."""
    channel = str(fields.get("channel") or "")
    if not _CHANNEL.match(channel) or channel == RESEARCH_CHANNEL:
        raise CaptureError(
            f"bad channel {channel!r}: lowercase letters, digits, '-' or '_' "
            f"(and not {RESEARCH_CHANNEL!r}, which holds researchkit packs)"
        )
    external_id = str(fields.get("external_id") or "").strip()
    if not external_id:
        raise CaptureError("an item needs an external_id (its id in the source)")
    sensitivity = str(fields.get("sensitivity") or "internal")
    if sensitivity not in LABELS:
        raise CaptureError(
            f"bad sensitivity {sensitivity!r}: one of {', '.join(LABELS)}"
        )
    if not payload:
        raise CaptureError(f"{channel}:{external_id}: empty payload")
    digest = hashlib.sha256(payload).hexdigest()
    filename = str(fields.get("filename") or "")
    ext = Path(filename).suffix.lower()
    return Envelope(
        channel=channel,
        external_id=external_id,
        sha256=digest,
        filename=f"{digest[:12]}{ext if _EXT.match(ext) else ''}",
        size=len(payload),
        captured_at=_text(fields.get("captured_at")) or _now(),
        captured_by=_text(fields.get("captured_by")) or ws.machine,
        revision=_text(fields.get("revision")),
        occurred=_iso(_text(fields.get("occurred"))),
        title=_text(fields.get("title")) or Path(filename).stem or external_id,
        link=_text(fields.get("link")),
        participants=_strings(fields.get("participants")),
        sensitivity=sensitivity,
        scope_reason=_text(fields.get("scope_reason")),
        # (Only a private item has one: a public one may be used as it is.)
        use=_text(fields.get("use")) if sensitivity != SENSITIVITIES[0] else "",
        gold=_text(fields.get("gold")),
        replaces=_text(fields.get("replaces")),
        replaced_by=_text(fields.get("replaced_by")),
    )


def _read_envelope(path: Path) -> Envelope:
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError) as e:
        raise CaptureError(f"{path}: unreadable envelope ({e})") from e
    if not isinstance(data, dict) or data.get("schema") != ENVELOPE_SCHEMA:
        raise CaptureError(f"{path}: not a {ENVELOPE_SCHEMA} envelope")
    size = data.get("size")
    return Envelope(
        channel=str(data.get("channel", "")),
        external_id=str(data.get("external_id", "")),
        sha256=str(data.get("sha256", "")),
        filename=str(data.get("filename", "")),
        size=size if isinstance(size, int) else 0,
        captured_at=str(data.get("captured_at", "")),
        captured_by=str(data.get("captured_by", "")),
        revision=str(data.get("revision", "")),
        occurred=str(data.get("occurred", "")),
        title=str(data.get("title", "")),
        link=str(data.get("link", "")),
        participants=_strings(data.get("participants")),
        sensitivity=str(data.get("sensitivity", "internal")),
        scope_reason=str(data.get("scope_reason", "")),
        use=str(data.get("use", "")),
        gold=str(data.get("gold", "")),
        replaces=str(data.get("replaces", "")),
        replaced_by=str(data.get("replaced_by", "")),
    )


# What seeing the same bytes again can still say something new about.
# (Its label and where it is cited from. Not the wording a capturer chose for
# a title or a reason: that would file a new observation on every pull.)
_DESCRIBED = (
    "revision",
    "link",
    "sensitivity",
    "use",
    "gold",
    "replaces",
    "replaced_by",
)


def _revisions(directory: Path) -> list[Envelope]:
    """Every observation of one item, oldest first.

    Ordered by when each was SEEN (not when it reached the writer): a laptop
    coming back online must not put an older observation on top of a newer one.
    """
    found: list[tuple[str, bool, str, Envelope]] = []
    for path in sorted(directory.glob(f"*{META_SUFFIX}")):
        try:
            envelope = _read_envelope(path)
        except CaptureError:
            continue
        if (directory / envelope.filename).is_file():
            # At the same instant, a second look at known bytes is the later one.
            again = path.name != f"{envelope.sha256[:12]}{META_SUFFIX}"
            found.append((envelope.captured_at, again, envelope.sha256, envelope))
    return [envelope for *_key, envelope in sorted(found, key=lambda row: row[:3])]


# The drop folder's channel, and how it describes what it takes (see
# :mod:`brainkit.drop`).
DROP_CHANNEL = "drop"
STATEMENTS_CHANNEL = "statements"
OWNER_SAID_PUBLIC = "the owner said it is public"
DROPPED = "dropped into the workspace"
WATCHED = "in a folder the brain watches"


def _store(
    ws: Workspace, payload: bytes, envelope: Envelope, *, relabel: bool = False
) -> tuple[Envelope, bool]:
    """:func:`_store_one`, and then: what describes the item is made as private
    as the item has just become (a description kept while a picture was still
    public does not stay behind when the picture is made private)."""
    stored, created = _store_one(ws, payload, envelope, relabel=relabel)
    if created and not stored.external_id.endswith(_DESCRIPTION_SUFFIX):
        directory = (
            ws.raw
            / stored.channel
            / item_key(f"{stored.external_id}{_DESCRIPTION_SUFFIX}")
        )
        said = _revisions(directory)
        if said and sensitivity_rank(stored.sensitivity) > sensitivity_rank(
            said[-1].sensitivity
        ):
            _store_one(
                ws,
                (directory / said[-1].filename).read_bytes(),
                dataclasses.replace(
                    said[-1],
                    sensitivity=stored.sensitivity,
                    use=said[-1].use or stored.use,
                    scope_reason="it describes a private original",
                    captured_at=_now(),
                ),
            )
    return stored, created


def _store_one(
    ws: Workspace, payload: bytes, envelope: Envelope, *, relabel: bool = False
) -> tuple[Envelope, bool]:
    """Put one observation of an item into ``raw/`` (writer).

    Seeing an item again never makes it less private than it is here: only the
    owner's own relabel (``relabel``) does. A capture that arrives with a
    weaker label (from a machine that has not heard, from a source whose
    setting changed, from an old writer sending what it held) keeps the label
    the item has.

    The same bytes, described the same way, while they are still what the item
    says: a no-op. But bytes seen again after the item moved on (a file
    reverted to what it was) or described differently (another sensitivity,
    another commit) are news: the payload is already kept, so only a second
    envelope is written, and it becomes the item's latest.
    """
    directory = ws.raw / envelope.channel / item_key(envelope.external_id)
    if envelope.external_id.endswith(_DESCRIPTION_SUFFIX) and not relabel:
        # What someone wrote down of a picture or a recording says what that
        # holds: it is at least as private, and used as that may be used.
        described = _revisions(
            ws.raw
            / envelope.channel
            / item_key(envelope.external_id.removesuffix(_DESCRIPTION_SUFFIX))
        )
        if described and sensitivity_rank(described[-1].sensitivity) > sensitivity_rank(
            envelope.sensitivity
        ):
            envelope = dataclasses.replace(
                envelope,
                sensitivity=described[-1].sensitivity,
                use=envelope.use or described[-1].use,
                scope_reason="it describes a private original",
            )
    if not directory.exists() and record_slug(
        envelope.channel, envelope.external_id
    ) in hidden(ws.bundle):
        # Forgotten, and its original deleted: a copy that turns up later (a
        # mirror's old inbox, a machine that was away) does not bring the
        # bytes back. (Its id stays forgotten after a purge, so a record of it
        # would be hidden from every reader anyway.)
        return envelope, False
    # (The owner's own relabel says all three itself: label, use note, gold.)
    held = _revisions(directory) if not relabel else []
    same = bool(held) and held[-1].sha256 == envelope.sha256
    if held and held[-1].sensitivity != envelope.sensitivity:
        # The same dropped or watched file keeps the label its item has HERE,
        # either way: the machine it is on may not have heard yet that the
        # owner relabelled it. Once its text changes it is judged again, and
        # can only become more private by that.
        dropped = (
            envelope.channel == DROP_CHANNEL and envelope.scope_reason == DROPPED
        ) or envelope.scope_reason == WATCHED
        if (dropped and same) or sensitivity_rank(
            held[-1].sensitivity
        ) > sensitivity_rank(envelope.sensitivity):
            envelope = dataclasses.replace(envelope, sensitivity=held[-1].sensitivity)
    if held:
        # An item has the use note it was given when it was first kept, or
        # the one the owner gave it since, which may be none: whatever sees
        # it again (a rescan, a pull from a source with a note of its own, a
        # job that files it once more) changes nothing. `label --use` does.
        # A public item has none.
        kept = held[-1].use if envelope.sensitivity != SENSITIVITIES[0] else ""
        envelope = dataclasses.replace(envelope, use=kept)
    if held and not relabel:
        # Gold is a word about these bytes. The same bytes seen again stay
        # gold, with the day it was declared; other bytes under the same id
        # are not gold until the owner says so of them.
        # (The same bytes declared gold now, for the first time: that is the
        # owner's word too. An agent's sidecar never carries one.)
        envelope = dataclasses.replace(
            envelope,
            gold=(held[-1].gold or envelope.gold) if same else envelope.gold,
            # (What replaced what is about the item, whatever its bytes are
            # now; only the owner's own command changes it.)
            replaces=held[-1].replaces,
            replaced_by=held[-1].replaced_by,
        )
    stored = next(
        (e.filename for e in _revisions(directory) if e.sha256 == envelope.sha256), ""
    )
    if stored and stored != envelope.filename:
        # The same bytes as an earlier observation, under another file name:
        # the payload that is kept is the one to name, or this observation
        # (its label, too) would point at nothing.
        envelope = dataclasses.replace(envelope, filename=stored)
    meta = directory / f"{envelope.sha256[:12]}{META_SUFFIX}"
    if not meta.is_file():
        _write_new(directory / envelope.filename, payload)
        # The envelope is the commit marker: a payload without one is ignored.
        _write_new(meta, _json_bytes(envelope.to_json()))
        return envelope, True
    seen = _revisions(directory)
    latest = seen[-1] if seen else None
    if (
        latest is not None
        and latest.sha256 == envelope.sha256
        and all(getattr(latest, f) == getattr(envelope, f) for f in _DESCRIBED)
    ):
        return latest, False
    stamp = re.sub(r"\D", "", envelope.captured_at)
    again = directory / f"{envelope.sha256[:12]}.{stamp}{META_SUFFIX}"
    if again.is_file():
        return _read_envelope(again), False
    _write_new(again, _json_bytes(envelope.to_json()))
    return envelope, True


def _queue(ws: Workspace, payload: bytes, envelope: Envelope) -> tuple[Envelope, bool]:
    """Publish one revision as an inbox batch (mirror)."""
    # The same observation is published once; another description of the same
    # bytes, or the same bytes at another time, is another batch.
    described = [envelope.channel, envelope.external_id]
    described += [str(getattr(envelope, name)) for name in _DESCRIBED]
    # (And what this machine last saw of the item: the same word said again
    # after the item changed on the writer is a new delivery, not one the
    # writer has a receipt for.)
    held = _revisions(ws.raw / envelope.channel / item_key(envelope.external_id))
    described += [held[-1].captured_at] if held else []
    identity = hashlib.sha1("\0".join(described).encode()).hexdigest()[:8]
    name = f"cap-{envelope.sha256[:12]}-{identity}"
    if (ws.inbox / name).is_dir():
        return envelope, False
    ext = Path(envelope.filename).suffix
    staging = _scratch(ws.local / "staging", name)
    (staging / f"payload{ext}").write_bytes(payload)
    sidecar = {**envelope.to_json(), "filename": f"payload{ext}"}
    (staging / f"payload{ext}{ENVELOPE_SUFFIX}").write_bytes(_json_bytes(sidecar))
    publish_batch(ws, staging, name)
    shutil.rmtree(staging)
    return envelope, True


def capture(
    ws: Workspace,
    payload: bytes,
    *,
    channel: str,
    external_id: str,
    filename: str = "",
    revision: str = "",
    occurred: str = "",
    title: str = "",
    link: str = "",
    participants: Sequence[str] = (),
    sensitivity: str = "internal",
    scope_reason: str = "",
    relabel: bool = False,
    use: str = "",
    gold: str = "",
    replaces: str = "",
    replaced_by: str = "",
) -> tuple[Envelope, bool]:
    """Keep one payload verbatim; returns its envelope and whether it is new.

    On the writer it goes straight into ``raw/``. On a mirror it is published
    to this machine's inbox, and the writer admits it on its next pass; so it
    is while the writer role is changing hands. ``relabel`` is for the owner's
    own relabel, made on the writer: it alone may make an item less private.
    """
    envelope = _envelope(
        ws,
        payload,
        {
            "channel": channel,
            "external_id": external_id,
            "filename": filename,
            "revision": revision,
            "occurred": occurred,
            "title": title,
            "link": link,
            "participants": list(participants),
            "sensitivity": sensitivity,
            "scope_reason": scope_reason,
            "use": use,
            "gold": gold,
            "replaces": replaces,
            "replaced_by": replaced_by,
        },
    )
    # (The role is held while the original is written: it cannot move to
    # another machine between the question and the write.)
    with workspace.writing(ws) as writer:
        if writer:
            with outside_job(ws.bundle) as free:
                if free:
                    return _store(ws, payload, envelope, relabel=relabel)
    # (On the writer while an agent job runs: it is admitted when the job ends.)
    return _queue(ws, payload, envelope)


def _file_digest(path: Path) -> str:
    digest = hashlib.sha256()
    with open(path, "rb") as handle:
        for chunk in iter(lambda: handle.read(1 << 20), b""):
            digest.update(chunk)
    return digest.hexdigest()


def publish_batch(
    ws: Workspace,
    source: Path,
    name: str,
    *,
    forced: Mapping[str, str] | None = None,
    ignore: Callable[[str, list[str]], set[str]] | None = None,
) -> Path:
    """Copy ``source`` into this machine's inbox as batch ``name``.

    The manifest lists every file with its size and digest and is what lets
    the writer tell a complete batch from one still in transit. ``forced``
    carries fields brainkit (not an agent) decided, such as a source's
    configured sensitivity. Publishing is a rename, so a batch appears whole.
    """
    target = ws.inbox / name
    if target.exists():
        return target
    staging = _scratch(ws.inbox, name)
    shutil.copytree(source, staging, ignore=ignore, dirs_exist_ok=True)
    files = {
        path.relative_to(staging).as_posix(): [path.stat().st_size, _file_digest(path)]
        for path in sorted(staging.rglob("*"))
        if path.is_file()
    }
    manifest = {
        "schema": BATCH_SCHEMA,
        "machine": ws.machine,
        "created_at": _now(),
        "forced": dict(forced or {}),
        "files": files,
    }
    (staging / BATCH_MANIFEST).write_bytes(_json_bytes(manifest))
    os.replace(staging, target)
    return target


def _batch_manifest(batch: Path) -> Mapping[str, object] | None:
    """The manifest of a batch whose every file has arrived intact, else None."""
    try:
        manifest = json.loads((batch / BATCH_MANIFEST).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    if not isinstance(manifest, dict) or manifest.get("schema") != BATCH_SCHEMA:
        return None
    files = manifest.get("files")
    if not isinstance(files, dict):
        return None
    for relative, expected in files.items():
        path = batch / str(relative)
        if not (isinstance(expected, list) and len(expected) == 2 and path.is_file()):
            return None
        if path.stat().st_size != expected[0] or _file_digest(path) != expected[1]:
            return None
    return manifest


@dataclass
class BatchReport:
    captured: list[Envelope] = field(default_factory=list)
    unchanged: int = 0
    quarantined: list[str] = field(default_factory=list)


def capture_batch(
    ws: Workspace,
    directory: Path,
    *,
    forced: Mapping[str, str] | None = None,
    trusted: bool = False,
) -> BatchReport:
    """Admit every payload in ``directory`` into ``raw/`` (writer).

    Each payload ``NAME`` needs ``NAME.envelope.json`` beside it with at least
    ``channel`` and ``external_id``. A payload without a usable envelope is
    set aside in this machine's quarantine with the reason: it is never
    guessed into the brain. ``forced`` fields win over what the sidecar says.
    A sidecar an agent wrote says nothing about what may be used from an item
    (that is the owner's word): only a batch brainkit itself made
    (``trusted``) carries a use note.
    """
    report = BatchReport()
    # (The role is held for the whole batch: it cannot move to another machine
    # between the question and the last original.)
    with workspace.writing(ws) as writer:
        if not writer:
            _require_writer(ws, "admitting captures")
            raise CaptureError(
                f"the writer role of {ws.name} is changing hands on this "
                "machine; try again in a moment"
            )
        _capture_batch(ws, directory, forced, report, trusted)
    return report


def _capture_batch(
    ws: Workspace,
    directory: Path,
    forced: Mapping[str, str] | None,
    report: BatchReport,
    trusted: bool,
) -> None:
    for payload in sorted(p for p in directory.iterdir() if p.is_file()):
        if (
            payload.name.endswith(ENVELOPE_SUFFIX)
            or payload.name == BATCH_MANIFEST
            or payload.name.startswith(".")
        ):
            continue
        sidecar = payload.with_name(payload.name + ENVELOPE_SUFFIX)
        try:
            meta = json.loads(sidecar.read_text(encoding="utf-8"))
            if not isinstance(meta, dict):
                raise ValueError("envelope is not a JSON object")
            data = payload.read_bytes()
            if not trusted:
                # (What may be used from an item, and that it is gold, is the
                # owner's word: never an agent's sidecar's.)
                meta.pop("use", None)
                meta.pop("gold", None)
                meta.pop("replaces", None)
                meta.pop("replaced_by", None)
            fields = {**meta, "filename": payload.name, **(forced or {})}
            envelope = _envelope(ws, data, fields)
            now = ws.table("sources").get(envelope.channel)
            if not trusted and isinstance(now, Mapping) and envelope.use:
                # (What may be used from a source is what its table says NOW:
                # a mirror may have pulled before it heard a note was taken away.)
                held_use = privacy.source_rule(now)[1]
                envelope = dataclasses.replace(envelope, use=held_use)
            if envelope.sensitivity == SENSITIVITIES[0]:
                # Whatever its source's rule says: an item that names a
                # private term is private (also one a mirror queued before it
                # heard of the term), and one an agent brought that marks
                # itself private is too.
                text = privacy.readable(data.decode("utf-8", errors="replace"))
                term = privacy.named_term(
                    ws, envelope.title, envelope.external_id, envelope.link, text
                )
                words = "" if term or trusted else privacy.marker(text)
                # (And what its source's table says NOW: a mirror may have
                # pulled it before it heard the owner made the source private.)
                table = ws.table("sources").get(envelope.channel)
                rule = privacy.source_rule(
                    table if isinstance(table, Mapping) else None
                )
                closed = rule[0] not in ("", SENSITIVITIES[0]) and not trusted
                # (A brain that is private as a whole here, whatever the
                # machine that queued it believed: unless the owner said
                # "public" of this very item.)
                whole = (
                    privacy.brain_default(ws)
                    if envelope.scope_reason != OWNER_SAID_PUBLIC
                    and not envelope.scope_reason.startswith("relabelled ")
                    else ""
                )
                if term or words or whole or closed:
                    envelope = dataclasses.replace(
                        envelope,
                        sensitivity=privacy.brain_default(ws) or privacy.PRIVATE,
                        use=envelope.use or (rule[1] if closed else ""),
                        scope_reason=f'it names "{term}"'
                        if term
                        else f'it says "{words}"'
                        if words
                        else "its source is private"
                        if closed
                        else "this brain is private as a whole",
                    )
            envelope, created = _store(ws, data, envelope)
        except (OSError, ValueError) as e:
            report.quarantined.append(_quarantine(ws, payload, sidecar, str(e)))
            continue
        if created:
            report.captured.append(envelope)
        else:
            report.unchanged += 1


def _quarantine(ws: Workspace, payload: Path, sidecar: Path, reason: str) -> str:
    """Set an unusable payload aside for a person to look at."""
    target = ws.state / "quarantine" / f"{_now()[:10]}-{payload.name}"
    target.parent.mkdir(parents=True, exist_ok=True)
    shutil.copy2(payload, target)
    if sidecar.is_file():
        shutil.copy2(sidecar, target.with_name(target.name + ENVELOPE_SUFFIX))
    target.with_name(target.name + ".reason.txt").write_text(
        reason + "\n", encoding="utf-8"
    )
    return f"{payload.name}: {reason}"


@dataclass
class AdmitReport:
    captured: list[Envelope] = field(default_factory=list)
    unchanged: int = 0
    packs: list[str] = field(default_factory=list)
    quarantined: list[str] = field(default_factory=list)
    # Batches still in transit (or damaged): left for the next pass.
    waiting: list[str] = field(default_factory=list)
    admitted: list[str] = field(default_factory=list)


def _receipts(ws: Workspace, machine: str) -> list[str]:
    """The batches of ``machine`` this writer has already admitted."""
    try:
        known = json.loads(
            (ws.state / "receipts" / f"{machine}.json").read_text(encoding="utf-8")
        )
    except (OSError, ValueError):
        return []
    return [str(name) for name in known] if isinstance(known, list) else []


def _receipt(ws: Workspace, machine: str, batch: str) -> None:
    """Tell ``machine`` (through synced state) that ``batch`` is in ``raw/``."""
    path = ws.state / "receipts" / f"{machine}.json"
    names = [*_receipts(ws, machine), batch]
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(f".{path.name}.tmp-{os.getpid()}")
    tmp.write_bytes(_json_bytes(names[-_RECEIPTS_KEPT:]))
    os.replace(tmp, path)


def admit(ws: Workspace) -> AdmitReport:
    """Move every complete inbox batch, from every machine, into ``raw/``."""
    report = AdmitReport()
    root = ws.root / INBOX_DIRNAME
    with workspace.writing(ws) as writer:
        if not writer:
            _require_writer(ws, "admitting inboxes")
            # (It is the writer, and the role is changing hands this moment.)
            raise CaptureError(
                f"the writer role of {ws.name} is changing hands on this "
                "machine; try again in a moment"
            )
        if not root.is_dir():
            return report
        with outside_job(ws.bundle) as free:
            # (While an agent job runs, everything waits for it; and no job
            # starts while batches are being moved into raw/.)
            if free:
                _admit_all(ws, root, report)
    return report


def _sent_at(batch: Path) -> tuple[str, str, str]:
    """Where a batch stands in a machine's inbox: by kind as before (a capture
    before a request to delete), and one capture after another in the order
    they were made."""
    kind = batch.name.split("-")[0]
    made: object = ""
    if kind == "cap":
        try:
            manifest = json.loads((batch / BATCH_MANIFEST).read_text(encoding="utf-8"))
        except (OSError, ValueError):
            manifest = None
        made = manifest.get("created_at") if isinstance(manifest, dict) else ""
    return kind, str(made or ""), batch.name


def _admit_all(ws: Workspace, root: Path, report: AdmitReport) -> None:
    for machine_dir in sorted(p for p in root.iterdir() if p.is_dir()):
        done = set(_receipts(ws, machine_dir.name))
        # (In the order the machine made them: a later capture of an item is
        # judged knowing the earlier one, its label too.)
        for batch in sorted(
            (p for p in machine_dir.iterdir() if p.is_dir()), key=_sent_at
        ):
            if batch.name.startswith("."):
                continue
            if batch.name.startswith(FORWARDED_PREFIX):
                # A note a mirror forwarded is ingested by the command that
                # sent it. One still here a day later was abandoned.
                if time.time() - batch.stat().st_mtime > _FORWARDED_KEPT_SECONDS:
                    shutil.rmtree(batch)
                continue
            if batch.name in done:
                # A mirror pushed it again before it saw the receipt. A batch
                # name is its content, so there is nothing new in it.
                shutil.rmtree(batch)
                continue
            label = f"{machine_dir.name}/{batch.name}"
            manifest = _batch_manifest(batch)
            if manifest is None:
                report.waiting.append(label)
                continue
            if batch.name.startswith(PACK_PREFIX) and (batch / "result.json").is_file():
                sent = manifest.get("forced")
                sent = sent if isinstance(sent, dict) else {}
                name = str(sent.get("pack") or batch.name.removeprefix(PACK_PREFIX))
                held = ws.raw / RESEARCH_CHANNEL / name / "result.json"
                digest = _pack_digest(batch)
                if held.is_file() and _file_digest(held) != digest:
                    # Another run under a name the brain already holds (two
                    # machines can both have a "pricing"): kept beside it,
                    # never dropped in its favour.
                    name = f"{name}-{digest[:8]}"
                store_pack(ws, batch, name=name, private=bool(sent.get("private")))
                report.packs.append(name)
            elif batch.name.startswith(TOMBSTONE_PREFIX):
                # Only a batch brainkit named so: a payload that happens to
                # be called tombstones.json is just a payload.
                problems, early = _apply_tombstones(ws, batch)
                young = time.time() - batch.stat().st_mtime < _FORWARDED_KEPT_SECONDS
                if early and young:
                    # Its capture may still be on the way: ask again next pass.
                    report.waiting.append(label)
                    continue
                report.quarantined += problems
            else:
                forced = manifest.get("forced")
                outcome = capture_batch(
                    ws,
                    batch,
                    forced={str(k): str(v) for k, v in forced.items()}
                    if isinstance(forced, dict)
                    else None,
                    # (A capture a machine queued itself, or sends again.)
                    trusted=batch.name.startswith(("cap-", "again-")),
                )
                report.captured += outcome.captured
                report.unchanged += outcome.unchanged
                report.quarantined += outcome.quarantined
            _receipt(ws, machine_dir.name, batch.name)
            shutil.rmtree(batch)
            report.admitted.append(label)


def tombstone(ws: Workspace, channel: str, external_id: str, reason: str) -> bool:
    """Record that the owner says an item is gone upstream. The bytes stay;
    the record is hidden from answers on the next normalize."""
    _require_writer(ws, "tombstoning")
    directory = ws.raw / channel / item_key(external_id)
    if not directory.is_dir():
        raise CaptureError(f"{channel}:{external_id} was never captured")
    path = directory / TOMBSTONE_FILENAME
    if path.exists():
        return False
    record = {"at": _now(), "by": ws.machine, "reason": reason}
    _write_new(path, _json_bytes(record), mode=0o644)
    return True


def untombstone(ws: Workspace, channel: str, external_id: str) -> bool:
    """Withdraw a tombstone (the item is back, or it was a mistake)."""
    _require_writer(ws, "removing a tombstone")
    path = ws.raw / channel / item_key(external_id) / TOMBSTONE_FILENAME
    if not path.exists():
        return False
    path.unlink()
    return True


def request_tombstone(
    ws: Workspace, channel: str, external_id: str, reason: str, *, undo: bool = False
) -> bool:
    """Say that an item is gone at its source (or, with ``undo``, back).

    The writer records it at once. Any other machine publishes the request to
    its inbox, and the writer applies it when it admits the batch: the machine
    that follows a source is the one that sees an item disappear, and it is not
    always the writer. Returns whether anything changed (or was queued).
    """
    with workspace.writing(ws) as writer:
        if writer:
            with outside_job(ws.bundle) as free:
                if free and undo:
                    return untombstone(ws, channel, external_id)
                if free:
                    return tombstone(ws, channel, external_id, reason)
    request = {
        "channel": channel,
        "external_id": external_id,
        "reason": reason,
        "undo": undo,
        "at": _now(),
    }
    # The time leads the name: the writer admits batches in name order, so
    # gone, back and gone again are applied in the order they happened.
    digest = hashlib.sha1(_json_bytes(request)).hexdigest()[:8]
    stamp = re.sub(r"\D", "", str(request["at"]))
    name = f"{TOMBSTONE_PREFIX}{stamp}-{digest}"
    staging = _scratch(ws.local / "staging", name)
    (staging / TOMBSTONES_FILE).write_bytes(_json_bytes([request]))
    publish_batch(ws, staging, name)
    shutil.rmtree(staging)
    return True


def _apply_tombstones(ws: Workspace, batch: Path) -> tuple[list[str], bool]:
    """Carry out the requests in a mirror's tombstone batch. Returns what could
    not be done, and whether that may only be because the item's own capture
    has not arrived yet (then the batch is worth keeping for the next pass)."""
    problems: list[str] = []
    early = False
    try:
        requests = json.loads((batch / TOMBSTONES_FILE).read_text(encoding="utf-8"))
    except (OSError, ValueError) as e:
        return [f"{batch.name}: unreadable tombstone request ({e})"], False
    for request in requests if isinstance(requests, list) else []:
        if not isinstance(request, dict):
            continue
        # The id exactly as the follower sent it: a file name may hold two
        # spaces in a row, and tidying it would name another item.
        channel = str(request.get("channel") or "")
        ident = str(request.get("external_id") or "").strip()
        asked = _text(request.get("at"))
        seen = (
            _revisions(ws.raw / channel / item_key(ident))
            if _CHANNEL.match(channel) and ident
            else []
        )
        # (A relabel is the owner describing it again, not the item seen again.)
        seen = [env for env in seen if not env.scope_reason.startswith("relabelled")]
        if asked and seen and not request.get("undo") and seen[-1].captured_at > asked:
            # Batches are admitted capture first: the item was seen again
            # AFTER it was said to be gone, so it is back, and stays.
            continue
        try:
            if request.get("undo"):
                untombstone(ws, channel, ident)
            else:
                tombstone(ws, channel, ident, _text(request.get("reason")) or "gone")
        except CaptureError as e:
            problems.append(f"{batch.name}: {e}")
            early = early or "was never captured" in str(e)
    return problems, early


def items(ws: Workspace) -> list[Item]:
    """Every captured item, with its revisions oldest first."""
    out: list[Item] = []
    if not ws.raw.is_dir():
        return out
    for channel_dir in sorted(p for p in ws.raw.iterdir() if p.is_dir()):
        if channel_dir.name == RESEARCH_CHANNEL or not _CHANNEL.match(channel_dir.name):
            continue
        for directory in sorted(p for p in channel_dir.iterdir() if p.is_dir()):
            revisions = _revisions(directory)
            if not revisions:
                continue
            stone: Mapping[str, object] | None = None
            try:
                loaded = json.loads(
                    (directory / TOMBSTONE_FILENAME).read_text(encoding="utf-8")
                )
                stone = loaded if isinstance(loaded, dict) else None
            except (OSError, ValueError):
                stone = None
            out.append(Item(directory, tuple(revisions), stone))
    return out


# --- converters: payload bytes -> markdown, no model involved -----------------


def _decode(data: bytes) -> str:
    return data.decode("utf-8", errors="replace").replace("\r\n", "\n")


_CUE_TIME = re.compile(
    r"(?:(\d+):)?(\d{2}):(\d{2})[.,]\d{3}\s*-->\s*(?:\d+:)?\d{2}:\d{2}[.,]\d{3}"
)
_VOICE = re.compile(r"^<v\s+([^>]+)>(.*)$", re.DOTALL)
_TAG = re.compile(r"<[^>]+>")
_SPEAKER = re.compile(r"^([^:\n]{1,40}):\s+(\S.*)$", re.DOTALL)


def _transcript(data: bytes) -> str:
    """WebVTT or SRT as speaker turns, one section per few minutes."""
    lines: list[str] = []
    section = -1
    speaker = ""
    for block in re.split(r"\n\s*\n", _decode(data)):
        rows = [row.strip() for row in block.strip().splitlines() if row.strip()]
        cues = [(i, m) for i, row in enumerate(rows) if (m := _CUE_TIME.search(row))]
        if not cues:
            continue
        timing, match = cues[0]
        minutes = int(match.group(1) or 0) * 60 + int(match.group(2))
        text = " ".join(rows[timing + 1 :])
        voice = _VOICE.match(text)
        who = ""
        if voice:
            who, text = voice.group(1).strip(), voice.group(2)
        text = _TAG.sub("", text).strip()
        if not who:
            spoken = _SPEAKER.match(text)
            if spoken:
                who, text = spoken.group(1).strip(), spoken.group(2).strip()
        if not text:
            continue
        bucket = minutes // _TRANSCRIPT_SECTION_MINUTES
        if bucket != section:
            section = bucket
            start = bucket * _TRANSCRIPT_SECTION_MINUTES
            lines += ["", f"## [{start // 60:02d}:{start % 60:02d}]", ""]
            speaker = ""
        if who and who != speaker:
            speaker = who
            lines.append(f"**{who}:** {text}")
        elif lines[-1]:
            lines[-1] += f" {text}"
        else:
            lines.append(text)
    return "\n".join(lines).strip()


class _TextExtractor(html.parser.HTMLParser):
    _SKIP = frozenset({"script", "style", "head", "noscript", "template"})
    _BREAK = frozenset(
        {"p", "div", "br", "li", "tr", "h1", "h2", "h3", "h4", "h5", "h6", "section"}
    )

    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self.parts: list[str] = []
        self._skipping = 0

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        if tag in self._SKIP:
            self._skipping += 1
        elif tag in self._BREAK:
            self.parts.append("\n")

    def handle_endtag(self, tag: str) -> None:
        if tag in self._SKIP:
            self._skipping = max(0, self._skipping - 1)
        elif tag in self._BREAK:
            self.parts.append("\n")

    def handle_data(self, data: str) -> None:
        if not self._skipping:
            self.parts.append(data)


def _html(data: bytes) -> str:
    parser = _TextExtractor()
    parser.feed(_decode(data))
    parser.close()
    text = re.sub(r"[ \t]+", " ", "".join(parser.parts))
    return re.sub(r"\n\s*\n\s*", "\n\n", text).strip()


def _email(data: bytes) -> str:
    # policy.default yields the modern message API (get_body, get_content).
    message = message_from_bytes(data, policy=policy.default)
    head = [
        f"- **{name}:** {message[name]}"
        for name in ("From", "To", "Cc", "Date", "Subject")
        if message[name]
    ]
    part = message.get_body(preferencelist=("plain", "html"))
    body = ""
    if part is not None:
        content = part.get_content()
        text = content if isinstance(content, str) else _decode(content)
        body = _html(text.encode()) if part.get_content_subtype() == "html" else text
    return ("\n".join(head) + "\n\n" + body.replace("\r\n", "\n")).strip()


def _json(data: bytes) -> str:
    """Chat exports as turns; anything else as readable JSON."""
    try:
        value = json.loads(_decode(data))
    except ValueError:
        return _decode(data).strip()
    messages = value.get("messages") if isinstance(value, dict) else value
    if (
        isinstance(messages, list)
        and messages
        and all(
            isinstance(m, dict) and isinstance(m.get("text"), str) for m in messages
        )
    ):
        turns = []
        for message in messages:
            who = _text(
                message.get("user_name")
                or message.get("user")
                or message.get("author")
                or message.get("from")
                or "unknown"
            )
            when = _text(message.get("ts") or message.get("date") or "")
            stamp = f" ({when})" if when else ""
            turns.append(f"**{who}**{stamp}: {message['text'].strip()}")
        return "\n\n".join(turns)
    return "```json\n" + json.dumps(value, ensure_ascii=False, indent=1) + "\n```"


def _fenced(data: bytes, language: str) -> str:
    """Source or configuration text, verbatim inside a code fence long enough
    that nothing in the text can close it."""
    text = _decode(data).strip("\n")
    ticks = "`" * max(
        3, max((len(run) for run in re.findall(r"`+", text)), default=0) + 1
    )
    return f"{ticks}{language}\n{text}\n{ticks}"


def _external(command: Sequence[str], *trailer: str) -> Callable[[Path], str]:
    """A converter that shells out: ``command <path> <trailer…>`` -> stdout."""

    def run(path: Path) -> str:
        done = subprocess.run(
            [*command, str(path), *trailer],
            capture_output=True,
            timeout=300,
            check=False,
        )
        if done.returncode != 0:
            raise CaptureError(
                f"{command[0]} failed: {_decode(done.stderr).strip()[:200]}"
            )
        return _decode(done.stdout).strip()

    return run


def converter_for(path: Path) -> tuple[Callable[[Path], str] | None, str]:
    """How to turn ``path`` into markdown, or (None, why it must wait)."""
    ext = path.suffix.lower()
    if ext in _TEXT_EXTENSIONS:
        return (lambda p: _decode(p.read_bytes()).strip()), ""
    if ext in (".vtt", ".srt"):
        return (lambda p: _transcript(p.read_bytes())), ""
    if ext in (".html", ".htm"):
        return (lambda p: _html(p.read_bytes())), ""
    if ext == ".eml":
        return (lambda p: _email(p.read_bytes())), ""
    if ext == ".json":
        return (lambda p: _json(p.read_bytes())), ""
    if ext in _CODE_EXTENSIONS:
        return (lambda p: _fenced(p.read_bytes(), ext.lstrip("."))), ""
    if ext == ".pdf":
        if shutil.which("pdftotext"):
            return _external(["pdftotext", "-layout", "-q"], "-"), ""
        return None, "needs pdftotext (poppler)"
    if ext in _PANDOC_EXTENSIONS:
        if shutil.which("pandoc"):
            return _external(["pandoc", "--to", "gfm", "--wrap", "none"]), ""
        return None, "needs pandoc"
    return None, f"no converter for {ext or 'this file type'}"


@dataclass
class NormalizeReport:
    written: list[str] = field(default_factory=list)
    unchanged: int = 0
    pending: list[str] = field(default_factory=list)
    packs: list[str] = field(default_factory=list)
    refused: list[str] = field(default_factory=list)
    # Pages raised to the label of a record they are built from.
    raised: list[str] = field(default_factory=list)

    @property
    def changed(self) -> bool:
        return bool(self.written or self.packs)


def _existing_records(bundle: Path) -> dict[str, tuple[str, str, str]]:
    """slug -> (content digest, status, when seen) of every record note."""
    out: dict[str, tuple[str, str, str]] = {}
    directory = bundle / NOTES_DIRNAME / RECORDS_DIRNAME
    if not directory.is_dir():
        return out
    for path in directory.glob("*.md"):
        meta = _typed_meta(path.read_text(encoding="utf-8"))
        if (
            meta.get("published")
            and meta.get("published") == meta.get("captured")
            and meta.get("channel") != sessions.RECORD_CHANNEL
        ):
            # (Dated by an older version with the day it was kept: filed
            # again, without that date. A session's date is its own.)
            continue
        out[path.stem] = (
            str(meta.get("content_digest") or ""),
            str(meta.get("status") or ""),
            str(meta.get("captured") or ""),
        )
    return out


def _record_markdown(item: Item, body: str, ws: Workspace) -> str:
    env = item.latest
    meta: dict[str, object] = {
        "title": env.title,
        "slug": record_slug(env.channel, env.external_id),
        "type": "record",
        "source": f"{env.channel}:{env.external_id}",
        "channel": env.channel,
        "external_id": env.external_id,
        "content_digest": f"sha256:{env.sha256}",
        "captured": env.captured_at,
        "source_type": env.channel,
        "sensitivity": env.sensitivity,
        "raw": item.payload.relative_to(ws.root).as_posix(),
        "revisions": len(item.revisions),
    }
    for name, value in (
        # The date of the content is when it happened; when it was captured
        # is a fact about the archive (`captured`). An item nobody dated has
        # no content date: it is not given the day it was captured.
        ("published", env.occurred),
        ("revision", env.revision),
        ("occurred", env.occurred),
        ("link", env.link),
    ):
        if value:
            meta[name] = value
    if env.participants:
        meta["participants"] = list(env.participants)
    if env.use:
        meta["use"] = env.use
    if env.gold:
        meta["gold"] = env.gold
    if env.replaces:
        meta["supersedes"] = [env.replaces]
    if env.replaced_by:
        meta["superseded_by"] = env.replaced_by
    if item.tombstone is not None:
        # Gone upstream: kept as history, hidden from answers like a draft.
        meta["status"] = "tombstoned"
        meta["tombstoned"] = dict(item.tombstone)
    return f"{_frontmatter(meta)}\n\n{body.strip()}\n"


def _text_of(payload: Path) -> tuple[str, str]:
    """What a payload says as a note, or "" and why it cannot be read."""
    if not payload.is_file():
        return "", "its file is not there"
    convert, why = converter_for(payload)
    if convert is None:
        return "", why
    try:
        body = convert(payload)
    except (OSError, CaptureError, subprocess.SubprocessError) as e:
        return "", str(e)
    return (body, "") if body.strip() else ("", "no text could be extracted")


def normalize(ws: Workspace) -> NormalizeReport:
    """File the latest revision of every captured item as a record note, and
    ingest every research pack the bundle has not seen (writer)."""
    _require_writer(ws, "normalize")
    report = NormalizeReport()
    if in_job_window(ws.bundle):
        report.pending.append("an agent job is running: filing waits until it ends")
        return report
    known = _existing_records(ws.bundle)
    records = ws.bundle / NOTES_DIRNAME / RECORDS_DIRNAME
    on_file_before = {p.stem for p in records.glob("*.md")}
    staging = _scratch(ws.local / "staging", RECORDS_NAMESPACE)
    staged = 0
    channel_of: dict[str, str] = {}
    for item in items(ws):
        label = f"{item.channel}:{item.latest.external_id}"
        slug = record_slug(item.channel, item.latest.external_id)
        channel_of[slug] = item.channel
        status = "tombstoned" if item.tombstone is not None else ""
        latest = item.latest
        if known.get(slug) == (f"sha256:{latest.sha256}", status, latest.captured_at):
            report.unchanged += 1
            continue
        body, why = _text_of(item.payload)
        stale = not body
        if stale:
            report.pending.append(f"{label}: {why}")
            # The record on file is of an earlier revision. It stays, as the
            # last text that could be read, under what is said of the item
            # NOW: its label, and whether it is gold.
            on_file = (
                ws.bundle / NOTES_DIRNAME / RECORDS_DIRNAME / f"{slug}.md"
            ).is_file()
            # (On file: also a record an older version dated, which `known`
            # leaves out so that it is filed again.)
            for old in reversed(item.revisions[:-1]) if on_file else ():
                body = _text_of(item.directory / old.filename)[0]
                if body:
                    shown = dataclasses.replace(
                        latest, sha256=old.sha256, filename=old.filename
                    )
                    item = dataclasses.replace(item, revisions=(*item.revisions, shown))
                    break
            if not body and on_file:
                # (No revision can be read on this machine: the text that is
                # on file stays, and is tried again when a converter is here.)
                body = parse_note(
                    (records / f"{slug}.md").read_text(encoding="utf-8")
                ).body.strip()
                if body:
                    shown = dataclasses.replace(latest, sha256="0" * 64)
                    item = dataclasses.replace(item, revisions=(*item.revisions, shown))
            if not body:
                continue
        term = (
            privacy.named_term(
                ws,
                latest.title,
                latest.external_id,
                latest.link,
                privacy.readable(body),
            )
            if not stale
            and latest.sensitivity == SENSITIVITIES[0]
            and latest.scope_reason != OWNER_SAID_PUBLIC
            and not latest.scope_reason.startswith("relabelled ")
            else ""
        )
        if term:
            # What it says could not be read when it was captured (no
            # converter then, or an encoded file): it names a private term.
            again = dataclasses.replace(
                latest,
                sensitivity=privacy.brain_default(ws) or privacy.PRIVATE,
                scope_reason=f'it names "{term}"',
                captured_at=_now(),
            )
            again = _store(ws, item.payload.read_bytes(), again)[0]
            item = dataclasses.replace(item, revisions=(*item.revisions, again))
        target = staging / item.channel / f"{item.key}.md"
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(_record_markdown(item, body, ws), encoding="utf-8")
        staged += 1
    staged += _stage_sessions(ws, known, staging)
    if staged:
        # (A record is filed from its original, which carries the owner's
        # word about it: here, and only here, a use note is taken as said.)
        outcome = ingest_notes(
            staging, ws.bundle, namespace=RECORDS_NAMESPACE, owner_fields=True
        )
        report.refused += outcome.refused + outcome.skipped
        report.written = [path.stem for path in outcome.written]
        report.raised = outcome.raised
    shutil.rmtree(staging)
    packs, problems = _ingest_packs(ws)
    report.packs = packs
    report.pending += problems
    settle_forgotten(ws)
    _note_unread(ws)
    _note_arrivals(
        ws,
        Counter(
            channel_of.get(slug, sessions.RECORD_CHANNEL)
            for slug in report.written
            if slug not in on_file_before
        ),
    )
    return report


def replace_item(ws: Workspace, new: str, old: str) -> bool:
    """Write down that the captured item whose note is ``new`` takes the place
    of the one whose note is ``old`` (writer). Both originals stay as they
    are. The older one is labelled replaced, comes last in a search, is left
    out of ``context``, and is no longer gold. False when either is not a
    captured item here, or they are the same."""
    _require_writer(ws, "replacing an item")
    found = {record_slug(i.channel, i.latest.external_id): i for i in items(ws)}
    if new == old or new not in found or old not in found:
        return False
    for slug, changes in (
        (new, {"replaces": old, "replaced_by": ""}),
        (old, {"replaced_by": new, "replaces": "", "gold": ""}),
    ):
        item = found[slug]
        env = item.latest
        fields: dict[str, str] = {
            "gold": env.gold,
            "replaces": env.replaces,
            "replaced_by": env.replaced_by,
            **changes,
        }
        capture(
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
            scope_reason=f"replaced by {new}" if slug == old else f"replaces {old}",
            relabel=True,
            use=env.use,
            **fields,
        )
    return True


ARRIVALS_FILENAME = "arrivals.jsonl"
_ARRIVALS_KEPT = 400


def _note_arrivals(ws: Workspace, channels: Mapping[str, int], packs: int = 0) -> None:
    """Write down what a filing pass brought: how many new notes, by the way
    they came. Counts only. It travels with ``state/``, so a session on any
    machine can say what is new without reading the brain."""
    if not channels and not packs:
        return
    path = ws.state / ARRIVALS_FILENAME
    line = json.dumps(
        {"at": _now(), "channels": dict(sorted(channels.items())), "research": packs}
    )
    try:
        held = path.read_text(encoding="utf-8").splitlines() if path.is_file() else []
        path.parent.mkdir(parents=True, exist_ok=True)
        _atomic_write(path, "\n".join([*held, line][-_ARRIVALS_KEPT:]) + "\n")
    except OSError:
        return  # an account of what arrived; the notes themselves are filed


def arrivals(ws: Workspace, since: str = "") -> dict[str, int]:
    """New notes by the way they came (``research`` for research runs), over
    every machine's account, after the moment ``since`` (all of it for "")."""
    found: Counter[str] = Counter()
    for path in sorted(ws.root.glob(f"{STATE_DIRNAME}/*/{ARRIVALS_FILENAME}")):
        try:
            lines = path.read_text(encoding="utf-8").splitlines()
        except OSError:
            continue
        for line in lines:
            try:
                row = json.loads(line)
                if str(row["at"]) <= since:
                    continue
                found.update({str(k): int(v) for k, v in row["channels"].items()})
                found["research"] += int(row["research"])
            except (ValueError, KeyError, TypeError, AttributeError):
                continue
    return {name: count for name, count in found.items() if count}


UNREAD_FILENAME = "unread.json"
_DESCRIPTION_SUFFIX = ".description.md"


def unread(ws: Workspace) -> list[str]:
    """Captured items brainkit holds but cannot read (a picture, a recording, a
    PDF with no converter installed) and nobody has described yet."""
    held: dict[tuple[str, str], Path] = {}
    for item in items(ws):
        if item.tombstone is None:
            held[(item.channel, item.latest.external_id)] = item.payload
    gone = hidden(ws.bundle)  # the notes themselves, not ids they once had
    return sorted(
        f"{channel}:{name}"
        for (channel, name), payload in held.items()
        if converter_for(payload)[0] is None
        and (channel, f"{name}{_DESCRIPTION_SUFFIX}") not in held
        and record_slug(channel, name) not in gone
    )


def _note_unread(ws: Workspace) -> None:
    """Leave the list where a session-start hook can read it without walking
    ``raw/`` (it is synced with the rest of the writer's state)."""
    path = ws.state / UNREAD_FILENAME
    text = json.dumps(unread(ws))
    try:
        if path.read_text(encoding="utf-8") == text:
            return
    except OSError:
        pass
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(f".{path.name}.tmp-{os.getpid()}")
    tmp.write_text(text, encoding="utf-8")
    os.replace(tmp, path)


def settle_forgotten(ws: Workspace) -> bool:
    """Rebuild the indexes when the set of forgotten notes changed since they
    were last built (writer): an index must not go on listing a note the owner
    asked to forget, wherever the request was made. True when it rebuilt."""
    _require_writer(ws, "rebuilding the index")
    gone = sorted(hidden(ws.bundle))  # what an index must not list
    stamp = ws.local / "forgotten.seen"
    try:
        seen = json.loads(stamp.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        seen = []
    if seen == gone or not (ws.bundle / NOTES_DIRNAME).is_dir():
        return False
    build_index(ws.bundle)
    stamp.parent.mkdir(parents=True, exist_ok=True)
    stamp.write_text(json.dumps(gone), encoding="utf-8")
    return True


def _stage_sessions(
    ws: Workspace, known: Mapping[str, tuple[str, str, str]], staging: Path
) -> int:
    """Stage a record for every finished agent session that has none yet, or
    has grown since. The transcript under ``sessions/`` is the original (it is
    not copied into ``raw/``); the record is always ``restricted``."""
    if not ws.flag("sessions", "records"):
        return 0
    staged = 0
    gone = hidden(ws.bundle)  # the notes themselves, not ids they once had
    for info in sessions.finished(ws):
        slug = record_slug(sessions.RECORD_CHANNEL, info.session_id)
        if slug in gone or known.get(slug, ("", "", ""))[2] == info.updated_at:
            continue
        try:
            body = sessions.render(info.path)
        except OSError:
            continue
        if not body.strip():
            continue
        where = "/".join(part for part in (info.repo, info.rel) if part)
        meta: dict[str, object] = {
            "title": sessions._safe(info.first_prompt, 120)
            or f"Agent session {info.session_id[:8]}",
            "slug": slug,
            "type": "record",
            "source": f"{sessions.RECORD_CHANNEL}:{info.session_id}",
            "channel": sessions.RECORD_CHANNEL,
            "external_id": info.session_id,
            "content_digest": f"sha256:{hashlib.sha256(body.encode()).hexdigest()}",
            "published": info.updated_at,
            "captured": info.updated_at,
            "source_type": sessions.RECORD_CHANNEL,
            "sensitivity": SENSITIVITIES[-1],
            "raw": info.path.relative_to(ws.root).as_posix(),
            "participants": [f"{sessions.AGENT} on {info.machine}"],
        }
        if where:
            meta["link"] = where
        target = staging / sessions.RECORD_CHANNEL / f"{item_key(info.session_id)}.md"
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(f"{_frontmatter(meta)}\n\n{body}\n", encoding="utf-8")
        staged += 1
    return staged


def _pack_digest(pack: Path) -> str:
    return _file_digest(pack / "result.json")


def _seen_packs(ws: Workspace) -> dict[str, str]:
    try:
        seen = json.loads((ws.local / "packs.json").read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    if not isinstance(seen, dict):
        return {}
    return {str(name): str(digest) for name, digest in seen.items()}


def mark_pack(ws: Workspace, pack: Path) -> None:
    """Remember that the bundle holds ``pack`` as it is now."""
    seen = _seen_packs(ws)
    seen[pack.name] = _pack_digest(pack)
    path = ws.local / "packs.json"
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(f".{path.name}.tmp-{os.getpid()}")
    tmp.write_bytes(_json_bytes(seen))
    os.replace(tmp, path)


def old_landscape_pages(ws: Workspace) -> int:
    """How many category and entity pages an earlier version left in the brain."""
    notes = ws.bundle / NOTES_DIRNAME
    return sum(
        1
        for level in ("categories", "entities")
        for path in (notes / level).glob("*.md")
        if path.name != "index.md"
    )


def refile_packs(ws: Workspace) -> list[str]:
    """Ingest every stored research pack again (writer): how a brain made by
    an earlier version gets its run notes as this one writes them (a pack that
    was never stored keeps the notes it has). Nothing counts as new."""
    _require_writer(ws, "filing research packs again")
    return _ingest_packs(ws, again=True)[0]


def _ingest_packs(ws: Workspace, *, again: bool = False) -> tuple[list[str], list[str]]:
    """Run the research ingest on every stored pack whose result changed
    (``again``: on every one).

    Returns the packs ingested and, as sentences, the ones that could not be
    (an incomplete or damaged pack is refused by the pack contract; it stays
    pending and is retried when its files change).
    """
    root = ws.raw / RESEARCH_CHANNEL
    done: list[str] = []
    problems: list[str] = []
    notes = 0  # how many notes the runs ingested now hold
    if not root.is_dir():
        return done, problems
    seen = _seen_packs(ws)
    for pack in sorted(p for p in root.iterdir() if (p / "result.json").is_file()):
        if not again and seen.get(pack.name) == _pack_digest(pack):
            continue
        try:
            report = ingest_research_project(pack.resolve(), ws.bundle)
        except (OSError, ValueError) as e:
            problems.append(f"research:{pack.name}: {e}")
            continue
        mark_pack(ws, pack)
        done.append(pack.name)
        todo = [report]
        while todo:  # (a large run holds runs of its own)
            one = todo.pop()
            notes += 1 + len(one.source_notes) + len(one.report_notes)
            todo += one.sub_reports
    _note_arrivals(ws, {}, 0 if again else notes)
    return done, problems


def store_pack(
    ws: Workspace, pack: Path, *, name: str = "", private: bool = False
) -> Path:
    """Copy a finished research pack into ``raw/research/`` (writer), once.

    A pack is immutable after its run, so an existing copy is left alone. The
    copy appears by rename: nothing ever ingests half of one. One that came
    from a folder the owner marked private (``private``: a mirror found it
    so) carries that with it, as a file the ingest looks for.
    """
    _require_writer(ws, "storing a research pack")
    target = ws.raw / RESEARCH_CHANNEL / (name or pack.name)
    if target.exists() or pack.resolve() == target.resolve():
        return target
    staging = _scratch(target.parent, target.name)
    shutil.copytree(
        pack,
        staging,
        ignore=shutil.ignore_patterns(
            "brain", "repos", "__pycache__", ".DS_Store", BATCH_MANIFEST
        ),
        dirs_exist_ok=True,
    )
    if private or privacy.under_private_path(ws, pack):
        (staging / PRIVATE_PACK).write_text("", encoding="utf-8")
    os.replace(staging, target)
    return target


def submit_pack(ws: Workspace, pack: Path) -> tuple[Path, bool]:
    """Bring a finished researchkit run into the workspace as bronze.

    On the writer it is stored and ingested at once. On a mirror it is
    published to the inbox and the writer ingests it on its next pass.
    Returns where the pack went and whether it was ingested here.
    """
    pack = pack.resolve()
    if not (pack / "result.json").is_file():
        raise CaptureError(f"{pack} is not a research pack (no result.json)")
    with workspace.writing(ws) as writer:
        if writer:
            with outside_job(ws.bundle) as free:
                if free:
                    target = store_pack(ws, pack)
                    _ingest_packs(ws)
                    return target, True
    # (Named by what is in it: another run in a folder of the same name is
    # another batch, not one the writer has a receipt for.)
    forced = {"pack": pack.name}
    if privacy.under_private_path(ws, pack):
        forced["private"] = "1"
    name = f"{PACK_PREFIX}{pack.name}-{_pack_digest(pack)[:8]}"
    return publish_batch(ws, pack, name, forced=forced, ignore=_PACK_SKIP), False
