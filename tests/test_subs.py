"""Sub-brains: a main brain's reads also read the workspaces it names."""

from __future__ import annotations

import json
from pathlib import Path
from types import SimpleNamespace
from typing import Any, cast

import pytest
from test_easy import keep, run_cli, tool

from brainkit import bronze, doctor, subs, targets, wscli
from brainkit import workspace as wsp
from brainkit.brain import read_ceiling
from brainkit.mcp import Server
from brainkit.workspace import ConfigError, Workspace

DB = bronze.record_slug("meeting", "db")
ZEBRA = bronze.record_slug("meeting", "zebra")
BUDGET = bronze.record_slug("meeting", "budget")


@pytest.fixture
def foo(tmp_path: Path) -> Workspace:
    """The main brain, with bar as a sub and one note in each."""
    main = wsp.init(tmp_path / "foo", name="foo")[0]
    bar = wsp.init(tmp_path / "bar", name="bar")[0]
    keep(main, "We chose Postgres for the ledger.", external_id="db")
    keep(bar, "The zebra migration runs on Fridays.", external_id="zebra")
    keep(
        bar,
        "The zebra budget for next year is four million euros.",
        external_id="budget",
        sensitivity="restricted",
    )
    assert subs.add(main, "bar")
    return wsp.load(main.root)


def bar(foo: Workspace) -> Workspace:
    return wsp.load(foo.root.parent / "bar")


def hits(capsys: pytest.CaptureFixture[str], *argv: str) -> list[dict[str, Any]]:
    out = run_cli(capsys, *argv, "--json")[1]
    found: list[dict[str, Any]] = json.loads(out)["hits"] if out.strip() else []
    return found


