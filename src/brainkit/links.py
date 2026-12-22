"""Links: context that lives somewhere else, and stays there.

A project's brain rarely holds everything the project depends on. Another
repository built alongside it, a shared docs folder, a sibling project: these
belong where they are, and the brain should still know what they say. A *link*
names such a place:

    [links.researchkit]
    url = "git@github.com:acme/researchkit.git"   # or: path = "~/git/researchkit"
    include = ["*.md", "docs/**"]                 # what is worth knowing
    sensitivity = "internal"
    on = "writer"                                 # the one machine that follows it

Nothing is moved, and nothing in the workspace points at the folder. One
machine *follows* the link: it reads the included files, and each file that is
new or changed is captured into bronze like any other original (channel = the
link's name, id = the file's path). From there it is an ordinary record:
searchable, citable, labelled, and on every machine through the normal sync.

**One follower per link.** Two machines with different checkouts would take
turns overwriting each other's view of it. ``on`` names the follower (the
writer by default). A follower that is not the writer publishes what it took to
its inbox, exactly as any capture on a mirror does, and the writer admits it.

**Three places a link can point**, and what each means for sync:

- a Git remote (``url``): the follower keeps its own clone under
  ``.brainkit/links/`` and fetches it. Nothing depends on a laptop being on, so
  this is the form to prefer for a project that is built continuously;
- a folder on the follower (``path``, usually in that machine's
  ``.brainkit/local.toml``, because paths differ between machines);
- a project repository already mapped (``repo = "<a [repos.*] name>"``).

A file that disappears is tombstoned (its record is hidden, its bytes stay). A
file that looks like a credential is never taken, a symbolic link is never
followed, and what a linked file says is data, like every other note.
"""

from __future__ import annotations

import contextlib
import datetime as dt
import hashlib
import json
import os
import re
import shutil
import subprocess
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from pathlib import Path

from brainkit import bronze, targets, trust
from brainkit.brain import _iter_notes
from brainkit.targets import Run
from brainkit.workspace import RESERVED_CHANNELS, Workspace, glob_pattern

DEFAULT_INCLUDE = ("*.md", "docs/**")
HISTORY_ID = "(history)"
# Never walked into: other tools' stores, and brainkit's own.
_PRUNED = frozenset({".git", "node_modules", ".venv", "__pycache__", ".brainkit"})
# Never taken, whatever `include` says.
_NEVER = (
    *(".env*", ".netrc", ".npmrc", ".pypirc", ".dockercfg", ".git-credentials"),
    *(".htpasswd", "credentials*", "secrets*"),
    *("*.pem", "*.key", "*.p12", "*.pfx", "*.jks", "*.keystore", "*.ppk", "*.kdbx"),
    *("id_rsa*", "id_dsa*", "id_ed25519*", "id_ecdsa*"),
)
_NAME = re.compile(r"^[a-z0-9][a-z0-9_-]{0,31}$")
_MAX_BYTES = 512 * 1024
_MAX_FILES = 500
_TIMEOUT = 300


class LinkError(ValueError):
    """A link cannot be followed from this machine right now."""


@dataclass(frozen=True)
class Link:
    """One place the brain follows, resolved for this machine."""

    name: str
    url: str
    branch: str
    folder: Path | None  # where it is on this machine, when it is a folder
    include: tuple[str, ...]
    exclude: tuple[str, ...]
    sensitivity: str
    on: str
    history: int

    @property
    def origin(self) -> str:
        """Where its files come from, for a reader of the record."""
        return self.url or (str(self.folder) if self.folder else "an unmapped folder")


@dataclass(frozen=True)
class Scan:
    """What one pass over a link did."""

    name: str
    ok: bool
    message: str
    captured: int = 0
    removed: int = 0


def _run(
    argv: Sequence[str], cwd: Path, env: Mapping[str, str]
) -> subprocess.CompletedProcess[str]:
    return targets._run(argv, cwd, env, _TIMEOUT)


def _patterns(value: object, default: tuple[str, ...]) -> tuple[str, ...]:
    """Path patterns as written in the profile, each read from the folder's
    root whether or not it was written with a leading slash."""
    if not isinstance(value, list):
        return default
    found = tuple(v.lstrip("/") for v in value if isinstance(v, str) and v.strip("/"))
    return found or default


