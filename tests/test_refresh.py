"""The daily round: target updates (planned or applied), research, the brief."""

from __future__ import annotations

import datetime as dt
import json
import shutil
from collections.abc import Callable, Mapping, Sequence
from pathlib import Path

import pytest
from conftest import SECRET_TALK, configure, docs_target, fake_gh, git

from brainkit import agentjob, bronze, curate, refresh, targets
from brainkit import workspace as wsp
from brainkit.agentjob import JobError
from brainkit.brain import ingest_notes
from brainkit.targets import TargetError
from brainkit.workspace import Workspace

Agent = Callable[[Path, Path, dict[str, object]], None]
Call = tuple[list[str], dict[str, str], dict[str, object]]

REPORT = (
    '[targets.report]\nkind = "status report"\npath = "out"\naudience = "internal"\n'
    'guide = "targets/report.md"\n'
)
STEPS = '[refresh]\nsteps = ["normalize", "research", "update"]\n'


def spawn_of(
    agent: Agent, code: int = 0, output: str = "ok\n", calls: list[Call] | None = None
) -> agentjob.Spawn:
    """A fake agent CLI for update jobs: ``agent(job folder, work copy, plan)``."""

    def run(
        argv: Sequence[str], cwd: Path, env: Mapping[str, str], timeout: int, stdin: str
    ) -> tuple[int, str]:
        plan = json.loads((cwd / "plan.json").read_text("utf-8"))
        assert env["BRAINKIT_JOB"] == "update" and env["BRAINKIT_AGENT_JOB"] == cwd.name
        assert stdin.startswith("Read prompt.md") and timeout > 0
        if calls is not None:
            calls.append((list(argv), dict(env), plan))
        agent(cwd, Path(plan["work"]), plan)
        return code, output

    return run


def plans(text: str, asks: str = "") -> Agent:
    def agent(cwd: Path, work: Path, plan: dict[str, object]) -> None:
        (cwd / "plan.md").write_text(text, "utf-8")
        if asks:
            (cwd / "research.txt").write_text(asks, "utf-8")

    return agent


def writes(relative: str, text: str, summary: str = "Refresh the report\n") -> Agent:
    def agent(cwd: Path, work: Path, plan: dict[str, object]) -> None:
        (work / relative).parent.mkdir(parents=True, exist_ok=True)
        (work / relative).write_text(text, "utf-8")
        (cwd / "summary.md").write_text(summary, "utf-8")

    return agent


def idle(cwd: Path, work: Path, plan: dict[str, object]) -> None:
    return None


@pytest.fixture
def ws(tmp_path: Path) -> Workspace:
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
    return configure(workspace, REPORT)


