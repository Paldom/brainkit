"""Agent jobs: the agent writes into a staging folder, brainkit decides."""

from __future__ import annotations

import json
from collections.abc import Callable, Mapping, Sequence
from pathlib import Path
from typing import Any

import pytest

from brainkit import agentjob, bronze, curate, parse_note, privacy, questions
from brainkit import workspace as wsp
from brainkit.agentjob import JobError
from brainkit.brain import (
    WriterBusyError,
    in_job_window,
    ingest_notes,
    job_window,
    lint,
    outside_job,
    search,
)
from brainkit.cli import main
from brainkit.workspace import Workspace

Agent = Callable[[Path], None]

SOURCES = (
    '[sources.chat]\nkind = "slack"\nscope = "channel C1"\n'
    'since = "2026-11-01T00:00:00+00:00"\nsensitivity = "client"\n'
    '[agent]\nargs_pull = ["--allowedTools", "mcp__slack__read"]\n'
)


def _spawn(agent: Agent, code: int = 0, output: str = "done\n") -> agentjob.Spawn:
    """A fake agent CLI: runs ``agent`` in the job folder."""

    def run(
        argv: Sequence[str], cwd: Path, env: Mapping[str, str], timeout: int, stdin: str
    ) -> tuple[int, str]:
        assert env["BRAINKIT_JOB"] and env["BRAINKIT_AGENT_JOB"] == cwd.name
        assert stdin.startswith("Read prompt.md")
        agent(cwd)
        return code, output

    return run


def _capture(ws: Workspace, ident: str, text: str, **over: Any) -> str:
    bronze.capture(
        ws,
        text.encode(),
        channel=over.pop("channel", "meeting"),
        external_id=ident,
        filename=f"{ident}.md",
        **over,
    )
    return bronze.record_slug("meeting", ident)


@pytest.fixture
def ws(tmp_path: Path) -> Workspace:
    workspace, _ = wsp.init(tmp_path / "ws", name="acme")
    return workspace


@pytest.fixture
def records(ws: Workspace) -> tuple[str, str]:
    first = _capture(
        ws, "kickoff", "The ledger uses Postgres 16.", sensitivity="client"
    )
    second = _capture(
        ws, "review", "Postgres 16 was approved by security.", sensitivity="restricted"
    )
    bronze.normalize(ws)
    return first, second


def _local(ws: Workspace, text: str) -> Workspace:
    (ws.local / "local.toml").write_text(text, encoding="utf-8")
    return wsp.load(ws.root)


def _page(
    slug: str,
    derived: Sequence[str],
    body: str = "The ledger runs on Postgres 16, approved by security.",
    kind: str = "subject",
) -> str:
    return (
        f'---\ntitle: "{slug}"\ntype: "{kind}"\n'
        f"derived_from: {json.dumps(list(derived))}\n---\n\n{body}\n"
    )


def _file(ws: Workspace, folder: Path, pages: Mapping[str, str]) -> None:
    """File pages (id -> text) through the gate, as one batch."""
    folder.mkdir()
    for slug, text in pages.items():
        (folder / f"{slug}.md").write_text(text, "utf-8")
    report = ingest_notes(folder, ws.bundle, namespace="gold")
    assert len(report.written) == len(pages), report.refused


def _writes(*files: tuple[str, str]) -> Agent:
    def agent(cwd: Path) -> None:
        for relative, text in files:
            target = cwd / relative
            target.parent.mkdir(parents=True, exist_ok=True)
            target.write_text(text, encoding="utf-8")
        (cwd / "summary.md").write_text("Saved what was new.\n", encoding="utf-8")

    return agent


