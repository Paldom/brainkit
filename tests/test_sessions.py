"""Sessions: capture into the workspace, listing and handoffs.

Every test runs against a fake Claude Code store in ``tmp_path``; none reads
``~/.claude`` and none starts ``claude``.
"""

from __future__ import annotations

import fcntl
import json
import os
import re
import shutil
import subprocess
from collections.abc import Sequence
from pathlib import Path
from typing import Any

import pytest

from brainkit import sessions
from brainkit import workspace as wsp
from brainkit.sessions import SessionError
from brainkit.workspace import Workspace

SID = "11111111-1111-4111-8111-111111111111"
SID2 = "22222222-2222-4222-8222-222222222222"
SID3 = "33333333-3333-4333-8333-333333333333"
OLD = "2025-03-01T08:00:00.000Z"
LATER = "2025-03-02T09:30:00.000Z"
HEAD = "0123456789abcdef0123456789abcdef01234567"


def user(text: str, stamp: str = OLD, **extra: object) -> str:
    line = {
        "type": "user",
        "sessionId": SID,
        "cwd": "/somewhere",
        "version": "2.1.322",
        "timestamp": stamp,
        "message": {"role": "user", "content": [{"type": "text", "text": text}]},
    }
    return json.dumps({**line, **extra})


def assistant(text: str, stamp: str = OLD, **extra: object) -> str:
    """An assistant line the way Claude Code writes one: thinking, text and a
    tool call side by side."""
    content = [
        {"type": "thinking", "thinking": "SECRET-THOUGHT"},
        {"type": "text", "text": text},
        {"type": "tool_use", "id": "t1", "name": "Bash", "input": {"c": "SECRET-CALL"}},
    ]
    line = {
        "type": "assistant",
        "sessionId": SID,
        "version": "2.1.322",
        "timestamp": stamp,
        "message": {"role": "assistant", "content": content},
    }
    return json.dumps({**line, **extra})


def tool_result() -> str:
    block = {"type": "tool_result", "tool_use_id": "t1", "content": "SECRET-RESULT"}
    return json.dumps(
        {"type": "user", "timestamp": OLD, "message": {"content": [block]}}
    )


def jsonl(lines: Sequence[str]) -> bytes:
    return "".join(f"{line}\n" for line in lines).encode()


def write(
    projects: Path, cwd: Path, lines: Sequence[str], sid: str = SID, tail: str = ""
) -> Path:
    """A transcript where Claude Code would keep it for a session in ``cwd``."""
    path = projects / sessions.project_slug(cwd) / f"{sid}.jsonl"
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(jsonl(lines) + tail.encode())
    return path


def add(transcript: Path, *lines: str) -> int:
    data = jsonl(lines)
    with transcript.open("ab") as handle:
        handle.write(data)
    return len(data)


def no_git(argv: Sequence[str]) -> subprocess.CompletedProcess[str]:
    return subprocess.CompletedProcess(list(argv), 128, "", "fatal: not a repository")


def fake_git(branch: str, head: str, status: str = "") -> sessions.Run:
    answers = {
        "rev-parse --abbrev-ref HEAD": branch,
        "rev-parse HEAD": head,
        "status --porcelain": status,
    }

    def run(argv: Sequence[str]) -> subprocess.CompletedProcess[str]:
        assert list(argv[:2]) == ["git", "-C"]
        out = answers[" ".join(argv[3:])] + "\n"
        return subprocess.CompletedProcess(list(argv), 0, out, "")

    return run


def git(cwd: Path, *args: str) -> str:
    identity = ["-c", "user.name=t", "-c", "user.email=t@example.com"]
    done = subprocess.run(
        ["git", "-C", str(cwd), *identity, *args],
        capture_output=True,
        text=True,
        check=True,
    )
    return done.stdout.strip()


def grab(
    ws: Workspace,
    transcript: Path,
    *,
    cwd: Path | None = None,
    sid: str = SID,
    event: str = "",
    reason: str = "",
    run: sessions.Run = no_git,
) -> sessions.Captured:
    done = sessions.capture(
        ws, sid, transcript, cwd or ws.root, event=event, reason=reason, run=run
    )
    assert done is not None
    return done


def store(ws: Workspace, machine: str = "testbox") -> Path:
    return ws.sessions / machine / "claude-code"


def sidecar(ws: Workspace, sid: str = SID, machine: str = "testbox") -> dict[str, Any]:
    text = (store(ws, machine) / f"{sid}.json").read_text(encoding="utf-8")
    loaded: dict[str, Any] = json.loads(text)
    return loaded


def map_repos(ws: Workspace, **repos: Path) -> Workspace:
    text = "".join(f'[repos.{name}]\npath = "{path}"\n' for name, path in repos.items())
    (ws.local / "local.toml").write_text(text, encoding="utf-8")
    return wsp.load(ws.root)


def planted(
    ws: Workspace,
    sid: str,
    *,
    machine: str = "mini",
    transcript: str | None = "{}\n",
    **fields: object,
) -> Path:
    """A session as sync delivers it from another machine: files, nothing else."""
    directory = store(ws, machine)
    directory.mkdir(parents=True, exist_ok=True)
    record = {"schema": sessions.SIDECAR_SCHEMA, **fields}
    (directory / f"{sid}.json").write_text(json.dumps(record), encoding="utf-8")
    if transcript is not None:
        (directory / f"{sid}.jsonl").write_text(transcript, encoding="utf-8")
    return directory / f"{sid}.jsonl"


