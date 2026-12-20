"""Finding things: several phrasings, an honest count, the map, a full sweep."""

from __future__ import annotations

import functools
import json
import re
from pathlib import Path
from types import SimpleNamespace
from typing import Any, cast

import pytest
from test_easy import keep, tool
from test_hierarchy import boosted

from brainkit import atlas, brain, bronze, subs, sweep, targets
from brainkit import workspace as wsp
from brainkit.brain import Corpus, ingest_research_project, set_read_ceiling
from brainkit.cli import main
from brainkit.mcp import Server
from brainkit.workspace import Workspace


@pytest.fixture
def research(tmp_path: Path) -> Path:
    bundle = tmp_path / "brain"
    ingest_research_project(boosted(tmp_path), bundle)
    return bundle


def cli(capsys: pytest.CaptureFixture[str], *argv: str) -> tuple[int, str, str]:
    code = main(list(argv))
    out = capsys.readouterr()
    return code, out.out, out.err


@pytest.fixture
def acme(tmp_path: Path) -> Workspace:
    """A project brain with a few of the owner's own records."""
    ws = wsp.init(tmp_path / "acme", name="acme")[0]
    public = {"sensitivity": "public"}
    keep(ws, "We chose Postgres for the ledger.", external_id="db", **public)
    keep(ws, "The ledger moves to Frankfurt in May.", external_id="region", **public)
    keep(
        ws,
        "The ledger contract margin is twenty two percent.",
        external_id="margin",
        sensitivity="private",
        use="the fact that there is a margin; never the figure",
    )
    return wsp.load(ws.root)


