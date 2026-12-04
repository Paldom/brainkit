"""The drop folder: put a file in ``<workspace>/drop/`` and it is in the brain.

Nothing is typed. Each machine watches its own ``drop/``; a file that is new or
changed, and has stopped changing, is captured into bronze like any other
original (channel ``drop``, id = ``<machine>/<its path below the folder>``, so
two machines' files never pass for one another), labelled ``[intake]
sensitivity`` (``restricted`` unless the profile says otherwise). A top-level
folder named after a label (``drop/public/``, ``drop/client/``,
``drop/internal/``, ``drop/restricted/``) labels what is put in it. A folder
holding a ``result.json`` is a finished researchkit run and goes through the
research ingest instead.

The folder is the owner's, not brainkit's: files stay where they were put,
nothing is moved, and a file that is deleted later is still known (``brainkit
forget`` is how to un-know something). It is not synced and never committed;
what was taken from it travels as records do.

A file that looks like a credential is never taken, a symbolic link is never
followed, and a file brainkit cannot read as text (an image, a recording) is
still kept: it waits for someone to describe it.
"""

from __future__ import annotations

import datetime as dt
import hashlib
import json
import os
import subprocess
import time
from collections.abc import Mapping
from dataclasses import dataclass, field
from pathlib import Path

from brainkit import bronze, trust
from brainkit.brain import SENSITIVITIES, _preflight
from brainkit.links import _NEVER, _PRUNED
from brainkit.workspace import STATE_DIRNAME, Workspace, glob_pattern, write_ignore

DIRNAME = "drop"
CHANNEL = bronze.DROP_CHANNEL
DESCRIPTION_SUFFIX = bronze._DESCRIPTION_SUFFIX
# A file still being copied changes under the reader: wait until it is quiet.
SETTLE_SECONDS = 60
PACK_SETTLE_SECONDS = 300
_STATE = "drop.json"
# What a run folder says in words: checked for credentials like a loose file.
_PACK_TEXT = frozenset({".md", ".txt", ".json"})
_PACK_SCAN_BYTES = 2 * 1024 * 1024
_README = (
    "Put files here and they are in this project's brain within minutes.\n\n"
    "They stay here; deleting one later does not remove what the brain learned.\n"
    "A researchkit run folder (it holds result.json) is ingested as research.\n"
    "Everything dropped is private until you relabel it; a file put in a\n"
    "folder named public, client, internal or restricted gets that label.\n"
)


@dataclass
class Report:
    """What one pass over the drop folder did."""

    captured: list[str] = field(default_factory=list)
    packs: list[str] = field(default_factory=list)
    waiting: list[str] = field(default_factory=list)
    skipped: list[str] = field(default_factory=list)

    @property
    def changed(self) -> bool:
        return bool(self.captured or self.packs)

    @property
    def message(self) -> str:
        parts = [f"{len(self.captured)} captured"]
        parts += [f"{len(self.packs)} research run(s)"] if self.packs else []
        parts += [f"{len(self.waiting)} still arriving"] if self.waiting else []
        parts += [f"{len(self.skipped)} left out"] if self.skipped else []
        return ", ".join(parts)


def folder(ws: Workspace) -> Path:
    return ws.root / DIRNAME


def ensure(ws: Workspace) -> bool:
    """Create the drop folder with a note saying what it is; True when made."""
    target = folder(ws)
    if target.is_dir():
        return False
    target.mkdir(parents=True)
    (target / "README.txt").write_text(_README, encoding="utf-8")
    return True


def sensitivity(ws: Workspace, relative: str = "") -> str:
    """The label of a dropped file: the one it already has in the brain (the
    owner may have relabelled it, and an edit must not undo that), else its
    top-level folder's name when that is a label, else the workspace's label
    for new material."""
    if relative:
        held = bronze._revisions(
            ws.raw / CHANNEL / bronze.item_key(item_id(ws, relative))
        )
        if held:
            return held[-1].sensitivity
    top = relative.split("/", 1)[0] if "/" in relative else ""
    if top in SENSITIVITIES:
        return top
    return ws.text("intake", "sensitivity") or SENSITIVITIES[-1]


def item_id(ws: Workspace, relative: str) -> str:
    """The id of a dropped file: which machine's folder, and where in it."""
    return f"{ws.machine}/{relative}"