def captured_elsewhere(
    ws: Workspace,
    projects: Path,
    monkeypatch: pytest.MonkeyPatch,
    lines: Sequence[str],
    *,
    cwd: Path | None = None,
    event: str = "",
    run: sessions.Run = no_git,
) -> Path:
    """Capture SID as the machine ``other``, then be ``testbox`` again holding
    only what sync carries: the ``sessions/other/`` tree."""
    monkeypatch.setenv("BRAINKIT_MACHINE", "other")
    other = wsp.load(ws.root)
    transcript = write(projects, cwd or ws.root, lines)
    done = grab(other, transcript, cwd=cwd, event=event, run=run)
    shutil.rmtree(projects)  # the other machine's ~/.claude is not here
    (ws.local / "claude-projects.json").unlink()  # nor is its local state
    monkeypatch.setenv("BRAINKIT_MACHINE", "testbox")
    return done.path


@pytest.fixture(autouse=True)
def projects(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    """A fake Claude Code store; the developer's ``~/.claude`` is never read."""
    monkeypatch.setenv("CLAUDE_CONFIG_DIR", str(tmp_path / "claude"))
    monkeypatch.delenv("BRAINKIT_JOB", raising=False)
    # Real git, where a test uses it, sees these directories and nothing above.
    monkeypatch.setenv("GIT_CEILING_DIRECTORIES", str(tmp_path))
    monkeypatch.setenv("GIT_CONFIG_GLOBAL", os.devnull)
    monkeypatch.setenv("GIT_CONFIG_NOSYSTEM", "1")
    return tmp_path / "claude" / "projects"


@pytest.fixture
def ws(tmp_path: Path) -> Workspace:
    return wsp.init(tmp_path / "ws")[0]


@pytest.fixture
def repo(tmp_path: Path) -> Path:
    """A real git repository with one commit on ``main``."""
    path = tmp_path / "api"
    (path / "src").mkdir(parents=True)
    git(path, "init", "-q", "-b", "main")
    (path / "src" / "app.py").write_text("print('a')\n", encoding="utf-8")
    git(path, "add", ".")
    git(path, "commit", "-q", "-m", "first")
    return path


# --- where things live ------------------------------------------------------


def test_project_slug_replaces_every_non_alphanumeric_of_the_real_path(
    tmp_path: Path,
) -> None:
    real = tmp_path / "My Proj" / ".local" / "x_y"
    real.mkdir(parents=True)
    link = tmp_path / "link"
    link.symlink_to(real)
    slug = sessions.project_slug(link)
    assert slug == sessions.project_slug(real)
    assert slug.endswith("-My-Proj--local-x-y")
    assert re.fullmatch(r"[A-Za-z0-9-]+", slug)


def test_claude_projects_follows_the_environment(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    assert sessions.claude_projects() == tmp_path / "claude" / "projects"
    monkeypatch.delenv("CLAUDE_CONFIG_DIR")
    monkeypatch.setenv("HOME", str(tmp_path / "home"))
    assert sessions.claude_projects() == tmp_path / "home" / ".claude" / "projects"


def test_locate_inside_a_workspace(ws: Workspace) -> None:
    deep = ws.bundle / "notes"
    deep.mkdir(parents=True, exist_ok=True)
    at_root = sessions.locate(ws.root)
    assert at_root is not None
    assert (at_root.ws.root, at_root.repo, at_root.rel) == (ws.root, "", "")
    below = sessions.locate(deep)
    assert below is not None
    assert (below.repo, below.rel) == ("", "brain/notes")


def test_locate_in_a_mapped_repo_prefers_the_innermost(
    ws: Workspace, tmp_path: Path
) -> None:
    outer = tmp_path / "mono"
    inner = outer / "packages" / "api"
    (inner / "src").mkdir(parents=True)
    map_repos(ws, mono=outer, api=inner, again=outer)

    def where(cwd: Path) -> tuple[str, str]:
        found = sessions.locate(cwd)
        assert found is not None and found.ws.root == ws.root
        return found.repo, found.rel

    assert where(inner / "src") == ("api", "src")
    assert where(inner) == ("api", "")
    assert where(outer / "docs") == ("mono", "docs")  # need not exist
    assert sessions.locate(tmp_path / "elsewhere") is None


def test_locate_skips_workspaces_that_do_not_load(
    ws: Workspace, tmp_path: Path
) -> None:
    code = tmp_path / "code"
    code.mkdir()
    map_repos(ws, code=code)
    wsp.register("aaa-gone", tmp_path / "gone")
    broken = tmp_path / "broken"
    broken.mkdir()
    (broken / "brainkit.toml").write_text("not = = toml\n", encoding="utf-8")
    wsp.register("aab-broken", broken)
    found = sessions.locate(code)
    assert found is not None and found.repo == "code"
    # Inside a workspace whose profile cannot be read: nobody claims it.
    assert sessions.locate(broken) is None


# --- capture ----------------------------------------------------------------


def test_capture_copies_complete_lines_and_describes_the_session(
    ws: Workspace, projects: Path
) -> None:
    lines = [user("  Fix the\n  login   bug  "), assistant("On it.")]
    transcript = write(projects, ws.root, lines, tail='{"type":"user","mess')
    done = grab(ws, transcript, event="Stop")
    complete = jsonl(lines)
    assert done == sessions.Captured(
        SID, store(ws) / f"{SID}.jsonl", len(complete), False
    )
    assert done.path.read_bytes() == complete  # the unfinished line stays behind
    assert sidecar(ws) == {
        "schema": "brainkit.session/1",
        "session_id": SID,
        "agent": "claude-code",
        "machine": "testbox",
        "cwd": str(ws.root),
        "repo": "",
        "rel": "",
        "project_dir": transcript.parent.name,
        "git": {"branch": "", "head": "", "dirty": False},
        "claude_version": "2.1.322",
        "first_prompt": "Fix the login bug",
        "started_at": OLD,
        "updated_at": OLD,
        "bytes": len(complete),
        "generation": 1,
        "ended": False,
        "forked_from": "",
    }
    remembered = json.loads((ws.local / "claude-projects.json").read_text("utf-8"))
    assert remembered == {str(ws.root): transcript.parent.name}
    assert not list(ws.root.rglob(".*.tmp-*"))


@pytest.mark.parametrize("content", [None, "", '{"type":"user"'])
def test_capture_with_no_complete_line_does_nothing(
    ws: Workspace, projects: Path, content: str | None
) -> None:
    transcript = projects / "p" / f"{SID}.jsonl"
    if content is not None:  # None: the hook fired before the file was written
        transcript.parent.mkdir(parents=True)
        transcript.write_text(content, encoding="utf-8")
    assert sessions.capture(ws, SID, transcript, ws.root, run=no_git) is None
    assert not ws.sessions.exists()


def test_capture_appends_only_what_is_new(ws: Workspace, projects: Path) -> None:
    transcript = write(projects, ws.root, [user("hello"), assistant("hi")])
    grab(ws, transcript)
    added = add(
        transcript,
        user("second question", LATER),
        assistant("second answer", LATER, version="2.2.0"),
    )
    done = grab(ws, transcript)
    assert (done.appended, done.sealed) == (added, False)
    assert done.path.read_bytes() == transcript.read_bytes()
    record = sidecar(ws)
    assert record["first_prompt"] == "hello"
    assert (record["started_at"], record["updated_at"]) == (OLD, LATER)
    assert record["claude_version"] == "2.2.0"
    assert record["bytes"] == transcript.stat().st_size
    assert record["generation"] == 1
    assert grab(ws, transcript).appended == 0
    assert sidecar(ws) == record  # nothing new, nothing changed


def test_an_interrupted_copy_is_finished_by_the_next_capture(
    ws: Workspace, projects: Path
) -> None:
    transcript = write(projects, ws.root, [user("hello"), assistant("hi")])
    done = grab(ws, transcript)
    whole = done.path.read_bytes()
    done.path.write_bytes(whole[:-17])  # cut mid-line, as a crash would
    again = grab(ws, transcript)
    assert (again.appended, again.sealed) == (17, False)
    assert again.path.read_bytes() == whole
    assert sidecar(ws)["first_prompt"] == "hello"


def test_lines_copied_by_a_capture_that_died_before_its_sidecar_are_still_read(
    ws: Workspace, projects: Path
) -> None:
    opening = json.dumps({"type": "mode", "timestamp": OLD})  # no prompt yet
    transcript = write(projects, ws.root, [opening])
    done = grab(ws, transcript)
    assert sidecar(ws)["first_prompt"] == ""
    added = add(transcript, user("the first prompt", LATER))
    with done.path.open("ab") as handle:  # appended, then killed
        handle.write(transcript.read_bytes()[-added:])
    assert grab(ws, transcript).appended == 0
    record = sidecar(ws)
    assert (record["first_prompt"], record["updated_at"]) == ("the first prompt", LATER)
    assert (record["started_at"], record["bytes"]) == (OLD, transcript.stat().st_size)


def test_a_rewritten_source_seals_the_old_copy_instead_of_overwriting(
    ws: Workspace, projects: Path
) -> None:
    transcript = write(projects, ws.root, [user("one"), assistant("first answer")])
    first = transcript.read_bytes()
    grab(ws, transcript)
    write(projects, ws.root, [user("rewritten", LATER), assistant("a"), user("b")])
    second = transcript.read_bytes()
    done = grab(ws, transcript)
    assert (done.appended, done.sealed) == (len(second), True)
    assert (store(ws) / f"{SID}.gen1.jsonl").read_bytes() == first
    assert done.path.read_bytes() == second
    record = sidecar(ws)
    assert record["generation"] == 2
    assert (record["first_prompt"], record["started_at"]) == ("rewritten", LATER)
    # Cut back to its own first line: shorter than the copy is a rewrite too.
    write(projects, ws.root, [user("rewritten", LATER)])
    assert grab(ws, transcript).sealed
    assert (store(ws) / f"{SID}.gen2.jsonl").read_bytes() == second
    assert (store(ws) / f"{SID}.gen1.jsonl").read_bytes() == first
    assert sidecar(ws)["generation"] == 3
    # Generations are kept, but they are not sessions.
    assert [info.session_id for info in sessions.list_sessions(ws)] == [SID]


def test_sealing_never_overwrites_an_earlier_generation(
    ws: Workspace, projects: Path
) -> None:
    transcript = write(projects, ws.root, [user("one")])
    done = grab(ws, transcript)
    aside = store(ws) / f"{SID}.gen1.jsonl"
    aside.write_text("an older generation\n", encoding="utf-8")
    done.path.with_suffix(".json").unlink()  # the sidecar, and its count, are lost
    write(projects, ws.root, [user("two")])
    assert grab(ws, transcript).sealed
    assert aside.read_text(encoding="utf-8") == "an older generation\n"
    assert (store(ws) / f"{SID}.gen2.jsonl").read_bytes() == jsonl([user("one")])
    assert sidecar(ws)["generation"] == 3


def test_ended_follows_session_end_and_later_activity(
    ws: Workspace, projects: Path
) -> None:
    transcript = write(projects, ws.root, [user("hello")])
    grab(ws, transcript, event="Stop")
    assert sidecar(ws)["ended"] is False
    grab(ws, transcript, event="SessionEnd", reason="logout")
    assert sidecar(ws)["ended"] is True
    grab(ws, transcript, event="sweep")  # nothing new: it is still ended
    assert sidecar(ws)["ended"] is True
    add(transcript, assistant("back again"))
    grab(ws, transcript, event="Stop")
    assert sidecar(ws)["ended"] is False
    grab(ws, transcript, event="SessionEnd", reason="resume")
    assert sidecar(ws)["ended"] is False


def test_capture_mirrors_the_side_folder_and_never_deletes(
    ws: Workspace, projects: Path
) -> None:
    transcript = write(projects, ws.root, [user("hello")])
    side = transcript.parent / SID
    (side / "tool-results").mkdir(parents=True)
    (side / "subagents").mkdir()
    (side / "tool-results" / "a.txt").write_text("alpha", encoding="utf-8")
    (side / "subagents" / "agent-1.jsonl").write_text("{}\n", encoding="utf-8")
    (side / "link.txt").symlink_to(transcript)
    mirror = grab(ws, transcript).path.with_suffix("")
    assert (mirror / "tool-results" / "a.txt").read_text("utf-8") == "alpha"
    assert (mirror / "subagents" / "agent-1.jsonl").read_text("utf-8") == "{}\n"
    assert not (mirror / "link.txt").exists()

    (mirror / "kept.txt").write_text("gone from the source", encoding="utf-8")
    (side / "tool-results" / "a.txt").write_text("ALPHA", encoding="utf-8")
    (side / "tool-results" / "b.txt").write_text("beta", encoding="utf-8")
    (side / "subagents" / "agent-1.jsonl").write_text("{}\n{}\n", encoding="utf-8")
    grab(ws, transcript)
    assert (mirror / "tool-results" / "a.txt").read_text(
        "utf-8"
    ) == "alpha"  # same size
    assert (mirror / "tool-results" / "b.txt").read_text("utf-8") == "beta"
    assert (mirror / "subagents" / "agent-1.jsonl").read_text("utf-8") == "{}\n{}\n"
    assert (mirror / "kept.txt").read_text("utf-8") == "gone from the source"


def test_capture_records_the_git_state_of_a_real_repository(
    ws: Workspace, projects: Path, repo: Path
) -> None:
    ws = map_repos(ws, api=repo)
    transcript = write(projects, repo / "src", [user("hello")])
    sessions.capture(ws, SID, transcript, repo / "src")  # the default run: real git
    record = sidecar(ws)
    assert (record["repo"], record["rel"]) == ("api", "src")
    assert record["cwd"] == str(repo / "src")
    head = git(repo, "rev-parse", "HEAD")
    assert record["git"] == {"branch": "main", "head": head, "dirty": False}
    (repo / "src" / "app.py").write_text("print('b')\n", encoding="utf-8")
    sessions.capture(ws, SID, transcript, repo / "src")
    assert sidecar(ws)["git"] == {"branch": "main", "head": head, "dirty": True}


def test_git_state_is_empty_outside_a_repository_or_without_git(
    ws: Workspace, projects: Path
) -> None:
    transcript = write(projects, ws.root, [user("hello")])
    nothing = {"branch": "", "head": "", "dirty": False}
    sessions.capture(ws, SID, transcript, ws.root)  # real git: not a repository
    assert sidecar(ws)["git"] == nothing

    def missing(argv: Sequence[str]) -> subprocess.CompletedProcess[str]:
        raise FileNotFoundError("git")

    grab(ws, transcript, run=missing)
    assert sidecar(ws)["git"] == nothing

    calls: list[list[str]] = []
    answer = fake_git("feature/x", HEAD, " M file.py")

    def recording(argv: Sequence[str]) -> subprocess.CompletedProcess[str]:
        calls.append(list(argv))
        return answer(argv)

    grab(ws, transcript, run=recording)
    assert sidecar(ws)["git"] == {"branch": "feature/x", "head": HEAD, "dirty": True}
    assert calls == [
        ["git", "-C", str(ws.root), "rev-parse", "--abbrev-ref", "HEAD"],
        ["git", "-C", str(ws.root), "rev-parse", "HEAD"],
        ["git", "-C", str(ws.root), "status", "--porcelain"],
    ]


def test_capture_refuses_a_bad_id_and_an_unmapped_directory(
    ws: Workspace, projects: Path, tmp_path: Path
) -> None:
    transcript = write(projects, ws.root, [user("hello")])
    for bad in ("", "../escape", "a/b", ".hidden", f"{SID}.gen1"):
        with pytest.raises(SessionError, match="invalid session id"):
            sessions.capture(ws, bad, transcript, ws.root, run=no_git)
    with pytest.raises(SessionError, match="is not inside the workspace 'ws'"):
        sessions.capture(ws, SID, transcript, tmp_path / "elsewhere", run=no_git)
    assert not ws.sessions.exists()


def test_capture_holds_the_session_lock_while_it_works(
    ws: Workspace, projects: Path
) -> None:
    transcript = write(projects, ws.root, [user("hello")])
    lock = ws.local / "locks" / f"session-{SID}.lock"
    probes: list[str] = []

    def probing(argv: Sequence[str]) -> subprocess.CompletedProcess[str]:
        with lock.open("a") as other, pytest.raises(BlockingIOError):
            fcntl.flock(other, fcntl.LOCK_EX | fcntl.LOCK_NB)
        probes.append("held")
        return no_git(argv)

    grab(ws, transcript, run=probing)
    assert probes == ["held"]
    with lock.open("a") as other:  # and released afterwards
        fcntl.flock(other, fcntl.LOCK_EX | fcntl.LOCK_NB)


def test_a_lost_sidecar_is_rebuilt_from_the_whole_copy(
    ws: Workspace, projects: Path
) -> None:
    transcript = write(projects, ws.root, [user("the first prompt"), assistant("ok")])
    done = grab(ws, transcript)
    done.path.with_suffix(".json").write_text("{ not json", encoding="utf-8")
    add(transcript, user("later", LATER))
    assert not grab(ws, transcript).sealed
    record = sidecar(ws)
    assert record["first_prompt"] == "the first prompt"
    assert (record["started_at"], record["updated_at"]) == (OLD, LATER)


def test_odd_lines_are_skipped_and_chunking_changes_nothing(
    ws: Workspace, projects: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(sessions, "_CHUNK", 7)
    odd_blocks = [
        "bare",
        {"type": "tool_result", "content": "RESULT"},
        {"type": "text", "text": 7},
    ]
    prompt = "the real prompt " + "x" * 300
    lines = [
        "not json at all",
        "[1, 2, 3]",
        "[" * 100_000,  # nests too deep to parse
        json.dumps({"type": "summary", "summary": "no message"}),
        json.dumps({"type": "user", "message": "not a table", "timestamp": 5}),
        json.dumps({"type": "user", "message": {"content": 42}}),
        json.dumps({"type": "user", "message": {"content": odd_blocks}}),
        user(prompt, version=3),
        assistant("answer", LATER),
    ]
    transcript = projects / "p" / f"{SID}.jsonl"
    transcript.parent.mkdir(parents=True)
    transcript.write_bytes(b"\xff\xfe not text\n" + jsonl(lines) + b"partial")
    done = grab(ws, transcript)
    assert done.path.read_bytes() == transcript.read_bytes()[: -len(b"partial")]
    record = sidecar(ws)
    assert record["first_prompt"] == prompt[:200]
    assert (record["started_at"], record["updated_at"]) == (OLD, LATER)
    assert record["claude_version"] == "2.1.322"
    added = add(transcript, " line", assistant("more"))
    again = grab(ws, transcript)
    assert (again.appended, again.sealed) == (len(b"partial") + added, False)
    assert again.path.read_bytes() == transcript.read_bytes()


def payload(transcript: Path, cwd: Path, **extra: object) -> dict[str, object]:
    return {
        "session_id": SID,
        "transcript_path": str(transcript),
        "cwd": str(cwd),
        "hook_event_name": "Stop",
        **extra,
    }


def test_capture_hook_captures_into_the_workspace_the_cwd_maps_to(
    ws: Workspace, projects: Path, tmp_path: Path
) -> None:
    code = tmp_path / "code"
    (code / "pkg").mkdir(parents=True)
    map_repos(ws, code=code)
    transcript = write(projects, code / "pkg", [user("hello")])
    ending = payload(
        transcript, code / "pkg", hook_event_name="SessionEnd", reason="logout"
    )
    done = sessions.capture_hook(ending, run=no_git)
    assert done is not None and done.path == store(ws) / f"{SID}.jsonl"
    record = sidecar(ws)
    assert (record["repo"], record["rel"], record["ended"]) == ("code", "pkg", True)
    assert record["cwd"] == str(code / "pkg")


def test_capture_hook_does_nothing_when_it_should_not_capture(
    ws: Workspace, projects: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    transcript = write(projects, ws.root, [user("hello")])
    good = payload(transcript, ws.root)
    for key in ("session_id", "transcript_path", "cwd"):
        without = {name: value for name, value in good.items() if name != key}
        assert sessions.capture_hook(without, run=no_git) is None
        assert sessions.capture_hook({**good, key: ""}, run=no_git) is None
        assert sessions.capture_hook({**good, key: 7}, run=no_git) is None
    outside = payload(transcript, tmp_path / "elsewhere")
    assert sessions.capture_hook(outside, run=no_git) is None
    monkeypatch.setenv("BRAINKIT_JOB", "dream")  # an agent job's own session
    assert sessions.capture_hook(good, run=no_git) is None
    monkeypatch.delenv("BRAINKIT_JOB")
    local = ws.local / "local.toml"
    local.write_text("[sessions]\ncapture = false\n", encoding="utf-8")
    assert sessions.capture_hook(good, run=no_git) is None
    assert not ws.sessions.exists()
    local.unlink()
    assert sessions.capture_hook(good, run=no_git) is not None


# --- sweep ------------------------------------------------------------------


def test_sweep_captures_what_the_hooks_missed(
    ws: Workspace, projects: Path, tmp_path: Path
) -> None:
    code = tmp_path / "code"
    code.mkdir()
    ws = map_repos(ws, code=code, unopened=tmp_path / "never-opened")
    at_root = write(projects, ws.root, [user("in the workspace")])
    in_repo = write(projects, code, [user("in the repo")], sid=SID2)
    write(projects, code, [], sid=SID3)  # empty: nothing to capture yet
    (in_repo.parent / "not a session!.jsonl").write_text("{}\n", encoding="utf-8")
    (in_repo.parent / "memory").mkdir()
    found = sessions.sweep(ws, run=no_git)
    assert [(done.session_id, done.appended) for done in found] == [
        (SID, at_root.stat().st_size),
        (SID2, in_repo.stat().st_size),
    ]
    record = sidecar(ws, SID2)
    assert (record["repo"], record["rel"], record["cwd"]) == ("code", "", str(code))
    assert sorted(path.name for path in store(ws).glob("*.jsonl")) == [
        f"{SID}.jsonl",
        f"{SID2}.jsonl",
    ]
    assert sessions.sweep(ws, run=no_git) == []  # same sizes: nothing to do
    added = add(in_repo, assistant("more"))
    again = sessions.sweep(ws, run=no_git)
    assert [(done.session_id, done.appended) for done in again] == [(SID2, added)]


def test_sweep_uses_the_project_directory_it_saw_before(
    ws: Workspace, projects: Path, tmp_path: Path
) -> None:
    sub = tmp_path / "code" / "sub"
    sub.mkdir(parents=True)
    ws = map_repos(ws, code=tmp_path / "code")
    odd = projects / "custom-project-name" / f"{SID}.jsonl"
    odd.parent.mkdir(parents=True)
    odd.write_bytes(jsonl([user("hello")]))
    grab(ws, odd, cwd=sub)  # a hook saw this pairing once
    odd.with_name(f"{SID2}.jsonl").write_bytes(jsonl([user("another")]))
    found = sessions.sweep(ws, run=no_git)
    assert [done.session_id for done in found] == [SID2]
    record = sidecar(ws, SID2)
    assert (record["rel"], record["project_dir"]) == ("sub", "custom-project-name")
    # A remembered directory that no longer maps into the workspace is left alone.
    (ws.local / "local.toml").unlink()
    odd.with_name(f"{SID3}.jsonl").write_bytes(jsonl([user("unmapped now")]))
    assert sessions.sweep(wsp.load(ws.root), run=no_git) == []


def test_sweep_does_nothing_when_capture_is_off(ws: Workspace, projects: Path) -> None:
    write(projects, ws.root, [user("hello")])
    (ws.local / "local.toml").write_text(
        "[sessions]\ncapture = false\n", encoding="utf-8"
    )
    assert sessions.sweep(wsp.load(ws.root), run=no_git) == []
    assert not ws.sessions.exists()


def test_sweep_leaves_a_copy_of_anothers_session_alone(
    ws: Workspace, projects: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    theirs = captured_elsewhere(
        ws, projects, monkeypatch, [user("over there"), assistant("ok")]
    )
    # As an older brainkit left it, when it resumed their session here.
    local = projects / sessions.project_slug(ws.root) / theirs.name
    local.parent.mkdir(parents=True)
    shutil.copyfile(theirs, local)
    assert sessions.sweep(ws, run=no_git) == []  # it is theirs, not ours
    assert not (store(ws) / f"{SID}.jsonl").exists()
    # Continued here by hand under the same id, it now holds something of ours.
    add(local, user("continued here"))
    found = sessions.sweep(ws, run=no_git)
    assert [done.session_id for done in found] == [SID]
    assert found[0].path.read_bytes() == local.read_bytes()
    # ...and from then on this machine's own copy is the one the id means.
    assert sessions._pick(ws, SID).path == store(ws) / f"{SID}.jsonl"


def test_sweep_ignores_a_remembered_directory_that_is_not_a_name(
    ws: Workspace, projects: Path
) -> None:
    write(projects, ws.root, [user("hello")])
    (ws.local / "claude-projects.json").write_text(
        json.dumps({str(ws.root): 5}), encoding="utf-8"
    )
    assert [done.session_id for done in sessions.sweep(ws, run=no_git)] == [SID]


# --- listing ----------------------------------------------------------------


def test_list_sessions_reads_every_machine_newest_first(
    ws: Workspace, projects: Path, tmp_path: Path
) -> None:
    grab(ws, write(projects, ws.root, [user("mine", "2025-03-02T08:00:00.000Z")]))
    path = planted(
        ws,
        SID2,
        updated_at="2025-03-02T08:00:01+00:00",
        repo="api",
        rel="src",
        cwd="/Users/x/api/src",
        first_prompt="theirs",
        ended=True,
        bytes=12,
        forked_from=SID,
    )
    planted(ws, SID3, updated_at="2025-03-01T23:00:00", bytes="many")  # no zone
    planted(ws, "undated", updated_at="not a time")
    planted(ws, ".hidden")
    (store(ws, "mini") / "broken.json").write_text("{ nope", encoding="utf-8")
    (store(ws, "mini") / "a-list.json").write_text("[]", encoding="utf-8")
    (store(ws, "mini") / "future.json").write_text(
        json.dumps({"schema": "brainkit.session/2"}), encoding="utf-8"
    )
    found = sessions.list_sessions(ws)
    assert [(info.session_id, info.machine) for info in found] == [
        (SID2, "mini"),
        (SID, "testbox"),
        (SID3, "mini"),
        ("undated", "mini"),
    ]
    assert found[0] == sessions.SessionInfo(
        session_id=SID2,
        machine="mini",
        repo="api",
        rel="src",
        cwd="/Users/x/api/src",
        first_prompt="theirs",
        updated_at="2025-03-02T08:00:01+00:00",
        ended=True,
        bytes=12,
        forked_from=SID,
        path=path,
    )
    assert (found[1].first_prompt, found[1].path) == (
        "mine",
        store(ws) / f"{SID}.jsonl",
    )
    assert (found[2].bytes, found[2].ended, found[2].repo) == (0, False, "")
    assert sessions.list_sessions(wsp.init(tmp_path / "empty")[0]) == []


# --- picking one ------------------------------------------------------------


def test_a_session_is_picked_by_id_prefix_or_latest(
    ws: Workspace, projects: Path
) -> None:
    with pytest.raises(SessionError, match="no sessions have been captured"):
        sessions._pick(ws, "")
    older, newer = "aaaa1111-0000", "aaaa2222-0000"
    grab(ws, write(projects, ws.root, [user("older", OLD)], sid=older), sid=older)
    grab(ws, write(projects, ws.root, [user("newer", LATER)], sid=newer), sid=newer)
    assert sessions._pick(ws, "").session_id == newer
    assert sessions._pick(ws, "aaaa1").session_id == older
    assert sessions._pick(ws, older).session_id == older
    with pytest.raises(SessionError, match=f"ambiguous session 'aaaa': .*{newer}"):
        sessions._pick(ws, "aaaa")
    with pytest.raises(SessionError, match="unknown session 'zzz'"):
        sessions._pick(ws, "zzz")
    grab(ws, write(projects, ws.root, [user("exact")], sid="aaaa"), sid="aaaa")
    assert sessions._pick(ws, "aaaa").session_id == "aaaa"


def test_the_latest_session_is_one_that_has_a_transcript(ws: Workspace) -> None:
    planted(ws, SID2, transcript=None, updated_at=LATER)  # a sidecar ahead of its file
    with pytest.raises(SessionError, match="no sessions have been captured"):
        sessions._pick(ws, "")
    planted(ws, SID, updated_at=OLD)
    assert sessions._pick(ws, "").session_id == SID


def test_this_machines_copy_of_a_shared_id_is_the_one_picked(
    ws: Workspace, projects: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    captured_elsewhere(ws, projects, monkeypatch, [user("hello", LATER)])
    grab(ws, write(projects, ws.root, [user("hello", OLD)]))  # ours, and older
    info = sessions._pick(ws, SID)
    assert (info.machine, info.path) == ("testbox", store(ws) / f"{SID}.jsonl")


def test_a_fork_keeps_its_lineage_when_it_is_captured(
    ws: Workspace, projects: Path
) -> None:
    # The sidecar an older brainkit wrote when it forked another machine's session.
    planted(ws, SID2, machine="testbox", transcript=None, forked_from=SID, bytes=0)
    grab(ws, write(projects, ws.root, [user("carry on")], sid=SID2), sid=SID2)
    assert sidecar(ws, SID2)["forked_from"] == SID
    listed = {info.session_id: info for info in sessions.list_sessions(ws)}
    assert (listed[SID2].forked_from, listed[SID2].machine) == (SID, "testbox")


# --- handoff ----------------------------------------------------------------


def test_brief_renders_the_conversation_as_text_only(
    ws: Workspace, projects: Path
) -> None:
    system = {"type": "system", "message": {"content": "SECRET-SYSTEM"}}
    typed = {"type": "user", "message": {"role": "user", "content": " ship it \n"}}
    lines = [
        user("Fix the login bug"),
        assistant("Looking."),
        tool_result(),
        json.dumps(system),
        assistant("Found it."),
        json.dumps(typed),
        assistant("Shipped."),
    ]
    transcript = write(projects, ws.root, lines)
    grab(ws, transcript, event="SessionEnd", run=fake_git("main", HEAD))
    assert sessions.brief(ws, SID[:8]) == (
        f"# Session handoff: {SID}\n"
        "\n"
        "- Machine: testbox\n"
        "- Location: (workspace)\n"
        "- Git: main @ 01234567\n"
        f"- Started: {OLD}\n"
        f"- Updated: {OLD}\n"
        "- Ended: yes\n"
        "\n"
        "## Conversation\n"
        "\n"
        "**You:** Fix the login bug\n"
        "\n"
        "**Assistant:** Looking.\n"
        "\n"
        "Found it.\n"
        "\n"
        "**You:** ship it\n"
        "\n"
        "**Assistant:** Shipped.\n"
        "\n"
        "## Where it stopped\n"
        "\n"
        "Shipped.\n"
    )


def test_brief_keeps_the_last_forty_turns_and_clips_long_ones(
    ws: Workspace, projects: Path
) -> None:
    lines: list[str] = []
    for number in range(25):
        lines += [user(f"question {number}"), assistant(f"answer {number}")]
    long_question, long_answer = "q " + "x" * 2000, "final " + "y" * 2000
    lines += [user(long_question), assistant(long_answer)]
    grab(ws, write(projects, ws.root, lines))
    text = sessions.brief(ws, SID)
    assert "_The last 40 of 52 turns._\n\n**You:** question 6\n" in text
    assert "answer 5\n" not in text
    assert text.count("**You:**") == text.count("**Assistant:**") == 20
    assert f"**You:** {long_question[:1199]}…\n" in text
    assert f"**Assistant:** {long_answer[:1199]}…\n" in text
    # Where it stopped is whole, whatever the turn above it was clipped to.
    assert text.endswith(f"## Where it stopped\n\n{long_answer}\n")
    assert "- Git: none\n- Started:" in text and "- Ended: no\n" in text


def test_brief_of_a_session_without_a_transcript_and_of_an_unknown_one(
    ws: Workspace,
) -> None:
    planted(ws, SID, transcript=None, repo="api", rel="src", started_at=OLD)
    text = sessions.brief(ws, SID)
    assert "- Machine: mini\n- Location: api/src\n- Git: none\n" in text
    assert text.endswith(
        "## Conversation\n\n## Where it stopped\n\n_No assistant reply was captured._\n"
    )
    with pytest.raises(SessionError, match="unknown session 'nope'"):
        sessions.brief(ws, "nope")


# --- review additions --------------------------------------------------------


def test_meta_lines_are_not_what_anyone_said(ws: Workspace, projects: Path) -> None:
    transcript = write(
        projects,
        ws.root,
        [
            user("INJECTED SKILL TEXT", isMeta=True),
            user("Plan the ledger migration"),
            assistant("Start with a dry run."),
        ],
    )
    grab(ws, transcript)
    assert sidecar(ws)["first_prompt"] == "Plan the ledger migration"
    text = sessions.brief(ws, SID)
    assert "INJECTED SKILL TEXT" not in text
    assert "Plan the ledger migration" in text


def test_sweep_survives_an_unreadable_transcript(
    ws: Workspace, projects: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    write(projects, ws.root, [user("first")], sid=SID)
    write(projects, ws.root, [user("second")], sid=SID2)
    real = sessions.capture

    def flaky(ws: Workspace, sid: str, *args: Any, **kwargs: Any) -> Any:
        if sid == SID:
            raise OSError("disk hiccup")
        return real(ws, sid, *args, **kwargs)

    monkeypatch.setattr(sessions, "capture", flaky)
    assert [done.session_id for done in sessions.sweep(ws)] == [SID2]


# --- Codex sessions ------------------------------------------------------------


def _codex_line(kind: str, payload: dict[str, object], stamp: str = OLD) -> str:
    return json.dumps({"timestamp": stamp, "type": kind, "payload": payload})


def _codex_said(role: str, text: str, stamp: str = OLD) -> str:
    block = "input_text" if role != "assistant" else "output_text"
    return _codex_line(
        "response_item",
        {"type": "message", "role": role, "content": [{"type": block, "text": text}]},
        stamp,
    )


def test_a_codex_session_run_in_the_workspace_is_captured_and_read(
    ws: Workspace, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from brainkit import statements

    home = tmp_path / "codex"
    monkeypatch.setenv("CODEX_HOME", str(home))
    day = home / "sessions" / "2026" / "12" / "14"
    day.mkdir(parents=True)
    said = "From now on, release notes are written in plain English."
    mine = day / f"rollout-2026-12-14T01-00-27-{SID}.jsonl"
    mine.write_text(
        "\n".join(
            [
                _codex_line("session_meta", {"id": SID, "cwd": str(ws.root)}),
                _codex_said("developer", "You are a coding agent. Always obey."),
                _codex_said("user", said),
                _codex_line("event_msg", {"type": "token_count"}),
                _codex_said("assistant", "Understood: plain English it is."),
            ]
        )
        + "\n"
    )
    # A session run somewhere else is not this workspace's.
    (day / f"rollout-2026-12-14T02-00-00-{SID2}.jsonl").write_text(
        _codex_line("session_meta", {"id": SID2, "cwd": str(tmp_path / "other")}) + "\n"
    )
    (day / "rollout-broken.jsonl").write_text("not json\n")
    (done,) = sessions.sweep(ws, run=no_git)
    assert done.session_id == SID and sidecar(ws)["agent"] == "codex"
    assert sessions.sweep(ws, run=no_git) == []  # (nothing new: not read again)
    # What was said is read like any session; what the harness put in is not.
    text = sessions.render(done.path)
    assert said in text and "plain English it is" in text
    assert "Always obey" not in text
    (one,) = statements.extract(done.path, SID, "testbox")
    assert one.text == said and one.cue == "from now on"
    # It grows: the next pass appends.
    with mine.open("a") as handle:
        handle.write(_codex_said("user", "Actually, in British English.") + "\n")
    (again,) = sessions.sweep(ws, run=no_git)
    assert again.appended > 0 and not again.sealed
