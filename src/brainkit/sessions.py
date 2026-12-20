"""Sessions: Claude Code transcripts captured into the workspace.

Claude Code keeps each conversation as an append-only JSONL file,
``<claude>/projects/<slug>/<session-id>.jsonl``, with a sibling
``<session-id>/`` folder of large tool outputs. This module copies both into
the workspace, where sync carries them to the other machines:

    sessions/<machine>/claude-code/
    ├── <id>.jsonl          # the transcript, byte for byte
    ├── <id>.json           # sidecar: where it ran, git state, first prompt
    ├── <id>/               # the mirrored side folder
    └── <id>.gen1.jsonl     # an earlier copy the source no longer continues

Only this machine writes under its own name, so sync never merges transcripts.

**Why prefix checks.** A transcript only grows, so a capture is an append: the
workspace copy must be a byte-prefix of the source, and only the missing tail
(up to the last complete line) is copied. That is cheap enough for a hook that
fires on every turn, safe to interrupt (a partial copy is still a prefix; the
next capture finishes it) and safe to repeat. When the prefix does not hold,
the source was rewritten, and the old copy is set aside as ``<id>.gen<N>.jsonl``
instead of being overwritten: it may be the only record of what was said.

**Why the lock.** The Stop/SessionEnd hook and the periodic sweep can reach the
same session at the same moment, and two appenders would write the tail twice.
Every capture therefore runs under an exclusive ``flock`` per session id.

Nothing here calls a model or starts ``claude``.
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
from collections.abc import Callable, Iterator, Mapping, Sequence
from dataclasses import dataclass
from pathlib import Path

from brainkit import workspace
from brainkit.workspace import ConfigError, Workspace

AGENT = "claude-code"
SIDECAR_SCHEMA = "brainkit.session/1"
PROJECTS_FILENAME = "claude-projects.json"

# Transcripts reach hundreds of megabytes: they are streamed, never loaded.
_CHUNK = 1 << 20
# Ids become file names, and ``<id>.gen<N>.jsonl`` must stay unambiguous.
_ID = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_-]{0,127}$")
_UNPARSABLE = (ValueError, RecursionError)
_PROMPT_CHARS = 200
_TURN_CHARS = 1200
_BRIEF_TURNS = 40
_SPEAKERS = {"user": "You", "assistant": "Assistant"}

Run = Callable[[Sequence[str]], subprocess.CompletedProcess[str]]


def _run(argv: Sequence[str]) -> subprocess.CompletedProcess[str]:
    return subprocess.run(argv, capture_output=True, text=True, check=False)


class SessionError(ValueError):
    """A session cannot be captured or found as asked; nothing was overwritten."""


@dataclass(frozen=True)
class Target:
    """A working directory mapped into a workspace."""

    ws: Workspace
    repo: str  # "" when the directory is inside the workspace root itself
    rel: str  # posix path below the repo (or workspace) root, "" for the root


@dataclass(frozen=True)
class Captured:
    """What one ``capture`` call did."""

    session_id: str
    path: Path  # the workspace copy
    appended: int  # bytes added by this call
    sealed: bool  # an old copy the source no longer continues was set aside


@dataclass(frozen=True)
class SessionInfo:
    """One captured session, as its sidecar describes it."""

    session_id: str
    machine: str
    repo: str
    rel: str
    cwd: str
    first_prompt: str
    updated_at: str
    ended: bool
    bytes: int
    forked_from: str
    path: Path  # the transcript beside the sidecar


def _now() -> str:
    return dt.datetime.now(dt.UTC).isoformat(timespec="seconds")


def _when(text: str) -> dt.datetime | None:
    try:
        stamp = dt.datetime.fromisoformat(text)
    except ValueError:
        return None
    return stamp if stamp.tzinfo else stamp.replace(tzinfo=dt.UTC)


def _str(table: object, key: str) -> str:
    value = table.get(key) if isinstance(table, Mapping) else None
    return value if isinstance(value, str) else ""


def _read_json(path: Path) -> dict[str, object]:
    """A JSON object file; missing, unreadable or not an object reads as empty."""
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, *_UNPARSABLE):
        return {}
    return data if isinstance(data, dict) else {}


def _write_json(path: Path, data: Mapping[str, object]) -> None:
    """Replace ``path`` atomically: a reader sees the old file or the new one."""
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(f".{path.name}.tmp-{os.getpid()}")
    tmp.write_text(json.dumps(data, indent=1, sort_keys=True) + "\n", encoding="utf-8")
    os.replace(tmp, path)


@contextlib.contextmanager
def _locked(ws: Workspace, name: str) -> Iterator[None]:
    """Hold ``<ws.local>/locks/<name>.lock`` exclusively; closing releases it."""
    path = ws.local / "locks" / f"{name}.lock"
    path.parent.mkdir(parents=True, exist_ok=True)
    # Imported here so the package still imports where fcntl does not exist
    # (Windows): only session capture itself needs it.
    import fcntl

    with path.open("a") as handle:
        fcntl.flock(handle, fcntl.LOCK_EX)
        yield


# --- where things live ------------------------------------------------------


def project_slug(cwd: Path) -> str:
    """Claude Code's project directory name for ``cwd``: the real path with
    every non-alphanumeric character replaced by ``-``."""
    return re.sub(r"[^A-Za-z0-9]", "-", str(cwd.resolve()))


def claude_projects() -> Path:
    """Where Claude Code keeps transcripts on this machine."""
    override = os.environ.get("CLAUDE_CONFIG_DIR")
    base = Path(override).expanduser() if override else Path.home() / ".claude"
    return base / "projects"


def _store(ws: Workspace) -> Path:
    """The one directory of session copies this machine writes."""
    return ws.sessions / ws.machine / AGENT


def _projects(ws: Workspace) -> dict[str, str]:
    """Resolved cwd -> the project directory Claude Code was seen using for it.

    The name is not always the slug (long paths are shortened, and
    ``CLAUDE_CODE_PROJECT_DIR_NAME`` overrides it), so what was observed wins.
    """
    known = _read_json(ws.local / PROJECTS_FILENAME)
    return {cwd: name for cwd, name in known.items() if isinstance(name, str) and name}


def _remember(ws: Workspace, cwd: Path, project_dir: str) -> None:
    key = str(cwd.resolve())
    # Captures of different sessions share this file; the session lock does not.
    with _locked(ws, "claude-projects"):
        known = _projects(ws)
        if known.get(key) != project_dir:
            _write_json(ws.local / PROJECTS_FILENAME, {**known, key: project_dir})


def _relative(cwd: Path, base: Path) -> str | None:
    """``cwd`` below ``base`` as a posix path ("" for ``base`` itself); None
    when it is not at or below it."""
    try:
        rel = cwd.resolve().relative_to(base.resolve())
    except ValueError:
        return None
    return "" if rel == Path() else rel.as_posix()


def _in_repos(ws: Workspace, cwd: Path) -> Target | None:
    """The mapped repo holding ``cwd``; of nested repos, the innermost."""
    best: Target | None = None
    for name, path in ws.repos().items():
        rel = _relative(cwd, path)
        if rel is not None and (best is None or len(rel) < len(best.rel)):
            best = Target(ws, name, rel)
    return best


def _in_workspace(ws: Workspace, cwd: Path) -> Target | None:
    rel = _relative(cwd, ws.root)
    return Target(ws, "", rel) if rel is not None else _in_repos(ws, cwd)


def _load(root: Path) -> Workspace | None:
    try:
        return workspace.load(root)
    except ConfigError:
        return None


def locate(cwd: Path) -> Target | None:
    """The workspace ``cwd`` belongs to: the one it is inside, else the first
    registered workspace with a repo mapped at or above it."""
    root = workspace.find_root(cwd)
    inside = _load(root) if root is not None else None
    if inside is not None:
        return _in_workspace(inside, cwd)
    for known in workspace.load_registry().values():
        ws = _load(known)
        target = _in_repos(ws, cwd) if ws is not None else None
        if target is not None:
            return target
    return None


# --- bytes ------------------------------------------------------------------


def _complete_length(path: Path) -> int:
    """Bytes of ``path`` up to and including its last newline. A missing file
    counts as empty: the transcript may not have been written yet."""
    try:
        handle = path.open("rb")
    except FileNotFoundError:
        return 0
    with handle:
        position = handle.seek(0, os.SEEK_END)
        while position > 0:
            start = max(0, position - _CHUNK)
            handle.seek(start)
            newline = handle.read(position - start).rfind(b"\n")
            if newline >= 0:
                return start + newline + 1
            position = start
    return 0


def _digest(path: Path, length: int) -> bytes:
    """sha256 of the first ``length`` bytes of ``path``."""
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        while chunk := handle.read(min(_CHUNK, length)):
            digest.update(chunk)
            length -= len(chunk)
    return digest.digest()


def _is_prefix(short: Path, size: int, whole: Path, limit: int) -> bool:
    """Whether the ``size`` bytes of ``short`` are how ``whole[:limit]`` begins."""
    return size <= limit and _digest(short, size) == _digest(whole, size)


def _append(source: Path, copy: Path, start: int, end: int) -> int:
    """Append ``source[start:end]`` to ``copy`` and fsync; the bytes written."""
    written = 0
    with source.open("rb") as reader, copy.open("ab") as writer:
        reader.seek(start)
        while chunk := reader.read(min(_CHUNK, end - start - written)):
            writer.write(chunk)
            written += len(chunk)
        writer.flush()
        os.fsync(writer.fileno())
    return written


def _seal(copy: Path, generation: int) -> int:
    """Set ``copy`` aside as ``<id>.gen<N>.jsonl``; the generation that follows."""
    aside = copy.with_name(f"{copy.stem}.gen{generation}.jsonl")
    while aside.exists():  # a lost sidecar restarts the count: never overwrite
        generation += 1
        aside = copy.with_name(f"{copy.stem}.gen{generation}.jsonl")
    copy.rename(aside)
    return generation + 1


def _mirror(source: Path, destination: Path) -> None:
    """Copy the files under ``source`` that are missing or differ in size.
    Nothing is ever deleted; a missing ``source`` is nothing to copy."""
    for path in sorted(source.rglob("*")):
        if path.is_symlink() or not path.is_file():
            continue
        out = destination / path.relative_to(source)
        if out.is_file() and out.stat().st_size == path.stat().st_size:
            continue
        out.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(path, out)


# --- reading a transcript ---------------------------------------------------


def _records(path: Path, start: int, end: int) -> Iterator[Mapping[str, object]]:
    """The JSON objects on the lines of ``path[start:end]``. Any other line is
    skipped: a transcript is Claude Code's format, not ours."""
    with path.open("rb") as handle:
        handle.seek(start)
        while raw := handle.readline(end - handle.tell()):
            try:
                record = json.loads(raw)
            except _UNPARSABLE:
                continue
            if isinstance(record, dict):
                yield _from_codex(record)


