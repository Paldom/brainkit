"""Targets: what a workspace's knowledge is for.

    raw  --ingest-->  wiki  --an agent works-->  target(s)

A *target* is something the project produces and keeps current from the
brain: a repository's docs, a report, an article, a video script, a tutorial.
The profile declares each one (``[targets.<name>]``): what it is, where it
lives, who it is for, and whether an update is only *planned* or *applied*.

    [targets.docs]
    kind = "repo"                 # a label for the agent: repo, article, video…
    repo = "api"                  # a [repos.*] entry  (or: path = "…" for files)
    paths = ["docs/**"]           # the part of it an update may touch
    audience = "client"           # the most sensitive knowledge that may reach it
    brief = "Keep the architecture and decision pages current."
    update = "apply"              # or "plan"; default: [refresh] mode

Three rules, taken from how working second brains treat their outputs:

**Write narrowly.** An update touches one named place and nothing else. A
repository target is changed in a detached worktree (the owner's checkout and
branches are never touched) and arrives as one rolling pull request. A file
target is changed through a copy, with before-images.

**The audience is a ceiling.** The agent that updates a target reads the brain
through that ceiling, so more sensitive notes do not exist for it; and before
anything is delivered, the change and its summary are compared word for word
against every note above the ceiling and against the target's ``forbid`` list.

**The owner's edits win, and nobody else is named.** What the owner changed
since the last update is shown to the next one as theirs to keep. brainkit
makes the commit itself, as the owner (the Git identity and credentials of this
machine, or ``[identity]``), and refuses a change or a message that carries a
generator's signature.

Everything here is checked against what is on disk, never against what a tool
printed about it: a diff can be told to hide a file, a file cannot.
"""

from __future__ import annotations

import difflib
import hashlib
import json
import os
import re
import shutil
import subprocess
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass
from pathlib import Path

from brainkit import Note, subs, sync, trust, workspace
from brainkit.brain import _iter_notes, hidden, sensitivity_rank
from brainkit.workspace import WORK_MARK, Workspace, glob_pattern

# argv, cwd, extra environment -> the finished process. An empty value in the
# extra environment REMOVES that variable for the child.
Run = Callable[
    [Sequence[str], Path, Mapping[str, str]], "subprocess.CompletedProcess[str]"
]

# Kinds of note a target is told about when they change. Sources and landscape
# pages are too many to list; they stay reachable through search.
_LISTED_KINDS = ("subject", "note", "record", "topic", "domain", "report")
_MAX_LISTED = 80
_MAX_COPIED_FILES = 2000
_SHINGLE = 8
_TIMEOUT = 1800
_MAX_INSPECTED = 200  # unpushed commits `targets --check` reads
_BLOCKING_LABELS = ("secret", "injection", "hidden-chars")
_AGENTS = (
    r"claude|anthropic|chatgpt|openai|gpt|copilot|codex|cursor|devin|gemini|"
    r"grok|kimi|glm|aider|an? ai\b|ai\b"
)
# A generator signing its work. Only a line that IS a signature counts (a
# trailer, or a line that opens with "generated with…"), so prose that merely
# mentions a tool passes.
_SIGNATURES = (
    re.compile(rf"^[\W_]*co-authored-by:.*\b({_AGENTS})", re.IGNORECASE),
    re.compile(
        rf"^[\W_]*(generated|written|created|authored|made) (with|by) "
        rf"[\W_]*({_AGENTS})",
        re.IGNORECASE,
    ),
    re.compile(r"noreply@anthropic\.com", re.IGNORECASE),
)
# A lone character is not a word: the 0 in ``return 0``, the m in ``%m``, the a
# in ``[a-z]``. Counting them lets a line of code pass for a sentence.
_WORD = re.compile(r"\w\w+")
# A source's address says where a passage came from; it is not the passage. The
# target of a Markdown link is an address as well, also when it is a path.
_URL = re.compile(r"https?://\S+|(?<=\]\()[^\s)]+")
# Control codes and private-use code points. Text in any language has next to
# none; an image or an archive read as text has about one in ten.
_NOT_TEXT = re.compile(
    r"[\x00-\x08\x0e-\x1f\x7f-\x9f\ue000-\uf8ff\U000f0000-\U0010ffff]"
)
_NOT_TEXT_SHARE = 0.02
# Files that steer agents or automation. Ingested text must never reach them by
# way of an update (that is how a planted instruction spreads), so an update
# may change one only when the target's ``paths`` names it outright.
_STEERING = (
    "AGENTS.md",
    "CLAUDE.md",
    "GEMINI.md",
    ".cursorrules",
    ".claude/**",
    ".cursor/**",
    ".codex/**",
    ".github/workflows/**",
    ".github/copilot-instructions.md",
    ".gitlab-ci.yml",
    ".pre-commit-config.yaml",
    ".gitattributes",
    ".githooks/**",
)
# Hands the token to git for one https push without writing it anywhere: not on
# the command line, not in a config file, not in the remote's URL.
_ASKPASS = (
    '!f() { echo username=x-access-token; echo "password=${BRAINKIT_PUSH_TOKEN}"; }; f'
)


class TargetError(ValueError):
    """A target is misconfigured, not available on this machine, or its
    repository refused something."""


@dataclass(frozen=True)
class Target:
    """One declared output of the workspace, resolved for this machine."""

    name: str
    kind: str
    brief: str
    audience: str
    mode: str
    repo: str
    root: Path | None
    paths: tuple[str, ...]
    branch: str
    base: str
    remote: str
    pr: bool
    draft: bool
    check: tuple[str, ...]
    guide: Path | None
    forbid: tuple[str, ...]
    max_files: int
    secret: str  # the name of the variable that holds the push token, if any
    visibility: str  # "public" or "private" when the owner declared it, else ""

    @property
    def via(self) -> str:
        """How an update is delivered: a Git branch, or files."""
        return "git" if self.repo else "files"

    @property
    def where(self) -> Path:
        """Its folder (or file) on this machine."""
        if self.root is None:
            raise TargetError(
                f"target {self.name!r} lives in [repos.{self.repo}], which has no "
                "path on this machine (set it in .brainkit/local.toml)"
            )
        return self.root

    @property
    def single_file(self) -> bool:
        """A file target that names one file rather than a folder."""
        root = self.where
        return self.via == "files" and (
            root.is_file() or (not root.exists() and root.suffix != "")
        )

    @property
    def quiet(self) -> dict[str, str]:
        """Extra environment that keeps the push token from a program that has
        no use for it: a hook, the target's check command, git plumbing."""
        return {self.secret: ""} if self.secret else {}