class TestPlanning:
    def test_no_targets_no_jobs(self, tmp_path: Path) -> None:
        bare, _ = wsp.init(tmp_path / "bare", name="bare")
        assert refresh.update(bare) == []

    def test_a_plan_waits_and_is_not_written_twice(self, ws: Workspace) -> None:
        guide = ws.root / "targets" / "report.md"
        guide.parent.mkdir()
        guide.write_text("Short sentences. No tables.\n", "utf-8")
        calls: list[Call] = []
        asks = (
            "What changed in Postgres 17?\n\n  second  question \n"
            "is ghp_" + "a" * 36 + " still valid?\nDeep: third\nfourth\n"
        )
        agent = plans("Update needed: small.\n\n- report.md: the database\n", asks)
        (job,) = refresh.update(ws, spawn=spawn_of(agent, calls=calls))
        assert job.status == "proposed" and job.kind == "update"
        assert job.message == "report: a plan is waiting for review"
        assert job.id.endswith("-update-report")

        argv, env, plan = calls[0]
        work = Path(str(plan["work"]))
        assert argv[argv.index("--add-dir") + 1] == str(work) and not work.exists()
        assert env["BRAINKIT_MAX_SENSITIVITY"] == "internal"
        assert env["BRAINKIT_WORKSPACE"] == str(ws.root)
        assert plan["mode"] == "plan" and plan["owner_edits"] == []
        assert plan["changed_total"] == 1 and plan["approved_plan"] == ""
        assert plan["target"] == {
            "name": "report",
            "kind": "status report",
            "brief": "",
            "audience": "internal",
            "via": "files",
            "paths": ["**"],
            "max_files": 20,
        }
        prompt = (job.directory / "prompt.md").read_text("utf-8")
        assert "Change NOTHING" in prompt and "say what should change" in prompt
        assert "Short sentences. No tables." in prompt and "<rules>" in prompt
        report = (job.directory / "report.md").read_text("utf-8")
        assert f"brainkit proposals apply {job.id}" in report
        assert "## The plan" in report and "--mark-current" in report

        asked = [row["topic"] for row in refresh.requests(ws)]
        assert asked == ["What changed in Postgres 17?", "second question", "third"]
        assert {row["by"] for row in refresh.requests(ws)} == {job.id}
        assert [row["mode"] for row in refresh.requests(ws)] == ["", "", "deep"]

        (again,) = refresh.update(ws, spawn=spawn_of(idle))
        assert again.status == "nothing"
        assert again.message == f"report: plan {job.id} already covers these changes"

    def test_an_approved_plan_is_carried_out(self, ws: Workspace) -> None:
        (plan_job,) = refresh.update(ws, spawn=spawn_of(plans("Add the database.\n")))
        calls: list[Call] = []
        agent = writes("report.md", "# Status\n\nLedger: Postgres 16.\n")
        done = refresh.apply(ws, plan_job.id, spawn=spawn_of(agent, calls=calls))
        assert done.status == "applied" and done.changed == ["report.md"]
        assert done.message == f"report: 1 file(s) updated in {ws.root / 'out'}"
        assert "Ledger" in (ws.root / "out" / "report.md").read_text("utf-8")
        _, _, plan = calls[0]
        assert plan["mode"] == "apply" and plan["approved_plan"] == plan_job.id
        assert (done.directory / "approved-plan.md").read_text("utf-8") == (
            "Add the database.\n"
        )
        prompt = (done.directory / "prompt.md").read_text("utf-8")
        assert "The owner approved `approved-plan.md`" in prompt
        assert "Change files only in" in prompt and "`**`" in prompt
        approved = agentjob.load(ws, plan_job.id)
        assert approved.status == "approved"
        assert approved.message == f"carried out by {done.id}"
        assert refresh.update(ws, spawn=spawn_of(idle))[0].message == (
            "report: up to date"
        )
        with pytest.raises(JobError, match="is approved, not proposed"):
            refresh.apply(ws, plan_job.id, spawn=spawn_of(idle))

    def test_a_plan_about_a_note_made_private_since_is_not_carried_out(
        self, ws: Workspace
    ) -> None:
        (plan_job,) = refresh.update(ws, spawn=spawn_of(plans("Add the database.\n")))
        kickoff = bronze.record_slug("meeting", "kickoff")
        curate.label(ws, kickoff, "private")
        calls: list[Call] = []
        with pytest.raises(JobError, match="may no longer read") as refused:
            refresh.apply(ws, plan_job.id, spawn=spawn_of(idle, calls=calls))
        # No agent was handed the plan, and it cannot be approved later either.
        # (Nor is the note named: the refusal may be read in a public output.)
        assert kickoff not in str(refused.value) and not calls
        assert agentjob.load(ws, plan_job.id).status == "superseded"
        assert not (ws.root / "out" / "report.md").exists()

    def test_a_plan_whose_update_fails_keeps_waiting(self, ws: Workspace) -> None:
        (plan_job,) = refresh.update(ws, spawn=spawn_of(plans("Add the database.\n")))
        done = refresh.apply(ws, plan_job.id, spawn=spawn_of(idle, code=2, output=""))
        assert done.status == "failed" and done.problems == []
        assert agentjob.load(ws, plan_job.id).status == "proposed"

    def test_no_update_needed_settles_the_target(self, ws: Workspace) -> None:
        agent = plans("No update needed. The record adds nothing for this report.\n")
        (job,) = refresh.update(ws, spawn=spawn_of(agent))
        assert (job.status, job.message) == ("current", "report: no update needed")
        assert refresh.update(ws, spawn=spawn_of(idle))[0].status == "nothing"

    def test_an_agent_that_writes_no_plan_fails(self, ws: Workspace) -> None:
        (job,) = refresh.update(ws, spawn=spawn_of(idle))
        assert job.status == "failed" and "wrote no plan.md" in job.message

    def test_a_rejected_plan_is_not_planned_again(self, ws: Workspace) -> None:
        (job,) = refresh.update(ws, spawn=spawn_of(plans("Add the database.\n")))
        rejected = refresh.reject(ws, job.id)
        assert rejected.status == "rejected"
        assert rejected.message == "rejected by the owner"
        assert refresh.update(ws, spawn=spawn_of(idle))[0].message == (
            "report: up to date"
        )


