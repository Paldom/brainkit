"""Sync: carry a workspace between machines without ever merging.

Every path in a workspace has exactly ONE machine that writes it (the layout is
in :mod:`brainkit.workspace`). The *writer* owns the brain, the bronze layer,
the agent-job artifacts and the two policy files; every machine owns the
subtrees that carry its own name under ``inbox/``, ``sessions/`` and ``state/``.
No path has two writers, so there is never anything to merge and a sync is two
one-way copies between a *mirror* and its peer:

* **push** what this machine owns, never deleting anything on the peer;
* **pull** what the writer owns, deleting what the writer deleted.

A merge would have to guess which side is right; ownership makes the answer a
fact. The price is that a mirror must not edit writer-owned files, and the pull
is where such an edit would be lost. So a mirror checks before it copies:

* the peer must hold a profile naming the same writer (an empty or wrong
  directory is "unreachable", never "everything was deleted");
* no other machine may already sync under this machine's name;
* writer-owned files changed here since the last pull are copied to
  ``.brainkit/conflicts/<time>/`` before the pull replaces them.

**When the writer changes.** The profile carries ``[sync] term``, a number that
goes up by one with every change of writer, and only a higher term is believed
(never a clock). A mirror that finds a later term naming another writer at its
peer looks that machine up on the roster (the machine cards under ``state/``,
which travel with every sync), and follows it once that machine's own profile
says the same: until then it copies nothing, so it can never mirror a machine
that has not taken over yet. A peer whose term is LOWER than one this machine
has already seen is behind, and is not pulled from. The same term naming two
writers is a refusal that only the owner can settle. (How the writer changes
hands is in :mod:`brainkit.machines`.)

Transport is ``rsync`` (GNU rsync 3.x or macOS openrsync), with ``ssh`` for
remote commands; ``git`` runs on the writer only. The filter rules use nothing
beyond anchored paths and a single ``*`` so both rsync flavours read them the
same way.
"""

from __future__ import annotations

import contextlib
import getpass
import hashlib
import json
import os
import re
import shlex
import shutil
import socket
import stat
import subprocess
import tempfile
import time
from collections.abc import Callable, Iterator, Mapping, Sequence
from contextlib import contextmanager
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from fnmatch import fnmatch
from pathlib import Path

from brainkit import __version__, workspace
from brainkit.brain import in_job_window, outside_job, refresh_projections
from brainkit.workspace import (
    EVAL_DIRNAME,
    INBOX_DIRNAME,
    LOCAL_DIRNAME,
    LOCAL_FILENAME,
    MACHINE_OWNED,
    PROFILE_FILENAME,
    SESSIONS_DIRNAME,
    STATE_DIRNAME,
    WRITER_FILES,
    WRITER_OWNED,
    ConfigError,
    Workspace,
)

Run = Callable[[Sequence[str]], subprocess.CompletedProcess[str]]

IDENTITY_FILENAME = "identity.json"
# A machine's card: who it is here and where others reach its copy.
CARD_FILENAME = "machine.json"
SEEN_FILENAME = "seen.json"
# Never synced, only asked for: whose copy a folder is.
WHOAMI_FILENAME = "whoami.json"
# This machine handed the writer role on, and has not yet seen that the
# machine it named took it as planned.
HANDOVER_FILENAME = "handover.json"
# What a machine that was replaced still owes the new writer (see
# brainkit.machines).
OWED = ("replaced", "owed.json")
# How often a machine that cannot reach its peer looks at the rest of the
# roster for the writer (one small fetch per machine, seconds for one that is
# off).
LOOK_SECONDS = 900
# Half-written files (see the atomic-write rule): never copied, never deleted.
TEMP_PATTERN = ".*.tmp-*"

_BUNDLE = WRITER_OWNED[0]
# Content and times travel; permissions and ownership stay each machine's own
# business. (-a would also stamp the sender's mode on the receiver's workspace
# root and on the shared inbox/, sessions/ and state/ folders, because every
# transfer runs root to root.)
_RSYNC = ("rsync", "-rlt")
# Where rsync --delay-updates holds files until a transfer completes.
_RSYNC_HOLD = ".~tmp~"
# Unattended: never wait for a password, give up quickly when offline.
_SSH = ("ssh", "-o", "BatchMode=yes", "-o", "ConnectTimeout=5")

# Workspace-relative path -> (size, mtime_ns, sha256) as of the last pull.
Manifest = dict[str, tuple[int, int, str]]


class SyncError(RuntimeError):
    """A sync that must not go on: continuing could overwrite or lose data."""


@dataclass
class SyncReport:
    """What one :func:`sync` did."""

    role: str  # "writer" | "mirror"
    skipped: str = ""  # why nothing was transferred
    pushed: list[str] = field(default_factory=list)  # top-level names pushed
    pulled: bool = False
    # Writer-owned files edited here, copied to .brainkit/conflicts/ first.
    conflicts: list[str] = field(default_factory=list)
    pruned: list[str] = field(default_factory=list)  # inbox batches removed
    committed: str = ""  # short commit id, or a "skipped: ..." explanation
    # The writer was found somewhere else, and this machine now syncs there.
    followed: str = ""


def _run(argv: Sequence[str]) -> subprocess.CompletedProcess[str]:
    return subprocess.run(argv, capture_output=True, text=True, check=False)


def _reason(result: subprocess.CompletedProcess[str]) -> str:
    """Why a command failed, as one line."""
    lines = (result.stderr.strip() or result.stdout.strip()).splitlines()
    return lines[0].strip() if lines else f"exit status {result.returncode}"