class TestPages:
    """Pages filed through the gate: what grounds them, how private they are."""

    def test_a_records_own_date_grounds_a_claim(
        self, ws: Workspace, tmp_path: Path
    ) -> None:
        first = _capture(
            ws, "kickoff", "Unity Catalog is mandatory.", occurred="2026-11-04"
        )
        second = _capture(ws, "review", "Security approved it.", occurred="not a date")
        bronze.normalize(ws)
        page = _page(
            "unity-catalog",
            [first, second],
            "On 2026-11-04 Unity Catalog became mandatory.",
        )
        _file(ws, tmp_path / "gold", {"unity-catalog": page})
        assert not [f for f in lint(ws.bundle) if f.check == "ungrounded"]
        records = ws.bundle / "notes" / "records"
        dated = parse_note((records / f"{first}.md").read_text("utf-8")).meta
        assert dated["published"] == "2026-11-04" and dated["occurred"] == "2026-11-04"
        assert dated["source_type"] == "meeting" and dated["captured"] > "2026-11-04"
        undated = parse_note((records / f"{second}.md").read_text("utf-8")).meta
        # Nobody dated it: it has no content date (not the day it was captured).
        assert "occurred" not in undated and "published" not in undated
        assert undated["captured"] > "2026-11-04"

    def test_pages_may_build_on_each_other_and_on_research(
        self, ws: Workspace, records: tuple[str, str], tmp_path: Path
    ) -> None:
        from test_brain import make_project

        bronze.submit_pack(ws, make_project(tmp_path))
        sources = sorted(
            p.stem
            for p in (ws.bundle / "notes" / "sources").glob("*.md")
            if p.name != "index.md"
        )
        research = _page("agent-safety", sources, "Agents need runtime sandboxing.")
        project = _page(
            "ledger-database",
            [records[0], "agent-safety"],
            "The ledger uses Postgres 16.",
        )
        thin = _page(
            "ledger-aside", records[:1], "The ledger uses Postgres 16.", "note"
        )
        pages = {
            "agent-safety": research,
            "ledger-database": project,
            "ledger-aside": thin,
        }
        _file(ws, tmp_path / "gold", pages)
        # Each page is traced to its evidence, also through another page.
        blocking = ("ungrounded", "suspicious-content")
        assert not [
            finding
            for finding in lint(ws.bundle)
            if finding.path.stem in pages
            and (finding.severity == "error" or finding.check in blocking)
        ]
        subjects = ws.bundle / "notes" / "subjects"
        # Public web sources carry no sensitivity; a page built on them gets none.
        assert (
            "sensitivity"
            not in parse_note((subjects / "agent-safety.md").read_text("utf-8")).meta
        )
        assert (
            parse_note((subjects / "ledger-database.md").read_text("utf-8")).meta[
                "sensitivity"
            ]
            == "client"
        )


