"""The workspace commands, end to end through ``main``."""

from __future__ import annotations

import io
import json
import sys
from pathlib import Path

import pytest
from test_brain import make_project

from brainkit import agentjob, bronze, jobs, sessions, sync, wscli
from brainkit import workspace as wsp
from brainkit.cli import main
from brainkit.workspace import Workspace

# A stand-in for an agent CLI: writes whatever $FAKE_AGENT_FILES (a JSON object
# of relative path -> text) says into the job folder it is started in.
_AGENT = """\
import json, os, pathlib, sys
for name, text in json.loads(os.environ.get("FAKE_AGENT_FILES", "{}")).items():
    path = pathlib.Path(name)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8")
sys.exit(int(os.environ.get("FAKE_AGENT_EXIT", "0")))
"""


@pytest.fixture
def ws(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Workspace:
    """A workspace, with the cwd inside it and a scripted agent configured."""
    workspace, _ = wsp.init(tmp_path / "ws", name="acme")
    agent = tmp_path / "fake_agent.py"
    agent.write_text(_AGENT, encoding="utf-8")
    (workspace.local / "local.toml").write_text(
        f"[agent]\ncommand = [{json.dumps(sys.executable)}, {json.dumps(str(agent))}]\n"
        'args_pull = ["--read-only"]\n',
        encoding="utf-8",
    )
    monkeypatch.chdir(workspace.root)
    monkeypatch.setenv("CLAUDE_CONFIG_DIR", str(tmp_path / "claude"))
    # doctor looks under the home directory for a scheduler unit.
    monkeypatch.setenv("HOME", str(tmp_path / "home"))
    return wsp.load(workspace.root)


def _mirror(ws: Workspace, monkeypatch: pytest.MonkeyPatch) -> Workspace:
    monkeypatch.setenv("BRAINKIT_MACHINE", "laptop")
    return wsp.load(ws.root)


def _run(capsys: pytest.CaptureFixture[str], *argv: str) -> tuple[int, str, str]:
    code = main(list(argv))
    captured = capsys.readouterr()
    return code, captured.out, captured.err


def _note(path: Path, body: str = "The ledger uses Postgres 16.") -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(body, encoding="utf-8")
    return path


class TestInitAndConfig:
    def test_setup_creates_where_it_is_told_and_is_safe_to_repeat(
        self, tmp_path: Path, capsys: pytest.CaptureFixture[str]
    ) -> None:
        root, repo = tmp_path / "proj", tmp_path / "code"
        repo.mkdir()
        argv = ("setup", "proj", "--dir", str(root), "--repo", str(repo), "--no-timer")
        code, out, _ = _run(capsys, *argv)
        assert code == 0 and "Workspace 'proj' at " in out
        assert wsp.load(root).is_writer
        assert _run(capsys, *argv)[0] == 0
        code, _, err = _run(capsys, "setup", "Bad Name", "--no-timer")
        assert code != 0 and "name" in err
        # What this machine knows is said where no workspace is.
        code, out, _ = _run(capsys, "doctor")
        assert f"known here: proj at {root}" in out

    def test_config_shows_values_and_their_origin(
        self, ws: Workspace, capsys: pytest.CaptureFixture[str]
    ) -> None:
        code, out, _ = _run(capsys, "config")
        assert code == 0
        assert "# workspace acme at" in out and "(writer)" in out
        assert json.loads(out.split("\n", 2)[2])["git"]["mode"] == "off"
        assert _run(capsys, "config", "git.mode")[1].strip() == '"off"  (profile)'
        assert _run(capsys, "config", "research.days")[1].strip() == "7  (built-in)"
        code, _, err = _run(capsys, "config", "nope.key")
        assert code == 1 and "nope.key: not set" in err
        assert _run(capsys, "config", "toplevel")[0] == 1
        (ws.local / "local.toml").write_text('[git]\nmode = "sometimes"\n', "utf-8")
        _, out, err = _run(capsys, "config")
        assert "(writer)" in out and "problem: [git] mode" in err


class TestContext:
    def test_the_workspace_is_found_from_inside_it(
        self,
        ws: Workspace,
        capsys: pytest.CaptureFixture[str],
        monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        _note(ws.root / "kickoff.md")
        assert _run(capsys, "capture", "kickoff.md")[0] == 0
        monkeypatch.chdir(ws.bundle / "notes")
        code, out, _ = _run(capsys, "search", "postgres")
        assert code == 0 and "(record: file:kickoff.md)" in out

    def test_by_name_by_environment_and_by_explicit_bundle(
        self,
        ws: Workspace,
        tmp_path: Path,
        capsys: pytest.CaptureFixture[str],
        monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        _note(ws.root / "kickoff.md")
        _run(capsys, "capture", "kickoff.md")
        monkeypatch.chdir(tmp_path)
        assert _run(capsys, "search", "postgres")[0] == 2  # no ./brain here
        assert _run(capsys, "--workspace", "acme", "search", "postgres")[0] == 0
        assert _run(capsys, "--workspace", str(ws.root), "search", "postgres")[0] == 0
        monkeypatch.setenv("BRAINKIT_WORKSPACE", "acme")
        assert _run(capsys, "search", "postgres")[0] == 0
        monkeypatch.delenv("BRAINKIT_WORKSPACE")
        monkeypatch.setenv("BRAINKIT_DIR", str(ws.bundle))
        assert _run(capsys, "search", "postgres")[0] == 0
        monkeypatch.delenv("BRAINKIT_DIR")
        assert _run(capsys, "--brain", str(ws.bundle), "search", "postgres")[0] == 0
        code, _, err = _run(capsys, "--workspace", "unknown", "search", "x")
        assert code == 2 and "unknown workspace" in err
        code, _, err = _run(capsys, "config")
        assert code == 2 and "no workspace here" in err

    def test_a_broken_profile_blocks_bundle_commands_but_not_doctor(
        self, ws: Workspace, capsys: pytest.CaptureFixture[str]
    ) -> None:
        (ws.root / "brainkit.toml").write_text("not = = toml", "utf-8")
        code, _, err = _run(capsys, "search", "x")
        assert code == 2 and "not valid TOML" in err
        code, out, _ = _run(capsys, "doctor")
        assert "no workspace here" in out

    def test_pointer_names_the_workspace(
        self, ws: Workspace, capsys: pytest.CaptureFixture[str]
    ) -> None:
        _, out, _ = _run(capsys, "pointer")
        assert 'brainkit --workspace "acme" context' in out
        assert "## Project brain: acme" in out
        _, out, _ = _run(capsys, "--brain", "brain", "pointer")
        assert 'brainkit --brain "brain" context' in out
        assert 'brainkit --brain "brain" map' in out
        target = ws.root / "AGENTS.md"
        assert _run(capsys, "pointer", "--write", str(target))[0] == 0
        assert "--workspace" in target.read_text("utf-8")


class TestCapture:
    def test_capture_files_then_search(
        self, ws: Workspace, capsys: pytest.CaptureFixture[str]
    ) -> None:
        _note(ws.root / "a.md", "We chose Postgres.")
        _note(ws.root / "b.md", "Security approved it.")
        code, out, _ = _run(
            capsys,
            "capture",
            "a.md",
            "b.md",
            "--channel",
            "meeting",
            "--participant",
            "Anna",
        )
        assert code == 0
        assert "captured: meeting:a.md" in out and "captured: meeting:b.md" in out
        assert "normalized: 2 record(s) written" in out
        _, out, _ = _run(
            capsys, "capture", "a.md", "--channel", "meeting", "--no-normalize"
        )
        assert "unchanged: meeting:a.md" in out and "normalized" not in out
        assert len(bronze.items(ws)) == 2

    def test_capture_from_stdin_with_an_id(
        self,
        ws: Workspace,
        capsys: pytest.CaptureFixture[str],
        monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        monkeypatch.setattr(
            sys, "stdin", io.TextIOWrapper(io.BytesIO(b'[{"user": "a", "text": "hi"}]'))
        )
        code, out, _ = _run(
            capsys,
            "capture",
            "--stdin",
            "--name",
            "thread.json",
            "--channel",
            "slack",
            "--id",
            "C1/17.01",
            "--sensitivity",
            "client",
        )
        assert code == 0 and "captured: slack:C1/17.01" in out
        (item,) = bronze.items(ws)
        assert item.latest.sensitivity == "client" and item.payload.suffix == ".json"

    def test_capture_usage_errors(
        self,
        ws: Workspace,
        capsys: pytest.CaptureFixture[str],
        monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        _note(ws.root / "a.md")
        _note(ws.root / "b.md")
        assert _run(capsys, "capture")[0] == 2
        assert _run(capsys, "capture", "a.md", "--stdin")[0] == 2
        assert _run(capsys, "capture", "a.md", "b.md", "--id", "x")[0] == 2
        code, _, err = _run(capsys, "capture", "missing.md")
        assert code == 1 and "is not a file" in err
        code, _, err = _run(capsys, "capture", "a.md", "--channel", "Bad Channel")
        assert code == 1 and "bad channel" in err
        monkeypatch.setattr(sys, "stdin", io.TextIOWrapper(io.BytesIO(b"x")))
        assert _run(capsys, "capture", "--stdin")[0] == 0  # named stdin.txt

    def test_normalize_reports_what_waits(
        self,
        ws: Workspace,
        capsys: pytest.CaptureFixture[str],
        monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        monkeypatch.setattr("brainkit.bronze.shutil.which", lambda name: None)
        _note(ws.root / "deck.pdf", "%PDF-1.7")
        _run(capsys, "capture", "deck.pdf", "--no-normalize")
        half = ws.root / "inbox" / "laptop" / "cap-half"
        half.mkdir(parents=True)
        bad = ws.root / "inbox" / "laptop" / "bad"
        bad.mkdir()
        (bad / "x.txt").write_text("x", "utf-8")
        bronze.publish_batch(_mirror(ws, monkeypatch), bad, "cap-bad")
        monkeypatch.setenv("BRAINKIT_MACHINE", "testbox")
        code, out, err = _run(capsys, "normalize")
        assert code == 0
        assert "admitted 1 inbox batch(es)" in out
        assert "waiting (still arriving): laptop/bad" in out
        assert "waiting (still arriving): laptop/cap-half" in out
        assert "set aside: x.txt" in err
        assert "pending: file:deck.pdf: needs pdftotext" in err

    def test_forget_a_captured_item_and_undo(
        self, ws: Workspace, capsys: pytest.CaptureFixture[str]
    ) -> None:
        _note(ws.root / "a.md", "We chose Postgres.")
        _run(capsys, "capture", "a.md")
        # (`forget` takes a captured item by its channel and id as well.)
        code, out, _ = _run(capsys, "forget", "file:a.md")
        assert (
            code == 0 and "forgotten (hidden from every reader now): file-a-md-" in out
        )
        assert _run(capsys, "search", "postgres")[0] == 1
        assert "nothing to do" in _run(capsys, "forget", "file:a.md")[1]
        assert "back: " in _run(capsys, "forget", "file:a.md", "--undo")[1]
        assert _run(capsys, "search", "postgres")[0] == 0
        code, _, err = _run(capsys, "forget", "file:never-seen")
        assert code == 1 and "no note 'file:never-seen'" in err


class TestMirror:
    def test_writes_are_handed_to_the_writer(
        self,
        ws: Workspace,
        tmp_path: Path,
        capsys: pytest.CaptureFixture[str],
        monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        _note(ws.root / "seed.md", "Seed note.")
        _run(capsys, "capture", "seed.md")  # as the writer: the bundle has notes
        _note(ws.root / "a.md", "We chose Postgres.")
        pack = make_project(tmp_path)
        _mirror(ws, monkeypatch)
        code, out, _ = _run(capsys, "capture", "a.md")
        assert code == 0 and "queued for testbox: file:a.md" in out
        assert "already queued for testbox" in _run(capsys, "capture", "a.md")[1]
        code, out, _ = _run(capsys, "ingest", str(pack))
        assert code == 0 and "Queued 'ai agents' for the writer" in out
        for command in (["rebuild"],):
            code, _, err = _run(capsys, *command)
            assert code == 1 and "is a mirror" in err
        code, _, err = _run(capsys, "normalize")
        assert code == 1 and "runs on the writer" in err

    def test_ingest_notes_is_forwarded(
        self,
        ws: Workspace,
        capsys: pytest.CaptureFixture[str],
        monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        note = _note(
            ws.root / "page.md", '---\ntitle: "P"\nauthor: "me"\n---\n\nBody.\n'
        )
        _mirror(ws, monkeypatch)
        code, _, err = _run(capsys, "ingest-notes", str(note))
        assert code == 2 and "pass --namespace" in err
        calls: list[dict[str, object]] = []

        def forward(ws: Workspace, source: Path, **kwargs: object) -> tuple[int, str]:
            calls.append({"source": source, **kwargs})
            return (0, "Ingested 1 notes\n") if len(calls) == 1 else (1, "refused\n")

        monkeypatch.setattr("brainkit.sync.forward_notes", forward)
        code, out, _ = _run(
            capsys,
            "ingest-notes",
            str(note),
            "--namespace",
            "gold",
            "--expect-digest",
            "abcd1234",
        )
        assert code == 0 and out.strip() == "Ingested 1 notes"
        assert (
            calls[0]["namespace"] == "gold" and calls[0]["expect_digest"] == "abcd1234"
        )
        code, _, err = _run(capsys, "ingest-notes", str(note), "--namespace", "gold")
        assert code == 1 and err.strip() == "refused"


class TestSessions:
    def _transcript(
        self, ws: Workspace, tmp_path: Path, session: str = "s" * 8
    ) -> Path:
        project = tmp_path / "claude" / "projects" / sessions.project_slug(ws.root)
        project.mkdir(parents=True, exist_ok=True)
        path = project / f"{session}.jsonl"
        lines = [
            {
                "type": "user",
                "sessionId": session,
                "cwd": str(ws.root),
                "timestamp": "2026-11-30T08:00:00.000Z",
                "message": {"role": "user", "content": "Plan the ledger migration"},
            },
            {
                "type": "assistant",
                "sessionId": session,
                "timestamp": "2026-11-30T08:01:00.000Z",
                "message": {
                    "role": "assistant",
                    "content": [{"type": "text", "text": "Start with a dry run."}],
                },
            },
        ]
        path.write_text("".join(json.dumps(line) + "\n" for line in lines), "utf-8")
        return path

    def test_hook_capture_list_and_brief(
        self,
        ws: Workspace,
        tmp_path: Path,
        capsys: pytest.CaptureFixture[str],
        monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        assert "No sessions captured yet" in _run(capsys, "session", "list")[1]
        transcript = self._transcript(ws, tmp_path)
        payload = {
            "session_id": "s" * 8,
            "transcript_path": str(transcript),
            "cwd": str(ws.root),
            "hook_event_name": "Stop",
        }
        monkeypatch.setattr(sys, "stdin", io.StringIO(json.dumps(payload)))
        assert _run(capsys, "session", "capture", "--hook") == (0, "", "")
        _, out, _ = _run(capsys, "session", "list")
        assert (
            "ssssssss" in out and "Plan the ledger migration" in out and "[open]" in out
        )
        rows = json.loads(_run(capsys, "session", "list", "--json")[1])
        assert rows[0]["machine"] == "testbox" and rows[0]["ended"] is False
        _, out, _ = _run(capsys, "session", "brief", "ssss")
        assert "Start with a dry run." in out
        code, _, err = _run(capsys, "session", "brief", "nope")
        assert code == 1 and "Error:" in err

    def test_hooks_snippet_sweep_and_a_hook_that_cannot_fail(
        self,
        ws: Workspace,
        tmp_path: Path,
        capsys: pytest.CaptureFixture[str],
        monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        _, out, _ = _run(capsys, "session", "hooks")
        snippet = json.loads(out.split("\n", 1)[1])
        assert sorted(snippet["hooks"]) == ["PreCompact", "SessionEnd", "Stop"]
        assert snippet["hooks"]["Stop"][0]["hooks"][0]["async"] is True
        self._transcript(ws, tmp_path)
        assert "captured 1 session(s)" in _run(capsys, "session", "sweep")[1]
        for garbage in ("not json", "[1, 2]", ""):
            monkeypatch.setattr(sys, "stdin", io.StringIO(garbage))
            assert _run(capsys, "session", "capture", "--hook") == (0, "", "")
        assert _run(capsys, "session", "capture") == (0, "", "")
        monkeypatch.chdir(tmp_path)
        code, _, err = _run(capsys, "session", "list")
        assert code == 2 and "no workspace here" in err


class TestSync:
    def test_writer_admits_and_reports(
        self,
        ws: Workspace,
        capsys: pytest.CaptureFixture[str],
        monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        _note(ws.root / "a.md")
        _mirror(ws, monkeypatch)
        _run(capsys, "capture", "a.md")
        monkeypatch.setenv("BRAINKIT_MACHINE", "testbox")
        code, out, _ = _run(capsys, "sync")
        assert code == 0 and "admitted 1 inbox batch(es)" in out

    def test_a_mirror_pulls_from_a_local_peer(
        self,
        ws: Workspace,
        tmp_path: Path,
        capsys: pytest.CaptureFixture[str],
        monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        _note(ws.root / "a.md", "We chose Postgres.")
        _run(capsys, "capture", "a.md")
        mirror_root = tmp_path / "mirror"
        monkeypatch.setenv("BRAINKIT_MACHINE", "laptop")
        wsp.init(
            mirror_root, name="acme-mirror", overrides={"sync": {"writer": "testbox"}}
        )
        (mirror_root / ".brainkit" / "local.toml").write_text(
            f"[sync]\npeer = {json.dumps(str(ws.root))}\n", "utf-8"
        )
        monkeypatch.chdir(mirror_root)
        assert "not synced" not in _run(capsys, "sync")[1]
        code, out, _ = _run(capsys, "search", "postgres")
        assert code == 0 and "(record: file:a.md)" in out
        # A local edit of a writer-owned file is set aside, not lost.
        rules = mirror_root / "RULES.md"
        rules.write_text(rules.read_text("utf-8") + "\nlocal edit\n", "utf-8")
        _, out, err = _run(capsys, "sync")
        assert "your local edit was set aside" in err and "RULES.md" in err
        assert "local edit" not in rules.read_text("utf-8")

    def test_no_peer_is_not_an_error(
        self,
        ws: Workspace,
        capsys: pytest.CaptureFixture[str],
        monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        _mirror(ws, monkeypatch)
        code, out, _ = _run(capsys, "sync")
        assert code == 0 and "not synced: no peer configured" in out


class TestJobs:
    def test_status_run_and_tick(
        self, ws: Workspace, capsys: pytest.CaptureFixture[str]
    ) -> None:
        _, out, _ = _run(capsys, "jobs", "status")
        assert "normalize" in out and "every 10m" in out
        assert "(disabled)" in out  # the agent jobs
        rows = json.loads(_run(capsys, "jobs", "status", "--json")[1])
        assert {row["name"] for row in rows} >= {
            "sync",
            "sessions",
            "normalize",
            "doctor",
        }
        _note(ws.root / "a.md")
        _run(capsys, "capture", "a.md", "--no-normalize")
        code, out, _ = _run(capsys, "jobs", "run", "normalize")
        assert code == 0 and "normalize: ok" in out and "1 written" in out
        code, out, _ = _run(capsys, "jobs", "tick")
        assert code == 0 and "sync: ok" in out and "sessions: ok" in out
        code, _, err = _run(capsys, "jobs", "run", "nope")
        assert code == 2 and "nope" in err

    def test_tick_all_survives_a_broken_workspace(
        self, ws: Workspace, tmp_path: Path, capsys: pytest.CaptureFixture[str]
    ) -> None:
        wsp.register("broken", tmp_path / "broken")
        code, out, err = _run(capsys, "jobs", "tick", "--all")
        assert code == 1
        assert "acme: sync: ok" in out
        assert "broken:" in err and "is not a workspace" in err

    def test_install_and_uninstall_delegate(
        self,
        ws: Workspace,
        capsys: pytest.CaptureFixture[str],
        monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        seen: list[dict[str, object]] = []

        def install(**kwargs: object) -> list[str]:
            seen.append(kwargs)
            return ["wrote a unit"]

        monkeypatch.setattr("brainkit.wscli.jobs.install", install)
        monkeypatch.setattr(
            "brainkit.wscli.jobs.uninstall", lambda **kw: ["removed it"]
        )
        assert (
            "wrote a unit"
            in _run(capsys, "jobs", "install", "--no-load", "--system", "cron")[1]
        )
        assert seen == [{"system": "cron", "load": False}]
        assert "removed it" in _run(capsys, "jobs", "uninstall")[1]

    def test_jobs_need_a_workspace(
        self,
        tmp_path: Path,
        capsys: pytest.CaptureFixture[str],
        monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        monkeypatch.chdir(tmp_path)
        code, _, err = _run(capsys, "jobs", "status")
        assert code == 2 and "no workspace here" in err
        assert _run(capsys, "jobs", "tick", "--all")[0] == 0  # nothing registered

    def test_runners_report_what_a_scheduler_needs(
        self, ws: Workspace, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        table = wscli.runners()
        assert set(table) == set(wsp.JOB_KINDS)
        assert table["pull"](ws) == jobs.Outcome(
            "pull", "skipped", "no [sources.*] configured in the profile"
        )
        assert table["doctor"](ws).status == "ok"
        laptop = _mirror(ws, monkeypatch)
        assert table["sync"](laptop) == jobs.Outcome(
            "sync", "skipped", "no peer configured"
        )
        assert table["doctor"](laptop).status == "failed"  # a mirror with no peer

    def test_a_mirror_sync_job_refreshes_its_caches(
        self,
        ws: Workspace,
        tmp_path: Path,
        capsys: pytest.CaptureFixture[str],
        monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        _note(ws.root / "a.md", "We chose Postgres.")
        _run(capsys, "capture", "a.md")
        mirror_root = tmp_path / "mirror"
        monkeypatch.setenv("BRAINKIT_MACHINE", "laptop")
        wsp.init(mirror_root, overrides={"sync": {"writer": "testbox"}})
        (mirror_root / ".brainkit" / "local.toml").write_text(
            f"[sync]\npeer = {json.dumps(str(ws.root))}\n", "utf-8"
        )
        outcome = wscli.runners()["sync"](wsp.load(mirror_root))
        assert outcome == jobs.Outcome("sync", "ok", "0 conflict(s)")
        assert (mirror_root / "brain" / ".brainkit" / "cache" / "tokens.json").is_file()


# What the scripted agent saves on a pull: one item, and a file with no envelope.
_THREAD = json.dumps(
    {
        "pull/chat/t.json": '[{"user": "a", "text": "SSO by January"}]',
        "pull/chat/t.json.envelope.json": '{"external_id": "C1/1.1"}',
        "pull/chat/loose.txt": "no envelope",
    }
)


class TestAgentJobs:
    def _sources(self, ws: Workspace) -> None:
        local = ws.local / "local.toml"
        local.write_text(
            local.read_text("utf-8") + '[sources.chat]\nkind = "slack"\nscope = "C1"\n',
            "utf-8",
        )

    def test_proposals_with_no_job_to_show(
        self, ws: Workspace, capsys: pytest.CaptureFixture[str]
    ) -> None:
        assert "No agent jobs have run" in _run(capsys, "proposals", "list")[1]
        code, _, err = _run(capsys, "proposals", "apply", "no-such-job")
        assert code == 1 and "no job" in err

    def test_a_failed_job_exits_nonzero(
        self,
        ws: Workspace,
        capsys: pytest.CaptureFixture[str],
        monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        self._sources(ws)
        monkeypatch.setenv("FAKE_AGENT_EXIT", "3")
        code, out, _ = _run(capsys, "pull")
        assert code == 1 and "failed — the agent exited with 3" in out
        job = agentjob.runs(ws)[0]
        assert "Status: **failed**" in _run(capsys, "proposals", "show", job.id)[1]

    def test_the_scheduled_runner_reports_what_a_pull_did(
        self, ws: Workspace, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        self._sources(ws)
        monkeypatch.setenv("FAKE_AGENT_FILES", _THREAD)
        outcome = wscli.runners()["pull"](wsp.load(ws.root))
        assert outcome.status == "ok" and outcome.message.startswith("captured:")
        monkeypatch.setenv("FAKE_AGENT_EXIT", "3")
        outcome = wscli.runners()["pull"](wsp.load(ws.root))
        assert outcome.status == "failed" and "exited with 3" in outcome.message

    def test_the_pull_command(
        self,
        ws: Workspace,
        capsys: pytest.CaptureFixture[str],
        monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        assert "no [sources.*] configured" in _run(capsys, "pull")[1]
        self._sources(ws)
        code, out, _ = _run(capsys, "pull", "--plan-only")
        assert code == 0 and "planned" in out
        monkeypatch.setenv("FAKE_AGENT_FILES", _THREAD)
        code, out, err = _run(capsys, "pull", "chat")
        assert code == 0 and "captured — chat: 1 captured" in out
        assert "loose.txt" in err  # what was set aside is said
        code, out, _ = _run(capsys, "pull", "mail")
        assert code == 0 and "no source named 'mail'" in out

    def test_what_a_retired_job_left_is_shown_and_never_acted_on(
        self, ws: Workspace, capsys: pytest.CaptureFixture[str]
    ) -> None:
        job = ws.dreams / "20261201T000000Z-compile"
        job.mkdir(parents=True)
        (job / "status.json").write_text(
            json.dumps({"kind": "compile", "status": "proposed"}), "utf-8"
        )
        assert f"{job.name}  proposed" in _run(capsys, "proposals", "list")[1]
        assert _run(capsys, "proposals", "show", job.name)[1] == (
            f"{job.name}: proposed\n"
        )
        for action in ("apply", "reject", "undo"):
            code, _, err = _run(capsys, "proposals", action, job.name)
            assert code == 1 and "compile and dream jobs were removed" in err
        assert agentjob.load(ws, job.name).status == "proposed"
        code, _, err = _run(capsys, "jobs", "run", "compile")
        assert code == 2 and "removed in this version" in err
        for gone in wsp.RETIRED_JOB_KINDS:  # the commands went with the jobs
            with pytest.raises(SystemExit):
                main([gone])


class TestGuards:
    def test_a_job_agent_can_read_but_not_write(
        self,
        ws: Workspace,
        capsys: pytest.CaptureFixture[str],
        monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        _note(ws.root / "a.md", "We chose Postgres.")
        _run(capsys, "capture", "a.md")
        monkeypatch.setenv("BRAINKIT_AGENT_JOB", "20261130T000000Z-pull")
        assert _run(capsys, "search", "postgres")[0] == 0
        for argv in (
            ["capture", "a.md"],
            ["normalize"],
            ["rebuild"],
            ["sync"],
            ["setup"],
        ):
            code, _, err = _run(capsys, *argv)
            assert code == 2 and "not available inside an agent job" in err

    def test_doctor_text_json_and_exit_code(
        self,
        ws: Workspace,
        capsys: pytest.CaptureFixture[str],
        monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        code, out, _ = _run(capsys, "doctor")
        assert code == 0 and "] workspace:" in out and "] role: writer" in out
        rows = json.loads(_run(capsys, "doctor", "--json")[1])
        assert {"name", "status", "detail", "fix"} <= set(rows[0])
        _mirror(ws, monkeypatch)
        code, out, _ = _run(capsys, "doctor")
        assert code == 1 and "fix:" in out


class TestLanesAndReports:
    def test_version(self, capsys: pytest.CaptureFixture[str]) -> None:
        with pytest.raises(SystemExit) as stop:
            main(["--version"])
        assert stop.value.code == 0
        assert capsys.readouterr().out.startswith("brainkit ")

    def test_a_tick_serves_the_fast_lane_and_detaches_the_slow_one(
        self,
        ws: Workspace,
        capsys: pytest.CaptureFixture[str],
        monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        local = ws.local / "local.toml"
        local.write_text(
            local.read_text("utf-8") + '[jobs.pull]\nenabled = true\nevery = "1h"\n',
            "utf-8",
        )
        started: list[tuple[list[str], dict[str, object]]] = []
        monkeypatch.setattr(
            "brainkit.wscli.subprocess.Popen",
            lambda argv, **kwargs: started.append((argv, kwargs)),
        )
        code, out, _ = _run(capsys, "jobs", "tick")
        assert (
            code == 0 and "sync: ok" in out and "pull:" not in out.split("slow lane")[0]
        )
        assert "slow lane: started in the background" in out
        ((argv, kwargs),) = started
        assert argv[1:] == [
            "-m",
            "brainkit.cli",
            "--workspace",
            str(ws.root),
            "jobs",
            "tick",
            "--lane",
            "slow",
        ]
        assert kwargs["start_new_session"] is True
        assert (ws.local / "logs" / "slow-lane.log").is_file()
        # The detached process then runs the agent lane itself.
        code, out, _ = _run(capsys, "jobs", "tick", "--lane", "slow")
        assert (
            code == 0
            and out.strip() == "pull: skipped no [sources.*] configured in the profile"
        )
        assert len(started) == 1
        assert _run(capsys, "jobs", "tick", "--lane", "both")[0] == 0
        assert len(started) == 1

    def test_sync_reports_everything_it_did(
        self,
        ws: Workspace,
        capsys: pytest.CaptureFixture[str],
        monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        assert _run(capsys, "sync") == (0, "", "")  # a writer with nothing waiting
        report = sync.SyncReport(role="mirror", pruned=["cap-1"], committed="abc1234")
        monkeypatch.setattr("brainkit.wscli.sync.sync", lambda ws: report)
        _, out, _ = _run(capsys, "sync")
        assert (
            "1 inbox batch(es) confirmed by the writer" in out and "git: abc1234" in out
        )

    def test_status_shows_a_failing_job(
        self, ws: Workspace, capsys: pytest.CaptureFixture[str]
    ) -> None:
        ws.state.mkdir(parents=True)
        (ws.state / jobs.STATE_FILENAME).write_text(
            json.dumps(
                {
                    "sync": {
                        "status": "failed",
                        "failures": 3,
                        "message": "peer said no",
                        "last_start": "2026-11-30T08:00:00+00:00",
                    }
                }
            ),
            "utf-8",
        )
        _, out, _ = _run(capsys, "jobs", "status")
        assert "3 failure(s): peer said no" in out