def _write_atomic(path: Path, text: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(f".{path.name}.tmp-{os.getpid()}")
    tmp.write_text(text, encoding="utf-8")
    os.replace(tmp, path)


def _sha256(path: Path) -> str:
    with path.open("rb") as handle:
        return hashlib.file_digest(handle, "sha256").hexdigest()


def peer_parts(peer: str) -> tuple[str, str]:
    """``("user@host", "path")`` for a remote peer, ``("", "/local/path")`` for
    a local one.

    rsync's own rule decides: a colon before any slash means remote. A
    Windows-style ``C:\\x`` is therefore not supported.
    """
    head, colon, tail = peer.partition(":")
    if colon and "/" not in head:
        path = tail.rstrip("/")
        # A leading "-" would be read as an option by ssh and rsync.
        if not head or head.startswith("-") or not path:
            raise SyncError(f"bad peer {peer!r}: expected [user@]host:path")
        return head, path
    local = Path(peer).expanduser()
    if not local.is_absolute():
        raise SyncError(
            f"bad peer {peer!r}: expected [user@]host:path or an absolute path"
        )
    return "", str(local)


def _address(host: str, path: str) -> str:
    """The peer's root as an rsync source or destination."""
    return f"{host}:{path}/" if host else f"{path}/"


def _rsync(
    run: Run, host: str, options: Sequence[str], source: str, target: str
) -> subprocess.CompletedProcess[str]:
    shell = ["-e", shlex.join(_SSH)] if host else []
    return run([*_RSYNC, *shell, *options, source, target])


def _scratch(ws: Workspace) -> Path:
    """Where the peer's profile and identity record are fetched for checking."""
    return ws.local / "sync" / "peer"


def _manifest_path(ws: Workspace) -> Path:
    return ws.local / "sync" / "manifest.json"


def _seen_path(ws: Workspace) -> Path:
    return ws.local / "sync" / SEEN_FILENAME


def seen(ws: Workspace) -> dict[str, object]:
    """What this machine remembers of its syncs of ``ws``: the highest term it
    has come across (``term``), when it last completed a sync (``synced_at``)
    and when it last looked for the writer elsewhere (``looked_at``)."""
    try:
        data = json.loads(_seen_path(ws).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    return data if isinstance(data, dict) else {}


def high_term(ws: Workspace) -> int:
    """The highest term this machine has come across for ``ws``. It never goes
    back: a copy at a lower term is behind, whatever else it says."""
    held = seen(ws).get("term")
    known = held if isinstance(held, int) and not isinstance(held, bool) else 0
    return max(known, ws.term)


def note_seen(ws: Workspace, **changes: object) -> None:
    """Add to what this machine remembers of ``ws``. Under a lock (the
    scheduler's two lanes may both be at it). A term only ever goes up, and an
    address learnt for a machine is added to the ones already known."""
    import fcntl

    path = _seen_path(ws)
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.with_suffix(".lock").open("a") as handle:
        fcntl.flock(handle, fcntl.LOCK_EX)
        held = seen(ws)
        record = {**held, **changes}
        term = changes.get("term")
        if isinstance(term, int) and not isinstance(term, bool):
            record["term"] = max(term, high_term(ws))
        known, learnt = held.get("addresses"), changes.get("addresses")
        if isinstance(learnt, dict):
            record["addresses"] = {
                **(known if isinstance(known, dict) else {}),
                **learnt,
            }
        _write_atomic(path, json.dumps(record, indent=1, sort_keys=True) + "\n")


def pending_handover(ws: Workspace) -> dict[str, object]:
    """What this machine wrote down when it handed the writer role on
    (``to``, ``nonce``); empty when no handover is waiting to be confirmed."""
    try:
        data = json.loads((ws.local / HANDOVER_FILENAME).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    return data if isinstance(data, dict) and data.get("to") else {}


def set_handover(ws: Workspace, record: Mapping[str, object] | None) -> None:
    path = ws.local / HANDOVER_FILENAME
    if record is None:
        path.unlink(missing_ok=True)
    else:
        _write_atomic(path, json.dumps(dict(record), indent=1) + "\n")


def _stamp() -> str:
    return datetime.now(UTC).isoformat(timespec="seconds")


# --- machine cards: who is where ---------------------------------------------------


@dataclass(frozen=True)
class Card:
    """What one machine says about itself in one workspace. A hint about where
    it is; never authority about who writes."""

    name: str
    id: str = ""
    role: str = ""  # "writer" or "mirror", as that machine saw itself
    writer: str = ""  # who it took the writer to be
    term: int = 0
    address: str = ""  # where others reach its copy: host:path, or a path
    version: str = ""
    seen_at: str = ""  # when it wrote this card
    synced_at: str = ""  # a mirror's last completed sync

    def to_json(self) -> dict[str, object]:
        return dict(vars(self))


def own_address(ws: Workspace) -> str:
    """Where other machines reach this machine's copy of the workspace.

    ``[sync] address`` in this machine's ``.brainkit/local.toml`` when it says
    so (a whole ``host:path``, or a path on a shared disk); else ``[machine]
    host`` from the machine configuration (a VPN name, say) with the
    workspace's folder; else this user at this host name."""
    explicit = ws.text("sync", "address")
    if explicit:
        return explicit
    table = workspace.machine_config().get("machine")
    host = str(table.get("host") or "") if isinstance(table, dict) else ""
    if not host:
        try:
            user = getpass.getuser()
        except (OSError, KeyError):  # pragma: no cover - no user database entry
            user = ""
        host = f"{user}@{socket.gethostname()}" if user else socket.gethostname()
    return f"{host}:{ws.root}"


def read_card(path: Path) -> Card | None:
    """The card in ``path``; None when there is none or it cannot be read."""
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    if not isinstance(data, dict) or not isinstance(data.get("name"), str):
        return None
    term = data.get("term")
    return Card(
        name=data["name"],
        id=str(data.get("id") or ""),
        role=str(data.get("role") or ""),
        writer=str(data.get("writer") or ""),
        term=term if isinstance(term, int) and not isinstance(term, bool) else 0,
        address=str(data.get("address") or ""),
        version=str(data.get("version") or ""),
        seen_at=str(data.get("seen_at") or ""),
        synced_at=str(data.get("synced_at") or ""),
    )


def write_card(ws: Workspace) -> Card:
    """Write this machine's card for ``ws``. A card that would say the same as
    the one on file is rewritten only once an hour: it travels with every
    sync, and a new time on every tick would be a change on every tick."""
    fresh = Card(
        name=ws.machine,
        id=workspace.machine_id(),
        role="writer" if ws.is_writer else "mirror",
        writer=ws.writer,
        term=ws.term,
        address=own_address(ws),
        version=__version__,
        seen_at=_stamp(),
        synced_at="" if ws.is_writer else str(seen(ws).get("synced_at") or ""),
    )
    path = ws.state / CARD_FILENAME
    held = read_card(path)
    if held is not None:
        same = {**held.to_json(), "seen_at": ""} == {**fresh.to_json(), "seen_at": ""}
        try:
            age = datetime.now(UTC) - datetime.fromisoformat(held.seen_at)
        except (ValueError, TypeError):
            age = timedelta(days=1)
        if same and age < timedelta(hours=1):
            return held
    _write_atomic(path, json.dumps(fresh.to_json(), indent=1, sort_keys=True) + "\n")
    return fresh


def write_whoami(ws: Workspace) -> None:
    """Say, in a file that is never synced, whose copy this folder is. Another
    machine asks for it before it treats this copy as the writer's own (a
    mirror's copy names the same writer in its profile)."""
    path = ws.local / WHOAMI_FILENAME
    text = json.dumps({"name": ws.machine, "id": workspace.machine_id()}) + "\n"
    try:
        same = path.read_text(encoding="utf-8") == text
    except OSError:
        same = False
    if not same:
        _write_atomic(path, text)


def _owner_of(copy: Path) -> str:
    """Whose copy the folder fetched into ``copy`` is ("" when it does not
    say: a copy made by an older brainkit)."""
    try:
        data = json.loads(
            (copy / LOCAL_DIRNAME / WHOAMI_FILENAME).read_text(encoding="utf-8")
        )
    except (OSError, ValueError):
        return ""
    name = data.get("name") if isinstance(data, dict) else None
    return name if isinstance(name, str) else ""


def roster(ws: Workspace, root: Path | None = None) -> list[Card]:
    """Every machine's card this copy holds (or the copy under ``root``): the
    writer first, then by name."""
    found = [
        card
        for path in sorted(
            ((root or ws.root) / STATE_DIRNAME).glob(f"*/{CARD_FILENAME}")
        )
        if (card := read_card(path)) is not None and card.name == path.parent.name
    ]
    return sorted(found, key=lambda card: (card.name != ws.writer, card.name))


def card_address(root: Path, name: str) -> str:
    """Where the machine ``name`` says its copy is, by the card under
    ``root``; "" when there is no card, or it gives no address."""
    card = read_card(root / STATE_DIRNAME / name / CARD_FILENAME)
    return card.address if card is not None else ""


def known_address(ws: Workspace, name: str) -> str:
    """Where ``name``'s copy is, by its card here or by what this machine
    learnt while following the writer; "" when neither says."""
    learnt = seen(ws).get("addresses")
    remembered = learnt.get(name) if isinstance(learnt, dict) else None
    return card_address(ws.root, name) or (
        remembered if isinstance(remembered, str) else ""
    )


# --- one machine's view of another ------------------------------------------------


def adopt_tree(ws: Workspace) -> None:
    """Record the writer-owned files here, as they are, as what the writer
    has: the next pull then sets aside only what is edited after this. For a
    machine that WAS the writer until now."""
    _write_manifest(ws, _scan(ws, {}))


def repoint(ws: Workspace, address: str) -> None:
    """Make ``address`` this machine's peer for ``ws`` (in its local file)."""
    workspace.set_values(ws.local / LOCAL_FILENAME, "sync", {"peer": address})


def _same_workspace(ws: Workspace, profile: Mapping[str, object]) -> bool:
    """Whether a profile fetched from elsewhere is this workspace's. A folder
    can be replaced by another project's since its address was written down."""
    table = profile.get("workspace")
    name = table.get("name") if isinstance(table, dict) else None
    return not name or name == ws.name


def copy_at(
    ws: Workspace, address: str, run: Run = _run
) -> tuple[Workspace | None, str]:
    """The profile of the copy at ``address`` (as a bare workspace: its
    ``writer`` and ``term`` are what count), and whose copy it is. ``(None,
    "")`` when it cannot be read, or is another workspace's."""
    try:
        host, path = peer_parts(address)
    except SyncError:
        return None, ""
    parent = ws.local / "sync"
    parent.mkdir(parents=True, exist_ok=True)
    # A folder of its own: two lanes of the scheduler may look at once.
    scratch = Path(tempfile.mkdtemp(prefix="look-", dir=parent))
    try:
        rules = [
            f"--include=/{PROFILE_FILENAME}",
            f"--include=/{LOCAL_DIRNAME}/",
            f"--include=/{LOCAL_DIRNAME}/{WHOAMI_FILENAME}",
            "--exclude=*",
        ]
        result = _rsync(run, host, rules, _address(host, path), f"{scratch}/")
        if result.returncode != 0 or not (scratch / PROFILE_FILENAME).is_file():
            return None, ""
        try:
            profile = workspace.read_toml(scratch / PROFILE_FILENAME)
        except ConfigError:
            return None, ""
        owner = _owner_of(scratch)
    finally:
        shutil.rmtree(scratch, ignore_errors=True)
    if not _same_workspace(ws, profile):
        return None, ""
    return Workspace(root=ws.root, config=profile, machine=""), owner


def profile_at(ws: Workspace, address: str, run: Run = _run) -> Workspace | None:
    """The profile of the copy at ``address``; see :func:`copy_at`."""
    return copy_at(ws, address, run)[0]


def fresh(ws: Workspace) -> Workspace:
    """``ws`` as its files say now, still as the machine it was loaded as."""
    now = workspace.load(ws.root)
    return Workspace(
        root=now.root, config=now.config, machine=ws.machine, layers=now.layers
    )


def sync(ws: Workspace, *, run: Run = _run) -> SyncReport:
    """Bring this machine's copy of the workspace up to date.

    The writer transfers nothing (mirrors come to it) and commits when the
    profile asks for that. A mirror pushes what it owns, sets local edits of
    writer-owned files aside, pulls what the writer owns, and drops the inbox
    batches the writer has admitted. An unreachable peer is a skip, not an
    error; anything that could lose data raises :class:`SyncError`.

    What the machine IS here is asked of the files as they are once the sync
    lock is held, not of ``ws``: a command that loaded the workspace as a
    mirror must not pull over it after it became the writer.
    """
    with _exclusive(ws) as mine:
        if not mine:
            # The scheduler's tick and a hand-run `brainkit sync` must not
            # both judge "what did I edit" against one moving tree.
            return SyncReport(
                role="writer" if ws.is_writer else "mirror",
                skipped="another sync of this workspace is running",
            )
        ws = fresh(ws)
        write_card(ws)  # before the push that carries it
        write_whoami(ws)
        if ws.is_writer:
            auto = ws.text("git", "auto_commit") == "job"
            done = commit(ws, "brainkit: sync", run=run) if auto else ""
            return SyncReport(role="writer", committed=done)
        report = SyncReport(role="mirror")
        if in_job_window(ws.bundle):
            # A pull would be taken for the running agent's doing, and undone.
            report.skipped = "an agent job is running here"
            return report
        if ws.bundle != ws.root / _BUNDLE:
            raise SyncError(
                f"sync carries the bundle as {_BUNDLE}/ only; this workspace keeps "
                f"it in {ws.bundle.name}/"
            )
        if not ws.peer:
            report.skipped = "no peer configured"
            return _look_elsewhere(ws, report, run)
        host, path = peer_parts(ws.peer)
        return _exchange(ws, host, _address(host, path), report, run)


def _exchange(
    ws: Workspace,
    host: str,
    address: str,
    report: SyncReport,
    run: Run,
    *,
    expect: str = "",
    least: int = 0,
    hops: int = 0,
) -> SyncReport:
    """One exchange with the copy at ``address``, which is taken to be the
    machine ``expect`` at term ``least`` or later (the writer this machine
    knows, unless it just followed the writer somewhere else)."""
    report.skipped = _fetch_facts(ws, host, address, run)
    if report.skipped:
        return report if hops else _look_elsewhere(ws, report, run)
    theirs = _peer_profile(ws)
    owner = _owner_of(_scratch(ws))
    known = max(high_term(ws), least)
    if theirs.term < known:
        # A copy that is behind is not pulled from; the writer may be found
        # somewhere else.
        report.skipped = (
            f"the copy at {ws.peer} is behind: its profile is at term "
            f"{theirs.term}, and this machine has already seen term {known}; "
            "nothing was copied"
        )
        return report if hops else _look_elsewhere(ws, report, run)
    expect = expect or ws.writer
    moved = _leadership(ws, theirs, expect)
    taking = theirs.writer == ws.machine
    if taking and owner and owner != expect:
        raise SyncError(
            f"the copy at {ws.peer} names this machine the writer, and it is "
            f"{owner}'s copy, not {expect}'s: the role is taken over from the "
            "machine that had it; nothing was copied"
        )
    if moved and owner == moved:
        moved = ""  # this copy IS the new writer's own: nothing to look up
    elif not moved and not taking and owner and owner != theirs.writer:
        # A mirror's copy. What is pushed there never reaches the writer, and
        # what is pulled from there is as old as its last sync.
        if not (
            card_address(_scratch(ws), theirs.writer)
            or known_address(ws, theirs.writer)
        ):
            raise SyncError(
                f"the copy at {ws.peer} is {owner}'s, a mirror of "
                f"{theirs.writer}: this machine must sync with {theirs.writer} "
                f"itself. Set [sync] peer in {LOCAL_DIRNAME}/{LOCAL_FILENAME} to "
                "its address (host:path); nothing was copied"
            )
        moved = theirs.writer
    if moved:
        return _follow(ws, moved, theirs.term, report, run, hops)
    _check_identity(ws)
    report.pushed = _push(ws, host, address, run)
    # Set edits aside as late as possible: an edit made after this is lost.
    known_files = _read_manifest(ws)
    report.conflicts = _set_aside(ws, known_files)
    # The peer is looked at once more, just before anything here is replaced or
    # deleted: what was checked a moment ago must still be what is there (a
    # volume can be unmounted, a copy restored from a backup, in between).
    agreed = (_scratch(ws) / PROFILE_FILENAME).read_bytes()
    gone = _fetch_facts(ws, host, address, run)
    if gone or (_scratch(ws) / PROFILE_FILENAME).read_bytes() != agreed:
        raise SyncError(
            f"the copy at {ws.peer} changed while this machine was syncing with "
            "it; nothing was pulled (the next sync starts over)"
        )
    _check_identity(ws)
    # No agent job may start here until the pull and the profile are in: its
    # guard would take what arrives for the agent's doing, and put it back.
    with outside_job(ws.bundle) as free:
        if not free:
            report.skipped = "an agent job is running here"
            return report
        _before_pull(ws, theirs)
        # Compared by content, not by size and time, when it matters that
        # nothing is missed: the last copy before this machine writes, and
        # the first pull of a machine that wrote until now.
        careful = taking or (ws.local.joinpath(*OWED)).is_file()
        pulled = _pull(ws, host, address, run, checksum=careful)
        if pulled.returncode == 0:
            # Last, and only after everything else arrived: the profile is
            # what says who writes. A machine that is taking over is the
            # writer from here on, and not while half the tree is on its way.
            _install_profile(ws, agreed)
        # Whatever the pull changed came from the writer, even when it failed
        # half way, and every local edit is already set aside. Recording the
        # tree now keeps the next sync from setting the same files aside again.
        _write_manifest(ws, _scan(ws, known_files or {}))
    if pulled.returncode != 0:
        raise SyncError(f"pull from {ws.peer} failed: {_reason(pulled)}")
    set_handover(ws, None)
    note_seen(ws, term=theirs.term, synced_at=_stamp())
    report.pulled = True
    report.pruned = _prune(ws)
    return report


def _before_pull(ws: Workspace, theirs: Workspace) -> None:
    """For a machine that handed the writer role on: has the machine it named
    taken it as planned? That machine's profile then carries the mark this
    one wrote into it, which only its last pull from here can have brought.
    If not (another machine took over, or the named one did without that
    pull), what this machine held when it stepped down may be on no other
    machine: it is kept, and owed, before this pull can delete it."""
    pending = pending_handover(ws)
    if not pending:
        return
    planned = theirs.writer == pending.get("to") and theirs.text(
        "sync", "handover"
    ) == pending.get("nonce")
    if not planned:
        from brainkit import machines  # (machines imports this module)

        machines.keep_for_recovery(ws, theirs.writer)
        set_handover(ws, None)  # what is owed is on file now


def _install_profile(ws: Workspace, data: bytes) -> None:
    """Put the profile fetched from the peer in place, compared by content
    (rsync compares size and time, and two profiles that differ in one name
    can agree on both)."""
    path = ws.root / PROFILE_FILENAME
    try:
        same = path.read_bytes() == data
    except OSError:
        same = False
    if not same:
        tmp = path.with_name(f".{path.name}.tmp-{os.getpid()}")
        tmp.write_bytes(data)
        os.replace(tmp, path)


def _follow(
    ws: Workspace, name: str, term: int, report: SyncReport, run: Run, hops: int
) -> SyncReport:
    """The writer is ``name`` now (at ``term``): sync with it, once it has
    taken over. Until its own profile says so nothing is copied from anyone:
    the machine it takes over from holds a full copy, and this one is not to
    be replaced by a machine that is still catching up."""
    told = card_address(_scratch(ws), name)
    if told:
        # Remembered: the copy this was read from may be gone next time.
        note_seen(ws, addresses={name: told})
    where = told or known_address(ws, name)
    if not where:
        raise SyncError(
            f"{name!r} writes this workspace now (term {term}), and nothing here "
            f"says where it is: set [sync] peer in {LOCAL_DIRNAME}/"
            f"{LOCAL_FILENAME} to its address (host:path), then sync again"
        )
    if hops >= 3:
        raise SyncError(
            "the writer changed again while this machine was following it: sync again"
        )
    there, _owner = copy_at(ws, where, run)
    if there is None:
        report.skipped = (
            f"{name} writes this workspace now (term {term}) and cannot be "
            f"reached at {where}"
        )
        return report
    if there.term > term and there.writer not in ("", name):
        # It has handed the role on already: follow that, not this.
        note_seen(ws, term=there.term)
        if there.writer == ws.machine:
            return _go_to(ws, name, where, there.term, report, run, hops)
        return _follow(ws, there.writer, there.term, report, run, hops + 1)
    if there.writer != name or there.term < term:
        report.skipped = (
            f"{name} is taking over as the writer (term {term}) and has not "
            "finished: nothing was copied"
        )
        return report
    return _go_to(ws, name, where, there.term, report, run, hops)


def _go_to(
    ws: Workspace,
    name: str,
    where: str,
    term: int,
    report: SyncReport,
    run: Run,
    hops: int,
) -> SyncReport:
    repoint(ws, where)
    report.followed = f"{name} at {where}"
    report.skipped = ""
    host, path = peer_parts(where)
    return _exchange(
        fresh(ws),
        host,
        _address(host, path),
        report,
        run,
        expect=name,
        least=term,
        hops=hops + 1,
    )


def claims(
    ws: Workspace, run: Run, *, also: Sequence[str] = ()
) -> list[tuple[int, str, str, str]]:
    """What every other reachable copy says about who writes: (term, the
    writer it names, where that copy is, whose copy it is). The copies are the
    ones on the roster, the ones this machine learnt of while following the
    writer, and ``also`` any other address worth asking."""
    asked = [(card.name, card.address) for card in roster(ws) if card.address]
    learnt = seen(ws).get("addresses")
    if isinstance(learnt, dict):
        asked += [(str(name), str(where)) for name, where in learnt.items()]
    asked += [("", where) for where in also if where]
    found: list[tuple[int, str, str, str]] = []
    done: set[str] = set()
    for name, where in asked:
        if name == ws.machine or where in done:
            continue
        done.add(where)
        there, owner = copy_at(ws, where, run)
        if there is not None and there.text("sync", "writer"):
            found.append((there.term, there.writer, where, owner or name))
    return found


def _look_elsewhere(ws: Workspace, report: SyncReport, run: Run) -> SyncReport:
    """The peer cannot be used: is the writer somewhere else?

    Every other copy this machine knows of is asked for its profile, not more
    than every :data:`LOOK_SECONDS`. The highest term any of them names is
    remembered whatever comes of it. A copy counts as the writer's only when
    it says so of itself; the one at the highest term is followed, when it is
    the only one there. Two at the highest term is a refusal, and a copy that
    names a later term than any writer found is a reason to wait."""
    now = time.time()
    last = seen(ws).get("looked_at")
    if isinstance(last, int | float) and now - float(last) < LOOK_SECONDS:
        return report
    found = [claim for claim in claims(ws, run) if claim[2] != ws.peer]
    heard = max((term for term, _n, _w, _c in found), default=0)
    note_seen(ws, looked_at=now, term=heard)
    own = [(term, name, where) for term, name, where, whose in found if name == whose]
    if not own:
        return report
    top = max(term for term, _name, _where in own)
    writers = sorted({name for term, name, _where in own if term == top})
    if len(writers) > 1:
        raise SyncError(
            f"{' and '.join(writers)} both say they write this workspace at "
            f"term {top}; nothing was copied. On the one that should, run "
            "`brainkit role writer --force --yes`"
        )
    later = top > ws.term or (top == ws.term and writers[0] == ws.writer)
    if not later or top < high_term(ws):
        # (Below a term this machine has heard of: that writer was replaced
        # too, by one that does not answer yet.)
        return report
    where = next(where for term, name, where in own if term == top)
    return _go_to(ws, writers[0], where, top, report, run, 0)


@contextmanager
def _exclusive(ws: Workspace) -> Iterator[bool]:
    """Hold this workspace's sync lock; yields False when another process has it."""
    # Imported here so the package still imports where fcntl does not exist.
    import fcntl

    path = ws.local / "locks" / "sync.lock"
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("a") as handle:
        try:
            fcntl.flock(handle, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            yield False
            return
        yield True


def _fetch_facts(ws: Workspace, host: str, address: str, run: Run) -> str:
    """Fetch the peer's profile and its record of this machine's identity.

    Returns why the peer cannot be used right now, or ``""``.
    """
    scratch = _scratch(ws)
    shutil.rmtree(scratch, ignore_errors=True)  # never judge by a stale copy
    scratch.mkdir(parents=True, exist_ok=True)
    mine = f"/{STATE_DIRNAME}/{ws.machine}/"
    rules = [
        f"--include=/{PROFILE_FILENAME}",
        f"--include=/{STATE_DIRNAME}/",
        f"--include={mine}",
        f"--include={mine}{IDENTITY_FILENAME}",
        # Every machine's card: where to find the writer, should it be another.
        f"--include=/{STATE_DIRNAME}/*/",
        f"--include=/{STATE_DIRNAME}/*/{CARD_FILENAME}",
        # Whose copy it is (a file that is asked for, never synced).
        f"--include=/{LOCAL_DIRNAME}/",
        f"--include=/{LOCAL_DIRNAME}/{WHOAMI_FILENAME}",
        "--exclude=*",
    ]
    result = _rsync(run, host, rules, address, f"{scratch}/")
    if result.returncode != 0:
        return f"peer unreachable: {_reason(result)}"
    # An unmounted volume is an empty directory: rsync succeeds and a pull
    # from it would delete everything. No profile, no workspace, no sync.
    if not (scratch / PROFILE_FILENAME).is_file():
        return f"peer unreachable: no {PROFILE_FILENAME} at {ws.peer}"
    return ""


def _peer_profile(ws: Workspace) -> Workspace:
    """The profile just fetched from the peer, as a bare workspace (which
    reads ``[sync] writer`` and ``term`` exactly as :func:`workspace.load`
    would)."""
    try:
        profile = workspace.read_toml(_scratch(ws) / PROFILE_FILENAME)
    except ConfigError as e:
        raise SyncError(f"the peer's profile is unreadable: {e}") from e
    # (Before the first pull this folder has only the profile `init` made,
    # under whatever name: the writer's replaces it. After that, a peer that
    # turns out to be another project is not pulled over this one.)
    theirs = Workspace(root=ws.root, config=profile, machine="")
    first = not _manifest_path(ws).is_file() and theirs.writer == ws.writer
    if not first and not _same_workspace(ws, profile):
        raise SyncError(
            f"the copy at {ws.peer} is another workspace, not {ws.name!r}; "
            "nothing was copied"
        )
    return theirs


def _leadership(ws: Workspace, theirs: Workspace, expect: str) -> str:
    """Whether to go on with this peer (``""``), or which machine writes the
    workspace now and must be followed. Raises when going on could overwrite
    one writer's work with another's. (A peer that is behind has been turned
    away before this.)"""
    if theirs.term > high_term(ws):
        # Remembered the moment it is seen, whatever comes of this sync: a
        # takeover from here must go above it.
        note_seen(ws, term=theirs.term)
    if theirs.writer == expect:
        return ""
    if theirs.term == ws.term or not theirs.text("sync", "writer"):
        # Both ends at one term must name one writer, or each would overwrite
        # the other. Nothing but the owner can say which of the two it is.
        raise SyncError(
            f"the peer's profile names the writer {theirs.writer or '(none)'!r}, "
            f"this machine expects {ws.writer!r}; nothing was copied"
        )
    # A later term names another writer: the role moved. To this machine?
    return "" if theirs.writer == ws.machine else theirs.writer


def _check_identity(ws: Workspace) -> None:
    """Refuse to share a name: two machines called the same would push into,
    and overwrite, one subtree on the writer."""
    mine = {"machine": ws.machine, "id": workspace.machine_id()}
    recorded = _scratch(ws) / STATE_DIRNAME / ws.machine / IDENTITY_FILENAME
    seen: object
    try:
        seen = json.loads(recorded.read_text(encoding="utf-8"))
    except FileNotFoundError:
        seen = mine  # nobody has synced under this name yet
    except (OSError, ValueError):
        seen = None
    if not isinstance(seen, dict) or seen.get("id") != mine["id"]:
        raise SyncError(
            f"another machine already syncs as {ws.machine!r}: give this one "
            "its own name ([machine] name in the machine config), or, if it "
            f"is the same machine, delete {STATE_DIRNAME}/{ws.machine}/"
            f"{IDENTITY_FILENAME} on the writer"
        )
    text = json.dumps(mine, indent=1, sort_keys=True) + "\n"
    local = ws.state / IDENTITY_FILENAME
    if not local.is_file() or local.read_bytes() != text.encode():
        _write_atomic(local, text)


def _push(
    ws: Workspace,
    host: str,
    address: str,
    run: Run,
    names: Sequence[str] = MACHINE_OWNED,
) -> list[str]:
    """Copy this machine's own subtrees to the peer. Never deletes there."""
    mine = [name for name in names if (ws.root / name / ws.machine).is_dir()]
    if not mine:
        return []
    rules = [f"--exclude={TEMP_PATTERN}"]
    for name in mine:
        rules += [
            f"--include=/{name}/",
            f"--include=/{name}/{ws.machine}/",
            f"--exclude=/{name}/*",
        ]
    options = ["--partial", *rules, "--exclude=/*"]
    result = _rsync(run, host, options, f"{ws.root}/", address)
    if result.returncode != 0:
        raise SyncError(f"push to {ws.peer} failed: {_reason(result)}")
    return mine


def _pull(
    ws: Workspace, host: str, address: str, run: Run, *, checksum: bool = False
) -> subprocess.CompletedProcess[str]:
    """Mirror what the writer owns, in one call.

    Everything the rules exclude is left alone on both sides: neither copied
    nor deleted. That is what keeps ``inbox/``, ``.brainkit/``, this machine's
    own subtrees and any file brainkit does not know about out of ``--delete``.
    """
    own = (SESSIONS_DIRNAME, STATE_DIRNAME)
    rules = [
        f"--exclude={TEMP_PATTERN}",
        f"--exclude=/{_BUNDLE}/{LOCAL_DIRNAME}/",
        *(f"--exclude=/{name}/{ws.machine}/" for name in own),
        *(f"--include=/{name}/" for name in (*WRITER_OWNED, *own)),
        # (Not the profile: it is put in place last, by content.)
        *(f"--include=/{name}" for name in WRITER_FILES if name != PROFILE_FILENAME),
        "--exclude=/*",
    ]
    options = ["--delete", "--delay-updates", "--partial", *rules]
    if checksum:
        # (A file changed within one second, to the same size, is otherwise
        # taken for the same file.)
        options.insert(0, "--checksum")
    return _rsync(run, host, options, address, f"{ws.root}/")


def _protected(ws: Workspace) -> Iterator[tuple[str, Path]]:
    """Writer-owned files a person might edit on a mirror by mistake: the
    bundle, the eval set and the two policy files."""
    for name in WRITER_FILES:
        yield name, ws.root / name
    unsynced = ws.root / _BUNDLE / LOCAL_DIRNAME
    for top in (_BUNDLE, EVAL_DIRNAME):
        for folder, dirs, files in os.walk(ws.root / top):
            here = Path(folder)
            dirs[:] = sorted(
                name
                for name in dirs
                if not _untouched(name) and here / name != unsynced
            )
            for name in sorted(files):
                if not _untouched(name):
                    yield (here / name).relative_to(ws.root).as_posix(), here / name


def _untouched(name: str) -> bool:
    """Half-written files and rsync's own leftovers: never a person's edit, and
    (the temp files) never transferred, so there is nothing to set aside."""
    return fnmatch(name, TEMP_PATTERN) or name == _RSYNC_HOLD


def _scan(ws: Workspace, known: Manifest) -> Manifest:
    """The protected files as they are now. A file whose size and mtime match
    ``known`` is assumed unchanged and not hashed again."""
    out: Manifest = {}
    for rel, path in _protected(ws):
        try:
            info = path.lstat()
            if not stat.S_ISREG(info.st_mode):
                continue
            old = known.get(rel)
            if old is not None and old[:2] == (info.st_size, info.st_mtime_ns):
                out[rel] = old
            else:
                out[rel] = (info.st_size, info.st_mtime_ns, _sha256(path))
        except OSError:
            continue  # absent or unreadable: nothing here to set aside
    return out


def _read_manifest(ws: Workspace) -> Manifest | None:
    """The record of the last pull; None before the first one."""
    try:
        raw = json.loads(_manifest_path(ws).read_text(encoding="utf-8"))
        return {
            str(rel): (int(size), int(mtime), str(digest))
            for rel, (size, mtime, digest) in raw.items()
        }
    except FileNotFoundError:
        return None
    except (OSError, ValueError, TypeError, AttributeError):
        # Unreadable: trust nothing, so the pull sets every file aside first.
        return {}


def _write_manifest(ws: Workspace, entries: Manifest) -> None:
    text = json.dumps(entries, indent=1, sort_keys=True) + "\n"
    _write_atomic(_manifest_path(ws), text)


def _set_aside(ws: Workspace, known: Manifest | None) -> list[str]:
    """Copy local edits of writer-owned files out of the pull's way."""
    first = known is None
    if known is None:
        # First sync: nothing here came from the writer. A freshly initialized
        # mirror has no notes and nothing to keep. A folder that already holds
        # a brain is about to have it replaced, so all of it is kept aside.
        notes = ws.root / _BUNDLE / "notes"
        if not (notes.is_dir() and any(notes.rglob("*.md"))):
            return []
        known = {}
    current = _scan(ws, known)
    edited = sorted(
        rel
        for rel, entry in current.items()
        if (rel not in known or entry[2] != known[rel][2])
        # The two policy files `init` wrote are not somebody's work.
        and not (first and rel in WRITER_FILES)
    )
    if edited:
        # Colon-free, so the folder is easy to type and to open anywhere.
        stamp = datetime.now(UTC).strftime("%Y%m%dT%H%M%SZ")
        for rel in edited:
            target = ws.local / "conflicts" / stamp / rel
            target.parent.mkdir(parents=True, exist_ok=True)
            shutil.copy2(ws.root / rel, target)
    return edited


def _prune(ws: Workspace) -> list[str]:
    """Remove the inbox batches the writer says it has admitted."""
    receipt = ws.root / STATE_DIRNAME / ws.writer / "receipts" / f"{ws.machine}.json"
    try:
        admitted = json.loads(receipt.read_text(encoding="utf-8"))
        # Only real folders directly in this machine's inbox can go: a name
        # in the receipt is looked up here, never turned into a path.
        batches = sorted(
            path
            for path in ws.inbox.iterdir()
            if path.is_dir() and not path.is_symlink()
        )
    except (OSError, ValueError):
        return []
    pruned: list[str] = []
    for batch in batches:
        if isinstance(admitted, list) and batch.name in admitted:
            shutil.rmtree(batch)
            pruned.append(batch.name)
    return pruned


def forward_notes(
    ws: Workspace,
    source: Path,
    *,
    namespace: str,
    expect_digest: str = "",
    force: bool = False,
    run: Run = _run,
) -> tuple[int, str]:
    """File a note from a mirror: hand it to the writer and let it ingest.

    ``source`` (a file or a folder) is staged as an inbox batch, pushed, and
    ingested by the writer's own brainkit over ssh. Returns that command's exit
    status and output. A batch that was not filed stays in the inbox, so a
    retry reuses it.
    """
    if ws.is_writer:
        return 1, "this machine is the writer; file the note here, not through sync"
    try:
        host, path = peer_parts(ws.peer) if ws.peer else ("", "")
    except SyncError as e:
        return 1, str(e)
    if not host:
        return 1, (
            f"this machine is a mirror of {ws.writer}; filing a note needs a "
            'remote peer ([sync] peer = "host:path") whose brainkit can ingest it'
        )
    files = _note_files(source)
    if not files:
        return 1, f"{source}: nothing to forward"
    batch = ws.inbox / f"notes-{_content_id(files)}"
    _stage(files, batch)
    try:
        _push(ws, host, _address(host, path), run, names=(INBOX_DIRNAME,))
    except SyncError as e:
        return 1, f"writer unreachable: {e}; nothing was written"
    # A bare relative path would be taken for a registered workspace name,
    # and a quoted "~" is not expanded by the remote shell: ssh starts in the
    # home directory, so "~/x" and "x" are both "./x" there.
    there = path if path.startswith("/") else f"./{path.removeprefix('~/')}"
    command = [
        *shlex.split(ws.text("sync", "remote_command") or "brainkit"),
        "--workspace",
        there,
        "ingest-notes",
        f"{there}/{INBOX_DIRNAME}/{ws.machine}/{batch.name}",
        "--namespace",
        namespace,
    ]
    if expect_digest:
        command += ["--expect-digest", expect_digest]
    if force:
        command.append("--force")
    result = run(["ssh", host, "--", shlex.join(command)])
    if result.returncode == 255:  # ssh's own failure, not the command's
        return 1, f"writer unreachable: {_reason(result)}; nothing was written"
    output = result.stdout + result.stderr
    if result.returncode == 0:
        shutil.rmtree(batch, ignore_errors=True)
        output += _refresh(ws, run)
    return result.returncode, output


def on_writer(
    ws: Workspace, argv: Sequence[str], *, run: Run = _run, refresh: bool = True
) -> tuple[int, str]:
    """Run one brainkit command on the writer, from a mirror, and bring back
    what it changed. For the few things only the writer can do and the owner
    asks for from wherever they are (approve a proposal, relabel a page)."""
    try:
        host, path = peer_parts(ws.peer) if ws.peer else ("", "")
    except SyncError as e:
        return 1, str(e)
    if not host:
        return 1, (
            f"this machine is a mirror of {ws.writer}: that runs on the writer, "
            'and reaching it needs a remote peer ([sync] peer = "host:path")'
        )
    there = path if path.startswith("/") else f"./{path.removeprefix('~/')}"
    command = [
        *shlex.split(ws.text("sync", "remote_command") or "brainkit"),
        "--workspace",
        there,
        *argv,
    ]
    result = run(["ssh", host, "--", shlex.join(command)])
    if result.returncode == 255:  # ssh's own failure, not the command's
        return 1, f"writer unreachable: {_reason(result)}; nothing was changed"
    output = result.stdout + result.stderr
    if result.returncode == 0 and refresh:
        output += _refresh(ws, run)
    return result.returncode, output


def _note_files(source: Path) -> list[tuple[str, Path]]:
    """``source`` as (relative name, file) pairs in a stable order."""
    if source.is_file():
        return [(source.name, source)]
    return sorted(
        (path.relative_to(source).as_posix(), path)
        for path in source.rglob("*")
        if path.is_file()
    )


def _content_id(files: Sequence[tuple[str, Path]]) -> str:
    """Eight hex digits naming these files and their content."""
    digest = hashlib.sha256()
    for rel, path in files:
        digest.update(f"{rel}\0{_sha256(path)}\n".encode())
    return digest.hexdigest()[:8]


def _stage(files: Sequence[tuple[str, Path]], batch: Path) -> None:
    """Build the batch under a temp name (which sync skips), then rename it:
    nobody ever pushes or admits half of one."""
    if batch.is_dir():
        return  # a retry: same name, same content
    tmp = batch.with_name(f".{batch.name}.tmp-{os.getpid()}")
    shutil.rmtree(tmp, ignore_errors=True)
    for rel, path in files:
        target = tmp / rel
        target.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(path, target)
    os.replace(tmp, batch)


def _refresh(ws: Workspace, run: Run) -> str:
    """Pull the filed note back; a failure here must not undo the success."""
    try:
        problem = sync(ws, run=run).skipped
    except SyncError as e:
        problem = str(e)
    if not problem:
        # (What this machine keeps beside the notes, the saved top of the map
        # and gold among it, follows what was just changed on the writer.)
        with contextlib.suppress(OSError, ValueError):
            refresh_projections(ws.bundle)
        return ""
    return f"\nfiled on the writer; the local copy is not refreshed yet ({problem})"


def commit(ws: Workspace, message: str, *, run: Run = _run) -> str:
    """Commit the workspace on the writer, and push when the profile says so.

    Returns the short commit id, ``""`` when there was nothing to do, or a
    sentence starting ``"skipped: "`` / ``"committed <id>; "`` that says what
    did not happen. Never bypasses hooks, forces a push, or touches a remote.
    """
    if not ws.is_writer:
        return "skipped: not the writer"
    mode = ws.text("git", "mode")
    if mode not in ("local", "remote"):
        return ""

    def git(*args: str) -> subprocess.CompletedProcess[str]:
        return run(["git", "-C", str(ws.root), *args])

    top = git("rev-parse", "--show-toplevel")
    if top.returncode != 0:
        made = git("init")
        if made.returncode != 0:
            return f"skipped: git init failed: {_reason(made)}"
    elif Path(top.stdout.strip()).resolve() != ws.root:
        return (
            "skipped: the workspace is inside another repository "
            f"({top.stdout.strip()}); commit there yourself or set "
            '[git] mode = "off"'
        )
    workspace.write_ignore(ws.root, ws.bundle.name, ws.nested())
    added = git("add", "-A")
    if added.returncode != 0:
        return f"skipped: git add failed: {_reason(added)}"
    # A repository inside the workspace is a project of its own, with its own
    # remote, and may be public: it is never the brain's, declared or not.
    # (--cached: only the index is touched; the folder itself stays as it is.)
    forget = ("--literal-pathspecs", "rm", "-r", "-f", "--cached", "--quiet")
    for path in ws.nested():
        git(*forget, "--ignore-unmatch", "--", path)
    # (Ignoring a file does nothing for one that was committed before.)
    held = [*workspace.untracked_files(ws.root)]
    # (And under whatever name a copy of the list was saved in the workspace.)
    marked = git("grep", "--cached", "-l", "-z", "-E", workspace.WORK_MARK)
    held += [name for name in marked.stdout.split("\0") if name]
    git("update-index", "--force-remove", "--", *held)
    for entry in git("ls-files", "--stage", "-z").stdout.split("\0"):
        kind, _, path = entry.partition("\t")
        if kind.startswith("160000"):  # a gitlink: an embedded repository
            git("update-index", "--force-remove", "--", path)
    owed = ws.local / "push-owed"
    if git("diff", "--cached", "--quiet").returncode == 0:  # nothing is staged
        if mode == "remote" and owed.exists():
            # An earlier commit never reached the remote: try again now.
            problem = _push_commit(ws, git, run)
            if problem:
                return f"skipped: {problem}"
            owed.unlink()
            return "pushed the commits an earlier push left behind"
        return ""
    made = git("commit", "-m", message)
    if made.returncode != 0:
        return f"skipped: git commit failed: {_reason(made)}"
    sha = git("rev-parse", "--short", "HEAD").stdout.strip()
    problem = _push_commit(ws, git, run) if mode == "remote" else ""
    if problem:
        owed.parent.mkdir(parents=True, exist_ok=True)
        owed.write_text(f"{sha}\n", encoding="utf-8")
        return f"committed {sha}; {problem}"
    owed.unlink(missing_ok=True)
    return sha


_SCP_URL = re.compile(r"^(?:[^@/\s]+@)?([^:/\s]+):(.+)$")
_SCHEME_URL = re.compile(
    r"^[a-z][a-z0-9+.-]*://(?:[^@/\s]+@)?(\[[^\]]+\]|[^/:\s]+)(?::\d+)?/(.+)$",
    re.IGNORECASE,
)


def remote_parts(url: str) -> tuple[str, str]:
    """(host, path) of a Git remote URL; the host is "" for a path on this
    machine (``/srv/git/x.git``, ``../x``, ``file:///…``)."""
    url = url.strip()
    if url.lower().startswith("file://") or url.startswith(("/", ".", "~")):
        return "", url
    match = _SCHEME_URL.match(url) or (None if "://" in url else _SCP_URL.match(url))
    if match:
        return match.group(1).lower(), match.group(2).removesuffix(".git").strip("/")
    # Something with a scheme that could not be read is somewhere else, not
    # here: it must never count as a path on this machine.
    return ("?", url) if "://" in url else ("", url)


def visibility(url: str, run: Run = _run) -> str:
    """Who can read the repository at ``url``: "private", "internal",
    "public", or "unknown" when brainkit has no way to ask.

    A path on this machine is private by nature. GitHub is asked through
    ``gh``. Any other host is "unknown": it may be your own server or a public
    forge, and guessing either way would be wrong half the time.
    """
    host, path = remote_parts(url)
    if not host:
        return "private"
    if host != "github.com" or shutil.which("gh") is None:
        return "unknown"
    try:
        asked = run(
            ["gh", "repo", "view", path, "--json", "visibility", "--jq", ".visibility"]
        )
    except OSError:
        return "unknown"
    answer = asked.stdout.strip().lower() if asked.returncode == 0 else ""
    return answer if answer in ("private", "internal", "public") else "unknown"


def push_refusal(ws: Workspace, url: str, run: Run = _run) -> str:
    """Why the brain may not be pushed to ``url`` under ``[git] visibility``,
    or ``""``. A brain is a project's private context; the default is to push
    it only where it is confirmed private."""
    wanted = ws.text("git", "visibility")
    if wanted == "public":
        return ""
    seen = visibility(url, run)
    if seen == "private" or (wanted == "unverified" and seen == "unknown"):
        return ""
    if seen == "unknown":
        return (
            f"cannot confirm that {url} is private; check it, then set "
            '[git] visibility = "unverified"'
        )
    return (
        f"{url} is {seen}, and a brain is pushed only to a private repository "
        '(make it private, or set [git] visibility = "public" to publish this brain)'
    )


def _push_commit(
    ws: Workspace,
    git: Callable[..., subprocess.CompletedProcess[str]],
    run: Run = _run,
) -> str:
    """Push HEAD to the profile's remote. Returns why not, or ``""``.

    The remote must already exist and point where the profile says: brainkit
    never adds a remote or changes a URL. And it must be private, as far as
    ``[git] visibility`` asks.
    """
    name = ws.text("git", "remote")
    if name not in git("remote").stdout.split():
        return f"push skipped: no remote named {name!r}"
    # Where a push really goes: every push URL, which need not be the fetch URL.
    asked = git("remote", "get-url", "--push", "--all", name)
    places = asked.stdout.split() if asked.returncode == 0 else []
    if not places:
        return f"push skipped: cannot tell where {name!r} pushes"
    url = ws.text("git", "url")
    if url and any(actual != url for actual in places):
        return "push skipped: remote URL differs from the profile"
    for actual in places:
        refused = push_refusal(ws, actual, run)
        if refused:
            return f"push skipped: {refused}"
    pushed = git("push", name, "HEAD")
    return "" if pushed.returncode == 0 else f"push failed: {_reason(pushed)}"


def reachable(ws: Workspace, *, run: Run = _run) -> str:
    """``""`` when the peer answers, else the reason it does not."""
    if not ws.peer:
        return "no peer configured"
    try:
        host, path = peer_parts(ws.peer)
    except SyncError as e:
        return str(e)
    if not host:
        return "" if Path(path).is_dir() else f"{path} is not a directory"
    result = run([*_SSH, host, "true"])
    return "" if result.returncode == 0 else _reason(result)