def _from_codex(record: Mapping[str, object]) -> Mapping[str, object]:
    """A line of a Codex session as the line Claude Code would have written
    for the same turn; any other line as it is. Codex writes what was said as
    ``response_item`` messages with ``input_text`` and ``output_text`` blocks;
    what its harness put in (the developer's instructions) was said by nobody."""
    payload = record.get("payload")
    if record.get("type") != "response_item" or not isinstance(payload, Mapping):
        return record
    role = payload.get("role")
    if payload.get("type") != "message" or role not in ("user", "assistant"):
        return {}
    content = payload.get("content")
    texts = [
        {"type": "text", "text": _str(block, "text")}
        for block in (content if isinstance(content, list) else [])
        if isinstance(block, Mapping)
        and block.get("type") in ("input_text", "output_text", "text")
    ]
    return {
        "type": role,
        "timestamp": _str(record, "timestamp"),
        "message": {"role": role, "content": texts},
    }


def _text_of(record: Mapping[str, object]) -> str:
    """What was said on a user or assistant line: its text blocks only, so no
    tool calls, tool results or thinking. Lines Claude Code marks ``isMeta``
    (injected skill text, command wrappers) were not said by anyone."""
    if record.get("isMeta") is True:
        return ""
    message = record.get("message")
    content = message.get("content") if isinstance(message, Mapping) else None
    if isinstance(content, str):
        return content
    if not isinstance(content, list):
        return ""
    texts = (
        _str(block, "text")
        for block in content
        if isinstance(block, Mapping) and block.get("type") == "text"
    )
    return "\n\n".join(text for text in texts if text)