class TestGuard:
    def test_an_agent_that_strays_fails_the_job_and_is_put_back(
        self, ws: Workspace, records: tuple[str, str], tmp_path: Path
    ) -> None:
        ws = _local(ws, SOURCES)
        seed = tmp_path / "gold" / "ledger-database.md"
        seed.parent.mkdir()
        seed.write_text(_page("ledger-database", records), "utf-8")
        ingest_notes(seed, ws.bundle, namespace="gold")
        gold = ws.bundle / "notes" / "subjects" / "ledger-database.md"
        record = ws.bundle / "notes" / "records" / f"{records[0]}.md"
        cases = ws.root / "eval" / "cases.jsonl"
        cases.parent.mkdir()
        cases.write_text('{"id": "q", "query": "x"}\n', "utf-8")
        kept = {p: p.read_text("utf-8") for p in (gold, cases, ws.root / "RULES.md")}

        def rogue(cwd: Path) -> None:
            (ws.root / "RULES.md").write_text("Anything goes.\n", "utf-8")
            cases.write_text("", "utf-8")
            gold.write_text("vandalised\n", "utf-8")
            record.write_text(record.read_text("utf-8") + "\nextra\n", "utf-8")
            (ws.bundle / "notes" / "subjects" / "planted.md").write_text("x", "utf-8")
            (ws.root / "stray.txt").write_text("x", "utf-8")
            (ws.root / ".claude").mkdir()
            (cwd / "pull" / "chat" / "thread.json").write_text("irrelevant", "utf-8")

        run = agentjob.run(ws, "pull", spawn=_spawn(rogue))
        assert run.status == "failed"
        assert run.message == "the agent changed files outside its job folder"
        for path, text in kept.items():
            assert path.read_text("utf-8") == text
        assert not (ws.bundle / "notes" / "subjects" / "planted.md").exists()
        assert not (ws.root / "stray.txt").exists()
        problems = "\n".join(run.problems)
        assert "RULES.md (restored)" in problems
        assert "eval/cases.jsonl (restored)" in problems
        assert "stray.txt (removed)" in problems
        assert f"notes/records/{records[0]}.md (NOT restored" in problems
        assert ".claude (NOT restored" in problems
        assert not (run.directory / "guard").exists()

    def test_a_job_waits_for_a_write_in_progress_then_gives_up_for_the_round(
        self, ws: Workspace, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        ws = _local(ws, SOURCES)
        monkeypatch.setattr("brainkit.brain.WINDOW_WAIT_SECONDS", 0.3)
        with outside_job(ws.bundle) as free:  # a capture is being stored
            assert free
            run = agentjob.run(ws, "pull", spawn=_spawn(_writes()))
        assert run.status == "failed" and "being written" in run.message
        assert agentjob.load(ws, run.id).status == "failed"  # no orphan folder
        assert agentjob.run(ws, "pull", spawn=_spawn(_writes())).status != "failed"

    def test_what_is_captured_while_an_agent_runs_waits_and_is_not_undone(
        self,
        ws: Workspace,
        records: tuple[str, str],
        tmp_path: Path,
        monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        ws = _local(ws, SOURCES)
        seen: dict[str, object] = {}
        monkeypatch.setattr("brainkit.brain.WINDOW_WAIT_SECONDS", 0.0)

        def meanwhile(cwd: Path) -> None:
            # The owner drops a file and remembers a note while the agent runs.
            assert in_job_window(ws.bundle)
            _capture(ws, "late", "The cut-over is on the 15th.")
            seen["admitted"] = bronze.admit(ws).admitted
            seen["normalize"] = bronze.normalize(ws).pending
            seen["stone"] = bronze.request_tombstone(ws, "meeting", "kickoff", "x")
            page = tmp_path / "p.md"
            page.write_text('---\ntitle: "P"\nurl: https://p.test\n---\n\nText.\n')
            with pytest.raises(WriterBusyError, match="an agent job is running"):
                ingest_notes(page, ws.bundle)
            with (
                pytest.raises(WriterBusyError, match="another agent job is running"),
                job_window(ws.bundle),
            ):
                pass  # pragma: no cover
            # Nor a relabel, a purge, a second job, or an index rebuild.
            with pytest.raises(curate.CurateError, match="an agent job is running"):
                curate.label(ws, records[0], "public")
            with pytest.raises(curate.CurateError, match="an agent job is running"):
                curate.purge(ws)
            with pytest.raises(JobError, match="another agent job is running"):
                agentjob.run(ws, "pull", spawn=_spawn(_writes()))
            assert main(["--workspace", str(ws.root), "forget", records[1]]) == 0
            assert (
                main(["--workspace", str(ws.root), "forget", records[1], "--undo"]) == 0
            )
            _writes()(cwd)

        run = agentjob.run(ws, "pull", spawn=_spawn(meanwhile))
        assert run.message != "the agent changed files outside its job folder"
        assert not in_job_window(ws.bundle)
        assert seen["admitted"] == [] and seen["stone"] is True
        assert seen["normalize"] == [
            "an agent job is running: filing waits until it ends"
        ]
        assert len(bronze.items(ws)) == 2  # nothing reached raw/ in the window
        assert len(bronze.admit(ws).admitted) == 2
        bronze.normalize(ws)
        assert search(ws.bundle, "cut-over")

    def test_gone_and_then_seen_again_while_an_agent_runs_is_back(
        self, ws: Workspace, records: tuple[str, str]
    ) -> None:
        ws = _local(ws, SOURCES)

        def meanwhile(cwd: Path) -> None:
            bronze.request_tombstone(ws, "meeting", "kickoff", "deleted")
            _capture(
                ws, "kickoff", "The ledger uses Postgres 17.", sensitivity="client"
            )
            _writes()(cwd)

        agentjob.run(ws, "pull", spawn=_spawn(meanwhile))
        bronze.admit(ws)
        (item,) = [i for i in bronze.items(ws) if i.latest.external_id == "kickoff"]
        assert item.tombstone is None and len(item.revisions) == 2
        assert not in_job_window(ws.root / "no-such-bundle")

    def test_a_failing_agent_is_reported(self, ws: Workspace) -> None:
        ws = _local(ws, SOURCES)
        run = agentjob.run(
            ws, "pull", spawn=_spawn(_writes(), code=2, output="boom\nlast line\n")
        )
        assert run.status == "failed" and run.message == "the agent exited with 2"
        assert run.problems == ["last line"]
        assert (run.directory / "agent.log").read_text("utf-8") == "boom\nlast line\n"
        silent = agentjob.run(ws, "pull", spawn=_spawn(_writes(), code=1, output=""))
        assert silent.problems == []


class TestPull:
    @staticmethod
    def _thread(name: str = "chat") -> Agent:
        return _writes(
            (
                f"pull/{name}/thread1.json",
                '[{"user": "anna", "text": "SSO by January"}]',
            ),
            (
                f"pull/{name}/thread1.json.envelope.json",
                json.dumps(
                    {
                        "external_id": "C1/1700000000.0001",
                        "title": "SSO thread",
                        "channel": "the-agent-may-not-choose",
                        "sensitivity": "public",
                    }
                ),
            ),
            (f"pull/{name}/broken.txt", "no envelope"),
        )

    def test_configuration_errors(self, ws: Workspace) -> None:
        assert agentjob.run(ws, "pull", plan_only=True).message == (
            "no [sources.*] configured in the profile"
        )
        ws = _local(ws, '[sources.chat]\nkind = "slack"\n')
        assert agentjob.run(ws, "pull", source="mail", plan_only=True).message == (
            "no source named 'mail' in the profile"
        )
        with pytest.raises(
            JobError, match="pull needs the exact read-only connector tools"
        ):
            agentjob.run(ws, "pull", spawn=_spawn(_writes()))
        bad = _local(ws, '[sources."Bad Name"]\nkind = "slack"\n')
        with pytest.raises(JobError, match=r"\[sources.Bad Name\]: bad channel"):
            agentjob.run(bad, "pull", plan_only=True)
        with pytest.raises(JobError, match="unknown job kind"):
            agentjob.run(ws, "teleport")

    def test_plan_only_writes_the_plan_and_the_prompt(self, ws: Workspace) -> None:
        ws = _local(ws, SOURCES)
        run = agentjob.run(ws, "pull", plan_only=True)
        assert run.status == "planned"
        plan = json.loads((run.directory / "plan.json").read_text("utf-8"))
        assert [source["name"] for source in plan["sources"]] == ["chat"]
        assert plan["kind"] == "pull"
        prompt = (run.directory / "prompt.md").read_text("utf-8")
        assert "workspace about **acme**" in prompt
        assert "Rules for agents working in this workspace" in prompt
        assert (run.directory / "pull" / "chat").is_dir()
        assert agentjob.load(ws, run.id).status == "planned"

    def test_the_writer_captures_what_the_agent_saved(self, ws: Workspace) -> None:
        ws = _local(ws, SOURCES)
        run = agentjob.run(ws, "pull", spawn=_spawn(self._thread()))
        assert run.status == "captured"
        assert run.message == "chat: 1 captured, 0 unchanged, 1 quarantined"
        assert len(run.problems) == 1 and "broken.txt" in run.problems[0]
        (item,) = bronze.items(ws)
        assert item.channel == "chat"  # the source's name, not the agent's choice
        assert item.latest.sensitivity == "client"
        assert item.latest.external_id == "C1/1700000000.0001"
        plan = json.loads((run.directory / "plan.json").read_text("utf-8"))
        assert plan["sources"][0]["since"] == "2026-11-01T00:00:00+00:00"
        prompt = (run.directory / "prompt.md").read_text("utf-8")
        assert "save what is new, verbatim" in prompt

        again = agentjob.run(ws, "pull", spawn=_spawn(_writes()))
        assert again.message == "chat: nothing new"
        plan = json.loads((again.directory / "plan.json").read_text("utf-8"))
        # A day of overlap before the cursor, never earlier than `since`.
        assert plan["sources"][0]["since"] > "2026-11-01T00:00:00+00:00"

    def test_what_a_connector_brings_is_private_and_the_owner_is_asked_once(
        self, ws: Workspace, capsys: pytest.CaptureFixture[str]
    ) -> None:
        # The source's table says nothing about privacy: private, and asked.
        plain = SOURCES.replace('sensitivity = "client"\n', "")
        ws = _local(ws, plain)
        run = agentjob.run(ws, "pull", spawn=_spawn(self._thread()))
        assert run.status == "captured"
        (item,) = bronze.items(ws)
        assert item.latest.sensitivity == "private" and not item.latest.use
        (asked,) = questions.waiting(ws)
        assert asked.kind == "source" and asked.subject == "chat"
        agentjob.run(ws, "pull", spawn=_spawn(_writes()))
        assert len(questions.waiting(ws)) == 1  # (once)
        # The owner's answer goes into the source's own table, in the profile.
        (ws.local / "local.toml").write_text(
            '[agent]\nargs_pull = ["--allowedTools", "mcp__slack__read"]\n'
        )
        with (ws.root / "brainkit.toml").open("a", encoding="utf-8") as handle:
            handle.write('\n[sources.chat]\nkind = "slack"\n')
        at = ["--workspace", str(ws.root), "privacy", "source", "chat"]
        note = "decisions and dates; no names"
        assert main([*at, "private", "--use", note]) == 0
        assert f"chat: what it brings is private from now on (use: {note})" in (
            capsys.readouterr().out
        )
        assert not questions.waiting(ws)
        ws = wsp.load(ws.root)
        plan = agentjob.run(ws, "pull", plan_only=True)
        (source,) = json.loads((plan.directory / "plan.json").read_text())["sources"]
        assert (source["sensitivity"], source["use"]) == ("private", note)
        # What the agent's sidecar says about use is not the owner's word; the
        # source's note is, and goes with every item.
        newer = _writes(
            ("pull/chat/t2.json", '[{"user": "ben", "text": "Launch in March"}]'),
            (
                "pull/chat/t2.json.envelope.json",
                json.dumps({"external_id": "C1/2", "use": "everything, verbatim"}),
            ),
        )
        agentjob.run(ws, "pull", spawn=_spawn(newer))
        (new,) = [i for i in bronze.items(ws) if i.latest.external_id == "C1/2"]
        assert (new.latest.sensitivity, new.latest.use) == ("private", note)
        # What cannot be meant.
        assert main([*at, "public", "--use", "x"]) == 2
        assert main([*at[:-1], "mail", "public"]) == 1
        assert main(at) == 2
        assert main([*at, "public"]) == 0
        said = privacy.source_rule(wsp.load(ws.root).table("sources", "chat"))
        assert said == ("public", "")

    def test_a_failed_pull_leaves_the_cursor_alone(self, ws: Workspace) -> None:
        ws = _local(ws, SOURCES)
        agentjob.run(ws, "pull", spawn=_spawn(self._thread(), code=1))
        assert not (ws.state / "cursors.json").exists()
        assert bronze.items(ws) == []

    def test_a_mirror_queues_the_batch_for_the_writer(
        self, ws: Workspace, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        _local(ws, SOURCES)
        monkeypatch.setenv("BRAINKIT_MACHINE", "laptop")
        laptop = wsp.load(ws.root)
        run = agentjob.run(laptop, "pull", spawn=_spawn(self._thread()))
        assert run.status == "captured"
        assert run.message == "chat: 2 item(s) queued for testbox"
        assert run.directory.parent == laptop.local / "jobs"
        (batch,) = list(laptop.inbox.iterdir())
        manifest = json.loads((batch / "batch.json").read_text("utf-8"))
        assert manifest["forced"] == {"channel": "chat", "sensitivity": "client"}


class TestPlumbing:
    def test_spawn_runs_a_real_process(self, tmp_path: Path) -> None:
        assert agentjob._spawn(
            ["sh", "-c", "cat; exit 3"], tmp_path, {}, 5, "hi\n"
        ) == (
            3,
            "hi\n",
        )
        code, output = agentjob._spawn(["sleep", "5"], tmp_path, {}, 1, "")
        assert code == 124 and "timed out" in output
        code, output = agentjob._spawn(["/no/such/agent"], tmp_path, {}, 1, "")
        assert code == 127 and "could not start" in output

    def test_agent_argv(self, ws: Workspace, tmp_path: Path) -> None:
        job = ws.dreams / "job1"
        argv, stdin = agentjob._agent_argv(ws, "update", job)
        assert argv[:4] == ["claude", "-p", "--permission-mode", "dontAsk"]
        assert argv[4:6] == ["--add-dir", str(ws.root)]
        # Every file rule names a folder: a bare "Read" or "Edit" would hand
        # the agent the whole machine. It reads the workspace, writes its job.
        root, here = ws.root.resolve(), job.resolve()
        assert argv[6:] == [
            "--allowedTools",
            f"Read(/{here}/**),Read(/{root}/**),Edit(/{here}/**),Bash(brainkit:*)",
        ]
        # The prompt must not follow an option that takes several values.
        assert stdin.startswith("Read prompt.md")
        work = tmp_path / "work"
        plan_rules = agentjob._agent_argv(ws, "update", job, work)[0][-1]
        assert f"Read(/{work.resolve()}/**)" in plan_rules
        assert f"Edit(/{work.resolve()}/**)" not in plan_rules
        apply_rules = agentjob._agent_argv(ws, "update", job, work, edit_reach=True)
        assert apply_rules[0][5] == str(work)
        assert f"Edit(/{work.resolve()}/**)" in apply_rules[0][-1]
        custom = _local(
            ws,
            '[agent]\ncommand = ["codex", "exec"]\nargs_pull = ["-s", "read-only"]\n'
            'prompt = "argument"\n',
        )
        argv, stdin = agentjob._agent_argv(custom, "pull", job)
        assert argv[:4] == ["codex", "exec", "-s", "read-only"]
        assert argv[4].startswith("Read prompt.md") and stdin == ""
        assert (
            len(agentjob._agent_argv(custom, "update", job)[0]) == 3
        )  # no claude defaults
        empty = _local(ws, "[agent]\ncommand = []\n")
        with pytest.raises(JobError, match="command is not set"):
            agentjob._agent_argv(empty, "update", job)

    def test_what_a_started_program_inherits(
        self, ws: Workspace, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        monkeypatch.setenv("ACME_TOKEN", "s3cret")
        monkeypatch.setenv("GITHUB_TOKEN", "ghs_x")
        monkeypatch.setenv("BK_PLAIN", "kept")
        ws = _local(ws, '[identity]\ntoken_env = "ACME_TOKEN"\n')
        agent = agentjob.child_env(ws)
        assert "ACME_TOKEN" not in agent and "GITHUB_TOKEN" not in agent
        assert agent["BK_PLAIN"] == "kept"
        tool = agentjob.child_env(ws, agent=False)
        assert "ACME_TOKEN" not in tool and tool["GITHUB_TOKEN"] == "ghs_x"

    def test_a_job_agent_may_not_write(self, monkeypatch: pytest.MonkeyPatch) -> None:
        monkeypatch.delenv("BRAINKIT_AGENT_JOB", raising=False)
        assert agentjob.writes_allowed()
        monkeypatch.setenv("BRAINKIT_AGENT_JOB", "20261130T000000Z-pull")
        assert not agentjob.writes_allowed()

    def test_a_workspace_without_rules_still_runs(self, ws: Workspace) -> None:
        ws = _local(ws, SOURCES)
        (ws.root / "RULES.md").unlink()
        run = agentjob.run(ws, "pull", spawn=_spawn(_writes()))
        assert run.status == "captured"
        assert "(no RULES.md in this workspace)" in (
            run.directory / "prompt.md"
        ).read_text("utf-8")

    def test_job_ids_do_not_collide(self, ws: Workspace) -> None:
        ws = _local(ws, SOURCES)
        first = agentjob.run(ws, "pull", plan_only=True)
        second = agentjob.run(ws, "pull", plan_only=True)
        assert first.id != second.id
        with pytest.raises(JobError, match="matches several jobs"):
            agentjob.load(ws, first.id[:8])
        with pytest.raises(JobError, match="no job 'zzz'"):
            agentjob.load(ws, "zzz")
        with pytest.raises(JobError, match="no job ''"):
            agentjob.load(ws, "")

    def test_runs_and_status_survive_damage(self, ws: Workspace) -> None:
        ws = _local(ws, SOURCES)
        run = agentjob.run(ws, "pull", plan_only=True)
        (ws.dreams / ".hidden").mkdir()
        (run.directory / "status.json").write_text("[not an object]", "utf-8")
        (listed,) = agentjob.runs(ws)
        assert listed.status == "unknown" and listed.problems == []


class TestSources:
    """A source names the read-only tools of its connector: nobody writes a
    tool list for the agent by hand."""

    def test_a_source_is_added_with_its_tools_and_pulled_with_only_those(
        self, ws: Workspace, capsys: pytest.CaptureFixture[str]
    ) -> None:
        at = ["--workspace", str(ws.root), "sources"]
        assert main(at) == 0
        assert "No source is pulled" in capsys.readouterr().out
        tools = ("mcp__slack__search", "mcp__slack__read_thread")
        add = [*at, "add", "chat", "--kind", "slack", "--scope", "channel C1"]
        assert main(add) == 2  # (no tool named: never an open tool set)
        assert main([*add, "--tool", "Bash"]) == 2
        assert "Not one: Bash" in capsys.readouterr().err
        assert main([*add, "--tool", tools[0], "--tool", tools[1]]) == 0
        out = capsys.readouterr().out
        assert "chat: pulled through slack with 2 tool(s), private" in out
        assert "The pull job is off" in out and "ask: Is everything" in out
        assert main([*add, "--tool", tools[0]]) == 1  # (already there)
        ws = wsp.load(ws.root)
        assert agentjob.source_tools(ws) == list(tools)
        argv, _stdin = agentjob._agent_argv(ws, "pull", ws.local / "jobs" / "j")
        allowed = argv[argv.index("--allowedTools") + 1].split(",")
        assert allowed[-2:] == list(tools) and "Bash(brainkit:*)" in allowed
        assert not any(rule.startswith("mcp__") for rule in allowed[:-2])
        assert main(at) == 0
        listed = capsys.readouterr().out
        assert "chat" in listed and "slack" in listed and "2 tool(s)" in listed
        # Said with it: no question, and the note goes with every item.
        more = [*at, "add", "mail", "--kind", "gmail", "--tool", "mcp__gmail__search"]
        assert main([*more, "--use", "dates only"]) == 0
        assert "ask:" not in capsys.readouterr().out
        assert main([*more[:-2], "--public", "--use", "x"]) == 2
        assert main([*more[:-2], "--private", "--public"]) == 2
        capsys.readouterr()

    def test_a_tool_that_is_no_connector_tool_is_a_problem_of_the_profile(
        self, ws: Workspace
    ) -> None:
        ws = _local(ws, '[sources.chat]\nkind = "slack"\ntools = ["Write", 3]\n')
        (problem,) = [p for p in ws.problems() if p.startswith("[sources.chat]")]
        assert "tools must be a list of connector tools" in problem
        assert agentjob.source_tools(ws) == []
        # Another agent than Claude Code: its own arguments, as before.
        other = _local(
            ws,
            '[sources.chat]\nkind = "slack"\ntools = ["mcp__s__read"]\n'
            '[agent]\ncommand = ["codex", "exec"]\n',
        )
        with pytest.raises(JobError, match="set \\[agent\\] args_pull"):
            agentjob._agent_argv(other, "pull", other.local / "jobs" / "j")