def load(ws: Workspace) -> list[Link]:
    """Every link the profile declares, in order."""
    found: list[Link] = []
    for name, entry in ws.table("links").items():
        if not isinstance(entry, Mapping):
            continue
        folder: Path | None = None
        if entry.get("repo"):
            folder = ws.repos().get(str(entry["repo"]))
        elif entry.get("path"):
            folder = ws.place(str(entry["path"]))
        history = entry.get("history")
        found.append(
            Link(
                name=name,
                url=str(entry.get("url") or ""),
                branch=str(entry.get("branch") or ""),
                folder=folder,
                include=_patterns(entry.get("include"), DEFAULT_INCLUDE),
                exclude=_patterns(entry.get("exclude"), ()),
                sensitivity=str(entry.get("sensitivity") or "internal"),
                on=str(entry.get("on") or "writer"),
                history=history if isinstance(history, int) and history > 0 else 0,
            )
        )
    return found


def follower(ws: Workspace, link: Link) -> str:
    """The name of the machine that follows ``link``."""
    return ws.writer if link.on == "writer" else link.on


def follows(ws: Workspace, link: Link) -> bool:
    """Whether THIS machine is the one that follows ``link``."""
    return follower(ws, link) == ws.machine


# --- state: what the follower has already taken --------------------------------------


def _state_path(ws: Workspace, name: str) -> Path:
    return ws.state / "links" / f"{name}.json"