def _facts(
    copy: Path, prior: Mapping[str, object], have: int, size: int
) -> dict[str, object]:
    """What the transcript says about its session.

    The sidecar so far (``prior``) speaks for the bytes it counted, so only
    the lines after them are read. With no sidecar, or a copy started afresh
    (``have`` is 0), the whole transcript is. Reading from the sidecar's count
    and not from ``have`` picks up lines a capture appended just before it was
    killed, which no sidecar has described yet.
    """
    counted = prior.get("bytes")
    start = max(0, min(counted, have)) if isinstance(counted, int) else 0
    old = prior if start else {}
    version = prompt = started = updated = ""
    for record in _records(copy, start, size):
        version = _str(record, "version") or version
        stamp = _str(record, "timestamp")
        started = started or stamp
        updated = stamp or updated
        if not prompt and record.get("type") == "user":
            prompt = " ".join(_text_of(record).split())[:_PROMPT_CHARS]
    now = _now()
    return {
        "claude_version": version or _str(old, "claude_version"),
        "first_prompt": _str(old, "first_prompt") or prompt,
        "started_at": _str(old, "started_at") or started or now,
        "updated_at": updated or _str(old, "updated_at") or now,
        "bytes": size,
    }


def _git_state(cwd: Path, run: Run) -> tuple[str, str, bool]:
    """Branch, head commit and whether the tree is dirty; ``("", "", False)``
    when ``cwd`` is not a repository or git cannot be run."""
    answers: list[str] = []
    for args in (
        ("rev-parse", "--abbrev-ref", "HEAD"),
        ("rev-parse", "HEAD"),
        ("status", "--porcelain"),
    ):
        try:
            done = run(["git", "-C", str(cwd), *args])
        except OSError:
            return "", "", False
        if done.returncode != 0:
            return "", "", False
        answers.append(done.stdout.strip())
    return answers[0], answers[1], bool(answers[2])


