"""``brainkit setup``: everything a project needs to have a brain, in one step.

It is what an agent runs when its owner says "set up a brain for this project".
It composes what the other modules already do and is safe to run again:

1. a workspace beside the code (``~/brains/<name>``), never inside a repository;
2. the repository mapped to it on this machine, so every command and every
   agent session started in the repository finds the brain by itself;
3. a ``drop/`` folder;
4. the one timer that serves every workspace on this machine.

On a second machine, ``--join host:path`` makes a mirror of a workspace that
already exists: the profile comes from the peer, never from here, so two
machines can never both believe they are its writer.
"""

from __future__ import annotations

import re
import tempfile
import tomllib
from collections.abc import Mapping, Sequence
from pathlib import Path

from brainkit import drop, jobs, sessions, sync, work, workspace
from brainkit.workspace import ConfigError, Workspace

HOME_DIRNAME = "brains"
_POINTER = re.compile(r"brainkit workspace, `([a-z0-9][a-z0-9._-]{0,63})`")
# What a new workspace gets beyond the built-in defaults: finished agent
# sessions filed as records.
_PROFILE: Mapping[str, object] = {
    "sessions": {"records": True},
}


class SetupError(ValueError):
    """Setup cannot go on without the owner deciding something."""


def _slug(text: str) -> str:
    return re.sub(r"[^a-z0-9]+", "-", text.lower()).strip("-")[:64]


def append_table(path: Path, header: str, lines: Sequence[str]) -> bool:
    """Add ``[header]`` with ``lines`` to a TOML file a person may also edit.

    Appending leaves every comment and every other line alone. False, and
    nothing written, when the file already has that table (or keys under it).
    """
    path.parent.mkdir(parents=True, exist_ok=True)
    with workspace._folder_locked(path.parent):
        raw = path.read_bytes() if path.is_file() else b""
        existing = raw.decode("utf-8")
        node: object = tomllib.loads(existing)
        for part in header.split("."):
            node = node.get(part) if isinstance(node, Mapping) else None
        if node is not None:
            return False
        joiner = "" if not existing or existing.endswith("\n\n") else "\n"
        joiner = "\n\n" if existing and not existing.endswith("\n") else joiner
        text = f"{existing}{joiner}[{header}]\n" + "".join(f"{x}\n" for x in lines)
        tomllib.loads(text)  # what we wrote must be what we can read back
        # (Not over a file someone has saved since it was read: a profile
        # written back as it WAS would undo what they changed, the writer's
        # name included.)
        workspace.replace_if_unchanged(path, raw, text.encode("utf-8"))
    return True


def _checkout(folder: Path, home: Path) -> Path:
    """The Git checkout ``folder`` is in (itself when it is in none)."""
    for candidate in (folder, *folder.parents):
        if candidate == home:
            break
        if (candidate / ".git").exists():
            return candidate
    return folder


def _named_elsewhere(repo: Path) -> str:
    """The workspace a repository's own instructions point at, if any."""
    for name in ("AGENTS.md", "CLAUDE.md", "GEMINI.md"):
        try:
            found = _POINTER.search((repo / name).read_text(encoding="utf-8"))
        except OSError:
            continue
        if found:
            return found.group(1)
    return ""


def _peer_profile(peer: str, run: sync.Run) -> str:
    """The text of the profile at ``peer`` (``host:path`` or a path)."""
    host, path = sync.peer_parts(peer)
    if not host:
        try:
            return (Path(path) / workspace.PROFILE_FILENAME).read_text(encoding="utf-8")
        except OSError as e:
            raise SetupError(f"no workspace at {peer}: {e}") from e
    with tempfile.TemporaryDirectory() as scratch:
        source = f"{host}:{path}/{workspace.PROFILE_FILENAME}"
        result = sync._rsync(run, host, [], source, f"{scratch}/")
        fetched = Path(scratch) / workspace.PROFILE_FILENAME
        if result.returncode != 0 or not fetched.is_file():
            raise SetupError(
                f"cannot read the workspace at {peer}: {sync._reason(result)}"
            )
        return fetched.read_text(encoding="utf-8")