def _readable(path: Path, data: bytes) -> str:
    """What a reader of the record would see, for the credential check: the
    converted text when brainkit can convert the file, else its bytes."""
    convert = bronze.converter_for(path)[0]
    if convert is not None:
        try:
            return convert(path)
        except (OSError, ValueError, subprocess.SubprocessError):
            pass
    return data.decode("utf-8", errors="replace")


def _state(ws: Workspace) -> dict[str, list[object]]:
    try:
        data = json.loads((ws.local / _STATE).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    if not isinstance(data, dict):
        return {}
    return {str(k): v for k, v in data.items() if isinstance(v, list)}


def _save(ws: Workspace, state: Mapping[str, list[object]]) -> None:
    path = ws.local / _STATE
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(f".{path.name}.tmp-{os.getpid()}")
    tmp.write_text(json.dumps(state, sort_keys=True), encoding="utf-8")
    os.replace(tmp, path)


def _credential(relative: str) -> bool:
    lowered = relative.casefold()
    return any(
        glob_pattern(p).match(lowered) or glob_pattern(f"**/{p}").match(lowered)
        for p in _NEVER
    )


def _touched(stat: os.stat_result) -> float:
    """When a file last changed in any way. A copy that keeps the original's
    modification time (``rsync -a``, ``cp -p``, an unpacked archive) looks old
    by that time alone while it is still being written; the inode's change
    time does not."""
    return max(stat.st_mtime, stat.st_ctime)


def _newest(path: Path) -> float:
    """When anything below ``path`` last changed."""
    latest = _touched(path.stat())
    for base, _folders, names in os.walk(path, followlinks=False):
        for name in names:
            try:
                latest = max(latest, _touched((Path(base) / name).lstat()))
            except OSError:
                continue
    return latest


def _walk(root: Path, *, own: bool = False) -> tuple[list[Path], list[Path]]:
    """The files and the research packs below ``root`` (a pack is not entered).
    ``own`` is the drop folder itself, whose README brainkit wrote."""
    files: list[Path] = []
    packs: list[Path] = []
    for base, folders, names in os.walk(root, followlinks=False):
        here = Path(base)
        if here != root and (here / "result.json").is_file():
            packs.append(here)
            folders[:] = []
            continue
        folders[:] = sorted(
            name for name in folders if name not in _PRUNED and not name.startswith(".")
        )
        for name in sorted(names):
            path = here / name
            if name.startswith(".") or path.is_symlink() or not path.is_file():
                continue
            if own and here == root and name == "README.txt":
                continue
            files.append(path)
    return files, packs


def files(root: Path) -> list[Path]:
    """The files below ``root`` worth keeping: no hidden files, symbolic links,
    dependency folders, credential files or empty files."""
    return [
        path
        for path in _walk(root)[0]
        if not _credential(path.relative_to(root).as_posix()) and path.stat().st_size
    ]


def _take_file(
    ws: Workspace, root: Path, path: Path, state: dict[str, list[object]], now: float
) -> tuple[str, str]:
    """Capture one file; returns (what happened, a sentence about it)."""
    relative = path.relative_to(root).as_posix()
    stat = path.stat()
    seen = state.get(relative)
    if seen is not None and seen[:2] == [stat.st_size, stat.st_mtime_ns]:
        return "same", ""
    if _credential(relative):
        return "skipped", f"{relative}: looks like a credential file"
    if not relative.isprintable():
        return "skipped", f"{relative!r}: a name that cannot be written down"
    if stat.st_size == 0:
        return "same", ""
    limit = max(1, ws.number("drop", "max_mb")) * 1024 * 1024
    if stat.st_size > limit:
        return "skipped", f"{relative}: larger than [drop] max_mb"
    if now - _touched(stat) < SETTLE_SECONDS:
        return "waiting", relative
    data = path.read_bytes()
    if not path.suffix and b"\0" in data[:8192]:
        return "skipped", f"{relative}: a binary file with no type in its name"
    if "secret" in trust.labels(_readable(path, data)):
        return "skipped", f"{relative}: holds what looks like a credential"
    when = dt.datetime.fromtimestamp(stat.st_mtime, dt.UTC).isoformat(
        timespec="seconds"
    )
    _envelope, created = bronze.capture(
        ws,
        data,
        channel=CHANNEL,
        external_id=item_id(ws, relative),
        filename=path.name,
        occurred=when,
        title=relative,
        sensitivity=sensitivity(ws, relative),
        scope_reason=bronze.DROPPED,
    )
    state[relative] = [stat.st_size, stat.st_mtime_ns, hashlib.sha256(data).hexdigest()]
    return ("captured" if created else "same"), relative


def _take_pack(
    ws: Workspace, root: Path, pack: Path, state: dict[str, list[object]], now: float
) -> tuple[str, str]:
    relative = pack.relative_to(root).as_posix() + "/"
    digest = bronze._file_digest(pack / "result.json")
    seen = state.get(relative)
    if seen is not None and seen[:1] == [digest]:
        return "same", ""
    if now - _newest(pack) < PACK_SETTLE_SECONDS:
        return "waiting", relative
    if relative.split("/", 1)[0] in SENSITIVITIES:
        # A run's notes take the workspace's label for new material; a folder
        # cannot say otherwise, and must not seem to.
        return "skipped", (
            f"{relative}: put a research run directly in drop/ (it gets the "
            "workspace's label; relabel its notes afterwards)"
        )
    if not ws.text("intake", "sensitivity"):
        # A dropped file is private whatever the profile says; a run's notes
        # take the workspace's label, and with none they would be readable by
        # every audience.
        return "skipped", (
            f"{relative}: this workspace has no label for new material. Set "
            "[intake] sensitivity (or run `brainkit setup`), or ingest the run "
            "yourself: brainkit ingest <folder>"
        )
    for found in pack.rglob("*"):
        inside = found.relative_to(pack).as_posix()
        if found.is_symlink():
            return "skipped", f"{relative}: holds a symbolic link"
        if not found.is_file():
            continue
        if _credential(inside):
            return "skipped", f"{relative}: holds a credential file ({inside})"
        if (
            found.suffix.lower() in _PACK_TEXT
            and found.stat().st_size <= _PACK_SCAN_BYTES
            and "secret"
            in trust.labels(found.read_bytes().decode("utf-8", errors="replace"))
        ):
            return "skipped", (
                f"{relative}: {inside} holds what looks like a credential "
                "(`brainkit ingest <folder>` takes the run as it is)"
            )
    held = ws.raw / bronze.RESEARCH_CHANNEL / pack.name / "result.json"
    if held.is_file() and bronze._file_digest(held) != digest:
        # A stored run is never replaced: this one would be counted as taken
        # and never ingested.
        return "skipped", (
            f"{relative}: the brain already holds another run named "
            f"{pack.name!r}; rename this folder"
        )
    try:
        # A pack is copied once and for good: it must be whole before that.
        _preflight(pack)
        bronze.submit_pack(ws, pack)
    except (OSError, ValueError) as e:
        return "skipped", f"{relative}: {e}"
    state[relative] = [digest]
    return "pack", relative


def scan(ws: Workspace, *, now: float | None = None) -> Report:
    """Take what is new in this machine's drop folder."""
    report = Report()
    root = folder(ws)
    if not root.is_dir():
        return report
    # A workspace made before the drop folder existed does not ignore it yet,
    # and what is dropped must never be committed.
    write_ignore(ws.root, ws.bundle.name, ws.nested())
    moment = time.time() if now is None else now
    state = _state(ws)
    before = json.dumps(state, sort_keys=True)
    files, packs = _walk(root, own=True)
    for path, take in (
        *((p, _take_file) for p in files),
        *((p, _take_pack) for p in packs),
    ):
        try:
            outcome, said = take(ws, root, path, state, moment)
        except (OSError, bronze.CaptureError) as e:
            outcome, said = "skipped", f"{path.name}: {e}"
        if outcome == "captured":
            report.captured.append(said)
        elif outcome == "pack":
            report.packs.append(said)
        elif outcome == "waiting":
            report.waiting.append(said)
        elif outcome == "skipped":
            report.skipped.append(said)
    if json.dumps(state, sort_keys=True) != before:
        _save(ws, state)
    return report


def undescribed(ws: Workspace) -> list[str]:
    """Captured items brainkit holds but cannot read (a picture, a recording, a
    PDF with no converter installed) and nobody has described yet."""
    return bronze.unread(ws)


def undescribed_count(ws: Workspace) -> int:
    """How many there were at the writer's last filing pass: one small file to
    read, for a session-start hook that may not walk every original."""
    try:
        seen = json.loads(
            (ws.root / STATE_DIRNAME / ws.writer / bronze.UNREAD_FILENAME).read_text(
                encoding="utf-8"
            )
        )
    except (OSError, ValueError):
        return 0
    return len(seen) if isinstance(seen, list) else 0