# --- capture ----------------------------------------------------------------


def _forgotten(ws: Workspace, session_id: str) -> bool:
    from brainkit import bronze
    from brainkit.brain import hidden

    return bronze.record_slug(RECORD_CHANNEL, session_id) in hidden(ws.bundle)


def capture(
    ws: Workspace,
    session_id: str,
    transcript: Path,
    cwd: Path,
    *,
    target: Target | None = None,
    event: str = "",
    reason: str = "",
    run: Run = _run,
    agent: str = AGENT,
) -> Captured | None:
    """Bring the workspace copy of one session up to date with ``transcript``.

    Appends what is new, up to the last complete line; None when the source has
    no complete line yet. A copy the source no longer continues is set aside,
    never overwritten (``sealed``).
    """
    if not _ID.match(session_id):
        raise SessionError(f"invalid session id {session_id!r}")
    if _forgotten(ws, session_id):
        return None  # the owner asked the brain to forget it: not copied again
    target = target or _in_workspace(ws, cwd)
    if target is None:
        raise SessionError(
            f"{cwd} is not inside the workspace {ws.name!r} or one of its repos"
        )
    with _locked(ws, f"session-{session_id}"):
        end = _complete_length(transcript)
        if end == 0:
            return None
        store = _store(ws)
        store.mkdir(parents=True, exist_ok=True)
        copy = store / f"{session_id}.jsonl"
        prior = _read_json(copy.with_suffix(".json"))
        count = prior.get("generation")
        generation = count if isinstance(count, int) and count > 0 else 1
        have = copy.stat().st_size if copy.is_file() else 0
        sealed = have > 0 and not _is_prefix(copy, have, transcript, end)
        if sealed:
            generation, have = _seal(copy, generation), 0
        appended = _append(transcript, copy, have, end)
        _mirror(transcript.parent / session_id, store / session_id)
        if event == "SessionEnd":
            ended = reason != "resume"
        else:
            ended = prior.get("ended") is True and not appended
        branch, head, dirty = _git_state(cwd, run)
        _write_json(
            copy.with_suffix(".json"),
            {
                "schema": SIDECAR_SCHEMA,
                "session_id": session_id,
                "agent": agent,
                "machine": ws.machine,
                "cwd": str(cwd),
                "repo": target.repo,
                "rel": target.rel,
                "project_dir": transcript.parent.name,
                "git": {"branch": branch, "head": head, "dirty": dirty},
                **_facts(copy, prior, have, have + appended),
                "generation": generation,
                "ended": ended,
                "forked_from": _str(prior, "forked_from"),
            },
        )
        if agent == AGENT:  # (where Claude Code keeps this folder's sessions)
            _remember(ws, cwd, transcript.parent.name)
    return Captured(session_id, copy, appended, sealed)