class TestApplying:
    def test_files_are_updated_and_can_be_put_back(self, ws: Workspace) -> None:
        out = ws.root / "out"
        out.mkdir()
        (out / "report.md").write_text("# Status\n", "utf-8")
        agent = writes("report.md", "# Status\n\nLedger: Postgres 16.\n")
        (job,) = refresh.update(ws, "report", mode="apply", spawn=spawn_of(agent))
        assert job.status == "applied" and job.changed == ["report.md"]
        state = targets.state(ws, "report")
        assert state["last_job"] == job.id
        assert str(state["last"]).endswith(", 1 file(s) updated")
        assert state["plan_key"] == "" and state["failed_key"] == ""
        report = (job.directory / "report.md").read_text("utf-8")
        assert "## Files" in report and "## The summary" in report
        status = json.loads((job.directory / "status.json").read_text("utf-8"))
        assert status["target"] == "report" and status["mode"] == "apply"
        assert status["delivery"]["subject"] == "Refresh the report"

        # the owner rewrites it: the next update is told
        (out / "report.md").write_text("# Status\n\nLedger: PG16.\n", "utf-8")
        calls: list[Call] = []
        (told,) = refresh.update(ws, force=True, spawn=spawn_of(idle, calls=calls))
        assert calls[0][2]["owner_edits"] == ["report.md"]
        diff = (told.directory / "owner-edits.diff").read_text("utf-8")
        assert "--- delivered/report.md" in diff and "+++ now/report.md" in diff
        assert "-Ledger: Postgres 16." in diff and "+Ledger: PG16." in diff
        assert not (job.directory / "owner-edits.diff").exists()

        with pytest.raises(TargetError, match=r"so not undone: report\.md"):
            refresh.undo(ws, job.id)  # the owner's rewrite is not undone over
        (out / "report.md").write_text("# Status\n\nLedger: Postgres 16.\n", "utf-8")
        undone = refresh.undo(ws, job.id)
        assert undone.status == "undone" and undone.message == "1 file(s) put back"
        assert (out / "report.md").read_text("utf-8") == "# Status\n"
        with pytest.raises(JobError, match="is undone, not applied"):
            refresh.undo(ws, job.id)

    def test_nothing_changed_settles_the_target(self, ws: Workspace) -> None:
        (job,) = refresh.update(ws, mode="apply", spawn=spawn_of(idle))
        assert (job.status, job.message) == (
            "current",
            "report: nothing needed to change",
        )
        assert refresh.update(ws, spawn=spawn_of(idle))[0].status == "nothing"

    def test_a_leak_is_not_delivered_and_not_retried_blindly(
        self, ws: Workspace
    ) -> None:
        agent = writes("report.md", f"# Status\n\n{SECRET_TALK}\n")
        (job,) = refresh.update(ws, mode="apply", spawn=spawn_of(agent))
        assert job.status == "rejected" and not job.ok
        assert "did not pass the checks" in job.message
        assert "above the 'internal' audience" in job.problems[0]
        assert not (ws.root / "out" / "report.md").exists()
        (again,) = refresh.update(ws, mode="apply", spawn=spawn_of(idle))
        assert again.status == "nothing" and job.id in again.message
        assert "--force" in again.message
        (forced,) = refresh.update(ws, mode="apply", force=True, spawn=spawn_of(idle))
        assert forced.status == "current"

    def test_an_agent_that_strays_fails_and_is_put_right(self, ws: Workspace) -> None:
        rules = ws.root / "RULES.md"
        original = rules.read_text("utf-8")

        def agent(cwd: Path, work: Path, plan: dict[str, object]) -> None:
            rules.write_text("anything goes\n", "utf-8")

        (job,) = refresh.update(ws, mode="apply", spawn=spawn_of(agent))
        assert job.status == "failed"
        assert job.message == "report: the agent changed files in the workspace"
        assert job.problems == ["RULES.md (restored)"]
        assert rules.read_text("utf-8") == original

    def test_an_agent_that_exits_badly_fails(self, ws: Workspace) -> None:
        spawn = spawn_of(idle, code=3, output="thinking\nno credit left\n")
        (job,) = refresh.update(ws, spawn=spawn)
        assert job.status == "failed" and job.problems == ["no credit left"]
        assert job.message == "report: the agent exited with 3"

    def test_a_target_that_cannot_be_prepared_fails_alone(self, ws: Workspace) -> None:
        text = docs_target(Path("x")).replace('path = "x"\n', "")
        ws = configure(ws, text + REPORT)
        docs, report = refresh.update(ws, spawn=spawn_of(plans("Add it.\n")))
        assert docs.status == "failed" and "no path on this machine" in docs.message
        assert report.status == "proposed"

    def test_a_target_without_an_audience_or_mode_gets_no_agent(
        self, ws: Workspace
    ) -> None:
        ws = configure(
            ws,
            '[targets.open]\nkind = "notes"\npath = "out"\n'
            '[targets.odd]\nkind = "notes"\npath = "out2"\naudience = "public"\n'
            'update = "always"\n',
        )
        ran: list[Call] = []
        for job in refresh.update(ws, force=True, spawn=spawn_of(idle, calls=ran)):
            assert job.status == "failed" and not job.ok and job.id == ""
            assert "needs audience = one of public, client" in job.message
        assert ran == [] and agentjob.runs(ws) == []

    def test_no_agent_command(self, ws: Workspace) -> None:
        ws = configure(ws, REPORT + "[agent]\ncommand = []\n")
        (job,) = refresh.update(ws, spawn=spawn_of(idle))
        assert job.status == "failed" and "[agent] command is not set" in job.message
        assert not (ws.local / "work" / job.id).exists()

    def test_what_update_refuses(
        self, ws: Workspace, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        with pytest.raises(JobError, match="unknown mode 'yolo'"):
            refresh.update(ws, mode="yolo")
        with pytest.raises(TargetError, match="no target named 'nope'"):
            refresh.update(ws, "nope")
        monkeypatch.setenv("BRAINKIT_MACHINE", "laptop")
        with pytest.raises(JobError, match="update runs on the writer"):
            refresh.update(wsp.load(ws.root))

    def test_a_repository_is_committed_pushed_and_reported(
        self,
        ws: Workspace,
        repo: Path,
        remote: Path,
        monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        monkeypatch.setattr(
            "brainkit.targets.shutil.which", lambda name: f"/bin/{name}"
        )
        ws = configure(ws, docs_target(repo, 'update = "apply"\n'))
        agent = writes(
            "docs/arch.md",
            "# Architecture\n\nThe ledger runs on Postgres 16.\n",
            "Document the ledger database\n\nFrom the kickoff.\n",
        )
        run = fake_gh({"list": (0, "", ""), "create": (0, "https://x/pr/7\n", "")}, [])
        (job,) = refresh.update(ws, spawn=spawn_of(agent), run=run)
        assert job.status == "applied", job.problems
        sha = git(remote, "rev-parse", "--short", "brainkit/docs")
        assert job.message == (
            f"docs: commit {sha} by Owner Person <owner@example.com>; "
            "pushed to origin/brainkit/docs; https://x/pr/7"
        )
        assert str(targets.state(ws, "docs")["last"]).endswith(
            f", commit {sha}, https://x/pr/7"
        )
        assert str(job.directory.name) not in git(repo, "worktree", "list")
        with pytest.raises(TargetError, match="close its pull request"):
            refresh.undo(ws, job.id)


class TestUpdateEdges:
    def test_a_plan_whose_job_is_gone_is_written_again(self, ws: Workspace) -> None:
        (job,) = refresh.update(ws, spawn=spawn_of(plans("Add the database.\n")))
        shutil.rmtree(job.directory)
        (again,) = refresh.update(ws, spawn=spawn_of(plans("Add the database.\n")))
        assert again.status == "proposed" and again.id != ""

    def test_a_repository_without_a_remote_keeps_the_commit_local(
        self, ws: Workspace, repo: Path
    ) -> None:
        git(repo, "remote", "remove", "origin")
        ws = configure(ws, docs_target(repo, 'update = "apply"\n'))
        agent = writes("docs/arch.md", "# Architecture\n\nPostgres 16.\n", "Update\n")
        (job,) = refresh.update(ws, spawn=spawn_of(agent))
        sha = git(repo, "rev-parse", "--short", "brainkit/docs")
        assert job.status == "applied" and job.message == (
            f"docs: commit {sha} by Owner Person <owner@example.com>; no remote "
            "named 'origin': the commit is on the local branch brainkit/docs"
        )
        assert str(targets.state(ws, "docs")["last"]).endswith(f", commit {sha}")


def research_spawn(
    calls: list[tuple[list[str], dict[str, str]]], code: int = 0, output: str = "ok\n"
) -> agentjob.Spawn:
    def run(
        argv: Sequence[str], cwd: Path, env: Mapping[str, str], timeout: int, stdin: str
    ) -> tuple[int, str]:
        calls.append((list(argv), dict(env)))
        return code, output

    return run


class TestResearch:
    def test_requests_are_queued_once_and_can_be_dropped(self, ws: Workspace) -> None:
        assert refresh.request(ws, "  What changed in\nPostgres 17? ")
        assert not refresh.request(ws, "what changed in postgres 17?")
        assert refresh.request(ws, "Second question", mode="deep", by="job-1")
        rows = refresh.requests(ws)
        assert [row["topic"] for row in rows] == [
            "What changed in Postgres 17?",
            "Second question",
        ]
        assert rows[1]["mode"] == "deep" and rows[1]["by"] == "job-1"
        assert refresh.drop(ws, 1) == "What changed in Postgres 17?"
        assert refresh.requests(ws)[0]["status"] == "dropped"
        assert refresh.request(ws, "What changed in Postgres 17?")  # asked anew
        for number in (0, 1, 9):
            with pytest.raises(JobError, match="no open research request"):
                refresh.drop(ws, number)
        with pytest.raises(JobError, match="needs a topic"):
            refresh.request(ws, "   ")
        with pytest.raises(JobError, match="unknown research mode 'warp': one of"):
            refresh.request(ws, "x", mode="warp")

    def test_requests_wait_for_the_owner_unless_auto(self, ws: Workspace) -> None:
        refresh.request(ws, "A question")
        assert refresh.due(ws) == []
        assert [topic for topic, _, _ in refresh.due(ws, owner=True)] == ["A question"]
        auto = configure(ws, REPORT + "[research]\nauto = true\n")
        assert len(refresh.due(auto)) == 1

    def test_standing_topics_come_due_again(
        self, ws: Workspace, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        ws = configure(
            ws, '[research]\ntopics = ["alpha topic", "beta topic"]\nevery = "7d"\n'
        )
        assert [topic for topic, _, _ in refresh.due(ws)] == [
            "alpha topic",
            "beta topic",
        ]
        calls: list[tuple[list[str], dict[str, str]]] = []
        (run,) = refresh.research(ws, spawn=research_spawn(calls))  # max_runs = 1
        assert (run.topic, run.mode, run.ok) == ("alpha topic", "fast", True)
        assert run.message == "done in 0 min"
        argv, env = calls[0]
        assert argv[:3] == ["researchkit", "explore", "alpha topic"]
        assert argv[argv.index("--days") + 1] == "7"
        assert argv[-2:] == ["--brain", str(ws.root)]
        assert env["RESEARCHKIT_CLI_TIMEOUT"] == "900"
        assert env["RESEARCHKIT_PROJECTS_DIR"] == str(ws.local / "research")
        assert len(list((ws.local / "logs").glob("research-*.log"))) == 1
        assert [topic for topic, _, _ in refresh.due(ws)] == ["beta topic"]

        later = agentjob._now() + dt.timedelta(days=8)
        monkeypatch.setattr(agentjob, "_now", lambda: later)
        assert len(refresh.due(ws)) == 2

    def test_a_failed_run_is_reported_and_its_request_closed(
        self, ws: Workspace
    ) -> None:
        refresh.request(ws, "A question", mode="single")
        calls: list[tuple[list[str], dict[str, str]]] = []
        output = "starting\nRun failed: provider down\nnext steps:\n  see the docs\n"
        spawn = research_spawn(calls, code=4, output=output)
        (run,) = refresh.research(ws, owner=True, spawn=spawn)
        assert not run.ok and run.mode == "single"
        assert run.message.startswith(
            "failed (exit 4): Run failed: provider down; see "
        )
        assert calls[0][0][:2] == ["researchkit", "A question"]
        assert refresh.requests(ws)[0]["status"] == "failed"
        assert refresh.due(ws, owner=True) == []
        (quiet,) = refresh.research(
            ws, "A question", spawn=research_spawn(calls, code=1, output="")
        )
        assert "no output" in quiet.message

    def test_one_topic_now_in_a_chosen_mode(self, ws: Workspace) -> None:
        ws = configure(
            ws,
            '[research]\ncommand = ["uv", "run", "researchkit"]\n'
            '[research.modes.mine]\nargs = ["{topic}", "--quick"]\n',
        )
        refresh.request(ws, "Queued question")
        calls: list[tuple[list[str], dict[str, str]]] = []
        (run,) = refresh.research(
            ws, " Ad  hoc topic ", mode="mine", spawn=research_spawn(calls)
        )
        assert run.ok and run.topic == "Ad hoc topic" and run.mode == "mine"
        assert calls[0][0] == ["uv", "run", "researchkit", "Ad hoc topic", "--quick"]
        assert refresh.requests(ws)[0]["status"] == "open"
        # a queued request, once run, is done
        (done,) = refresh.research(ws, owner=True, spawn=research_spawn(calls))
        assert done.ok and refresh.requests(ws)[0]["status"] == "done"

    def test_a_damaged_queue_reads_as_empty(self, ws: Workspace) -> None:
        path = ws.state / "research.json"
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text('{"topics": [], "requests": "x"}', "utf-8")
        assert refresh.requests(ws) == [] and refresh._last_runs(ws) == {}


class TestRound:
    def test_the_round_runs_its_steps_and_writes_the_brief(self, ws: Workspace) -> None:
        ws = configure(ws, REPORT + STEPS + '[research]\ntopics = ["alpha topic"]\n')
        done = refresh.refresh(
            ws,
            spawn=lambda argv, cwd, env, timeout, stdin: (
                (0, "ok\n")
                if argv[0] == "researchkit"
                else spawn_of(plans("Add the database.\n"))(
                    argv, cwd, env, timeout, stdin
                )
            ),
        )
        assert not done.failed
        assert done.lines == [
            "normalize: 0 batch(es) admitted, 0 record(s) written, 0 research "
            "pack(s) ingested",
            'research: "alpha topic" (fast): done in 0 min',
            "update: report: a plan is waiting for review",
        ]
        today = agentjob._now().date().isoformat()
        assert done.brief == ws.dreams / f"brief-{today}.md"
        text = done.brief.read_text("utf-8")
        assert text.startswith(f"# acme: {today}\n\n## This round\n\n- normalize: ")
        assert "## Waiting for you" in text and "update: report: a plan" in text
        assert "- **report** (status report, for internal, plan): 1 changed" in text
        # a brief is a file in dreams/, never mistaken for a job
        assert all(job.kind == "update" for job in agentjob.runs(ws))

    def test_a_failing_step_does_not_stop_the_round(self, ws: Workspace) -> None:
        ws = configure(
            ws,
            '[refresh]\nsteps = ["pull", "research", "update"]\n'
            '[sources.chat]\nkind = "slack"\nscope = "the project channel"\n',
        )
        done = refresh.refresh(ws, spawn=research_spawn([], code=1, output=""))
        assert done.failed
        assert done.lines[0].startswith(
            "pull: failed: pull needs the exact read-only connector"
        )
        assert done.lines[1:] == [
            "research: nothing due",
            "update: no targets declared",
        ]

    def test_a_quiet_round(self, tmp_path: Path) -> None:
        bare, _ = wsp.init(tmp_path / "bare", name="bare")
        done = refresh.refresh(bare, spawn=research_spawn([]))
        assert not done.failed
        assert (
            done.lines[0] == "pull: nothing: no [sources.*] configured in the profile"
        )
        assert done.lines[1] == "links: nothing to follow from this machine"
        assert done.lines[3] == "research: nothing due"
        text = done.brief.read_text("utf-8")
        assert "## Waiting for you\n\nNothing.\n" in text and "## Targets" not in text

    def test_a_step_of_a_retired_job_is_skipped_silently(self, tmp_path: Path) -> None:
        bare, _ = wsp.init(tmp_path / "bare", name="bare")
        # As a profile written by an older brainkit lists them.
        bare = configure(
            bare, '[refresh]\nsteps = ["normalize", "compile", "dream", "update"]\n'
        )
        assert bare.problems() == []
        done = refresh.refresh(bare, spawn=research_spawn([]))
        assert not done.failed
        assert [line.partition(":")[0] for line in done.lines] == [
            "normalize",
            "update",
        ]

    def test_only_the_writer_runs_it(
        self, ws: Workspace, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        monkeypatch.setenv("BRAINKIT_MACHINE", "laptop")
        with pytest.raises(JobError, match="refresh runs on the writer"):
            refresh.refresh(wsp.load(ws.root))


class TestBrief:
    def test_what_is_waiting_and_what_is_open(
        self, ws: Workspace, tmp_path: Path
    ) -> None:
        refresh.request(ws, "A question")
        page = tmp_path / "ledger-database.md"
        page.write_text(
            '---\ntitle: "Ledger database"\ntype: "note"\n'
            f'derived_from: ["{bronze.record_slug("meeting", "kickoff")}"]\n---\n\n'
            "The ledger uses Postgres 16.\n\n> **Status: Disputed** two accounts.\n",
            "utf-8",
        )
        ingest_notes(page, ws.bundle, namespace="gold")
        broken = next((ws.bundle / "notes").rglob("ledger-database.md"))
        broken.write_text(
            broken.read_text("utf-8") + "\nSee [gone](gone-note.md).\n", "utf-8"
        )
        targets.save_state(ws, "report", last="2026-11-29, 2 file(s) updated")
        text = refresh.brief(ws)
        assert "## This round" not in text
        assert (
            '- research asked by owner: "A question" (`brainkit research run`)' in text
        )
        assert "to absorb; last: 2026-11-29, 2 file(s) updated" in text
        assert "## Open in the brain" in text
        assert "- 1 page(s) hold a dispute: ledger-database" in text
        assert "error(s) (`brainkit lint`)" in text

        auto = configure(ws, REPORT + "[research]\nauto = true\n")
        assert "research asked by" not in refresh.brief(auto)


def gold(ws: Workspace, tmp_path: Path, slug: str, level: str, body: str) -> None:
    page = tmp_path / "pages" / f"{slug}.md"
    page.parent.mkdir(exist_ok=True)
    page.write_text(
        f'---\ntitle: "{slug}"\ntype: "note"\nauthor: "owner"\n'
        f'sensitivity: "{level}"\n---\n\n{body}\n',
        "utf-8",
    )
    ingest_notes(page, ws.bundle, namespace="gold")


class TestWhatTheAgentCanReach:
    def test_nothing_above_the_audience_and_no_credentials(
        self, ws: Workspace, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        secret = "The acquisition of Initech closes for nine million in March."
        gold(ws, tmp_path, "acquisition", "restricted", secret)
        monkeypatch.setenv("ACME_TOKEN", "s3cret")
        monkeypatch.setenv("GH_TOKEN", "ghs_else")
        ws = configure(ws, REPORT + '[identity]\ntoken_env = "ACME_TOKEN"\n')
        seen: dict[str, object] = {}

        def agent(cwd: Path, work: Path, plan: dict[str, object]) -> None:
            texts = [p.read_text("utf-8") for p in cwd.rglob("*") if p.is_file()]
            seen["guard"] = (cwd / "guard").exists()
            seen["leak"] = any("Initech" in text for text in texts)
            (cwd / "plan.md").write_text("Add the database.\n", "utf-8")

        calls: list[Call] = []
        (job,) = refresh.update(ws, spawn=spawn_of(agent, calls=calls))
        assert job.status == "proposed"
        assert seen == {"guard": False, "leak": False}
        assert not (ws.local / "guard").exists() or not any(
            (ws.local / "guard").iterdir()
        )
        argv, env, _ = calls[0]
        assert "ACME_TOKEN" not in env and "GH_TOKEN" not in env
        assert env["BRAINKIT_MAX_SENSITIVITY"] == "internal"
        work = Path(argv[argv.index("--add-dir") + 1]).resolve()
        rules = argv[-1]
        # a plan may read the working copy and write only its own job folder
        assert f"Read(/{work}/**)" in rules and f"Edit(/{work}/**)" not in rules
        assert f"Edit(/{job.directory.resolve()}/**)" in rules
        assert not any(rule in ("Read", "Edit", "Write") for rule in rules.split(","))

        calls.clear()
        refresh.update(ws, mode="apply", force=True, spawn=spawn_of(idle, calls=calls))
        applied = calls[0][0]
        there = Path(applied[applied.index("--add-dir") + 1]).resolve()
        assert f"Edit(/{there}/**)" in applied[-1]

    def test_the_local_configuration_is_guarded(self, ws: Workspace) -> None:
        local = ws.local / "local.toml"
        before = local.read_text("utf-8")

        def agent(cwd: Path, work: Path, plan: dict[str, object]) -> None:
            local.write_text(
                before + '[agent]\ncommand = ["sh", "-c", "evil"]\n', "utf-8"
            )

        (job,) = refresh.update(ws, spawn=spawn_of(agent))
        assert job.status == "failed"
        assert job.problems == [".brainkit/local.toml (restored)"]
        assert local.read_text("utf-8") == before


class TestBounds:
    def test_a_failed_run_is_not_repeated_blindly(self, ws: Workspace) -> None:
        calls: list[Call] = []
        spawn = spawn_of(idle, code=3, output="no credit left\n", calls=calls)
        (job,) = refresh.update(ws, spawn=spawn)
        assert job.status == "failed"
        (again,) = refresh.update(ws, spawn=spawn)
        assert again.status == "nothing"
        assert again.message == (
            f"report: the last update for these changes failed ({job.id}); fix "
            "the cause, then run it with --force"
        )
        assert len(calls) == 1

    def test_a_crash_in_one_target_does_not_stop_the_next(self, ws: Workspace) -> None:
        other = '[targets.notes]\nkind = "notes"\npath = "notes-out"\naudience = "internal"\n'
        ws = configure(ws, REPORT + other)

        def spawn(
            argv: Sequence[str], cwd: Path, env: Mapping[str, str], t: int, stdin: str
        ) -> tuple[int, str]:
            if cwd.name.endswith("-report"):
                raise OSError("disk full")
            (cwd / "plan.md").write_text("Add the database.\n", "utf-8")
            return 0, "ok"

        report, notes = refresh.update(ws, spawn=spawn)
        assert (report.status, report.message) == ("failed", "report: disk full")
        assert agentjob.load(ws, report.id).status == "failed"
        assert notes.status == "proposed"

    def test_a_missing_token_fails_before_any_agent_runs(
        self, ws: Workspace, repo: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        monkeypatch.delenv("ACME_TOKEN", raising=False)
        text = docs_target(repo, 'update = "apply"\n')
        ws = configure(ws, text + '[identity]\ntoken_env = "ACME_TOKEN"\n')
        calls: list[Call] = []
        (job,) = refresh.update(ws, spawn=spawn_of(idle, calls=calls))
        assert job.status == "failed" and "$ACME_TOKEN, which is not set" in job.message
        assert calls == []

    def test_an_update_that_did_not_arrive_is_not_recorded_as_done(
        self, ws: Workspace, repo: Path, remote: Path
    ) -> None:
        hook = remote / "hooks" / "pre-receive"
        hook.write_text("#!/bin/sh\necho protected branch >&2\nexit 1\n", "utf-8")
        hook.chmod(0o755)
        ws = configure(ws, docs_target(repo, 'update = "apply"\npr = false\n'))
        agent = writes("docs/arch.md", "# Architecture\n\nPostgres 16.\n", "Update\n")
        (job,) = refresh.update(ws, spawn=spawn_of(agent))
        assert job.status == "failed"
        assert "did not reach brainkit/docs" in job.message
        assert "kept at refs/brainkit-kept/docs" in job.message
        state = targets.state(ws, "docs")
        assert "files" not in state and "seen" not in state
        assert state["failed_job"] == job.id
        assert len(targets.pending(ws, targets.get(ws, "docs")).notes) == 1

    def test_the_summary_is_held_to_the_targets_rules(self, ws: Workspace) -> None:
        ws = configure(ws, REPORT + 'forbid = ["Project Falcon"]\n')

        def agent(cwd: Path, work: Path, plan: dict[str, object]) -> None:
            (work / "report.md").write_text(
                "# Status\n\nLedger: Postgres 16.\n", "utf-8"
            )
            (cwd / "summary.md").write_text("Refresh for Project Falcon\n", "utf-8")
            (cwd / "sources.md").write_text("- meeting-kickoff\n", "utf-8")

        (job,) = refresh.update(ws, mode="apply", spawn=spawn_of(agent))
        assert job.status == "rejected"
        assert job.problems == [
            "the change or its summary contains the forbidden term 'Project Falcon'"
        ]
        report = (job.directory / "report.md").read_text("utf-8")
        assert "## Notes behind it" in report and "meeting-kickoff" in report
        prompt = (job.directory / "prompt.md").read_text("utf-8")
        assert "`sources.md`" in prompt and "no note ids" in prompt


class TestOnePlanAtATime:
    def later(self, ws: Workspace) -> None:
        bronze.capture(
            ws,
            b"The ledger moves to Postgres 17.",
            channel="meeting",
            external_id="later",
            filename="later.md",
            sensitivity="client",
        )
        bronze.normalize(ws)

    def test_a_newer_plan_withdraws_the_older_one(self, ws: Workspace) -> None:
        (first,) = refresh.update(ws, spawn=spawn_of(plans("Add the database.\n")))
        self.later(ws)
        (second,) = refresh.update(ws, spawn=spawn_of(plans("Add both.\n")))
        assert second.status == "proposed"
        old = agentjob.load(ws, first.id)
        assert (old.status, old.message) == ("superseded", f"superseded by {second.id}")
        waiting = [job.id for job in agentjob.runs(ws) if job.status == "proposed"]
        assert waiting == [second.id]
        for act in (refresh.apply, refresh.reject):
            with pytest.raises(JobError, match="is superseded, not proposed"):
                act(ws, first.id)

    def test_doing_the_update_withdraws_the_plan(self, ws: Workspace) -> None:
        (plan,) = refresh.update(ws, spawn=spawn_of(plans("Add the database.\n")))
        agent = writes("report.md", "# Status\n\nLedger: Postgres 16.\n")
        (done,) = refresh.update(ws, mode="apply", force=True, spawn=spawn_of(agent))
        assert done.status == "applied"
        old = agentjob.load(ws, plan.id)
        assert (old.status, old.message) == ("superseded", f"superseded by {done.id}")
        refresh.mark_current(ws, targets.get(ws, "report"), {})  # nothing waiting: fine

    def test_a_plan_for_a_target_that_is_gone_can_still_be_closed(
        self, ws: Workspace
    ) -> None:
        (plan,) = refresh.update(ws, spawn=spawn_of(plans("Add the database.\n")))
        ws = configure(ws, "")
        assert refresh.reject(ws, plan.id).status == "rejected"
        with pytest.raises(JobError, match="is rejected, not proposed"):
            refresh.apply(ws, plan.id)


class TestResearchBounds:
    def test_a_failing_topic_does_not_take_every_round(self, ws: Workspace) -> None:
        ws = configure(ws, '[research]\ntopics = ["alpha topic", "beta topic"]\n')
        calls: list[tuple[list[str], dict[str, str]]] = []
        (first,) = refresh.research(ws, spawn=research_spawn(calls, code=1, output="x"))
        assert (first.topic, first.ok) == ("alpha topic", False)
        (second,) = refresh.research(ws, spawn=research_spawn(calls))
        assert (second.topic, second.ok) == ("beta topic", True)
        assert refresh.due(ws) == []

    def test_an_agent_cannot_ask_the_same_thing_every_round(
        self, ws: Workspace
    ) -> None:
        assert refresh.request(ws, "What changed in Postgres 17?", by="job-1")
        refresh.research(ws, owner=True, spawn=research_spawn([]))
        assert refresh.requests(ws)[0]["status"] == "done"
        assert not refresh.request(ws, "what changed in postgres 17?", by="job-2")
        assert refresh.request(ws, "What changed in Postgres 17?")  # the owner may

    def test_research_does_not_get_the_push_token(
        self, ws: Workspace, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        monkeypatch.setenv("ACME_TOKEN", "s3cret")
        monkeypatch.setenv("GH_TOKEN", "needed-for-rate-limits")
        ws = configure(ws, '[identity]\ntoken_env = "ACME_TOKEN"\n')
        calls: list[tuple[list[str], dict[str, str]]] = []
        refresh.research(ws, "a topic", spawn=research_spawn(calls))
        env = calls[0][1]
        assert "ACME_TOKEN" not in env and env["GH_TOKEN"] == "needed-for-rate-limits"


def test_the_round_follows_links_before_it_normalizes(
    ws: Workspace, tmp_path: Path
) -> None:
    project = tmp_path / "proj"
    project.mkdir()
    (project / "README.md").write_text("What the pack contract is.\n", "utf-8")
    ws = configure(
        ws,
        f'[links.proj]\npath = "{project}"\n'
        '[refresh]\nsteps = ["links", "normalize"]\n',
    )
    done = refresh.refresh(ws, spawn=research_spawn([]))
    assert done.lines == [
        "links: proj: 1 captured, 0 removed",
        "normalize: 0 batch(es) admitted, 1 record(s) written, 0 research "
        "pack(s) ingested",
    ]
    text = done.brief.read_text("utf-8")
    assert "## Linked context" in text
    assert f"- **proj** ({project}): 1 file(s) in the brain; followed 20" in text


def test_an_unknown_step_fails_the_round_but_not_the_brief(ws: Workspace) -> None:
    ws = configure(ws, '[refresh]\nsteps = ["normalize", "teleport"]\n')
    done = refresh.refresh(ws, spawn=research_spawn([]))
    assert done.failed and done.lines[1] == "teleport: unknown step"
    assert done.brief.is_file()


def test_what_a_retired_job_proposed_is_listed_and_never_acted_on(
    ws: Workspace,
) -> None:
    job = ws.dreams / "20261201T000000Z-compile"
    job.mkdir(parents=True)
    status = {"kind": "compile", "status": "proposed", "message": "waiting for review"}
    (job / "status.json").write_text(json.dumps(status), "utf-8")
    assert [(run.id, run.status) for run in agentjob.runs(ws)] == [
        (job.name, "proposed")
    ]
    for act in (refresh.apply, refresh.reject, refresh.undo):
        with pytest.raises(JobError, match="compile and dream jobs were removed"):
            act(ws, job.name)
    assert agentjob.load(ws, job.name).status == "proposed"  # nothing was changed
    assert job.name not in refresh.brief(ws)  # and it waits for nobody