def _join(
    root: Path, peer: str, name: str, run: sync.Run
) -> tuple[Workspace, list[str]]:
    text = _peer_profile(peer, run)
    try:
        profile = tomllib.loads(text)
    except tomllib.TOMLDecodeError as e:
        raise SetupError(f"the profile at {peer} is unreadable: {e}") from e
    named = profile.get("sync")
    said = named.get("writer") if isinstance(named, Mapping) else None
    if not (isinstance(said, str) and said.strip()):
        # (With no writer written down, each machine would take itself for it.)
        raise SetupError(
            f"the profile at {peer} names no writer: on that machine, add "
            'writer = "<its name>" under [sync] (`brainkit doctor` there says '
            "its name), then join again"
        )
    theirs = Workspace(root=root, config=profile, machine="")
    if name and theirs.name != name:
        raise SetupError(f"the workspace at {peer} is {theirs.name!r}, not {name!r}")
    if theirs.writer == workspace.machine_name(workspace.machine_config()):
        raise SetupError(
            f"the workspace at {peer} names THIS machine's name ({theirs.writer!r}) "
            "as its writer: give this machine its own name ([machine] name in "
            "the machine config) before joining"
        )
    done: list[str] = []
    profile_path = root / workspace.PROFILE_FILENAME
    if profile_path.is_file() and workspace.load(root).is_writer:
        # Before anything is written: this folder is not a mirror to complete.
        raise SetupError(
            f"{root} is already a workspace this machine writes: two machines "
            "each made their own. Move this one aside (its notes can be dropped "
            "into the other), then join again"
        )
    if not profile_path.is_file():
        root.mkdir(parents=True, exist_ok=True)
        profile_path.write_text(text, encoding="utf-8")
        done.append(f"copied the profile of {theirs.name!r} from {peer}")
    local = root / workspace.LOCAL_DIRNAME / workspace.LOCAL_FILENAME
    if append_table(local, "sync", [f"peer = {_quote(peer)}"]):
        done.append(f"this machine mirrors {theirs.writer!r} at {peer}")
    elif workspace.load(root).peer != peer:
        done.append(
            f"kept the peer already set ({workspace.load(root).peer}); to change "
            f"it, edit [sync] peer in {local}"
        )
    ws, made = workspace.init(root)
    done += made
    report = sync.sync(ws, run=run)
    done.append(
        f"sync skipped: {report.skipped}" if report.skipped else "fetched the brain"
    )
    return workspace.load(root), done


def _quote(text: str) -> str:
    return '"' + text.replace("\\", "\\\\").replace('"', '\\"') + '"'


def _map_repo(ws: Workspace, repo: Path) -> str:
    """Map ``repo`` to ``ws`` on this machine; returns what was done."""
    for name, path in ws.repos().items():
        if path.resolve() == repo:
            return f"{repo} is already mapped as {name!r}"
    taken = set(ws.table("repos"))
    base = _slug(repo.name) or "repo"
    name = next(
        candidate
        for candidate in (base, *(f"{base}-{n}" for n in range(2, 1000)))
        if candidate not in taken
    )
    local = ws.local / workspace.LOCAL_FILENAME
    append_table(local, f"repos.{name}", [f"path = {_quote(str(repo))}"])
    return f"mapped {repo} as {name!r}: sessions and commands there use this brain"