def capture_hook(payload: Mapping[str, object], *, run: Run = _run) -> Captured | None:
    """Capture from a Claude Code hook's stdin payload; None when it is not
    for a workspace, or capture is off, or this is a brainkit agent job."""
    if os.environ.get("BRAINKIT_JOB"):
        return None
    session_id = _str(payload, "session_id")
    transcript = _str(payload, "transcript_path")
    cwd = _str(payload, "cwd")
    if not (session_id and transcript and cwd):
        return None
    target = locate(Path(cwd))
    if target is None or not target.ws.flag("sessions", "capture"):
        return None
    return capture(
        target.ws,
        session_id,
        Path(transcript).expanduser(),
        Path(cwd),
        target=target,
        event=_str(payload, "hook_event_name"),
        reason=_str(payload, "reason"),
        run=run,
    )


def _uncaptured(ws: Workspace, transcript: Path) -> bool:
    """Whether a transcript in Claude Code's store has something to capture."""
    size = transcript.stat().st_size
    copy = _store(ws) / transcript.name
    if copy.is_file() and copy.stat().st_size == size:
        return False
    # A copy of another machine's session (an older brainkit put one there to
    # resume it) is not ours until it holds something that machine's does not.
    for other in ws.sessions.glob(f"*/{AGENT}/{transcript.name}"):
        theirs = other.parent.parent.name != ws.machine
        if theirs and _is_prefix(transcript, size, other, other.stat().st_size):
            return False
    return True


def sweep(ws: Workspace, *, run: Run = _run) -> list[Captured]:
    """Capture what the hooks missed: every transcript Claude Code holds for
    the workspace root, its mapped repos, and each directory captured before."""
    if not ws.flag("sessions", "capture"):
        return []
    known = _projects(ws)
    projects = claude_projects()
    seen: set[str] = set()
    captured: list[Captured] = []
    for cwd in (ws.root, *ws.repos().values(), *map(Path, known)):
        key = str(cwd.resolve())
        target = _in_workspace(ws, cwd)
        if key in seen or target is None:
            continue
        seen.add(key)
        directory = projects / (known.get(key) or project_slug(cwd))
        for transcript in sorted(directory.glob("*.jsonl")):
            if not _ID.match(transcript.stem) or not _uncaptured(ws, transcript):
                continue
            try:
                done = capture(
                    ws,
                    transcript.stem,
                    transcript,
                    cwd,
                    target=target,
                    event="sweep",
                    run=run,
                )
            except OSError:
                continue  # one unreadable transcript must not stop the rest
            if done is not None:
                captured.append(done)
    return [*captured, *_sweep_codex(ws, run)]


CODEX = "codex"


def codex_sessions() -> Path:
    """Where the Codex CLI keeps its sessions on this machine."""
    override = os.environ.get("CODEX_HOME")
    base = Path(override).expanduser() if override else Path.home() / ".codex"
    return base / "sessions"


def _sweep_codex(ws: Workspace, run: Run) -> list[Captured]:
    """Capture the Codex sessions that were run in the workspace or one of its
    repositories. Codex has no hook to call brainkit, so this pass is the only
    way they arrive. A session says where it ran on its first line."""
    root = codex_sessions()
    if not root.is_dir():
        return []
    seen_path = ws.local / "codex-seen.json"
    seen = _read_json(seen_path)  # file -> its size when it was last looked at
    captured: list[Captured] = []
    for transcript in sorted(root.rglob("rollout-*.jsonl")):
        key, size = str(transcript), transcript.stat().st_size
        if seen.get(key) == size:
            continue
        try:
            with transcript.open(encoding="utf-8") as handle:
                first = json.loads(handle.readline())
            meta = first.get("payload") if first.get("type") == "session_meta" else None
            session_id, cwd = _str(meta, "id"), _str(meta, "cwd")
            if not (_ID.match(session_id) and cwd):
                continue
            target = _in_workspace(ws, Path(cwd))
            if target is None:
                continue  # (not ours now; a repository may be mapped later)
            done = capture(
                ws,
                session_id,
                transcript,
                Path(cwd),
                target=target,
                event="sweep",
                run=run,
                agent=CODEX,
            )
        except (OSError, *_UNPARSABLE, AttributeError):
            continue  # one unreadable session must not stop the rest
        seen[key] = size  # (taken, or forgotten on purpose: not read again)
        if done is not None:
            captured.append(done)
    with contextlib.suppress(OSError):
        _write_json(seen_path, seen)
    return captured