class TestReading:
    def test_a_question_to_the_main_is_also_put_to_its_subs(
        self, foo: Workspace, capsys: pytest.CaptureFixture[str]
    ) -> None:
        at = ("--workspace", str(foo.root))
        found = hits(capsys, *at, "search", "zebra migration")
        assert (found[0]["brain"], found[0]["id"]) == ("bar", ZEBRA)
        # Its own notes carry no brain, and come first.
        both = hits(capsys, *at, "search", "zebra postgres ledger migration")
        assert "brain" not in both[0] and both[0]["id"] == DB
        # Alone when asked, and in an agent job always.
        assert hits(capsys, *at, "--no-subs", "search", "zebra migration") == []
        text = run_cli(capsys, *at, "search", "zebra migration")[1]
        assert "brain: bar (read it with --sub bar)" in text

    def test_a_hit_from_a_sub_is_read_and_verified_there(
        self, foo: Workspace, capsys: pytest.CaptureFixture[str]
    ) -> None:
        at = ("--workspace", str(foo.root))
        assert run_cli(capsys, *at, "read", ZEBRA)[0] == 1  # not foo's
        code, out, _ = run_cli(capsys, *at, "--sub", "bar", "read", ZEBRA)
        assert code == 0 and "runs on Fridays" in out
        quote = "runs on Fridays"
        assert run_cli(capsys, *at, "--sub", "bar", "verify", ZEBRA, quote)[0] == 0
        # Read through --sub, a hit says which brain it is from, as always.
        direct = hits(capsys, *at, "--sub", "bar", "search", "zebra migration")
        assert direct[0]["brain"] == "bar"
        direct = json.loads(
            run_cli(capsys, *at, "--sub", "bar", "context", "zebra", "--json")[1]
        )["hits"]
        assert direct[0]["brain"] == "bar"
        packed = json.loads(
            run_cli(
                capsys,
                *at,
                "--sub",
                "bar",
                "context",
                "zebra",
                "--budget",
                "300",
                "--json",
            )[1]
        )
        assert packed["pack"][0]["brain"] == "bar"
        # Only a declared sub, only for reading.
        assert run_cli(capsys, *at, "--sub", "nope", "read", "x")[0] == 2
        assert run_cli(capsys, *at, "--sub", "bar", "lint")[0] == 2
        # Never with a command that writes: it would act on the main brain.
        code, _, err = run_cli(capsys, *at, "--sub", "bar", "label", DB, "public")
        assert code == 2 and "act on it: --workspace bar" in err
        assert 'sensitivity: "public"' not in next(
            (foo.bundle / "notes" / "records").glob(f"{DB}.md")
        ).read_text("utf-8")
        assert read_ceiling() == ""

    def test_context_and_its_pack_cover_the_subs(
        self, foo: Workspace, capsys: pytest.CaptureFixture[str]
    ) -> None:
        at = ("--workspace", str(foo.root))
        out = json.loads(
            run_cli(capsys, *at, "context", "zebra migration", "--json")[1]
        )
        assert out["hits"][0]["brain"] == "bar"
        # "zebra" is a word bar has: it is not reported as unmatched.
        assert "zebra" not in out["coverage"]["unmatched_terms"]
        text = run_cli(capsys, *at, "context", "zebra migration")[1]
        assert "brain: bar" in text
        packed = json.loads(
            run_cli(
                capsys, *at, "context", "zebra migration", "--budget", "500", "--json"
            )[1]
        )
        assert packed["pack"][0]["brain"] == "bar"
        assert "runs on Fridays" in packed["pack"][0]["content"]
        shown = run_cli(capsys, *at, "context", "zebra migration", "--budget", "500")
        assert "brain: bar" in shown[1]
        # A rephrasing is put to the subs too.
        also = hits(capsys, *at, "search", "stripes", "--also", "zebra migration")
        assert also and also[0]["brain"] == "bar"

    def test_ceilings_combine(
        self, foo: Workspace, capsys: pytest.CaptureFixture[str]
    ) -> None:
        at = ("--workspace", str(foo.root))
        found = hits(capsys, *at, "search", "zebra budget million")
        assert found[0]["id"] == BUDGET
        # The reader's ceiling reaches into the sub ...
        capped = hits(
            capsys, *at, "--max-sensitivity", "internal", "search", "zebra budget"
        )
        assert BUDGET not in [h["id"] for h in capped]
        # ... and so does the most the main may read of that sub.
        profile = foo.root / "brainkit.toml"
        profile.write_text(
            profile.read_text("utf-8").replace(
                '[subs."bar"]', '[subs."bar"]\nmax_sensitivity = "internal"'
            )
        )
        capped = hits(capsys, *at, "search", "zebra budget million")
        assert BUDGET not in [h["id"] for h in capped]
        assert run_cli(capsys, *at, "--sub", "bar", "read", BUDGET)[0] == 1
        assert read_ceiling() == ""

    def test_not_inside_an_agent_job(
        self, foo: Workspace, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        assert [s.name for s in subs.active(foo)] == ["bar"]
        monkeypatch.setenv("BRAINKIT_NO_SUBS", "1")
        assert subs.active(foo) == []
        monkeypatch.delenv("BRAINKIT_NO_SUBS")
        monkeypatch.setenv("BRAINKIT_AGENT_JOB", "j1")
        assert subs.active(foo) == [] and subs.active(None) == []

    def test_the_main_gets_two_places_for_each_of_a_subs(self, foo: Workspace) -> None:
        from brainkit.brain import Corpus, search

        mine = search(foo.bundle, "postgres ledger", corpus=Corpus(foo.bundle))
        theirs = search(bar(foo).bundle, "zebra", corpus=Corpus(bar(foo).bundle))
        merged = subs.merge(mine * 3, [("bar", theirs), ("xyz", theirs)], 6)
        assert [h.brain for h in merged] == ["", "", "bar", "xyz", "", "bar"]

    def test_a_sub_that_cannot_be_read_is_skipped(
        self,
        foo: Workspace,
        capsys: pytest.CaptureFixture[str],
        monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        def broken(*_a: object, **_k: object) -> None:
            raise OSError("disk gone")

        # One note that is not text does not take the main's answer with it.
        (bar(foo).bundle / "notes" / "records" / "latin.md").write_bytes(b"caf\xe9")
        at = ("--workspace", str(foo.root))
        code, out, err = run_cli(capsys, *at, "search", "postgres ledger")
        assert code == 0 and "Postgres" in out and "bar was not read" in err
        assert run_cli(capsys, *at, "context", "postgres ledger")[0] == 0
        capsys.readouterr()

        monkeypatch.setattr(subs, "Corpus", broken)
        got = subs.search([], subs.active(foo), "zebra")
        assert got == [] and "bar was not read: disk gone" in capsys.readouterr().err
        with pytest.raises(OSError, match="disk gone"):  # the main is not optional
            subs.context(foo.bundle, subs.active(foo), "zebra")

    def test_a_main_with_no_notes_of_its_own_answers_from_its_subs(
        self, foo: Workspace, tmp_path: Path, capsys: pytest.CaptureFixture[str]
    ) -> None:
        top = wsp.init(tmp_path / "top", name="top")[0]
        assert not (top.bundle / "notes").is_dir()
        at = ("--workspace", str(top.root))
        assert run_cli(capsys, *at, "search", "zebra")[0] == 2  # not a brain yet
        subs.add(top, "bar")
        assert hits(capsys, *at, "search", "zebra migration")[0]["brain"] == "bar"
        assert run_cli(capsys, *at, "context", "zebra migration")[0] == 0
        assert run_cli(capsys, *at, "--no-subs", "search", "zebra")[0] == 2

    def test_a_page_built_from_a_subs_note_inherits_its_label(
        self, foo: Workspace, tmp_path: Path
    ) -> None:
        from brainkit import curate
        from brainkit.brain import ingest_notes

        page = tmp_path / "plan.md"
        page.write_text(
            '---\ntitle: "Plan"\ntype: "subject"\nsensitivity: "public"\n'
            f'derived_from: ["{BUDGET}", "{DB}"]\n---\n\nThe plan, from the budget.\n'
        )
        (filed,) = ingest_notes(page, foo.bundle, namespace="gold").written
        assert 'sensitivity: "restricted"' in filed.read_text("utf-8")
        with pytest.raises(curate.CurateError, match="no note for"):
            curate.label(foo, filed.stem, "internal")
        # An old id of one of this brain's own notes is not such a source.
        record = next((foo.bundle / "notes" / "records").glob(f"{DB}.md"))
        record.write_text(
            record.read_text("utf-8").replace("---\n", '---\naliases: ["olddb"]\n', 1)
        )
        curate.label(foo, DB, "public")
        again = tmp_path / "two.md"
        again.write_text(
            '---\ntitle: "Two"\ntype: "subject"\nsensitivity: "public"\n'
            f'derived_from: ["olddb", "{DB}"]\n---\n\nFrom the ledger decision.\n'
        )
        (second,) = ingest_notes(again, foo.bundle, namespace="gold").written
        assert 'sensitivity: "public"' in second.read_text("utf-8")
        assert curate.label(foo, second.stem, "public")
        # ... and it is that note: a page cannot go below it by its old id.
        curate.label(foo, DB, "restricted")
        with pytest.raises(curate.CurateError, match="relabel those first"):
            curate.label(foo, second.stem, "public")
        # (Whatever becomes of that note in bar: this brain cannot vouch for a
        # source it has no note for.)
        from brainkit.brain import raise_derived

        filed.write_text(filed.read_text("utf-8").replace("restricted", "public"))
        assert raise_derived(foo.bundle) == [filed.stem]


class TestDeclaring:
    def test_what_is_declared_and_what_is_wrong_with_it(
        self, foo: Workspace, tmp_path: Path, capsys: pytest.CaptureFixture[str]
    ) -> None:
        profile = foo.root / "brainkit.toml"
        profile.write_text(
            profile.read_text("utf-8")
            + '\n[subs.gone]\n\n[subs.foo]\n\n[subs.odd]\nmax_sensitivity = "secret"\n'
            + "\n[subs.torn]\n"
        )
        torn = wsp.init(tmp_path / "torn", name="torn")[0]
        (torn.root / "brainkit.toml").write_text("[workspace\n")
        wsp.init(tmp_path / "odd", name="odd")
        loaded = wsp.load(foo.root)
        found = {sub.name: sub for sub in subs.declared(loaded)}
        assert found["bar"].ws is not None and found["bar"].problem == ""
        assert "not a workspace on this machine" in found["gone"].problem
        assert "this workspace itself" in found["foo"].problem
        assert "max_sensitivity" in found["odd"].problem
        assert found["torn"].ws is None and found["torn"].problem
        assert [sub.name for sub in subs.active(loaded)] == ["bar"]
        problems = "\n".join(loaded.problems())
        assert "[subs.foo]: name another workspace" in problems
        assert "[subs.odd]: max_sensitivity must be one of" in problems
        with pytest.raises(ConfigError, match="not a sub-brain here"):
            subs.named(loaded, "nope")
        with pytest.raises(ConfigError, match="sub-brain 'gone'"):
            subs.named(loaded, "gone")
        checks = {c.name: c for c in doctor.check_subs(loaded)}
        assert checks["sub:bar"].status == "ok" and checks["sub:gone"].status == "info"
        at = ("--workspace", str(foo.root))
        listed = run_cli(capsys, *at, "subs")[1]
        assert "bar  " in listed and "gone  not read:" in listed
        assert "also reads its sub-brains (bar, gone" in wscli.pointer(loaded)

    def test_what_is_not_a_declaration(self, foo: Workspace, tmp_path: Path) -> None:
        profile = foo.root / "brainkit.toml"
        text = profile.read_text("utf-8")
        profile.write_text(text.replace('[subs."bar"]\n', '[subs]\nbar = "yes"\n'))
        loaded = wsp.load(foo.root)
        assert "[subs.bar]: expected a table" in loaded.problems()
        assert subs.active(loaded) == []  # not read at all, rather than uncapped
        # A table inside a table is not a name with a dot ...
        profile.write_text(text.replace('[subs."bar"]\n', "[subs.bar.api]\n"))
        loaded = wsp.load(foo.root)
        assert "only max_sensitivity goes here" in "\n".join(loaded.problems())
        assert subs.active(loaded) == []
        # ... a cap that says nothing is not "no cap" ...
        profile.write_text(
            text.replace('[subs."bar"]\n', '[subs.bar]\nmax_sensitivity = ""\n')
        )
        assert subs.active(wsp.load(foo.root)) == []
        # ... and one machine's own layer declares nothing: every machine, and
        # the writer's checks, read the same subs.
        profile.write_text(text.replace('[subs."bar"]\n', ""))
        (foo.local / "local.toml").write_text("[subs.bar]\n")
        assert subs.active(wsp.load(foo.root)) == []
        assert not subs.has_any(wsp.load(foo.root))
        # (Nor can it hide the subs the profile names from the checks.)
        profile.write_text(text)
        (foo.local / "local.toml").write_text('subs = ""\n')
        assert subs.has_any(wsp.load(foo.root))
        (foo.local / "local.toml").unlink()
        profile.write_text("[workspace\n")
        assert subs.has_any(foo)  # unreadable: the checks stay on
        with pytest.raises(targets.TargetError, match="cannot read the sub-brains"):
            targets.leaks(
                foo,
                cast(targets.Target, SimpleNamespace(audience="internal")),
                "one two three four five six seven eight nine",
            )
        # A sub whose own profile is broken is not read, and no target is
        # passed as clean without it.
        target = cast(targets.Target, SimpleNamespace(audience="internal"))
        words = "one two three four five six seven eight nine"
        profile.write_text(text)
        theirs = bar(foo).root / "brainkit.toml"
        kept = theirs.read_text("utf-8")
        theirs.write_text("[workspace\n")
        assert subs.active(wsp.load(foo.root)) == []
        with pytest.raises(targets.TargetError, match="cannot check sub-brain bar"):
            targets.leaks(wsp.load(foo.root), target, words)
        theirs.write_text(kept)
        assert targets.leaks(wsp.load(foo.root), target, words) == []
        # With a registry that cannot be read, no sub is; nor is a target then
        # passed as clean.
        registry = wsp.config_dir() / wsp.REGISTRY_FILENAME
        registry.write_text("[workspaces\n")
        assert subs.declared(wsp.load(foo.root)) == []
        with pytest.raises(ConfigError):
            targets.leaks(wsp.load(foo.root), target, words)

    def test_adding(
        self,
        foo: Workspace,
        tmp_path: Path,
        capsys: pytest.CaptureFixture[str],
        monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        at = ("--workspace", str(foo.root))
        wsp.init(tmp_path / "xyz", name="xyz")
        code, out, _ = run_cli(
            capsys, *at, "subs", "add", "xyz", "--max-sensitivity", "client"
        )
        assert code == 0 and "xyz is now a sub-brain of foo" in out
        assert "xyz is already" in run_cli(capsys, *at, "subs", "add", "xyz")[1]
        code, _, err = run_cli(
            capsys, *at, "subs", "add", "xyz", "--max-sensitivity", "public"
        )
        assert code == 2 and 'edit max_sensitivity under [subs."xyz"]' in err
        # A name with a dot is one name.
        wsp.init(tmp_path / "team.api", name="team.api")
        assert run_cli(capsys, *at, "subs", "add", "team.api")[0] == 0
        assert "team.api" in wsp.load(foo.root).table("subs")
        assert "up to client" in run_cli(capsys, *at, "subs")[1]
        assert wsp.load(foo.root).problems() == []
        assert run_cli(capsys, *at, "subs", "add")[0] == 2
        assert run_cli(capsys, *at, "subs", "add", "nowhere")[0] == 2
        assert run_cli(capsys, *at, "subs", "add", "foo")[0] == 2
        # One level: a sub does not take its main as a sub.
        code, _, err = run_cli(
            capsys, "--workspace", str(bar(foo).root), "subs", "add", "foo"
        )
        assert code == 2 and "one level only" in err
        assert "no sub-brains" in run_cli(capsys, "--workspace", "xyz", "subs")[1]
        # The profile is the writer's.
        monkeypatch.setenv("BRAINKIT_MACHINE", "laptop")
        code, _, err = run_cli(capsys, *at, "subs", "add", "bar")
        assert code == 2 and "written on testbox" in err

    def test_setup_under_a_main(
        self,
        foo: Workspace,
        tmp_path: Path,
        capsys: pytest.CaptureFixture[str],
        monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        home = tmp_path / "home"
        home.mkdir()
        monkeypatch.setattr(Path, "home", lambda: home)
        code = tmp_path / "code"
        code.mkdir()
        done, out, err = run_cli(
            capsys, "setup", "xyz", "--repo", str(code), "--no-timer", "--under", "foo"
        )
        assert err == ""
        assert done == 0 and "xyz is now a sub-brain of foo" in out
        assert "xyz" in wsp.load(foo.root).table("subs")
        # Refused before anything is made, when it could not be finished.
        again = ("setup", "xyz", "--repo", str(code), "--no-timer", "--under", "xyz")
        assert run_cli(capsys, *again)[0] == 2
        monkeypatch.setenv("BRAINKIT_MACHINE", "laptop")
        args = ("--repo", str(code), "--no-timer", "--under", "foo")
        assert run_cli(capsys, "setup", "late", *args)[0] == 2
        assert "late" not in wsp.load_registry()


class TestBeyondTheCommandLine:
    def test_the_mcp_server(self, foo: Workspace) -> None:
        server = Server(foo.bundle, foo)
        found = tool(server, "search", query="zebra migration")["structuredContent"]
        assert found["hits"][0]["brain"] == "bar"
        found = tool(server, "context", query="zebra migration")["structuredContent"]
        assert found["hits"][0]["brain"] == "bar"
        packed = tool(server, "context", query="zebra migration", budget=400)
        assert packed["structuredContent"]["pack"][0]["brain"] == "bar"
        assert tool(server, "read_note", id=ZEBRA)["isError"]
        read = tool(server, "read_note", id=ZEBRA, brain="bar")
        assert "runs on Fridays" in read["structuredContent"]["content"]
        assert not tool(server, "fetch", id=ZEBRA, brain="bar")["isError"]
        checked = tool(
            server, "verify", ref=ZEBRA, quote="runs on Fridays", brain="bar"
        )
        assert checked["structuredContent"]["found"] is True
        # A cap the owner writes while the server runs holds from the next call.
        profile = foo.root / "brainkit.toml"
        text = profile.read_text("utf-8")
        profile.write_text(
            text.replace('[subs."bar"]', '[subs."bar"]\nmax_sensitivity = "internal"')
        )
        assert tool(server, "read_note", id=BUDGET, brain="bar")["isError"]
        found = tool(server, "search", query="zebra budget euros")["structuredContent"]
        assert BUDGET not in [h["id"] for h in found["hits"]]
        profile.write_text(text.replace('[subs."bar"]\n', ""))
        assert tool(server, "read_note", id=ZEBRA, brain="bar")["isError"]
        profile.write_text(text)
        # A server started before a brain had any sub reads one named later.
        top = wsp.init(foo.root.parent / "top", name="top")[0]
        late = Server(top.bundle, top)
        subs.add(top, "bar")
        found = tool(late, "search", query="zebra migration")["structuredContent"]
        assert found["hits"][0]["brain"] == "bar"
        # Only a declared sub: never any other workspace of this machine.
        refused = tool(server, "read_note", id=DB, brain="foo")
        assert refused["isError"] and "not a sub-brain" in refused["content"][0]["text"]

    def test_the_mcp_server_inside_a_job_reads_no_sub(
        self, foo: Workspace, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        monkeypatch.setenv("BRAINKIT_AGENT_JOB", "j1")
        refused = tool(Server(foo.bundle, foo), "read_note", id="x", brain="bar")
        assert refused["isError"] and "not read here" in refused["content"][0]["text"]
        monkeypatch.delenv("BRAINKIT_AGENT_JOB")
        alone = Server(foo.bundle, foo, no_subs=True)
        assert tool(alone, "read_note", id=ZEBRA, brain="bar")["isError"]
        found = tool(alone, "search", query="zebra migration")["structuredContent"]
        assert found["hits"] == []

    def test_a_target_may_not_quote_a_subs_private_note(self, foo: Workspace) -> None:
        target = cast(targets.Target, SimpleNamespace(audience="internal"))
        quoted = "As agreed: the zebra budget for next year is four million euros. Go."
        assert targets.leaks(foo, target, quoted) == [BUDGET]