def setup(
    *,
    name: str = "",
    repos: Sequence[Path] = (),
    directory: Path | None = None,
    join: str = "",
    timer: bool = True,
    home: Path | None = None,
    run: sync.Run = sync._run,
) -> tuple[Workspace, list[str]]:
    """Create (or complete, or join) the workspace for a project.

    Returns it and what was done, as sentences. Raises :class:`SetupError`
    when going on would need a decision only the owner can make.
    """
    home = home or Path.home()
    # Before anything names this machine: a name taken from the host name
    # changes when the host name does.
    pinned = workspace.pin_machine_name()
    if join and not name:
        # The workspace's name is the peer's to say, not this folder's.
        try:
            name = Workspace(
                root=home, config=tomllib.loads(_peer_profile(join, run)), machine=""
            ).name
        except tomllib.TOMLDecodeError as e:
            raise SetupError(f"the profile at {join} is unreadable: {e}") from e
    found = [repo.expanduser().resolve() for repo in repos]
    for repo in found:
        if not repo.is_dir():
            raise SetupError(f"{repo} is not a folder")
    linked = [target.ws for repo in found if (target := sessions.locate(repo))]
    if len({ws.root for ws in linked}) > 1:
        raise SetupError(
            "these repositories belong to different workspaces ("
            + ", ".join(sorted({ws.name for ws in linked}))
            + "): set up one project at a time"
        )
    existing = linked[0] if linked else None
    if existing is not None and name and existing.name != name:
        raise SetupError(
            f"{found[0]} already belongs to the workspace {existing.name!r}"
        )
    # What the repository's own instructions call its brain, when that brain
    # is on this machine: the project's name is that, not the folder's.
    known = workspace.load_registry()
    claims = sorted({said for repo in found if (said := _named_elsewhere(repo))})
    if len(claims) > 1:
        raise SetupError(
            f"these repositories point at different workspaces ({', '.join(claims)}"
            "): set up one project at a time"
        )
    claimed = claims[0] if claims and claims[0] in known else ""
    if name and claimed and name != claimed and existing is None:
        raise SetupError(
            f"{found[0]} points at the workspace {claimed!r}, not {name!r}"
        )
    # (What a repository says about itself is not the owner's word: a name
    # found there must still be confirmed, as a folder's name must.)
    given = bool(name)
    name = (
        name
        or (existing.name if existing else "")
        or claimed
        or (_slug(found[0].name) if found else "")
    )
    if not name:
        raise SetupError(
            "name the workspace, or run this inside the project's repository"
        )
    workspace.check_name(name)
    registered = workspace.load_registry().get(name)
    if (
        registered is not None
        and directory is not None
        and directory.expanduser().resolve() != registered.resolve()
    ):
        # A name is one workspace on a machine: this would point it elsewhere.
        raise SetupError(
            f"the workspace {name!r} is already at {registered}, not {directory}"
        )
    if registered is not None and existing is None and not given and not directory:
        # A folder name is not an identity: another project's repository may
        # be called the same, and must not be filed into this one's brain.
        raise SetupError(
            f"a workspace named {name!r} already exists at {registered}. If this "
            f"repository belongs to that project, say so: brainkit setup {name}. "
            "If it is another project, give it a name of its own: brainkit "
            "setup <name>"
        )
    root = (
        existing.root
        if existing is not None
        else (directory.expanduser().resolve() if directory else None)
        or registered
        or home / HOME_DIRNAME / name
    )
    if not (root / workspace.PROFILE_FILENAME).is_file():
        # A new workspace never goes into a code checkout: a brain holds
        # private context, and a mirror's first sync replaces what it finds.
        inside = next(
            (
                folder
                for folder in (root, *root.parents)
                if folder != home and (folder / ".git").exists()
            ),
            None,
        ) or next((repo for repo in found if root.is_relative_to(repo)), None)
        if inside is not None:
            raise SetupError(
                f"{root} is inside the repository {inside}: a brain holds private "
                "context and lives beside the code, not in it"
            )
    for repo in found:
        own = repo / "brain"
        if (
            existing is None
            and (own / "notes").is_dir()
            and own.resolve() != (root / "brain").resolve()
        ):
            # Linked, the repository would answer from the new, empty brain,
            # and what it knows today would be out of reach.
            raise SetupError(
                f"{repo} has a brain of its own ({own}). Make it the project's "
                f"brain first: mkdir -p {root} && mv {own} {root}/brain, then "
                "run setup again (an existing brain/ is adopted untouched)"
            )
        claimed = _named_elsewhere(repo)
        if claimed and not join and claimed not in workspace.load_registry():
            raise SetupError(
                f"{repo} points at the workspace {claimed!r}, which is not on this "
                "machine. Creating it here would make a second, separate brain: "
                "join the existing one with --join HOST:PATH (the machine and "
                "folder that hold it)"
            )
    if join:
        ws, done = _join(root, join, name, run)
    else:
        ws, done = workspace.init(root, name=name, overrides=_PROFILE)
        if ws.is_writer:
            done += _complete_profile(ws)
            ws = workspace.load(root)
    if pinned:
        done.append(
            f"this machine is called {pinned!r} from now on (written to "
            f"{workspace.config_dir() / workspace.MACHINE_CONFIG_FILENAME})"
        )
    done += [_map_repo(ws, repo) for repo in found if repo != ws.root]
    ws = workspace.load(root)
    if drop.ensure(ws):
        done.append(
            f"created {drop.folder(ws)}: files put there are filed by themselves"
        )
    if not work.list_path(ws).exists():
        work.refresh(ws)
        done.append(f"created {work.list_path(ws)}: the list of what is open")
    if timer:
        done += jobs.install(home=home)
    return ws, done


def _complete_profile(ws: Workspace) -> list[str]:
    """Give a workspace that existed before setup the same policy a new one
    gets, without rewriting anything its owner wrote."""
    done: list[str] = []
    profile = ws.root / workspace.PROFILE_FILENAME
    try:
        if not ws.flag("sessions", "records"):
            if append_table(profile, "sessions", ["records = true"]):
                done.append("finished agent sessions are now filed as records")
            else:
                done.append(
                    "to make finished agent sessions searchable, add `records = "
                    f"true` under [sessions] in {profile.name}"
                )
    except (
        tomllib.TOMLDecodeError,
        ConfigError,
    ) as e:  # pragma: no cover - guarded by load
        done.append(f"left {profile.name} alone: {e}")
    return done