class TestContext:
    def test_other_phrasings_add_what_the_first_one_missed(
        self, research: Path, capsys: pytest.CaptureFixture[str]
    ) -> None:
        at = ("--brain", str(research), "context", "--json")
        code, out, _ = cli(capsys, *at, "inventory of systems")
        one = json.loads(out)
        code, out, _ = cli(capsys, *at, "inventory of systems", "portable formats")
        two = json.loads(out)
        assert code == 0 and two["also"] == ["portable formats"]
        assert {h["id"] for h in one["hits"]} <= {h["id"] for h in two["hits"]}
        assert two["coverage"]["matched"] >= one["coverage"]["matched"]
        # What was literally asked for stays on top.
        assert two["hits"][0]["id"] == one["hits"][0]["id"]
        assert {hit["channel"] for hit in two["hits"]} == {"fused"}
        # One phrasing alone is ranked exactly as before.
        assert "fused" not in {hit["channel"] for hit in one["hits"]}
        # A phrasing that finds nothing proves nothing: the next one is tried.
        code, out, _ = cli(capsys, *at, "zzzqqq", "portable formats")
        other = json.loads(out)
        assert other["hits"] and other["coverage"]["matched"] == len(other["hits"])
        assert other["coverage"]["unmatched_terms"] == ["zzzqqq"]

    def test_a_result_says_what_it_left_out(
        self, research: Path, capsys: pytest.CaptureFixture[str]
    ) -> None:
        at = ("--brain", str(research), "context")
        code, out, _ = cli(capsys, *at, "inventory formats markdown", "-n", "1")
        assert code == 0
        found = re.search(r"(\d+) notes match, showing 1; (\d+) not shown: (.+)", out)
        assert found is not None and int(found[1]) == int(found[2]) + 1
        # ... and where the rest are: the run each is under, to walk.
        assert re.search(
            r"\d+ under '(Inventory of systems|Portable formats)' ", found[3]
        )
        assert "(map portable-formats--" in found[3]
        code, out, _ = cli(capsys, *at, "inventory formats markdown", "-n", "50")
        assert "note(s) match; all are shown" in out
        # Each hit names its id, and the branch of the map it is under.
        assert re.search(
            r"    id: inventory-of-systems--\S+  ·  map inventory-of-systems--", out
        )
        code, out, _ = cli(capsys, *at, "--json", "inventory formats", "-n", "1")
        coverage = json.loads(out)["coverage"]
        rest = coverage["not_shown"]
        assert sum(there["notes"] for there in rest) == coverage["matched"] - 1
        assert {"Inventory of systems", "Portable formats"} >= {
            there["title"] for there in rest
        } - {"Agent brains, surveyed"}

    def test_nothing_found_is_an_answer_and_says_where_to_look(
        self, research: Path, capsys: pytest.CaptureFixture[str]
    ) -> None:
        at = ("--brain", str(research), "context")
        code, out, _ = cli(capsys, *at, "zzzqqq", "yyywww")
        assert code == 0 and "No matches for: 'zzzqqq'; 'yyywww'" in out
        assert "Where to look instead" in out
        assert "- Agent brains, surveyed: " in out and "(map agent-brains-" in out
        code, out, _ = cli(capsys, *at, "zzzqqq", "--budget", "2000")
        assert code == 0 and "No matches for: 'zzzqqq'" in out
        code, out, _ = cli(capsys, *at, "zzzqqq", "--json")
        assert code == 0 and json.loads(out)["hits"] == []
        code, out, _ = cli(capsys, *at, "zzzqqq", "--budget", "2000", "--json")
        assert code == 0 and json.loads(out)["matched"] == 0

    def test_a_private_hit_says_what_may_be_done_with_it(
        self, acme: Workspace, capsys: pytest.CaptureFixture[str]
    ) -> None:
        at = ("--workspace", str(acme.root))
        code, out, _ = cli(capsys, *at, "context", "ledger contract margin")
        note = "private · use: the fact that there is a margin; never the figure"
        assert code == 0 and f"\n    {note}\n" in out
        assert "  ·  map yours/meeting" in out
        code, out, _ = cli(capsys, *at, "search", "ledger contract margin")
        assert f"\n    {note}\n" in out
        code, out, _ = cli(capsys, *at, "context", "ledger margin", "--budget", "900")
        assert f"\n{note}\n" in out
        # A record with no note: handled with care.
        keep(acme, "The board meets on Monday.", external_id="b", sensitivity="private")
        code, out, _ = cli(capsys, *at, "context", "board meets Monday")
        assert "private · no note: do not quote or reuse; ask first" in out

    def test_the_library_call_keeps_its_shape(self, research: Path) -> None:
        # (researchkit calls it so.)
        hits, coverage = brain.context(research, "inventory", limit=3, kind="source")
        assert all(hit.kind == "source" for hit in hits) and len(hits) <= 3
        assert coverage.matched >= coverage.total == len(hits)
        packed = brain.context_pack(research, "inventory", 2000, also=["formats"])
        assert packed["matched"] and packed["signals"]