# --- a session as knowledge ---------------------------------------------------

RECORD_CHANNEL = "sessions"
# A session still being written would be filed again on every pass.
_SETTLED = dt.timedelta(hours=1)
_TOOL_CHARS = 2000
_INPUT_CHARS = 600
_RECORD_CHARS = 400_000
_LEFT_OUT = "[left out: it looked like a credential]"


def finished(ws: Workspace, *, now: dt.datetime | None = None) -> list[SessionInfo]:
    """Sessions worth filing as records: ended, or quiet for an hour."""
    moment = now or dt.datetime.now(dt.UTC)
    return [
        info
        for info in list_sessions(ws)
        if info.path.is_file()
        and (
            info.ended
            or (
                (updated := _when(info.updated_at)) is not None
                and moment - updated >= _SETTLED
            )
        )
    ]


def _safe(text: str, limit: int) -> str:
    """``text`` cut to ``limit``, or a placeholder when it holds a secret."""
    from brainkit import trust

    if "secret" in trust.labels(text):
        return _LEFT_OUT
    return text if len(text) <= limit else text[: limit - 1] + "…"


def _blocks(record: Mapping[str, object]) -> list[Mapping[str, object]]:
    message = record.get("message")
    content = message.get("content") if isinstance(message, Mapping) else None
    if isinstance(content, str):
        return [{"type": "text", "text": content}]
    if not isinstance(content, list):
        return []
    return [block for block in content if isinstance(block, Mapping)]


def _result_text(block: Mapping[str, object]) -> str:
    content = block.get("content")
    if isinstance(content, str):
        return content
    if not isinstance(content, list):
        return ""
    return "\n".join(
        _str(part, "text") for part in content if isinstance(part, Mapping)
    )


def render(path: Path) -> str:
    """One transcript as markdown: what was said, each tool call and what came
    back (cut short), in order. Thinking is left out, and so is anything that
    looks like a credential, and so is what brainkit itself returned (a
    session must not become a source that cites the brain back to itself)."""
    lines: list[str] = []
    own: set[str] = set()  # tool calls that were brainkit reading this brain
    size = 0
    for record in _records(path, 0, path.stat().st_size):
        role = _str(record, "type")
        if role not in _SPEAKERS or record.get("isMeta") is True:
            continue
        for block in _blocks(record):
            kind = block.get("type")
            if kind == "text" and _str(block, "text").strip():
                said = _safe(_str(block, "text").strip(), _RECORD_CHARS)
                piece = f"**{_SPEAKERS[role]}:** {said}"
            elif kind == "tool_use":
                call = json.dumps(block.get("input"), ensure_ascii=False)
                name = _str(block, "name")
                if "brainkit" in call or "brainkit" in name:
                    own.add(_str(block, "id"))
                piece = f"> used `{name}`: {_safe(call, _INPUT_CHARS)}"
            elif kind == "tool_result" and _str(block, "tool_use_id") not in own:
                result = _result_text(block).strip()
                if not result:
                    continue
                fence = "~~~~"
                piece = f"{fence}\n{_safe(result, _TOOL_CHARS)}\n{fence}"
            else:
                continue
            size += len(piece)
            if size > _RECORD_CHARS:
                lines.append("_The rest of this session is not shown here._")
                return "\n\n".join(lines)
            lines.append(piece)
    return "\n\n".join(lines)


# --- listing ----------------------------------------------------------------