def _run(
    argv: Sequence[str], cwd: Path, env: Mapping[str, str], timeout: int = _TIMEOUT
) -> subprocess.CompletedProcess[str]:
    merged = {**os.environ, **env}
    for name, value in env.items():
        if value == "":
            merged.pop(name, None)
    try:
        return subprocess.run(
            argv,
            cwd=cwd,
            env=merged,
            capture_output=True,
            encoding="utf-8",
            errors="replace",  # a target may hold text in any encoding
            check=False,
            stdin=subprocess.DEVNULL,
            timeout=timeout,
        )
    except (OSError, subprocess.TimeoutExpired) as e:
        return subprocess.CompletedProcess(list(argv), 127, "", str(e))


def _strings(value: object) -> tuple[str, ...]:
    if not isinstance(value, list):
        return ()
    return tuple(item for item in value if isinstance(item, str))


def _resolve(ws: Workspace, name: str, entry: Mapping[str, object]) -> Target:
    repo = str(entry.get("repo") or "")
    path = str(entry.get("path") or "")
    root: Path | None
    if repo:
        root = ws.repos().get(repo)
        default = (f"{path.strip('/')}/**",) if path else ("**",)
    else:
        root = ws.place(path)
        default = ("**",)
    guide = str(entry.get("guide") or "")
    limit = entry.get("max_files")
    return Target(
        name=name,
        kind=str(entry.get("kind") or ""),
        brief=" ".join(str(entry.get("brief") or "").split()),
        audience=str(entry.get("audience") or ""),
        mode=str(entry.get("update") or ws.text("refresh", "mode") or "plan"),
        repo=repo,
        root=root,
        paths=_strings(entry.get("paths")) or default,
        branch=str(entry.get("branch") or f"brainkit/{name}"),
        base=str(entry.get("base") or ""),
        remote=str(entry.get("remote") or "origin"),
        pr=entry.get("pr") is not False,
        draft=entry.get("pr") == "draft",
        check=_strings(entry.get("check")),
        guide=(ws.root / guide) if guide else None,
        forbid=_strings(entry.get("forbid")),
        max_files=limit if isinstance(limit, int) and limit > 0 else 20,
        secret=ws.text("identity", "token_env"),
        visibility=str(entry.get("visibility") or "").strip().lower(),
    )


def load(ws: Workspace) -> list[Target]:
    """Every target the profile declares, in order."""
    return [
        _resolve(ws, name, entry)
        for name, entry in ws.table("targets").items()
        if isinstance(entry, Mapping)
    ]


def get(ws: Workspace, name: str) -> Target:
    found = load(ws)
    for target in found:
        if target.name == name:
            return target
    known = ", ".join(t.name for t in found) or "none declared"
    raise TargetError(f"no target named {name!r} (known: {known})")


# --- state: what each target has seen and what was last written -------------------


def _state_path(ws: Workspace, name: str) -> Path:
    return ws.state / "targets" / f"{name}.json"


def _read_json(path: Path) -> dict[str, object]:
    try:
        loaded = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    return loaded if isinstance(loaded, dict) else {}