class TestMap:
    def test_every_note_is_a_few_steps_away(
        self, research: Path, capsys: pytest.CaptureFixture[str]
    ) -> None:
        at = ("--brain", str(research), "map")
        code, out, _ = cli(capsys, *at)
        assert code == 0 and out.startswith(f"{research}: ")
        (top,) = re.findall(
            r"- Agent brains, surveyed: \d+ note\(s\).*\(map (\S+)\)", out
        )
        assert "One step down: brainkit --brain" in out
        code, out, _ = cli(capsys, *at, top)
        assert code == 0 and out.startswith("Agent brains, surveyed: ")
        below = re.findall(r"\(map (\S+)\)", out)
        assert len(below) == 2  # the two runs under the boosted one
        code, out, _ = cli(capsys, *at, below[0])
        notes = re.findall(r"\(read (\S+)\)", out)
        assert notes and cli(capsys, "--brain", str(research), "read", notes[0])[0] == 0
        code, out, _ = cli(capsys, *at, "--json")
        data = json.loads(out)
        assert data["lines"][0]["open"] == "map" and data["notes"] > 5
        # What is not there says so.
        code, _, err = cli(capsys, *at, "no-such-branch")
        assert code == 1 and "no branch 'no-such-branch' on the map" in err
        code, _, err = cli(capsys, *at, "--page", "9")
        assert code == 1 and "has 1 page(s)" in err
        code, _, err = cli(capsys, *at, notes[0])
        assert code == 1 and "is a single note: read it" in err

    def test_the_owners_own_material_is_a_branch(
        self, acme: Workspace, capsys: pytest.CaptureFixture[str]
    ) -> None:
        at = ("--workspace", str(acme.root), "map")
        code, out, _ = cli(capsys, *at)
        assert code == 0 and out.startswith("acme: 3 note(s)\n- yours: 3 note(s)")
        code, out, _ = cli(capsys, *at, "yours")
        assert "- meeting: 3 note(s)" in out and "(map yours/meeting)" in out
        code, out, _ = cli(capsys, *at, "yours/meeting")
        assert out.count("(read meeting-") == 3
        # Under a ceiling the private one is not on the map at all.
        code, out, _ = cli(
            capsys, "--workspace", str(acme.root), "--max-sensitivity", "public", "map"
        )
        assert out.startswith("acme: 2 note(s)")

    def test_the_top_is_kept_for_a_session_start(self, acme: Workspace) -> None:
        kept = atlas.saved_top(acme.bundle)
        assert kept["notes"] == 3 and kept["yours"] == 3 and kept["more"] == 0
        assert kept["lines"] == ["- yours: 3 note(s)  (map yours)"] or (
            cast(list[str], kept["lines"])[0].startswith("- yours: 3 note(s), newest")
        )
        kept_at = acme.bundle / ".brainkit" / "cache" / "map-top.json"
        kept_at.write_text("{")
        assert atlas.saved_top(acme.bundle) == {}
        kept_at.write_text('{"lines": [1]}')
        assert atlas.saved_top(acme.bundle) == {}
        # It follows the notes: after the next write it is there again.
        brain.refresh_projections(acme.bundle)
        assert atlas.saved_top(acme.bundle) == kept
        # A reader under a ceiling never writes it (it would hold only a part).
        set_read_ceiling("public")
        with pytest.raises(ValueError, match="may not write the brain"):
            brain.refresh_projections(acme.bundle)

    def test_the_mcp_server_walks_it_too(self, acme: Workspace) -> None:
        server = Server(acme.bundle, acme)
        top = tool(server, "map")["structuredContent"]
        assert top["notes"] == 3 and top["lines"][0]["ref"] == "yours"
        step = tool(server, "map", ref="yours/meeting")["structuredContent"]
        assert {line["open"] for line in step["lines"]} == {"read"}
        wrong = tool(server, "map", ref="nowhere")
        assert wrong["isError"] and "no branch" in wrong["content"][0]["text"]
        found = tool(server, "context", query="ledger", also=["Frankfurt"], limit=1)
        assert found["structuredContent"]["matched"] == 3
        assert found["structuredContent"]["not_shown"][0]["map"] == "yours/meeting"


def words_in(path: str) -> list[str]:
    text = Path(path).read_text("utf-8")
    found = re.findall(r"\[sweep check \d of \d: ([a-z]+-\d\d)\]", text)
    last = re.search(r"\[sweep check, the last of \d: ([^\]]+)\]", text)
    assert last is not None
    return [*found, *last.group(1).split()]


