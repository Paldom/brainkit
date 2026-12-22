"""What is newer and can be trusted counts, wherever two things disagree."""

from __future__ import annotations

import datetime as dt
from pathlib import Path

import pytest
from conftest import configure
from test_brain import _material, make_project
from test_easy import keep

from brainkit import brain as brain_module
from brainkit import mcp, parse_note, sync, wscli
from brainkit import workspace as wsp
from brainkit.brain import context, ingest_research_project, search
from brainkit.cli import main
from brainkit.workspace import Workspace

PAGE = "https://prices.test/plan"
OLD = "The plan costs 10 euro a month, and support is by mail on working days."
NEW = "The plan costs 14 euro a month; support is by mail on all days."


@pytest.fixture
def ws(tmp_path: Path) -> Workspace:
    return wsp.load(wsp.init(tmp_path / "acme", name="acme")[0].root)


def run(tmp_path: Path, brain: Path, name: str, text: str) -> str:
    """Ingest a run that fetched the page as ``text``; what the brain says."""
    page = _material("Prices", PAGE, text)
    ingest_research_project(
        make_project(tmp_path, name, materials={"001.md": page}), brain
    )
    (note,) = (brain / "notes" / "sources").glob("*.md")
    return parse_note(note.read_text("utf-8")).body.strip()


def test_of_two_that_fit_about_equally_the_newer_comes_first(
    ws: Workspace, monkeypatch: pytest.MonkeyPatch
) -> None:
    said = "The launch of the ledger is on {} and the whole team knows about it."
    for name, day, when in (
        ("a-march", "1 May", "2026-03-02"),
        ("b-june", "1 July this year", "2026-06-02"),
        ("c-undated", "1 June", ""),
    ):
        keep(ws, said.format(day), external_id=name, filename="n.md", occurred=when)
    keep(ws, "Lunch is at noon.", external_id="lunch", occurred="2026-11-30")
    with monkeypatch.context() as without:
        without.setattr(brain_module, "_NEWER_BOOST", 0.0)
        older = search(ws.bundle, "launch of the ledger")[0]
    assert older.published[:10] == "2026-03-02"  # (shorter: a little better)
    hits = search(ws.bundle, "launch of the ledger")
    assert [hit.published[:10] for hit in hits[:2]] == ["2026-06-02", "2026-03-02"]
    # A date still to come makes nothing newer, and nothing else older.
    later = (dt.date.today() + dt.timedelta(days=90)).isoformat()
    keep(ws, said.format("1 April"), external_id="d-planned", occurred=later)
    assert search(ws.bundle, "launch of the ledger")[0].published[:10] == "2026-06-02"


def test_what_a_search_leaves_out_makes_nothing_look_old(ws: Workspace) -> None:
    keep(ws, "The ledger launch.", external_id="then", occurred="2025-01-02")
    before = search(ws.bundle, "ledger launch", as_of="2025-06-01")[0].score
    keep(ws, "The ledger launch!", external_id="now", occurred="2026-12-01")
    after = search(ws.bundle, "ledger launch", as_of="2025-06-01")
    others = [search(ws.bundle, "ledger launch")[n].score for n in (0, 1)]
    assert len(after) == 1 and before > 0
    # The same note, alone on that day: it gains the whole of the bonus.
    assert after[0].score / min(others) == pytest.approx(1.1, abs=0.01)


def test_a_date_does_not_carry_a_note_that_fits_worse(ws: Workspace) -> None:
    keep(ws, "Ledger launch: 1 May.", external_id="old", occurred="2026-01-02")
    text = "Notes of the week. " * 30 + "Someone asked about the ledger launch."
    keep(ws, text, external_id="new", occurred="2026-12-01")
    assert "1 May" in search(ws.bundle, "ledger launch")[0].snippet


def test_a_search_says_so_when_what_it_found_is_from_different_days(
    ws: Workspace,
) -> None:
    keep(ws, "Launch on 1 May.", external_id="a", occurred="2026-03-02")
    line = "the oldest is from 2026-03-02: where two disagree, the newer one counts"
    assert line not in "\n".join(context(ws.bundle, "launch")[1].signals())
    keep(ws, "Launch on 1 July.", external_id="b", occurred="2026-06-02")
    assert line in "\n".join(context(ws.bundle, "launch")[1].signals())