def _write_json(path: Path, record: Mapping[str, object]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(f".{path.name}.tmp-{os.getpid()}")
    tmp.write_text(
        json.dumps(record, ensure_ascii=False, indent=1, sort_keys=True) + "\n",
        encoding="utf-8",
    )
    os.replace(tmp, path)


def state(ws: Workspace, name: str) -> dict[str, object]:
    return _read_json(_state_path(ws, name))


def save_state(ws: Workspace, name: str, **changes: object) -> None:
    _write_json(_state_path(ws, name), {**state(ws, name), **changes})


def _table(value: object) -> dict[str, str]:
    if not isinstance(value, dict):
        return {}
    return {str(key): str(item) for key, item in value.items()}


def _digest(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def _file_digest(path: Path) -> str:
    """The digest of a file's bytes; "" when there is no such file."""
    return _digest(path.read_bytes()) if path.is_file() else ""


def _reads_as_text(text: str) -> bool:
    """Whether decoded bytes read as text and not as an image, an archive or
    text in another width: fewer than one character in fifty is a control code
    or a private-use code point."""
    return len(_NOT_TEXT.findall(text)) <= len(text) * _NOT_TEXT_SHARE


def _legible(text: str) -> str:
    """``text`` as the checks should see it. Bytes that are not text cannot hide
    a character from a reader, so the code points that count as hidden are
    dropped from them; a secret, an instruction or a quotation in those bytes is
    still found. Text keeps everything, also when a stray byte spoils it."""
    return text if _reads_as_text(text) else trust.visible(text)


def _text(data: bytes) -> str:
    return _legible(data.decode("utf-8", errors="replace"))


# --- what there is to do ------------------------------------------------------------


@dataclass(frozen=True)
class Pending:
    """What the brain learned since a target was last updated."""

    notes: list[dict[str, str]]  # the new or changed notes, most telling first
    seen: dict[str, str]  # slug -> digest of everything the audience may see
    key: str  # identifies this exact set of changes

    @property
    def listed(self) -> list[dict[str, str]]:
        return self.notes[:_MAX_LISTED]


def pending(ws: Workspace, target: Target) -> Pending:
    """The notes this target's audience may see that are new or different
    since its last update."""
    ceiling = sensitivity_rank(target.audience)
    before = _table(state(ws, target.name).get("seen"))
    order = {kind: index for index, kind in enumerate(_LISTED_KINDS)}
    seen: dict[str, str] = {}
    fresh: list[dict[str, str]] = []
    for path, note in _iter_notes(ws.bundle):
        kind = note.meta.get("type", "")
        if kind not in order or note.meta.get("status"):
            continue
        if sensitivity_rank(note.meta.get("sensitivity")) > ceiling:
            continue
        digest = _digest(note.body.strip().encode("utf-8"))[:16]
        seen[path.stem] = digest
        if before.get(path.stem) != digest:
            fresh.append(
                {"id": path.stem, "kind": kind, "title": note.title, "digest": digest}
            )
    fresh.sort(key=lambda row: (order[row["kind"]], row["id"]))
    key = _digest("\n".join(f"{r['id']}:{r['digest']}" for r in fresh).encode())[:16]
    return Pending(notes=fresh, seen=seen, key=key)


def owner_edits(ws: Workspace, target: Target, work: Path) -> list[str]:
    """Files the last update wrote that someone has since changed or removed,
    judged from the fresh working copy. They are the owner's: an update keeps
    them, and takes their choices as the house style."""
    return [
        relative
        for relative, digest in sorted(
            _table(state(ws, target.name).get("files")).items()
        )
        if _file_digest(work / relative) != digest
    ]


def _delivered(ws: Workspace, name: str) -> Path:
    """Where a copy of everything the last updates wrote is kept."""
    return ws.state / "targets" / f"{name}.delivered"


def owner_diff(ws: Workspace, target: Target, work: Path, limit: int = 20000) -> str:
    """How the owner changed what the last update wrote, as a unified diff:
    what an agent needs in order to learn their preferences, not just obey them."""
    lines: list[str] = []
    for relative in owner_edits(ws, target, work):
        now = work / relative
        try:
            before = (_delivered(ws, target.name) / relative).read_text("utf-8")
            after = now.read_text("utf-8") if now.is_file() else ""
        except (OSError, UnicodeDecodeError):
            continue  # nothing kept to compare with, or not text
        lines += difflib.unified_diff(
            before.splitlines(),
            after.splitlines(),
            f"delivered/{relative}",
            f"now/{relative}",
            lineterm="",
        )
    return "\n".join(lines)[:limit]


# --- scope ------------------------------------------------------------------------------


def _in_scope(target: Target, relative: str) -> bool:
    if target.single_file:
        return relative == target.where.name
    return any(glob_pattern(pattern).match(relative) for pattern in target.paths)


def _steers(target: Target, relative: str) -> bool:
    """Whether ``relative`` is an agent or automation file the target does not
    name outright. Matched at any depth: a nested AGENTS.md steers too."""
    if relative in target.paths:
        return False
    return any(
        glob_pattern(pattern).match(relative)
        or glob_pattern(f"**/{pattern}").match(relative)
        for pattern in _STEERING
    )


def _destination(target: Target, relative: str) -> Path:
    return target.where if target.single_file else target.where / relative


# --- the working copy an agent edits ------------------------------------------------


def _git(target: Target, run: Run, *args: str, cwd: Path | None = None) -> str:
    """Run git for the target; raise with git's own words on failure."""
    done = run(["git", *args], cwd or target.where, target.quiet)
    if done.returncode != 0:
        raise TargetError(_git_failure(target, args[0], done))
    return done.stdout.rstrip()


def _said(done: subprocess.CompletedProcess[str]) -> str:
    reason = (done.stderr or done.stdout).strip().splitlines()
    return reason[-1] if reason else "no output"


def _git_failure(
    target: Target, verb: str, done: subprocess.CompletedProcess[str]
) -> str:
    return f"git {verb} failed for target {target.name!r}: {_said(done)}"


def _ok(target: Target, run: Run, *args: str, cwd: Path | None = None) -> bool:
    return run(["git", *args], cwd or target.where, target.quiet).returncode == 0


def _exists(target: Target, run: Run, ref: str) -> bool:
    return _ok(target, run, "rev-parse", "--verify", "--quiet", f"{ref}^{{commit}}")


def _has_remote(target: Target, run: Run) -> bool:
    return target.remote in _git(target, run, "remote").split()


def _base_ref(target: Target, run: Run) -> str:
    """The ref an update is measured against and built on.

    With a remote it is always a branch OF THE REMOTE. A local branch may hold
    work the owner has not pushed, and an update built on it would publish
    that work inside its own branch. Only a repository with no such remote
    falls back to the local base, or to what is checked out.
    """
    remote = target.remote
    if not _has_remote(target, run):
        return target.base or _git(target, run, "rev-parse", "--abbrev-ref", "HEAD")
    if target.base:
        names = [target.base]
    else:
        head = run(
            ["git", "symbolic-ref", "--short", f"refs/remotes/{remote}/HEAD"],
            target.where,
            target.quiet,
        )
        default = head.stdout.strip().removeprefix(f"{remote}/")
        names = [default, "main", "master"] if head.returncode == 0 else []
        names = names or ["main", "master"]
    for name in names:
        if name and _exists(target, run, f"refs/remotes/{remote}/{name}"):
            return f"{remote}/{name}"
    raise TargetError(
        f"cannot tell which branch of {remote} target {target.name!r} builds on: "
        'set base = "<branch>" in its table (a branch that exists on the remote)'
    )


def _adds(target: Target, run: Run, ref: str, base: str) -> bool:
    """Whether ``ref`` holds anything ``base`` does not have yet.

    An ancestor of the base adds nothing. Neither does a branch whose merge
    into the base would leave the base as it is: that is what a squash merge
    looks like afterwards, and continuing such a branch would reopen a pull
    request that was already accepted.
    """
    if _ok(target, run, "merge-base", "--is-ancestor", ref, base):
        return False
    merged = run(
        ["git", "merge-tree", "--write-tree", base, ref], target.where, target.quiet
    )
    if merged.returncode != 0:  # a conflict, or a git too old to say: still open
        return True
    tree = _git(target, run, "rev-parse", f"{base}^{{tree}}")
    return merged.stdout.strip().splitlines()[:1] != [tree]


def _start_ref(target: Target, run: Run) -> str:
    """Where an update starts: the rolling branch while it still holds something
    the base lacks (so one pull request keeps growing), otherwise the base.
    With a remote only the REMOTE's rolling branch counts, never a local branch
    of the same name, which is the owner's."""
    base = _base_ref(target, run)
    remote = _has_remote(target, run)
    rolling = f"{target.remote}/{target.branch}" if remote else target.branch
    ref = f"refs/remotes/{rolling}" if remote else f"refs/heads/{rolling}"
    if _exists(target, run, ref) and _adds(target, run, rolling, base):
        return rolling
    return base


def _base_path(work: Path) -> Path:
    """Beside the working copy, out of the agent's reach: what a file target
    looked like when the copy was made."""
    return work.with_name(f"{work.name}.base.json")


def prepare(ws: Workspace, target: Target, job_id: str, *, run: Run = _run) -> Path:
    """Make the copy of the target an agent will read and edit: outside the
    workspace's synced folders, and away from the owner's own checkout."""
    root = target.where
    work = ws.local / "work" / job_id
    if work.exists():
        shutil.rmtree(work)
    work.parent.mkdir(parents=True, exist_ok=True)
    if target.via == "git":
        if not _ok(target, run, "rev-parse", "--is-inside-work-tree"):
            raise TargetError(f"{root} (target {target.name!r}) is not a Git checkout")
        if _has_remote(target, run):
            # A stale remote is not an error (the machine may be offline): the
            # update starts from what was last fetched, and the push says so
            # if that was wrong.
            _ok(target, run, "fetch", "--quiet", "--prune", target.remote)
        _git(target, run, "worktree", "prune")
        start = _start_ref(target, run)
        _git(target, run, "worktree", "add", "--detach", str(work), start)
        return work
    work.mkdir()
    base: dict[str, object] = {}
    if target.single_file:
        if root.is_file():
            shutil.copy2(root, work / root.name)
            base[root.name] = _file_digest(root)
        _write_json(_base_path(work), base)
        return work
    for path in sorted(root.rglob("*")) if root.is_dir() else ():
        relative = path.relative_to(root).as_posix()
        hidden = relative.startswith(".git/") or "/.git/" in relative
        if not path.is_file() or hidden or not _in_scope(target, relative):
            continue
        if len(base) >= _MAX_COPIED_FILES:
            shutil.rmtree(work)
            raise TargetError(
                f"target {target.name!r} covers more than {_MAX_COPIED_FILES} "
                "files: narrow it with `paths`"
            )
        (work / relative).parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(path, work / relative)
        base[relative] = _file_digest(path)
    _write_json(_base_path(work), base)
    return work


def discard(target: Target, work: Path, *, run: Run = _run) -> None:
    """Throw the working copy away."""
    if target.via == "git" and target.root is not None:
        run(
            ["git", "worktree", "remove", "--force", str(work)],
            target.root,
            target.quiet,
        )
    shutil.rmtree(work, ignore_errors=True)
    _base_path(work).unlink(missing_ok=True)


# --- checking a change before it leaves ----------------------------------------------


def _shingles(text: str) -> set[tuple[str, ...]]:
    words = [word.casefold() for word in _WORD.findall(_URL.sub(" ", text))]
    return {
        tuple(words[index : index + _SHINGLE])
        for index in range(len(words) - _SHINGLE + 1)
    }


def _says(note: Note) -> str:
    """Everything of a note that can be quoted: its title and description too."""
    return f"{note.title}\n\n{note.meta.get('description', '')}\n\n{note.body}"


def accepted(ws: Workspace, name: str) -> frozenset[tuple[str, ...]]:
    """The runs of words the owner has read and accepted for a target
    (``targets NAME --check --accept``): a line of code, a list of names from a
    standard, a licence, which a more sensitive note happens to hold as well."""
    listed = state(ws, name).get("accepted")
    phrases = listed if isinstance(listed, list) else []
    return frozenset(
        shingle
        for phrase in phrases
        if isinstance(phrase, str)
        for shingle in _shingles(phrase)
    )


def leaks(
    ws: Workspace,
    target: Target,
    added: str,
    known: frozenset[tuple[str, ...]] = frozenset(),
) -> list[str]:
    """Notes above the target's audience whose words appear in ``added``.

    Any run of eight consecutive words shared with a more sensitive note counts:
    that is a quotation, not a coincidence. A paraphrase is not caught here; it
    is prevented upstream, by the ceiling the updating agent reads through.
    An address (``https://…``) is left out on both sides: citing the page a note
    also cites quotes nothing, and its slug alone is eight words long. A name
    that must not appear in an address either belongs in ``forbid``. The target
    of a Markdown link is an address too, and a lone character is no word, so
    ``a`` and ``I`` do not count toward the eight either.
    """
    mine = _shingles(added) - known
    if not mine:
        return []
    found = subs.declared(ws)
    if subs.has_any(ws):
        # This check must not pass because a sub-brain could not be looked
        # through. (One that is simply not on this machine is not looked
        # through: what was never here cannot have been read here.)
        workspace.load_registry()
        if not found:  # it names sub-brains, and none could be read just now
            raise TargetError("cannot read the sub-brains this brain names")
        broken = [
            f"{sub.name} ({sub.problem})"
            for sub in found
            if sub.ws is None and sub.problem != subs.ABSENT
        ]
        if broken:
            raise TargetError(f"cannot check sub-brain {', '.join(broken)}")
    # (The brain above too: an agent in this project reads it as well. A
    # profile that cannot be read might be the one that names this brain: the
    # check does not pass by not looking.)
    try:
        over = subs.above(ws, strict=True)
    except workspace.ConfigError as e:
        raise TargetError(str(e)) from e
    found = [*found, *([over] if over is not None else [])]
    ceiling = sensitivity_rank(target.audience)
    return [
        path.stem
        # A forgotten note is hidden from readers and may not be quoted,
        # whatever its label was.
        # (The other brains' notes too: the owner's agent reads those as well.)
        for bundle in (ws.bundle, *(sub.bundle for sub in found if sub.ws))
        for gone in [hidden(bundle)]
        for path, note in _iter_notes(bundle, with_forgotten=True)
        if (
            sensitivity_rank(note.meta.get("sensitivity")) > ceiling
            or (note.meta.get("slug") or path.stem) in gone
        )
        and mine & _shingles(_says(note))
    ]


def signatures(text: str) -> list[str]:
    """Lines of ``text`` in which a generator signs its work."""
    return [
        line.strip()[:120]
        for line in text.splitlines()
        if any(pattern.search(line) for pattern in _SIGNATURES)
    ]


def clean_message(summary: str, fallback: str) -> tuple[str, str]:
    """A commit subject and body from an agent's summary, with nothing in them
    that names a generator. The owner is the author; the message reads so."""
    lines = [line.rstrip() for line in summary.splitlines() if not signatures(line)]
    subject = ""
    while lines and not subject:
        subject = lines.pop(0).lstrip("#").strip()
    subject = (subject or fallback)[:72].rstrip()
    return subject, "\n".join(lines).strip()[:4000]


def _words(text: str) -> str:
    """``text`` as its letters and digits only, space-separated and padded, so
    one phrase can be looked for inside another whatever joins the words."""
    return " " + " ".join(re.findall(r"[^\W_]+", text.casefold())) + " "


def _new_lines(old: str, new: str) -> list[str]:
    """The lines of ``new`` that ``old`` did not have."""
    had = set(old.splitlines())
    return [line for line in new.splitlines() if line not in had]


def _changed(target: Target, work: Path, run: Run) -> tuple[list[str], str]:
    """The files an update changed in the working copy, and the text it added.

    Both come from the files themselves. For a repository git only names what
    changed (with rename detection off, so a move is a removal and an
    addition); the added text is each file as it is now, less the lines its
    last commit already had. A diff is never parsed: an attribute, a NUL byte
    or an odd line can make one say less than the file does.
    """
    files: list[str] = []
    added: list[str] = []
    if target.via == "git":
        _git(target, run, "add", "--all", cwd=work)
        names = _git(
            target,
            run,
            *("diff", "--cached", "--name-only", "--no-renames", "-z", "HEAD"),
            cwd=work,
        )
        files = sorted(name for name in names.split("\0") if name)
        for name in files:
            path = work / name
            if path.is_symlink() or not path.is_file():
                continue  # a removal adds nothing; a link is refused elsewhere
            shown = run(["git", "show", f"HEAD:{name}"], work, target.quiet)
            old = shown.stdout if shown.returncode == 0 else ""
            added += _new_lines(old, _text(path.read_bytes()))
        return files, "\n".join(added)
    base = _table(_read_json(_base_path(work)))
    for path in sorted(p for p in work.rglob("*") if p.is_file() or p.is_symlink()):
        relative = path.relative_to(work).as_posix()
        if path.is_symlink():
            files.append(relative)
            continue
        if _file_digest(path) == base.get(relative, ""):
            continue
        files.append(relative)
        destination = _destination(target, relative)
        old = _text(destination.read_bytes()) if destination.is_file() else ""
        added += _new_lines(old, _text(path.read_bytes()))
    return files, "\n".join(added)


def _drifted(target: Target, work: Path, files: Sequence[str]) -> list[str]:
    """Changed files of a file target whose original was itself changed while
    the update ran. Overwriting one would undo the owner's edit."""
    base = _table(_read_json(_base_path(work)))
    return [
        relative
        for relative in files
        if _in_scope(target, relative)
        and _file_digest(_destination(target, relative)) != base.get(relative, "")
    ]


def _content_problems(
    ws: Workspace,
    target: Target,
    added: str,
    said: str = "",
    known: frozenset[tuple[str, ...]] = frozenset(),
) -> list[str]:
    """What is wrong with text that is about to leave for a target: ``added``
    (what the files gain) and ``said`` (messages and names that go with it).
    ``known`` holds the runs of words the owner has accepted as no quotation."""
    problems = [
        f"the change carries a generator's signature: {line!r}"
        for line in signatures(added)[:3]
    ]
    outgoing = f"{added}\n{said}"
    flags = [label for label in trust.labels(outgoing) if label in _BLOCKING_LABELS]
    if flags:
        problems.append(f"the change or its summary is flagged {', '.join(flags)}")
    # Compared word by word, so "Project Falcon" is also found in a file
    # named project-falcon.md or a slug written project_falcon.
    spoken = _words(outgoing)
    problems += [
        f"the change or its summary contains the forbidden term {term!r}"
        for term in target.forbid
        if _words(term).strip() and _words(term) in spoken
    ]
    if target.audience == "public" and re.search(WORK_MARK, added, re.MULTILINE):
        problems.append("the change holds a copy of the work list, which is private")
    leaked = leaks(ws, target, outgoing, known)
    if leaked:
        problems.append(
            f"the change or its summary quotes notes above the {target.audience!r} "
            "audience: " + ", ".join(leaked[:5])
        )
    return problems


def _push_urls(target: Target, run: Run) -> list[str]:
    """Where a push to the target's remote really goes (not its fetch URL)."""
    asked = run(
        ["git", "remote", "get-url", "--push", "--all", target.remote],
        target.where,
        target.quiet,
    )
    return asked.stdout.split() if asked.returncode == 0 else []


def token_for(ws: Workspace, url: str) -> str:
    """The machine user's token when ``url`` is on the host it is valid for
    (``[identity] host``, github.com unless set), else "". A token is never
    offered to another host: a mistyped or hostile URL would simply keep it."""
    variable = ws.text("identity", "token_env")
    token = os.environ.get(variable, "") if variable else ""
    host = ws.text("identity", "host") or "github.com"
    return token if sync.remote_parts(url)[0] == host else ""


def exposure(target: Target, run: Run = _run) -> str:
    """Who can read where this target's updates go: "public", "private",
    "internal" or "unknown". What the owner declared wins; otherwise every
    place its remote pushes to is asked (see :func:`brainkit.sync.visibility`),
    and the most exposed answer counts."""
    if target.visibility in ("public", "private"):
        return target.visibility
    if target.via != "git" or target.root is None:
        return "unknown"
    # `gh` is asked as the machine's user: on a machine that signs in by token
    # alone it could otherwise not answer, and "unknown" would let a public
    # target through.
    token = os.environ.get(target.secret, "") if target.secret else ""
    env = {**target.quiet, **({"GH_TOKEN": token} if token else {})}
    seen = {
        sync.visibility(url, lambda argv: run(argv, target.where, env))
        for url in _push_urls(target, run)
    }
    ranked = ("public", "internal", "unknown", "private")
    return next((level for level in ranked if level in seen), "unknown")


def audience_problem(target: Target, run: Run = _run) -> str:
    """Why this target may not be written for its audience, or ``""``.

    A brain is private; a target may be public. What makes that safe is that a
    public target is written for the public: only then does the agent read
    nothing else, and only then is everything else a leak to be caught.
    """
    if target.audience == "public" or exposure(target, run) != "public":
        return ""
    return (
        f"target {target.name!r} is public but its audience is "
        f'{target.audience!r}: set audience = "public" (the update then reads '
        "only what the public may see), or make it private"
    )


def _any_text(data: bytes) -> str:
    """Working-tree bytes as text, in each encoding Git may keep them in
    (``working-tree-encoding`` stores UTF-16 on disk for a UTF-8 blob)."""
    text = _text(data)
    if b"\x00" in data:
        for encoding in ("utf-16-le", "utf-16-be"):
            text += "\n" + _legible(data.decode(encoding, errors="replace"))
    return text


def _unpushed(
    target: Target, run: Run
) -> tuple[list[str], list[tuple[str, str]], list[str]]:
    """What a push of the owner's copy would publish: problems seen while
    reading it, the text each file gains (by name), and the names and messages
    that go with it."""
    problems: list[str] = []
    parts: list[tuple[str, str]] = []
    said: list[str] = []

    def gains(name: str, old: str, new: str) -> None:
        parts.append((name, "\n".join(_new_lines(old, new))))
        said.append(name)

    if target.via == "git":
        top = Path(_git(target, run, "rev-parse", "--show-toplevel"))

        def git(*args: str) -> str:
            return _git(target, run, *args, cwd=top)

        def blob(spec: str) -> str:
            shown = run(["git", "cat-file", "blob", spec], top, target.quiet)
            return _legible(shown.stdout) if shown.returncode == 0 else ""

        def names(listing: str) -> list[str]:
            return sorted({name for name in listing.split("\0") if name})

        span = f"{_base_ref(target, run)}..HEAD" if _has_remote(target, run) else "HEAD"
        commits = git("rev-list", f"--max-count={_MAX_INSPECTED + 1}", span).split()
        if len(commits) > _MAX_INSPECTED:
            problems.append(
                f"more than {_MAX_INSPECTED} commits are not on the remote yet; "
                "only the newest were read"
            )
        tree = ("diff-tree", "--root", "-m", "-r", "--no-commit-id", "--name-only")
        for commit in commits[:_MAX_INSPECTED]:
            for name in names(git(*tree, "--no-renames", "-z", commit)):
                gains(name, blob(f"{commit}^:{name}"), blob(f"{commit}:{name}"))
        messages = git("log", f"--max-count={_MAX_INSPECTED}", "--format=%B", span)
        said.append(messages)
        problems += [
            f"a commit message carries a generator's signature: {line!r}"
            for line in signatures(messages)[:3]
        ]
        staged = git("diff", "--cached", "--name-only", "--no-renames", "-z", "HEAD")
        for name in names(staged):
            gains(name, blob(f"HEAD:{name}"), blob(f":{name}"))
        loose = git("diff", "--name-only", "--no-renames", "-z")
        loose += "\0" + git("ls-files", "--others", "--exclude-standard", "-z")
        for name in names(loose):
            path = top / name
            if path.is_symlink() or not path.is_file():
                continue
            gains(name, blob(f":{name}"), _any_text(path.read_bytes()))
    else:
        root = target.where
        paths = [root] if target.single_file else sorted(root.rglob("*"))
        for path in paths:
            relative = (
                path.name if target.single_file else path.relative_to(root).as_posix()
            )
            if path.is_file() and not path.is_symlink() and _in_scope(target, relative):
                parts.append((relative, _any_text(path.read_bytes())))
                said.append(relative)
    return problems, parts, said


def inspect(ws: Workspace, target: Target, *, run: Run = _run) -> list[str]:
    """Check the owner's OWN copy of a target before it is pushed.

    Everything a push would publish is read from the commits themselves: each
    commit the remote does not have yet (all of them when there is no remote),
    the files it touched, as that commit has them, and its message. Text added
    in one unpushed commit and removed in the next is still published, so it
    still counts. Then what is staged, and what is only in the working tree.
    The same content rules an update is held to, for work done by hand or in
    an agent session. A file target is read whole.
    """
    problems = [audience_problem(target, run)]
    found, parts, said = _unpushed(target, run)
    added = "\n".join(text for _, text in parts)
    known = accepted(ws, target.name)
    problems += found
    problems += _content_problems(ws, target, added, "\n".join(said), known)
    return [problem for problem in problems if problem]


def _quoted(ws: Workspace, target: Target, run: Run) -> list[tuple[str, str, int]]:
    """Each place where the owner's copy quotes a note above the audience: the
    file, the words as the copy has them, and in how many notes they occur.
    A run that starts in one file and ends in the next is listed under the
    first. Runs the owner has accepted are left out."""
    _, parts, said = _unpushed(target, run)
    parts.append(("names and commit messages", "\n".join(said)))
    words: list[str] = []
    origin: list[int] = []
    for index, (_, text) in enumerate(parts):
        found = [word.casefold() for word in _WORD.findall(_URL.sub(" ", text))]
        words += found
        origin += [index] * len(found)
    known = accepted(ws, target.name)
    starts: dict[tuple[str, ...], list[int]] = {}
    for start in range(len(words) - _SHINGLE + 1):
        shingle = tuple(words[start : start + _SHINGLE])
        if shingle not in known:
            starts.setdefault(shingle, []).append(start)
    ceiling = sensitivity_rank(target.audience)
    hits: dict[int, set[str]] = {}
    # (The same brains the check itself looks through: this one, the ones
    # below it and the one above.)
    bundles = [ws.bundle, *(o.bundle for o in subs.others(ws) if o.ws is not None)]
    for path, note in (
        found
        for bundle in bundles
        for found in _iter_notes(bundle, with_forgotten=True)
    ):
        if sensitivity_rank(note.meta.get("sensitivity")) > ceiling:
            for shingle in starts.keys() & _shingles(_says(note)):
                for start in starts[shingle]:
                    hits.setdefault(start, set()).add(path.stem)
    places: list[tuple[str, str, int]] = []
    queue = sorted(hits)
    while queue:
        first = last = queue.pop(0)
        notes = set(hits[first])
        while queue and queue[0] == last + 1 and origin[queue[0]] == origin[first]:
            last = queue.pop(0)
            notes |= hits[last]
        quoted = " ".join(words[first : last + _SHINGLE])
        places.append((parts[origin[first]][0], quoted, len(notes)))
    return places


def quotations(ws: Workspace, target: Target, *, run: Run = _run) -> list[str]:
    """Where the owner's copy quotes a note above the target's audience: one
    line for each place, with the file and the words as the copy has them.

    ``inspect`` names the notes; this names what to reword. The words printed
    come from the copy, so nothing is shown that is not already in it.
    """
    return [
        f'{where}: "{quoted}" ({count} note(s))'
        for where, quoted, count in _quoted(ws, target, run)
    ]


def accept(ws: Workspace, target: Target, *, run: Run = _run) -> list[str]:
    """Record every quotation the owner's copy holds now as read and accepted,
    and return the lines that were added. Later checks leave those runs of
    words out and report only what is new. This is the owner's decision, made
    after reading what ``quotations`` lists: it is for words that cannot be
    said another way, never for a passage that could be reworded."""
    places = _quoted(ws, target, run)
    listed = state(ws, target.name).get("accepted")
    before = (
        [p for p in listed if isinstance(p, str)] if isinstance(listed, list) else []
    )
    fresh = sorted({quoted for _, quoted, _ in places} - set(before))
    if fresh:
        save_state(ws, target.name, accepted=sorted({*before, *fresh}))
    return [f'{where}: "{quoted}"' for where, quoted, _ in places]


def verify(
    ws: Workspace,
    target: Target,
    work: Path,
    summary: str = "",
    *,
    run: Run = _run,
) -> tuple[list[str], list[str]]:
    """The files an update changed, and every reason it may not be delivered.

    ``summary`` is the agent's own account of the change. It becomes the commit
    message and the pull request's text, so it leaves with the change and is
    held to the same rules.
    """
    files, added = _changed(target, work, run)
    problems: list[str] = []
    if not files:
        return [], []
    outside = [name for name in files if not _in_scope(target, name)]
    if outside:
        problems.append(
            f"changed files outside the target's paths: {', '.join(outside[:5])}"
        )
    links = [name for name in files if (work / name).is_symlink()]
    if links:
        # A link would be followed on delivery, and could point at anything.
        problems.append(f"changed files are symbolic links: {', '.join(links[:5])}")
    steering = [name for name in files if _steers(target, name)]
    if steering:
        problems.append(
            "changed files that steer agents or automation (name one in `paths` "
            f"to allow it): {', '.join(steering[:5])}"
        )
    if len(files) > target.max_files:
        problems.append(f"{len(files)} files changed; the limit is {target.max_files}")
    if target.via == "files":
        problems += [
            f"{name} changed in the target while the update ran; it was not overwritten"
            for name in _drifted(target, work, files)
        ]
    # Everything that leaves: the text, what is said about it, and the names.
    said = "\n".join([*clean_message(summary, ""), *files])
    problems += _content_problems(ws, target, added, said)
    if target.check and not problems:
        done = run(list(target.check), work, target.quiet)
        if done.returncode != 0:
            tail = (done.stdout + done.stderr).strip().splitlines()[-3:]
            problems.append(
                f"check `{' '.join(target.check)}` failed: " + " | ".join(tail)
            )
        elif _changed(target, work, run) != (files, added):
            # What was verified is what is delivered, nothing a check wrote.
            problems.append(
                f"check `{' '.join(target.check)}` changed the working copy; "
                "nothing was delivered"
            )
    return files, problems


# --- delivering -------------------------------------------------------------------------


def identity(ws: Workspace) -> tuple[list[str], dict[str, str]]:
    """Git options that make a change the owner's own, and the environment a
    push and ``gh`` need. Raises when the profile names a token that is not
    there, so a job can find that out before it spends an agent run."""
    options: list[str] = []
    name, email = ws.text("identity", "name"), ws.text("identity", "email")
    if name:
        options += ["-c", f"user.name={name}"]
    if email:
        options += ["-c", f"user.email={email}"]
    variable = ws.text("identity", "token_env")
    if not variable:
        return options, {}
    token = os.environ.get(variable, "")
    if not token:
        raise TargetError(
            f"[identity] token_env names ${variable}, which is not set in this "
            "environment"
        )
    return options, {"GH_TOKEN": token, "BRAINKIT_PUSH_TOKEN": token}


def _deliver_git(
    ws: Workspace,
    target: Target,
    work: Path,
    subject: str,
    body: str,
    run: Run,
) -> dict[str, object]:
    options, secret = identity(ws)

    def git(*args: str) -> str:
        # Hooks run here, and they never see the token: it is for the push.
        done = run(["git", *options, *args], work, target.quiet)
        if done.returncode != 0:
            raise TargetError(_git_failure(target, args[0], done))
        return done.stdout.strip()

    # Exactly what verify staged: nothing is added between the check and here.
    git("commit", "-m", subject, *(["-m", body] if body else []))
    # A commit hook or template may have added what brainkit left out.
    written = git("log", "-1", "--format=%an <%ae>%n%cn <%ce>%n%B")
    signed = signatures(written)
    if signed:
        raise TargetError(
            f"the commit for target {target.name!r} names a generator "
            f"({signed[0]!r}): a hook, a template or the Git identity on this "
            "machine adds it; nothing was pushed"
        )
    sha = git("rev-parse", "--short", "HEAD")
    result: dict[str, object] = {
        "commit": sha,
        "author": written.splitlines()[0],
        "branch": target.branch,
        "pushed": False,
        "pr": "",
    }
    notes: list[str] = []
    refspec = f"HEAD:refs/heads/{target.branch}"
    if _has_remote(target, run):
        helper = ["-c", "credential.helper=", "-c", f"credential.helper={_ASKPASS}"]
        places = _push_urls(target, run)
        if not (places and all(token_for(ws, url) for url in places)):
            secret = {}  # not the host the token is for: the machine's own login
        argv = ["git", *(helper if secret else []), "push", target.remote, refspec]
        pushed = run(argv, work, secret or target.quiet)
        if pushed.returncode != 0:
            raise TargetError(_kept(target, work, sha, run, f"push: {_said(pushed)}"))
        result["pushed"] = True
        base = _base_ref(target, run).removeprefix(f"{target.remote}/")
        if target.pr and base != target.branch:
            result["pr"], note = _pull_request(
                target, work, base, subject, body, secret, run
            )
            notes += [note] if note else []
    else:
        # No remote: the branch itself is the delivery. A push into this same
        # repository moves it only forward, and never under a checkout.
        moved = run(["git", "push", ".", refspec], work, target.quiet)
        if moved.returncode != 0:
            raise TargetError(_kept(target, work, sha, run, _said(moved)))
        notes.append(
            f"no remote named {target.remote!r}: the commit is on the local "
            f"branch {target.branch}"
        )
    result["notes"] = notes
    return result


def _kept(target: Target, work: Path, sha: str, run: Run, why: str) -> str:
    """Park an undeliverable commit where it cannot be lost and nothing of the
    owner's is moved; say where."""
    # Not under refs/brainkit/: git would then read the short name
    # "brainkit/<target>" as this ref instead of the owner's branch.
    ref = f"refs/brainkit-kept/{target.name}"
    run(["git", "update-ref", ref, "HEAD"], work, target.quiet)
    return (
        f"the update for target {target.name!r} did not reach {target.branch} "
        f"({why}); commit {sha} is kept at {ref} in {target.where}"
    )


def _pull_request(
    target: Target,
    work: Path,
    base: str,
    subject: str,
    body: str,
    env: Mapping[str, str],
    run: Run,
) -> tuple[str, str]:
    """The target's one rolling pull request: found, or opened. Returns its URL
    and, when there is none, why."""
    if shutil.which("gh") is None:
        return "", "gh is not installed: open the pull request yourself"
    found = run(
        [
            *("gh", "pr", "list", "--head", target.branch, "--state", "open"),
            *("--json", "url", "--jq", ".[0].url"),
        ],
        work,
        env,
    )
    if found.returncode == 0 and found.stdout.strip():
        return found.stdout.strip(), ""
    made = run(
        [
            *("gh", "pr", "create", "--head", target.branch, "--base", base),
            *("--title", subject, "--body", body or subject),
            *(["--draft"] if target.draft else []),
        ],
        work,
        env,
    )
    if made.returncode != 0 or not made.stdout.strip():
        return "", f"pull request not opened: {_said(made)[:200]}"
    return made.stdout.strip().splitlines()[-1], ""


def _deliver_files(
    target: Target, work: Path, files: Sequence[str], keep: Path
) -> dict[str, object]:
    drifted = _drifted(target, work, files)
    if drifted:
        raise TargetError(
            f"target {target.name!r} changed while the update ran "
            f"({', '.join(drifted[:5])}); nothing was overwritten"
        )
    for relative in files:
        destination = _destination(target, relative)
        if destination.is_file():
            saved = keep / relative
            saved.parent.mkdir(parents=True, exist_ok=True)
            shutil.copy2(destination, saved)
        destination.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(work / relative, destination)
    return {"notes": []}


def deliver(
    ws: Workspace,
    target: Target,
    work: Path,
    files: Sequence[str],
    summary: str,
    keep: Path,
    *,
    run: Run = _run,
) -> dict[str, object]:
    """Make a checked update real: a commit on the target's branch (pushed, with
    its pull request), or the changed files copied into place.

    Raises :class:`TargetError` when the change did not arrive; nothing is then
    recorded as delivered, so the next update does not mistake it for done.
    """
    subject, body = clean_message(summary, f"Update {target.name}")
    if target.via == "git":
        result = _deliver_git(ws, target, work, subject, body, run)
    else:
        result = _deliver_files(target, work, files, keep)
    written = _table(state(ws, target.name).get("files"))
    for relative in files:
        path = work / relative
        kept = _delivered(ws, target.name) / relative
        if path.is_file():
            written[relative] = _file_digest(path)
            kept.parent.mkdir(parents=True, exist_ok=True)
            shutil.copy2(path, kept)
        else:
            written.pop(relative, None)
            kept.unlink(missing_ok=True)
    save_state(ws, target.name, files=written)
    result["subject"] = subject
    result["files"] = list(files)
    return result


def undo(ws: Workspace, target: Target, files: Sequence[str], keep: Path) -> list[str]:
    """Put a file target back as it was before an update, if nothing touched
    what the update wrote. A repository target is undone in Git (close the
    pull request, or revert the commit)."""
    if target.via == "git":
        raise TargetError(
            f"target {target.name!r} is a repository: close its pull request or "
            f"revert the commit on {target.branch}"
        )
    written = _table(state(ws, target.name).get("files"))
    drifted = [
        relative
        for relative in files
        if _file_digest(_destination(target, relative)) != written.get(relative)
    ]
    if drifted:
        raise TargetError(
            "changed since the update wrote them, so not undone: " + ", ".join(drifted)
        )
    for relative in files:
        destination = _destination(target, relative)
        saved = keep / relative
        if saved.is_file():
            shutil.copy2(saved, destination)
        else:
            destination.unlink(missing_ok=True)
        written.pop(relative, None)
        (_delivered(ws, target.name) / relative).unlink(missing_ok=True)
    save_state(ws, target.name, files=written)
    return list(files)