def list_sessions(ws: Workspace) -> list[SessionInfo]:
    """Every session any machine captured into this workspace, newest first."""
    found: list[SessionInfo] = []
    for sidecar in ws.sessions.glob(f"*/{AGENT}/*.json"):
        record = _read_json(sidecar)
        if record.get("schema") != SIDECAR_SCHEMA or not _ID.match(sidecar.stem):
            continue
        size = record.get("bytes")
        found.append(
            SessionInfo(
                session_id=sidecar.stem,
                machine=sidecar.parent.parent.name,
                repo=_str(record, "repo"),
                rel=_str(record, "rel"),
                cwd=_str(record, "cwd"),
                first_prompt=_str(record, "first_prompt"),
                updated_at=_str(record, "updated_at"),
                ended=record.get("ended") is True,
                bytes=size if isinstance(size, int) else 0,
                forked_from=_str(record, "forked_from"),
                path=sidecar.with_suffix(".jsonl"),
            )
        )
    oldest = dt.datetime.min.replace(tzinfo=dt.UTC)
    found.sort(
        key=lambda info: (_when(info.updated_at) or oldest, info.session_id),
        reverse=True,
    )
    return found


def _pick(ws: Workspace, ref: str) -> SessionInfo:
    """The session ``ref`` names: an id or a unique prefix of one; empty means
    the most recently updated session that has a transcript."""
    known = list_sessions(ws)
    if not ref:
        for info in known:
            if info.path.is_file():
                return info
        raise SessionError("no sessions have been captured in this workspace")
    exact = [info for info in known if info.session_id == ref]
    matches = exact or [info for info in known if info.session_id.startswith(ref)]
    ids = sorted({info.session_id for info in matches})
    if not ids:
        raise SessionError(f"unknown session {ref!r}")
    if len(ids) > 1:
        raise SessionError(f"ambiguous session {ref!r}: matches {', '.join(ids)}")
    # The same id under two machines: this machine's own copy is the one meant.
    own = [info for info in matches if info.machine == ws.machine]
    return (own or matches)[0]


# --- handoff ----------------------------------------------------------------


def _turns(path: Path) -> tuple[list[tuple[str, str]], str]:
    """The conversation as (role, text) turns, consecutive lines of one role
    joined, and the last thing the assistant said."""
    turns: list[tuple[str, str]] = []
    final = ""
    if not path.is_file():
        return turns, final
    for record in _records(path, 0, path.stat().st_size):
        role, text = _str(record, "type"), _text_of(record).strip()
        if role not in _SPEAKERS or not text:
            continue
        if role == "assistant":
            final = text
        if turns and turns[-1][0] == role:
            turns[-1] = (role, f"{turns[-1][1]}\n\n{text}")
        else:
            turns.append((role, text))
    return turns, final


def _clip(text: str) -> str:
    return text if len(text) <= _TURN_CHARS else text[: _TURN_CHARS - 1] + "…"


def brief(ws: Workspace, session_id: str) -> str:
    """A markdown handoff for a session, rendered without a model: the facts,
    the last turns of the conversation (text only), and where it stopped."""
    info = _pick(ws, session_id)
    sidecar = _read_json(info.path.with_suffix(".json"))
    git = sidecar.get("git")
    head = _str(git, "head")
    where = "/".join(part for part in (info.repo or "(workspace)", info.rel) if part)
    turns, final = _turns(info.path)
    shown = turns[-_BRIEF_TURNS:]
    lines = [
        f"# Session handoff: {info.session_id}",
        "",
        f"- Machine: {info.machine}",
        f"- Location: {where}",
        f"- Git: {_str(git, 'branch')} @ {head[:8]}" if head else "- Git: none",
        f"- Started: {_str(sidecar, 'started_at')}",
        f"- Updated: {info.updated_at}",
        f"- Ended: {'yes' if info.ended else 'no'}",
        "",
        "## Conversation",
        "",
    ]
    if len(shown) < len(turns):
        lines += [f"_The last {len(shown)} of {len(turns)} turns._", ""]
    for role, text in shown:
        lines += [f"**{_SPEAKERS[role]}:** {_clip(text)}", ""]
    lines += ["## Where it stopped", "", final or "_No assistant reply was captured._"]
    return "\n".join(lines) + "\n"