class TestSweep:
    def test_everything_is_read_and_the_account_says_so(
        self, acme: Workspace, capsys: pytest.CaptureFixture[str]
    ) -> None:
        at = ("--workspace", str(acme.root), "sweep")
        code, out, _ = cli(capsys, *at, "start")
        assert code == 0
        begun = re.match(
            r"sweep (s-\w+) \(everything in acme\): 3 note\(s\) in full", out
        )
        assert begun is not None and "in 1 batch(es)" in out and "ask:" not in out
        ident = begun[1]
        assert f'brainkit --workspace "acme" sweep read {ident} <n>' in out
        code, out, _ = cli(capsys, *at, "status", ident)
        assert "read 0 of 1 batches, 0 of 3 notes" in out
        code, out, _ = cli(capsys, *at, "read", ident, "1")
        found = re.match(r"batch 1: (\S+) \((\d+) lines\)", out)
        assert code == 0 and found is not None
        text = Path(found[1]).read_text("utf-8")
        assert "twenty two percent" in text and "private · use: the fact" in text
        # Without the check words the batch is not read.
        code, _, err = cli(capsys, *at, "done", ident, "1", "amber-10")
        assert code == 1 and "is not confirmed" in err
        code, out, _ = cli(capsys, *at, "done", ident, "1", *words_in(found[1]))
        assert code == 0 and "read 1 of 1 batches, 3 of 3 notes, 0 skipped" in out
        code, _, err = cli(capsys, *at, "read", "s-nope", "1")
        assert code == 1 and "no sweep" in err

    def test_a_branch_or_what_matches(
        self, research: Path, acme: Workspace, capsys: pytest.CaptureFixture[str]
    ) -> None:
        at = ("--brain", str(research), "sweep", "start")
        (top,) = [line.ref for line in atlas.Atlas(Corpus(research)).top()]
        code, out, _ = cli(capsys, *at, top)
        everything = len(atlas.Atlas(Corpus(research)).entries)
        assert code == 0 and f"{everything} note(s) in full" in out
        code, out, _ = cli(capsys, *at, "--query", "inventory", "--query", "mem0")
        assert code == 0 and "(matches of 'inventory'; 'mem0')" in out
        code, _, err = cli(capsys, *at, top, "--query", "inventory")
        assert code == 1 and "a branch or --query, not both" in err
        code, _, err = cli(capsys, *at, "--query", "zzzqqq")
        assert code == 1 and "nothing to read" in err
        # The owner's own material is part of every sweep, whatever was asked.
        ws = ("--workspace", str(acme.root), "sweep", "start")
        code, out, _ = cli(capsys, *ws, "--query", "Frankfurt")
        assert code == 0 and ": 3 note(s) in full" in out

    def test_a_long_read_starts_as_summaries_and_asks(
        self,
        acme: Workspace,
        capsys: pytest.CaptureFixture[str],
        monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        small = functools.partial(sweep.start, batch_chars=200, ask_above=1)
        monkeypatch.setattr(sweep, "start", small)
        at = ("--workspace", str(acme.root), "sweep", "start")
        code, out, _ = cli(capsys, *at)
        assert code == 0 and "3 note(s) one line per note" in out
        assert "ask: Reading all of it in full is 3 batches" in out
        assert "     until answered: summaries (this sweep)" in out
        assert '     full: brainkit --workspace "acme" sweep start --depth full' in out
        code, out, _ = cli(capsys, *at, "--depth", "full")
        assert "3 note(s) in full, in 3 batch(es)" in out and "ask:" not in out

    def test_a_ceiling_is_part_of_the_account(
        self, acme: Workspace, capsys: pytest.CaptureFixture[str]
    ) -> None:
        at = ("--workspace", str(acme.root), "--max-sensitivity", "public", "sweep")
        code, out, _ = cli(capsys, *at, "start")
        ident = out.split()[1]
        assert code == 0 and ": 2 note(s) in full" in out
        _, out, _ = cli(capsys, *at, "read", ident, "1")
        path = out.split()[2]
        assert "twenty two percent" not in Path(path).read_text("utf-8")
        _, out, _ = cli(capsys, *at, "done", ident, "1", *words_in(path))
        assert out.rstrip().endswith(
            "1 private note(s) are hidden from this reader and were not read"
        )


class TestLevels:
    @pytest.fixture
    def personal(self, acme: Workspace, tmp_path: Path) -> Workspace:
        """The brain above acme: what the owner keeps for all their projects."""
        above = wsp.init(tmp_path / "personal", name="personal")[0]
        keep(
            above,
            "Always write commit messages in English.",
            external_id="rule",
            sensitivity="public",
        )
        keep(
            above,
            "The tax advisor's fee is nine thousand euros.",
            external_id="fee",
            sensitivity="private",
        )
        assert subs.add(above, "acme")
        return wsp.load(above.root)

    def test_a_project_also_asks_the_brain_above(
        self, acme: Workspace, personal: Workspace, capsys: pytest.CaptureFixture[str]
    ) -> None:
        over = subs.above(acme)
        assert over is not None and over.name == "personal"
        assert subs.above(personal) is None and subs.reads_others(acme)
        at = ("--workspace", str(acme.root))
        code, out, _ = cli(capsys, *at, "context", "commit messages", "--json")
        (hit,) = json.loads(out)["hits"]
        assert hit["brain"] == "personal"
        # Its own notes come first; the other brain's are named.
        asked = ("context", "Postgres ledger", "commit messages", "--json")
        code, out, _ = cli(capsys, *at, *asked)
        found = json.loads(out)["hits"]
        assert "brain" not in found[0]
        assert [h["brain"] for h in found if "brain" in h] == ["personal"]
        # Read where it lives; private there is private here.
        code, out, _ = cli(capsys, *at, "--sub", "personal", "read", hit["id"])
        assert code == 0 and "commit messages in English" in out
        code, out, _ = cli(capsys, *at, "context", "tax advisor fee")
        assert "brain: personal" in out and "private · no note" in out
        # Alone, when asked to be.
        code, out, _ = cli(capsys, *at, "--no-subs", "context", "commit messages")
        assert "No matches for" in out

    def test_the_map_and_a_sweep_name_it(
        self, acme: Workspace, personal: Workspace, capsys: pytest.CaptureFixture[str]
    ) -> None:
        at = ("--workspace", str(acme.root))
        code, out, _ = cli(capsys, *at, "map")
        assert (
            '- brain above: personal  (brainkit --workspace "acme" --sub personal'
            in out
        )
        code, out, _ = cli(capsys, *at, "--sub", "personal", "map")
        assert out.startswith("personal: 2 note(s)")
        top = cli(capsys, "--workspace", str(personal.root), "map")[1]
        assert "- brain below: acme" in top
        data = json.loads(cli(capsys, *at, "map", "--json")[1])
        assert data["brains"] == [{"brain": "personal", "above": True}]
        # A sweep of the project is the project; the brain above on request.
        code, out, _ = cli(capsys, *at, "sweep", "start")
        assert code == 0 and "(everything in acme): 3 note(s)" in out
        _, out, _ = cli(capsys, *at, "sweep", "start", "--above")
        assert "(everything in acme and personal): 5 note(s)" in out
        # From above, everything below is part of it.
        _, out, _ = cli(capsys, "--workspace", str(personal.root), "sweep", "start")
        assert "(everything in personal and acme): 5 note(s)" in out

    def test_what_was_read_above_may_not_be_quoted_below(
        self, acme: Workspace, personal: Workspace
    ) -> None:
        target = cast(targets.Target, SimpleNamespace(audience="public"))
        quoted = "For the record: the tax advisor's fee is nine thousand euros. End."
        assert targets.leaks(acme, target, quoted) == [
            bronze.record_slug("meeting", "fee")
        ]
        # A page built from a note this brain does not hold stays private.
        from brainkit.brain import _unknown_rank

        assert _unknown_rank(acme.bundle) > 0

    def test_the_mcp_server_reads_above(
        self, acme: Workspace, personal: Workspace
    ) -> None:
        server = Server(acme.bundle, acme)
        found: Any = tool(server, "context", query="commit messages")
        (hit,) = found["structuredContent"]["hits"]
        assert hit["brain"] == "personal"
        read = tool(server, "read_note", id=hit["id"], brain="personal")
        assert "commit messages" in read["structuredContent"]["content"]
        walked = tool(server, "map", brain="personal")["structuredContent"]
        assert walked["notes"] == 2