def test_a_page_fetched_again_later_replaces_the_earlier_copy(tmp_path: Path) -> None:
    brain = tmp_path / "brain"
    assert len(NEW) < len(OLD)
    run(tmp_path, brain, "20260301_100000_prices", OLD)
    assert run(tmp_path, brain, "20260601_100000_prices", NEW) == NEW
    # The earlier copy is kept, and an older run that comes in later, or the
    # same one again, does not bring it back.
    kept = list((brain / "notes" / "sources" / ".captures").rglob("*.md"))
    assert len(kept) == 1 and "10 euro" in kept[0].read_text("utf-8")
    assert run(tmp_path, brain, "20260201_100000_prices", OLD + " Really.") == NEW


def test_half_a_page_is_not_news_and_undated_runs_keep_the_fuller(
    tmp_path: Path,
) -> None:
    brain = tmp_path / "brain"
    run(tmp_path, brain, "20260301_100000_prices", OLD)
    assert run(tmp_path, brain, "20260601_100000_prices", "Accept cookies?") == OLD
    assert run(tmp_path, brain, "prices-again", NEW) == OLD


def test_the_rule_is_said_wherever_an_agent_reads(ws: Workspace) -> None:
    assert "WHEN NOTES DISAGREE the newer one counts" in wscli.pointer(ws)
    assert "disagree, the newer one (by `published`) counts" in mcp.INSTRUCTIONS
    rules = (ws.root / "RULES.md").read_text("utf-8")
    assert "the newer one counts if it can be trusted" in rules


def test_setup_replaces_the_old_rule_only_where_the_owner_left_it(
    ws: Workspace,
) -> None:
    rules = ws.root / "RULES.md"
    now = rules.read_text("utf-8")
    old = now.replace(wsp._RULE_NEWER_WINS, wsp._RULE_KEEP_BOTH) + "- My own rule.\n"
    rules.write_text(old, "utf-8")
    assert any("the newer one now counts" in line for line in wsp.init(ws.root)[1])
    assert rules.read_text("utf-8") == now + "- My own rule.\n"
    mine = old.replace("date them and flag", "date them and always flag")
    rules.write_text(mine, "utf-8")
    assert not any("RULES.md" in line for line in wsp.init(ws.root)[1])
    assert rules.read_text("utf-8") == mine


def test_a_public_output_folder_is_not_told_the_private_part_of_the_profile(
    ws: Workspace,
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    repo = tmp_path / "skills"
    repo.mkdir()
    ws = configure(
        ws,
        f'[targets.skills]\nkind = "docs"\npath = "{repo}"\naudience = "public"\n'
        '[privacy]\nterms = ["Heron"]\n'
        '[sources.chat]\nkind = "chat"\nuse = "the Heron dates"\n',
    )
    at = ("--workspace", str(ws.root), "config")
    asked = ((), ("privacy.terms",), ("sources.chat.use",), ("sources.chat",))
    assert main([*at]) == 0 and "Heron" in capsys.readouterr().out
    monkeypatch.chdir(repo)
    for argv in asked:
        main([*at, *argv])
        said = capsys.readouterr()
        assert "Heron" not in said.out + said.err
        assert "--show-private" in said.out + said.err
    assert main([*at, "targets.skills.audience"]) == 0
    assert "public" in capsys.readouterr().out


def test_a_mirror_counts_what_the_writer_says_was_built_on_a_page(
    tmp_path: Path, capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    repo = tmp_path / "skills"
    repo.mkdir()
    made = wsp.init(
        tmp_path / "m",
        name="m",
        overrides={
            "sync": {"writer": "elsewhere"},
            "targets": {
                "skills": {"kind": "docs", "path": str(repo), "audience": "public"}
            },
        },
    )[0]
    told = "filed\n  impact: 2 note(s) depend on it: the Heron deal\n"
    monkeypatch.setattr(sync, "forward_notes", lambda *_a, **_k: (0, told))
    page = tmp_path / "p.md"
    page.write_text('---\ntitle: "P"\nsource: "o"\n---\n\nText.\n', "utf-8")
    at = ("--workspace", str(made.root))
    argv = ("ingest-notes", str(page), "--namespace", "team")
    assert main([*at, *argv]) == 0 and "Heron" in capsys.readouterr().out
    monkeypatch.chdir(repo)
    assert main([*at, *argv]) == 0
    out = capsys.readouterr().out
    assert "Heron" not in out and "impact: 1 line(s); --show-private" in out
