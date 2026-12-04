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

Transport is ``rsync`` (GNU rsync 3.x or macOS openrsync), with ``ssh`` for
remote commands; ``git`` runs on the writer only. The filter rules use nothing
beyond anchored paths and a single ``*`` so both rsync flavours read them the
same way.
"""

from __future__ import annotations

import hashlib
import json
import os
import re
import shlex
import shutil
import stat
import subprocess
from collections.abc import Callable, Iterator, Sequence
from contextlib import contextmanager
from dataclasses import dataclass, field
from datetime import UTC, datetime
from fnmatch import fnmatch
from pathlib import Path

from brainkit import workspace
from brainkit.brain import in_job_window
from brainkit.workspace import (
    EVAL_DIRNAME,
    INBOX_DIRNAME,
    LOCAL_DIRNAME,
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


def sync(ws: Workspace, *, run: Run = _run) -> SyncReport:
    """Bring this machine's copy of the workspace up to date.

    The writer transfers nothing (mirrors come to it) and commits when the
    profile asks for that. A mirror pushes what it owns, sets local edits of
    writer-owned files aside, pulls what the writer owns, and drops the inbox
    batches the writer has admitted. An unreachable peer is a skip, not an
    error; anything that could lose data raises :class:`SyncError`.
    """
    if ws.is_writer:
        auto = ws.text("git", "auto_commit") == "job"
        done = commit(ws, "brainkit: sync", run=run) if auto else ""
        return SyncReport(role="writer", committed=done)
    report = SyncReport(role="mirror")
    if not ws.peer:
        report.skipped = "no peer configured"
        return report
    if in_job_window(ws.bundle):
        # A pull would be taken for the running agent's doing, and undone.
        report.skipped = "an agent job is running here"
        return report
    if ws.bundle != ws.root / _BUNDLE:
        raise SyncError(
            f"sync carries the bundle as {_BUNDLE}/ only; this workspace keeps "
            f"it in {ws.bundle.name}/"
        )
    host, path = peer_parts(ws.peer)
    address = _address(host, path)
    with _exclusive(ws) as mine:
        if not mine:
            # The scheduler's tick and a hand-run `brainkit sync` must not
            # both judge "what did I edit" against one moving tree.
            report.skipped = "another sync of this workspace is running"
            return report
        return _exchange(ws, host, address, report, run)


def _exchange(
    ws: Workspace, host: str, address: str, report: SyncReport, run: Run
) -> SyncReport:
    report.skipped = _fetch_facts(ws, host, address, run)
    if report.skipped:
        return report
    _check_writer(ws)
    _check_identity(ws)
    report.pushed = _push(ws, host, address, run)
    # Set edits aside as late as possible: an edit made after this is lost.
    known = _read_manifest(ws)
    report.conflicts = _set_aside(ws, known)
    pulled = _pull(ws, host, address, run)
    # Whatever the pull changed came from the writer, even when it failed half
    # way, and every local edit is already set aside. Recording the tree now
    # keeps the next sync from setting the same files aside again.
    _write_manifest(ws, _scan(ws, known or {}))
    if pulled.returncode != 0:
        raise SyncError(f"pull from {ws.peer} failed: {_reason(pulled)}")
    report.pulled = True
    report.pruned = _prune(ws)
    return report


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


def _check_writer(ws: Workspace) -> None:
    """Both ends must name the same writer, or each would overwrite the other."""
    try:
        profile = workspace.read_toml(_scratch(ws) / PROFILE_FILENAME)
    except ConfigError as e:
        raise SyncError(f"the peer's profile is unreadable: {e}") from e
    # A bare Workspace reads [sync] writer exactly as workspace.load would.
    theirs = Workspace(root=ws.root, config=profile, machine="").writer
    if theirs != ws.writer:
        raise SyncError(
            f"the peer's profile names the writer {theirs or '(none)'!r}, this "
            f"machine expects {ws.writer!r}; nothing was copied"
        )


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
    ws: Workspace, host: str, address: str, run: Run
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
        *(f"--include=/{name}" for name in WRITER_FILES),
        "--exclude=/*",
    ]
    options = ["--delete", "--delay-updates", "--partial", *rules]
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
