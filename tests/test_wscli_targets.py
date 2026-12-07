"""Targets, research, the daily round and the sensitivity ceiling, through ``main``."""

from __future__ import annotations

import json
import sys
from pathlib import Path
from typing import Any

import pytest
from conftest import SECRET_TALK, configure

from brainkit import agentjob, bronze, refresh, targets
from brainkit import workspace as wsp
from brainkit.brain import read_ceiling
from brainkit.cli import main
from brainkit.mcp import Server
from brainkit.workspace import Workspace

# A stand-in for an agent CLI. $FAKE_AGENT_FILES maps a relative path to text;
# a path under ``work/`` lands in the target's working copy (plan.json says
# where that is), anything else in the job folder.
_AGENT = """\
import json, os, pathlib, sys
plan = pathlib.Path("plan.json")
work = json.loads(plan.read_text())["work"] if plan.is_file() else "."
for name, text in json.loads(os.environ.get("FAKE_AGENT_FILES", "{}")).items():
    path = pathlib.Path(work, name[5:]) if name.startswith("work/") else pathlib.Path(name)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8")
sys.exit(int(os.environ.get("FAKE_AGENT_EXIT", "0")))
"""
_RESEARCHKIT = (
    "import os, sys\nsys.exit(int(os.environ.get('FAKE_RESEARCH_EXIT', '0')))\n"
)
REPORT = (
    '[targets.report]\nkind = "status report"\npath = "out"\naudience = "internal"\n'
)
PLAN = {"plan.md": "Update needed: small.\n\n- report.md: the database\n"}
EDIT = {
    "work/report.md": "# Status\n\nLedger: Postgres 16.\n",
    "summary.md": "Refresh\n",
}