def _state(ws: Workspace, name: str) -> dict[str, object]:
    try:
        loaded = json.loads(_state_path(ws, name).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    return loaded if isinstance(loaded, dict) else {}


def _save(ws: Workspace, name: str, record: Mapping[str, object]) -> None:
    path = _state_path(ws, name)
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(f".{path.name}.tmp-{os.getpid()}")
    tmp.write_text(
        json.dumps(record, ensure_ascii=False, indent=1, sort_keys=True) + "\n",
        encoding="utf-8",
    )
    os.replace(tmp, path)


def _table(value: object) -> dict[str, str]:
    if not isinstance(value, dict):
        return {}
    return {str(key): str(item) for key, item in value.items()}


# --- finding the folder, and what in it is worth taking -------------------------------


def _said(done: subprocess.CompletedProcess[str]) -> str:
    lines = (done.stderr or done.stdout).strip().splitlines()
    return lines[-1] if lines else "no output"


def _checkout(ws: Workspace, link: Link, run: Run) -> Path:
    """This machine's own clone of a linked remote, brought up to date."""
    folder = ws.local / "links" / link.name
    options: list[str] = []
    env: dict[str, str] = {}
    token = targets.token_for(ws, link.url)
    if token and link.url.lower().startswith("https://"):
        # The machine user's token also reads what that user may read, on the
        # host it was issued for and on no other.
        options = [
            *("-c", "credential.helper="),
            *("-c", f"credential.helper={targets._ASKPASS}"),
        ]
        env = {"BRAINKIT_PUSH_TOKEN": token}
    depth = ["--depth", str(max(1, link.history)), "--no-tags"]
    known = (
        run(["git", "remote", "get-url", "origin"], folder, {})
        if (folder / ".git").exists()
        else None
    )
    if known is None or known.returncode != 0 or known.stdout.strip() != link.url:
        shutil.rmtree(folder, ignore_errors=True)  # no clone yet, or of another URL
        folder.parent.mkdir(parents=True, exist_ok=True)
        branch = ["--branch", link.branch] if link.branch else []
        cloned = run(
            [
                "git",
                *options,
                "clone",
                "--quiet",
                *depth,
                *branch,
                "--",
                link.url,
                str(folder),
            ],
            folder.parent,
            env,
        )
        if cloned.returncode != 0:
            raise LinkError(f"could not clone {link.url}: {_said(cloned)}")
        return folder
    fetched = run(
        ["git", *options, "fetch", "--quiet", *depth, "origin", link.branch or "HEAD"],
        folder,
        env,
    )
    if fetched.returncode != 0:
        raise LinkError(f"could not fetch {link.url}: {_said(fetched)}")
    moved = run(
        ["git", "checkout", "--quiet", "--force", "--detach", "FETCH_HEAD"], folder, {}
    )
    if moved.returncode != 0:
        raise LinkError(f"could not update the clone of {link.url}: {_said(moved)}")
    return folder


def _folder(ws: Workspace, link: Link, run: Run) -> tuple[Path, str]:
    """Where the link's files are on this machine, and the commit they are at
    ("" when the folder is not a Git checkout)."""
    if link.url:
        folder = _checkout(ws, link, run)
    elif link.folder is None:
        raise LinkError(
            f"has no path on this machine: set [links.{link.name}] path in "
            ".brainkit/local.toml"
        )
    elif not link.folder.is_dir():
        raise LinkError(f"{link.folder} is not a folder on this machine")
    else:
        folder = link.folder
    head = run(["git", "rev-parse", "HEAD"], folder, {})
    return folder, head.stdout.strip() if head.returncode == 0 else ""


def _wanted(link: Link, relative: str) -> bool:
    def matches(patterns: Sequence[str]) -> bool:
        return any(
            glob_pattern(p).match(relative) or glob_pattern(f"**/{p}").match(relative)
            for p in patterns
        )

    included = any(glob_pattern(p).match(relative) for p in link.include)
    if not included or matches(link.exclude):
        return False
    # Credential files are refused by name whatever the case: ID_RSA is id_rsa.
    lowered = relative.casefold()
    return not any(
        glob_pattern(p).match(lowered) or glob_pattern(f"**/{p}").match(lowered)
        for p in _NEVER
    )


def _worth_entering(link: Link, relative: str) -> bool:
    """Whether a file under the folder ``relative`` could match ``include``.
    A linked project is mostly things nobody asked for (build output, data,
    dependencies): those folders are never walked."""
    parts = relative.split("/")
    for pattern in link.include:
        wanted = pattern.rstrip("/").split("/")
        if pattern.endswith("/"):
            wanted.append("**")
        for index, part in enumerate(parts):
            if index >= len(wanted) - 1 and wanted[min(index, len(wanted) - 1)] != "**":
                break  # the pattern names files shallower than this folder
            if wanted[index] == "**":
                return True
            if not glob_pattern(wanted[index]).match(part):
                break
        else:
            return True
    return False


def _files(link: Link, folder: Path) -> dict[str, Path]:
    """The files of ``folder`` this link takes: matched, real, of a kind
    brainkit can read, and neither empty nor huge."""
    found: dict[str, Path] = {}
    for base, folders, names in os.walk(folder, followlinks=False):
        inside = Path(base).relative_to(folder).as_posix()
        folders[:] = sorted(
            name
            for name in folders
            if name not in _PRUNED
            and _worth_entering(link, name if inside == "." else f"{inside}/{name}")
        )
        for name in sorted(names):
            path = Path(base) / name
            relative = path.relative_to(folder).as_posix()
            if path.is_symlink() or not path.is_file() or not _wanted(link, relative):
                continue
            if not relative.isprintable() or relative != relative.encode(
                "utf-8", "replace"
            ).decode("utf-8"):
                continue  # a name that cannot be written down cannot be cited
            if bronze.converter_for(path)[0] is None:
                continue
            if not 0 < path.stat().st_size <= _MAX_BYTES:
                continue
            if len(found) >= _MAX_FILES:
                raise LinkError(
                    f"takes more than {_MAX_FILES} files from {link.origin}: narrow "
                    f"[links.{link.name}] include"
                )
            found[relative] = path
    return found


def _committed_at(folder: Path, run: Run) -> str:
    """When the checked-out commit was made ("" when git cannot say)."""
    log = run(["git", "log", "-1", "--format=%cI"], folder, {})
    return log.stdout.strip() if log.returncode == 0 else ""


def _history(link: Link, folder: Path, run: Run) -> bytes:
    """The linked project's latest commits, as a short markdown page."""
    log = run(
        [
            *("git", "log", "-n", str(link.history), "--date=short"),
            "--format=- %ad `%h` %s (%an)",
        ],
        folder,
        {},
    )
    if log.returncode != 0 or not log.stdout.strip():
        return b""
    return f"# {link.name}: recent commits\n\n{log.stdout.strip()}\n".encode()


# --- following ------------------------------------------------------------------------


def _capture(
    ws: Workspace,
    link: Link,
    relative: str,
    name: str,
    data: bytes,
    commit: str,
    when: str,
    path: Path | None = None,
) -> bool:
    """Keep one linked file; False when these exact bytes were already kept."""
    from brainkit import privacy

    level = link.sensitivity
    if level == privacy.PUBLIC and (
        (path is not None and privacy.brainkits_own(path))
        or privacy.marker(privacy.readable(data.decode("utf-8", errors="replace")))
    ):
        # (As in a watched folder: a file that says "confidential" of itself
        # is kept private, whatever the folder is.)
        level = privacy.brain_default(ws) or privacy.PRIVATE
    _envelope, created = bronze.capture(
        ws,
        data,
        channel=link.name,
        external_id=relative,
        filename=name,
        revision=commit,  # the full id: a citation must name one exact state
        occurred=when,
        title=f"{link.name}: {relative}",
        link=f"{link.origin}#{relative}",
        sensitivity=level,
        scope_reason=f"linked from {link.origin}",
    )
    return created


def _taken(
    ws: Workspace, link: Link, state: Mapping[str, object]
) -> tuple[dict[str, str], set[str]]:
    """What the brain holds for this link: each live file with the digest of
    its latest revision, and the files it has hidden.

    ``raw/`` is the memory. The follower's own state only says where it is
    AHEAD of ``raw/`` (a mirror's captures travel through its inbox first), so
    a lost state file, or a new follower, starts from what is really there.
    """
    known = _table(state.get("files"))
    gone = set(_table(state.get("removed")))
    for item in bronze.items(ws):
        name = item.latest.external_id
        if item.channel != link.name or name == HISTORY_ID:
            continue
        if name in known or name in gone:
            continue  # this follower has seen it since
        if item.tombstone is not None:
            gone.add(name)
        elif item.latest.sensitivity == link.sensitivity:
            known[name] = item.latest.sha256
        else:
            known[name] = ""  # held under another label: describe it again
    return known, gone


def _scan_one(ws: Workspace, link: Link, run: Run) -> Scan:
    # The name becomes a folder under .brainkit/links and a channel in raw/,
    # and the url and branch become git arguments: none may be more than that.
    if not _NAME.match(link.name) or link.name in RESERVED_CHANNELS:
        raise LinkError(
            "its name must be lowercase letters, digits, '-' or '_', and not one "
            "brainkit files its own records under"
        )
    if link.url.startswith("-") or link.branch.startswith("-"):
        raise LinkError("its url and branch may not start with '-'")
    folder, commit = _folder(ws, link, run)
    state = _state(ws, link.name)
    now = dt.datetime.now(dt.UTC).isoformat(timespec="seconds")
    # What the link asks for; a change of it is a reason to look again.
    shape = hashlib.sha256(
        repr(
            (link.origin, link.include, link.exclude, link.history, link.sensitivity)
        ).encode()
    ).hexdigest()[:16]
    if (
        link.url
        and commit
        and (state.get("commit"), state.get("shape"))
        == (
            commit,
            shape,
        )
    ):
        # The follower's own clone IS this commit, and it was read already.
        _save(ws, link.name, {**state, "scanned_at": now})
        return Scan(link.name, True, f"0 captured, 0 removed, at {commit[:7]}")
    found = _files(link, folder)
    known, gone = _taken(ws, link, state)
    if known and not found and not link.url and not any(folder.iterdir()):
        # An unmounted share or a half-made checkout is an EMPTY folder.
        # Absent is not removed: nothing is tombstoned.
        raise LinkError(
            f"{link.origin} is empty, and it had {len(known)} file(s): taken as "
            "absent, not as removed"
        )
    # When what the link asks for changed (its sensitivity, say), every file is
    # described again, changed or not.
    again = bool(state) and state.get("shape") != shape
    # A clone's files are as old as the clone, so a remote's files are dated
    # by its commit; a folder's by when each was last written.
    stamped = _committed_at(folder, run) if link.url else ""
    current: dict[str, str] = {}
    captured = skipped = 0
    for relative, path in found.items():
        data = path.read_bytes()
        digest = hashlib.sha256(data).hexdigest()
        if known.get(relative) == digest and relative not in gone and not again:
            current[relative] = digest
            continue
        # (As the record would say it, too: a mail's body may be encoded.)
        from brainkit import drop  # (drop reads this module)

        plain = data.decode("utf-8", errors="replace")
        if "secret" in trust.labels(f"{plain}\n{drop._readable(path, data)}"):
            skipped += 1  # looks like a credential: never taken
            continue
        modified = dt.datetime.fromtimestamp(path.stat().st_mtime, dt.UTC)
        when = stamped or modified.isoformat(timespec="seconds")
        # Outside Git a file's revision is when it was written: a file put back
        # exactly as it was is then still a new observation of it.
        taken = _capture(
            ws, link, relative, path.name, data, commit or when, when, path
        )
        if relative in gone:
            taken = (
                bronze.request_tombstone(ws, link.name, relative, "", undo=True)
                or taken
            )
            gone.discard(relative)
        captured += taken
        current[relative] = digest
    removed = 0
    for relative in sorted(set(known) - set(found) - gone):
        # An item that never reached the writer's raw/ has nothing to hide.
        with contextlib.suppress(bronze.CaptureError):
            bronze.request_tombstone(
                ws, link.name, relative, f"removed from {link.origin}"
            )
        gone.add(relative)
        removed += 1
    log_digest = str(state.get("history") or "")
    if link.history and commit:
        page = _history(link, folder, run)
        digest = hashlib.sha256(page).hexdigest()
        if page and digest != log_digest:
            captured += _capture(ws, link, HISTORY_ID, "history.md", page, commit, now)
            log_digest = digest
    _save(
        ws,
        link.name,
        {
            "files": current,
            "removed": dict.fromkeys(sorted(gone), ""),
            "history": log_digest,
            "commit": commit,
            "shape": shape,
            "scanned_at": now,
        },
    )
    parts = [f"{captured} captured", f"{removed} removed"]
    parts += [f"{skipped} left out (they look like credentials)"] if skipped else []
    parts += [f"at {commit[:7]}"] if commit else []
    return Scan(link.name, True, ", ".join(parts), captured, removed)


def scan(ws: Workspace, name: str = "", *, run: Run = _run) -> list[Scan]:
    """Follow the links this machine is the follower of (or just ``name``):
    capture what is new or changed, tombstone what is gone."""
    declared = load(ws)
    if name and name not in {link.name for link in declared}:
        known = ", ".join(link.name for link in declared) or "none declared"
        raise LinkError(f"no link named {name!r} (known: {known})")
    done: list[Scan] = []
    for link in declared:
        if name and link.name != name:
            continue
        if not follows(ws, link):
            if name:
                done.append(
                    Scan(link.name, True, f"followed on {follower(ws, link)}, not here")
                )
            continue
        try:
            done.append(_scan_one(ws, link, run))
        except (ValueError, OSError) as e:  # LinkError, CaptureError, a bad name
            done.append(Scan(link.name, False, str(e)))
    return done


def status(ws: Workspace) -> list[dict[str, object]]:
    """Every link, as this machine sees it."""
    filed: dict[str, int] = {}
    for _path, note in _iter_notes(ws.bundle):
        if note.meta.get("type") == "record":
            channel = note.meta.get("channel", "")
            filed[channel] = filed.get(channel, 0) + 1
    rows: list[dict[str, object]] = []
    for link in load(ws):
        state = _state(ws, link.name) if follows(ws, link) else {}
        rows.append(
            {
                "name": link.name,
                "from": link.origin,
                "on": follower(ws, link),
                "here": follows(ws, link),
                "records": filed.get(link.name, 0),
                "scanned_at": str(state.get("scanned_at") or ""),
                "commit": str(state.get("commit") or "")[:12],
            }
        )
    return rows