@pytest.fixture
def base(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> str:
    """Configuration every test here shares: a scripted agent and researchkit."""
    agent = tmp_path / "fake_agent.py"
    agent.write_text(_AGENT, encoding="utf-8")
    kit = tmp_path / "fake_researchkit.py"
    kit.write_text(_RESEARCHKIT, encoding="utf-8")
    python = json.dumps(sys.executable)
    monkeypatch.setenv("HOME", str(tmp_path / "home"))
    return (
        f"[agent]\ncommand = [{python}, {json.dumps(str(agent))}]\n"
        f"[research]\ncommand = [{python}, {json.dumps(str(kit))}]\n"
    )


@pytest.fixture
def ws(tmp_path: Path, base: str, monkeypatch: pytest.MonkeyPatch) -> Workspace:
    workspace, _ = wsp.init(tmp_path / "ws", name="acme")
    for ident, text, level in (
        ("kickoff", "The ledger uses Postgres 16 with logical replication.", "client"),
        ("money", SECRET_TALK, "restricted"),
    ):
        bronze.capture(
            workspace,
            text.encode(),
            channel="meeting",
            external_id=ident,
            filename=f"{ident}.md",
            sensitivity=level,
        )
    bronze.normalize(workspace)
    monkeypatch.chdir(workspace.root)
    return configure(workspace, base + REPORT)


def _run(capsys: pytest.CaptureFixture[str], *argv: str) -> tuple[int, str, str]:
    code = main(list(argv))
    captured = capsys.readouterr()
    return code, captured.out, captured.err


def _agent(
    monkeypatch: pytest.MonkeyPatch, files: dict[str, str], code: int = 0
) -> None:
    monkeypatch.setenv("FAKE_AGENT_FILES", json.dumps(files))
    monkeypatch.setenv("FAKE_AGENT_EXIT", str(code))


class TestTargets:
    def test_none_declared(
        self, ws: Workspace, base: str, capsys: pytest.CaptureFixture[str]
    ) -> None:
        configure(ws, base)
        for command in ("targets", "update"):
            code, out, _ = _run(capsys, command)
            assert code == 0 and "No targets declared" in out
        assert "outputs current" not in _run(capsys, "pointer")[1]

    def test_list_and_show(
        self,
        ws: Workspace,
        base: str,
        capsys: pytest.CaptureFixture[str],
        monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        docs = (
            '[repos.api]\n[targets.docs]\nkind = "repo docs"\nrepo = "api"\n'
            'audience = "client"\nbrief = "Keep the docs current."\n'
        )
        configure(ws, base + REPORT + docs)
        code, out, _ = _run(capsys, "targets")
        assert code == 0
        report, docs_line = out.splitlines()
        assert report == "report         internal   plan   1 to absorb   status report"
        assert docs_line.split()[:3] == ["docs", "client", "plan"]
        rows = json.loads(_run(capsys, "targets", "--json")[1])
        assert rows[0] == {
            "name": "report",
            "kind": "status report",
            "via": "files",
            "audience": "internal",
            "update": "plan",
            "where": str(ws.root / "out"),
            "pending": 1,
            "last": "",
        }
        assert rows[1]["where"] == "" and rows[1]["via"] == "git"

        slug = bronze.record_slug("meeting", "kickoff")
        code, out, _ = _run(capsys, "targets", "docs")
        assert code == 0
        assert "a repository not mapped on this machine" in out
        assert "  Keep the docs current." in out and f"record   {slug}" in out
        detail = json.loads(_run(capsys, "targets", "report", "--json")[1])
        assert detail["paths"] == ["**"] and detail["brief"] == ""
        assert [row["id"] for row in detail["changed_notes"]] == [slug]

        monkeypatch.setattr(targets, "_MAX_LISTED", 0)
        assert "… and 1 more" in _run(capsys, "targets", "report")[1]
        pointer = _run(capsys, "pointer")[1]
        assert "outputs current from the brain: `report`, `docs`." in pointer
        assert 'brainkit --workspace "acme" targets <name> --mark-current' in pointer

    def test_marking_a_target_current_by_hand(
        self,
        ws: Workspace,
        capsys: pytest.CaptureFixture[str],
        monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        code, _, err = _run(capsys, "targets", "--mark-current")
        assert code == 2 and "needs a target name" in err
        code, _, err = _run(capsys, "targets", "nope")
        assert code == 1 and "no target named 'nope'" in err
        code, out, _ = _run(capsys, "targets", "report", "--mark-current")
        assert code == 0 and out == "report: marked up to date (1 note(s) absorbed)\n"
        assert "  up to date" in _run(capsys, "targets", "report")[1]
        assert "up to date" in _run(capsys, "targets")[1]
        assert _run(capsys, "update")[1] == "nothing to do: report: up to date\n"

        monkeypatch.setenv("BRAINKIT_MACHINE", "laptop")
        code, _, err = _run(capsys, "targets", "report", "--mark-current")
        assert code == 1 and "tracked on the writer (testbox)" in err


class TestUpdate:
    def test_a_plan_is_reviewed_like_a_proposal(
        self,
        ws: Workspace,
        capsys: pytest.CaptureFixture[str],
        monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        _agent(monkeypatch, PLAN)
        code, out, _ = _run(capsys, "update")
        (job,) = agentjob.runs(ws)
        assert code == 0
        assert out == (
            f"update {job.id}: proposed — report: a plan is waiting for review\n"
            f"  read the plan: brainkit proposals show {job.id}\n"
        )
        assert f"{job.id}  proposed" in _run(capsys, "proposals", "list")[1]
        shown = _run(capsys, "proposals", "show", job.id)[1]
        assert "## The plan" in shown and "the database" in shown
        assert f"`{job.id}` update: report: a plan" in _run(capsys, "brief")[1]

        _agent(monkeypatch, EDIT)
        code, out, _ = _run(capsys, "proposals", "apply", job.id)
        assert code == 0 and "applied — report: 1 file(s) updated" in out
        assert "Ledger" in (ws.root / "out" / "report.md").read_text("utf-8")
        applied = agentjob.runs(ws)[0]
        code, out, _ = _run(capsys, "proposals", "undo", applied.id)
        assert code == 0 and "undone — 1 file(s) put back" in out
        assert not (ws.root / "out" / "report.md").exists()

    def test_a_plan_can_be_turned_down(
        self,
        ws: Workspace,
        capsys: pytest.CaptureFixture[str],
        monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        _agent(monkeypatch, PLAN)
        _run(capsys, "update", "report")
        (job,) = agentjob.runs(ws)
        code, out, _ = _run(capsys, "proposals", "reject", job.id)
        assert code == 1 and "rejected — rejected by the owner" in out
        assert "up to date" in _run(capsys, "update")[1]

    def test_applying_directly_and_failing(
        self,
        ws: Workspace,
        capsys: pytest.CaptureFixture[str],
        monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        _agent(monkeypatch, {}, code=3)
        code, out, _ = _run(capsys, "update", "report", "--mode", "apply")
        assert code == 1 and "failed — report: the agent exited with 3" in out
        _agent(monkeypatch, EDIT)
        code, out, _ = _run(capsys, "update", "--mode", "apply", "--force")
        assert code == 0 and "applied — report: 1 file(s) updated" in out


class TestResearch:
    def test_queue_run_and_drop(
        self,
        ws: Workspace,
        base: str,
        capsys: pytest.CaptureFixture[str],
        monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        configure(ws, base + 'topics = ["standing topic"]\n')
        assert _run(capsys, "research", "add", "A question", "--mode", "deep") == (
            0,
            "queued\n",
            "",
        )
        assert _run(capsys, "research", "add", "a question")[1] == "already waiting\n"
        _, out, _ = _run(capsys, "research", "list")
        assert out == (
            "  1  open     A question [deep]\n"
            "  standing (every 7d): standing topic\n"
            "2 due now\n"
        )
        code, out, _ = _run(capsys, "research", "run")
        assert code == 0 and out == '"A question" (deep): done in 0 min\n'
        monkeypatch.setenv("FAKE_RESEARCH_EXIT", "5")
        code, out, _ = _run(capsys, "research", "run")
        assert code == 1 and out.startswith('"standing topic" (fast): failed (exit 5)')
        monkeypatch.delenv("FAKE_RESEARCH_EXIT")
        assert _run(capsys, "research", "run", "one off", "--mode", "single")[0] == 0
        _run(capsys, "research", "run")
        assert _run(capsys, "research", "run")[1] == "nothing due\n"
        assert _run(capsys, "research", "list")[1].endswith("nothing due\n")

        code, _, err = _run(capsys, "research", "drop", "1")
        assert code == 1 and "no open research request number 1" in err
        _run(capsys, "research", "add", "Another question")
        assert _run(capsys, "research", "drop", "2")[1] == "dropped: Another question\n"

        monkeypatch.setenv("BRAINKIT_MACHINE", "laptop")
        code, _, err = _run(capsys, "research", "add", "From the laptop")
        assert code == 1
        assert "brainkit research run 'From the laptop'" in err


class TestRoundAndJobs:
    def test_refresh_prints_the_round_and_writes_the_brief(
        self,
        ws: Workspace,
        base: str,
        capsys: pytest.CaptureFixture[str],
        monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        steps = '[refresh]\nsteps = ["normalize", "research", "update"]\n'
        configure(ws, base + REPORT + steps)
        _agent(monkeypatch, PLAN)
        code, out, _ = _run(capsys, "refresh")
        assert code == 0
        lines = out.splitlines()
        assert lines[1:3] == [
            "research: nothing due",
            "update: report: a plan is waiting for review",
        ]
        brief = Path(lines[3].removeprefix("brief: "))
        assert brief.parent == ws.dreams and "## This round" in brief.read_text("utf-8")
        assert _run(capsys, "brief")[1].startswith("# acme: ")

        _agent(monkeypatch, {}, code=2)
        code, out, _ = _run(capsys, "update", "--force")
        assert code == 1
        configure(ws, base + REPORT + steps + '[git]\nauto_commit = "never"\n')
        code, out, _ = _run(capsys, "jobs", "run", "refresh")
        assert code == 0 and "refresh: ok normalize: " in out

    def test_the_scheduler_runs_research_update_and_refresh(
        self,
        ws: Workspace,
        base: str,
        capsys: pytest.CaptureFixture[str],
        monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        assert _run(capsys, "jobs", "run", "research")[1] == (
            "research: skipped nothing due\n"
        )
        configure(ws, base + 'topics = ["standing topic"]\n' + REPORT)
        assert _run(capsys, "jobs", "run", "research")[1] == (
            "research: ok standing topic: done in 0 min\n"
        )
        monkeypatch.setenv("FAKE_RESEARCH_EXIT", "1")
        configure(ws, base + 'topics = ["another topic"]\n' + REPORT)
        code, out, _ = _run(capsys, "jobs", "run", "research")
        assert code == 1 and out.startswith("research: failed another topic: failed")

        _agent(monkeypatch, PLAN)
        assert _run(capsys, "jobs", "run", "update")[1] == (
            "update: ok report: a plan is waiting for review\n"
        )
        assert _run(capsys, "jobs", "run", "update")[1] == (
            "update: skipped every target is up to date\n"
        )
        _agent(monkeypatch, {}, code=4)
        refresh.reject(ws, agentjob.runs(ws)[0].id)
        bronze.capture(
            ws,
            b"The ledger moves to Postgres 17.",
            channel="meeting",
            external_id="later",
            filename="later.md",
            sensitivity="client",
        )
        bronze.normalize(ws)
        code, out, _ = _run(capsys, "jobs", "run", "update")
        assert code == 1 and "update: failed report: the agent exited with 4" in out

        _agent(monkeypatch, PLAN)
        configure(ws, base + REPORT + '[refresh]\nsteps = ["pull", "update"]\n')
        code, out, _ = _run(capsys, "jobs", "run", "refresh")
        assert code == 0 and "refresh: ok pull: nothing: no [sources.*]" in out
        configure(
            ws,
            base + '[refresh]\nsteps = ["pull"]\n[sources.chat]\nkind = "slack"\n',
        )
        code, out, _ = _run(capsys, "jobs", "run", "refresh")
        assert code == 1 and "refresh: failed pull: failed: pull needs" in out


class TestCeiling:
    def test_a_ceiling_hides_what_is_above_it(
        self, ws: Workspace, capsys: pytest.CaptureFixture[str]
    ) -> None:
        open_slug = bronze.record_slug("meeting", "kickoff")
        secret_slug = bronze.record_slug("meeting", "money")
        everything = _run(capsys, "search", "ledger")[1]
        assert open_slug in everything and secret_slug in everything

        code, out, _ = _run(capsys, "--max-sensitivity", "client", "search", "ledger")
        assert code == 0 and open_slug in out and secret_slug not in out
        code, _, err = _run(capsys, "--max-sensitivity", "client", "read", secret_slug)
        assert code == 1 and secret_slug in err
        assert (
            _run(capsys, "--max-sensitivity", "public", "search", "ledger")[1].count(
                "meeting-"
            )
            == 0
        )
        # the ceiling belongs to one invocation
        assert read_ceiling() == ""
        assert secret_slug in _run(capsys, "search", "ledger")[1]

    def test_the_stricter_of_flag_and_environment_wins(
        self,
        ws: Workspace,
        capsys: pytest.CaptureFixture[str],
        monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        secret_slug = bronze.record_slug("meeting", "money")
        monkeypatch.setenv("BRAINKIT_MAX_SENSITIVITY", "client")
        out = _run(capsys, "--max-sensitivity", "restricted", "search", "ledger")[1]
        assert secret_slug not in out
        monkeypatch.setenv("BRAINKIT_MAX_SENSITIVITY", "everything")
        code, _, err = _run(capsys, "search", "ledger")
        assert code == 2 and "bad $BRAINKIT_MAX_SENSITIVITY 'everything'" in err

    @pytest.mark.parametrize("command", ["lint", "rebuild", "update", "brief", "sync"])
    def test_only_read_commands_run_under_a_ceiling(
        self, ws: Workspace, capsys: pytest.CaptureFixture[str], command: str
    ) -> None:
        code, _, err = _run(capsys, "--max-sensitivity", "client", command)
        assert code == 2
        assert (
            f"`{command}` is not available under a sensitivity ceiling (client)" in err
        )

    def test_the_mcp_server_refuses_lint_under_a_ceiling(self, ws: Workspace) -> None:
        from brainkit.brain import set_read_ceiling

        server = Server(ws.bundle)
        call = {
            "jsonrpc": "2.0",
            "id": 1,
            "method": "tools/call",
            "params": {"name": "lint", "arguments": {}},
        }
        ok: Any = server.handle(call)
        assert ok is not None and ok["result"]["isError"] is False
        set_read_ceiling("client")
        refused: Any = server.handle(call)
        assert refused is not None and refused["result"]["isError"] is True
        assert "sensitivity ceiling" in json.dumps(refused)


class TestLinksAndChecks:
    def test_links_are_listed_followed_and_scheduled(
        self,
        ws: Workspace,
        base: str,
        tmp_path: Path,
        capsys: pytest.CaptureFixture[str],
        monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        assert _run(capsys, "links")[1].startswith("No links declared")
        assert (
            _run(capsys, "links", "scan")[1] == "nothing to follow from this machine\n"
        )
        assert _run(capsys, "jobs", "run", "links")[1] == (
            "links: skipped nothing to follow from this machine\n"
        )
        project = tmp_path / "proj"
        (project / "docs").mkdir(parents=True)
        (project / "README.md").write_text("What the pack contract is.\n", "utf-8")
        configure(ws, base + REPORT + f'[links.proj]\npath = "{project}"\n')
        code, out, _ = _run(capsys, "links", "scan")
        assert code == 0
        assert out.startswith("proj: 1 captured, 0 removed\nnormalized: 1 record(s)")
        _, out, _ = _run(capsys, "links")
        assert out.startswith("proj              1 file(s) in the brain  followed here")
        assert out.rstrip().endswith(str(project))
        rows = json.loads(_run(capsys, "links", "--json")[1])
        assert rows[0]["name"] == "proj" and rows[0]["records"] == 1
        assert _run(capsys, "jobs", "run", "links")[1] == (
            "links: ok proj: 0 captured, 0 removed\n"
        )
        pointer = _run(capsys, "pointer")[1]
        assert "linked as context and filed as records: `proj`" in pointer
        assert "targets <name> --check" in pointer
        assert "## Linked context" in _run(capsys, "brief")[1]

        code, _, err = _run(capsys, "links", "scan", "nope")
        assert code == 1 and "no link named 'nope'" in err
        configure(ws, base + f'[links.proj]\npath = "{tmp_path / "gone"}"\n')
        code, out, _ = _run(capsys, "links", "scan", "proj")
        assert code == 1 and "is not a folder on this machine" in out
        code, out, _ = _run(capsys, "jobs", "run", "links")
        assert code == 1 and out.startswith("links: failed proj: ")
        monkeypatch.setenv("BRAINKIT_MACHINE", "laptop")
        assert "followed on testbox" in _run(capsys, "links")[1]

    def test_a_target_is_checked_before_you_push_it(
        self, ws: Workspace, capsys: pytest.CaptureFixture[str]
    ) -> None:
        out_dir = ws.root / "out"
        out_dir.mkdir()
        (out_dir / "status.md").write_text("Ledger: Postgres 16.\n", "utf-8")
        code, out, _ = _run(capsys, "targets", "report", "--check")
        assert code == 0
        assert out == "report: nothing in it that its audience (internal) may not see\n"
        (out_dir / "status.md").write_text(f"{SECRET_TALK}\n", "utf-8")
        code, out, err = _run(capsys, "targets", "report", "--check")
        assert code == 1 and out == "report: 1 problem(s); do not push it as it is\n"
        assert "quotes notes above the 'internal' audience" in err
        assert "status.md" not in err  # the notes are named, the place is not
        code, _, err = _run(capsys, "targets", "report", "--check", "--why")
        words = "margin on the ledger contract is twenty two percent and must never"
        assert code == 1 and f'    status.md: "{words}' in err
        assert err.rstrip().endswith('client team" (1 note(s))')
        code, out, err = _run(capsys, "targets", "report", "--check", "--accept")
        assert code == 0 and f'    accepted status.md: "{words}' in err
        assert out.startswith("report: 1 quotation(s) accepted as read\n")
        assert out.endswith("may not see\n")
        assert _run(capsys, "targets", "report", "--check")[0] == 0

    def test_a_mirror_asks_the_writer_to_tombstone(
        self,
        ws: Workspace,
        capsys: pytest.CaptureFixture[str],
        monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        monkeypatch.setenv("BRAINKIT_MACHINE", "laptop")
        code, out, _ = _run(capsys, "tombstone", "meeting", "kickoff")
        assert code == 0
        assert out == "queued for testbox: meeting:kickoff (brainkit sync sends it)\n"
        laptop = wsp.load(ws.root)
        assert len(list(laptop.inbox.glob("tomb-*"))) == 1
        monkeypatch.setenv("BRAINKIT_MACHINE", "testbox")
        assert _run(capsys, "normalize")[0] == 0
        hidden = bronze.record_slug("meeting", "kickoff")
        assert hidden not in _run(capsys, "search", "ledger")[1]
