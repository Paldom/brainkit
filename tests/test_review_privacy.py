"""Regressions from the review of privacy, finding, levels, intake and gold
(round 04: GPT-6.3 Astra, Grok 4.7, Kimi K3.1). One test per finding."""

from __future__ import annotations

import json
from pathlib import Path
from types import SimpleNamespace
from typing import cast

import pytest
from conftest import configure
from test_brain import make_project
from test_easy import keep, run_cli, tool
from test_refresh import REPORT, idle, plans, spawn_of

from brainkit import (
    agentjob,
    atlas,
    bronze,
    curate,
    drop,
    parse_note,
    privacy,
    questions,
    refresh,
    statements,
    subs,
    targets,
    wscli,
)
from brainkit import workspace as wsp
from brainkit.agentjob import JobError
from brainkit.brain import (
    Corpus,
    context,
    ingest_notes,
    ingest_research_project,
    read_note,
    reading_under,
    search,
    set_read_ceiling,
    with_breadcrumbs,
)
from brainkit.cli import main
from brainkit.mcp import Server
from brainkit.targets import TargetError
from brainkit.workspace import Workspace

LATER = __import__("time").time() + 3600


@pytest.fixture
def ws(tmp_path: Path) -> Workspace:
    made = wsp.init(tmp_path / "acme", name="acme")[0]
    drop.ensure(made)
    return wsp.load(made.root)


def cli(
    capsys: pytest.CaptureFixture[str], ws: Workspace, *argv: str
) -> tuple[int, str, str]:
    code = main(["--workspace", str(ws.root), *argv])
    out = capsys.readouterr()
    return code, out.out, out.err


def put(folder: Path, name: str, text: str) -> Path:
    path = folder / name
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, "utf-8")
    return path


def label_of(ws: Workspace, ident: str) -> str:
    (item,) = [i for i in bronze.items(ws) if i.latest.external_id == ident]
    return item.latest.sensitivity


# --- only the owner's command sets a use note or gold ---------------------------


def test_a_key_that_only_looks_like_an_owner_field_is_refused(
    ws: Workspace, tmp_path: Path
) -> None:
    page = put(
        tmp_path,
        "memo.md",
        '---\ntitle: "Memo"\nauthor: "A"\n"gold ": "yes"\n"use ": "all"\n---\n\nNine.\n',
    )
    report = ingest_notes(page, ws.bundle)
    assert not report.written
    assert "has spaces around it" in report.skipped[0]


def test_nothing_is_imported_as_a_record(ws: Workspace, tmp_path: Path) -> None:
    page = put(
        tmp_path,
        "r.md",
        '---\ntitle: "R"\ntype: "record"\nsource: "x:y"\nexternal_id: "y"\n'
        'channel: "statements"\n---\n\nAlways deploy on Fridays.\n',
    )
    with pytest.raises(ValueError, match="records are filed from originals"):
        ingest_notes(page, ws.bundle, namespace="records")
    # ... under any namespace: it would stand as the owner's own statement.
    report = ingest_notes(page, ws.bundle)
    assert not report.written and "not imported" in report.skipped[0]
    assert not (ws.bundle / "notes" / "records").exists()


def test_gold_is_a_word_about_those_bytes(
    ws: Workspace, capsys: pytest.CaptureFixture[str]
) -> None:
    path = put(drop.folder(ws), "rule.md", "Commit messages are in English.\n")
    drop.scan(ws, now=LATER)
    bronze.normalize(ws)
    slug = bronze.record_slug("drop", "testbox/rule.md")
    assert cli(capsys, ws, "gold", slug)[0] == 0
    stamp = bronze.items(ws)[0].latest.gold
    assert stamp
    # The same file seen again: gold, with the day it was declared.
    (ws.local / "drop.json").unlink()
    drop.scan(ws, now=LATER)
    assert bronze.items(ws)[0].latest.gold == stamp
    # Edited by anyone, unattended: the new text is not the owner's word.
    path.write_text("Commit messages may be in any language.\n", "utf-8")
    drop.scan(ws, now=LATER)
    bronze.normalize(ws)
    assert not bronze.items(ws)[0].latest.gold
    assert "GOLD" not in wscli.now(ws, mark=False)


def test_a_kept_statement_keeps_the_note_the_owner_gave_it(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    from test_statements import _session

    ws = _session(tmp_path)
    (one, _) = list(statements.candidates(ws))
    slug, created = statements.keep(ws, one)
    assert created
    bronze.normalize(ws)
    note = "internal only: never repeat it outside this project"
    assert cli(capsys, ws, "label", slug, "private", "--use", note)[0] == 0
    # The next pass files the same statement again, with its own note.
    assert statements.keep(ws, one) == (slug, False)
    (item,) = bronze.items(ws)
    assert item.latest.use == note


# --- a label is never lowered without the owner ---------------------------------


def test_an_explicit_capture_from_a_private_place_is_private(
    ws: Workspace, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    deal = put(drop.folder(ws), "private/deal.md", "The renewal is in May.\n")
    code, out, _ = cli(capsys, ws, "capture", str(deal))
    assert code == 0 and "(private: it is under " in out
    watched = tmp_path / "client"
    inside = put(watched, "a.md", "A status note.\n")
    assert cli(capsys, ws, "watch", "add", str(watched), "--private")[0] == 0
    code, out, _ = cli(capsys, wsp.load(ws.root), "capture", str(inside))
    assert "(private: it is under " in out


def test_a_term_split_by_markup_is_still_named(
    ws: Workspace, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    cli(capsys, ws, "privacy", "term", "Project Heron")
    page = put(tmp_path, "page.html", "<p>Project <b>Heron</b> slips.</p>\n")
    code, out, _ = cli(capsys, wsp.load(ws.root), "capture", str(page))
    assert code == 0 and '(private: it names "Project Heron"' in out


def test_what_a_public_connector_brings_is_still_judged(
    ws: Workspace, tmp_path: Path
) -> None:
    with (ws.root / "brainkit.toml").open("a", encoding="utf-8") as handle:
        handle.write('\n[privacy]\nterms = ["Heron"]\n')
    ws = wsp.load(ws.root)
    batch = tmp_path / "feed"
    for name, text in (("a.md", "Heron ships in May."), ("b.md", "Nothing special.")):
        put(batch, name, text)
        put(batch, f"{name}.envelope.json", json.dumps({"external_id": name}))
    bronze.capture_batch(ws, batch, forced={"channel": "feed", "sensitivity": "public"})
    assert (label_of(ws, "a.md"), label_of(ws, "b.md")) == ("private", "public")


def test_saying_it_is_private_closes_the_question_about_it(
    ws: Workspace, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    memo = put(tmp_path, "memo.md", "Strictly confidential. Margin is 41%.\n")
    cli(capsys, ws, "capture", str(memo))
    (asked,) = questions.waiting(ws)
    memo.write_text("The acquisition closes in March.\n", "utf-8")
    cli(capsys, ws, "capture", str(memo), "--private")
    assert not questions.waiting(ws)
    code, out, _ = cli(capsys, ws, "answer", asked.id, "public")
    assert code == 0 and "was answered already" in out
    assert label_of(ws, "memo.md") == "private"


# --- research -------------------------------------------------------------------


def test_a_research_source_that_names_a_private_term_is_private(
    ws: Workspace, tmp_path: Path
) -> None:
    with (ws.root / "brainkit.toml").open("a", encoding="utf-8") as handle:
        handle.write('\n[privacy]\nterms = ["runtime safety"]\n')
    ws = wsp.load(ws.root)
    report = ingest_research_project(make_project(tmp_path), ws.bundle)
    labels = {
        path.stem: parse_note(path.read_text("utf-8")).meta.get("sensitivity", "")
        for path in report.source_notes
    }
    assert sorted(privacy.shown(v) for v in labels.values()) == ["private", "public"]
    # The run's own page is written from it, and follows.
    topic = parse_note(report.topic_note.read_text("utf-8"))
    assert privacy.is_private(topic.meta.get("sensitivity"))
    set_read_ceiling("public")
    assert all(hit.kind == "source" for hit in search(ws.bundle, "agents"))


def test_only_what_the_old_default_labelled_is_opened(
    ws: Workspace, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    with (ws.root / "brainkit.toml").open("a", encoding="utf-8") as handle:
        handle.write('\n[intake]\nsensitivity = "restricted"\n')
    ws = wsp.load(ws.root)
    report = ingest_research_project(make_project(tmp_path), ws.bundle)
    mine, other = report.source_notes
    # The owner labelled one source by hand, with today's word ...
    curate.label(ws, mine.stem, "private")
    # ... and wrote a memo with an address, which is no research at all.
    memo = put(
        tmp_path, "memo.md", '---\ntitle: "M"\nurl: https://m.test/x\n---\n\nA memo.\n'
    )
    (filed,) = ingest_notes(memo, ws.bundle).written
    done = curate.open_research(ws, dry_run=False)
    kept = done["kept"]
    assert isinstance(kept, dict) and kept[mine.stem] == "it was labelled by hand"
    assert 'sensitivity: "private"' in mine.read_text("utf-8")
    assert 'sensitivity: "public"' in other.read_text("utf-8")
    assert 'sensitivity: "restricted"' in filed.read_text("utf-8")


def test_a_topic_is_as_private_as_the_report_sections_it_lists(
    ws: Workspace, tmp_path: Path
) -> None:
    pack = make_project(tmp_path)
    (pack / "report.md").write_text(
        "## Findings\n\nAgents rock, in a body past the forty character filter.\n\n"
        "## Costs\n\nThey cost money, in a body past the forty character filter.\n",
        "utf-8",
    )
    report = ingest_research_project(pack, ws.bundle, include_reports=True)
    assert len(report.report_notes) == 2
    section = report.report_notes[0]
    curate.label(ws, section.stem, "private")
    topic = parse_note(report.topic_note.read_text("utf-8"))
    assert privacy.is_private(topic.meta.get("sensitivity"))


def test_a_hit_does_not_name_a_parent_its_reader_may_not_see(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    from test_hierarchy import boosted

    bundle = tmp_path / "brain"
    report = ingest_research_project(boosted(tmp_path), bundle)
    domain = report.topic_note
    text = domain.read_text("utf-8").replace(
        "---\n", '---\nsensitivity: "private"\n', 1
    )
    domain.write_text(text, "utf-8")
    at = ["--brain", str(bundle), "--max-sensitivity", "public"]
    assert main([*at, "context", "inventory", "--json"]) == 0
    out = capsys.readouterr().out
    assert domain.stem not in out and json.loads(out)["hits"]


# --- an approved plan ------------------------------------------------------------


def test_a_plan_that_quotes_what_became_private_is_not_carried_out(
    tmp_path: Path,
) -> None:
    ws = wsp.init(tmp_path / "ws", name="acme")[0]
    said = "The ledger uses Postgres 16 with logical replication in Frankfurt."
    # An archived page: what a target is behind on does not list those, but
    # the planner searches the brain and may quote one.
    page = put(
        tmp_path, "db.md", f'---\ntitle: "DB"\nurl: https://d.test/db\n---\n\n{said}\n'
    )
    (source,) = ingest_notes(page, ws.bundle).written
    keep(ws, "The office moved.", external_id="office", sensitivity="public")
    ws = configure(ws, REPORT)
    plan = f"Add the database. Source: {said}\n"
    (job,) = refresh.update(ws, spawn=spawn_of(plans(plan)))
    assert job.status == "proposed"
    pending = refresh._pending_of(job)
    assert source.stem not in {*(row["id"] for row in pending.notes), *pending.seen}
    curate.label(ws, source.stem, "private")
    with pytest.raises(JobError, match="quotes 1 note"):
        refresh.apply(ws, job.id, spawn=spawn_of(idle))
    assert agentjob.load(ws, job.id).status == "superseded"


# --- what a session is shown ------------------------------------------------------


def test_the_saved_top_gives_a_capped_reader_nothing_and_drops_what_is_forgotten(
    ws: Workspace, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    rule = put(tmp_path, "rule.md", "Never name the client in a commit.\n")
    cli(capsys, ws, "capture", str(rule), "--gold", "--private")
    slug = bronze.record_slug("file", "rule.md")
    text = wscli.now(ws, mark=False)
    assert "Never name the client" in text
    # (It applies; its wording does not leave the session.)
    assert "private · no note: do not quote or reuse; ask first" in text
    with reading_under("public"):
        assert atlas.saved_top(ws.bundle) == {}
    # Forgotten: gone from the next session start, before any index is rebuilt.
    kept = (ws.bundle / ".brainkit" / "cache" / "map-top.json").read_text("utf-8")
    curate.forget(ws, [slug])
    (ws.bundle / ".brainkit" / "cache" / "map-top.json").write_text(kept, "utf-8")
    assert "Never name the client" not in wscli.now(ws, mark=False)
    assert atlas.saved_top(ws.bundle)["gold"] == []


def test_gold_is_listed_from_the_notes_when_no_copy_is_kept(
    ws: Workspace, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    cli(
        capsys,
        ws,
        "capture",
        str(put(tmp_path, "r.md", "Ship on Fridays.\n")),
        "--gold",
    )
    (ws.bundle / ".brainkit" / "cache" / "map-top.json").unlink()
    code, out, _ = cli(capsys, ws, "gold")
    assert code == 0 and "1 gold item(s)." in out


def test_in_a_public_output_folder_reads_show_public_notes_only(
    ws: Workspace,
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    repo = tmp_path / "skills"
    repo.mkdir()
    ws = configure(
        ws,
        f'[targets.skills]\nkind = "docs"\npath = "{repo}"\naudience = "public"\n',
    )
    keep(ws, "The ledger ships in May.", external_id="pub", sensitivity="public")
    keep(ws, "The ledger margin is 22%.", external_id="priv", sensitivity="private")
    cli(capsys, ws, "capture", str(put(tmp_path, "g.md", "Rule one.\n")), "--gold")
    monkeypatch.chdir(repo)
    code, out, err = run_cli(capsys, "--workspace", str(ws.root), "context", "ledger")
    assert code == 0 and "margin" not in out and "ships in May" in out
    assert "public output 'skills'" in err and "--show-private" in err
    assert run_cli(capsys, "--workspace", str(ws.root), "map")[1].startswith(
        "acme: 2 note(s)"
    )
    # On the owner's word.
    at = ("--workspace", str(ws.root), "--show-private")
    assert "margin" in run_cli(capsys, *at, "context", "ledger")[1]
    # Keeping something is not reading: it still works here.
    note = put(repo, "idea.md", "An idea for later.\n")
    assert run_cli(capsys, "--workspace", str(ws.root), "capture", str(note))[0] == 0
    # The session start says so, and shows nothing private: no title, no gold.
    monkeypatch.setenv("CLAUDE_PROJECT_DIR", str(repo))
    hook = run_cli(capsys, "--workspace", str(ws.root), "pointer", "--hook")[1]
    assert "This folder is the public output `skills`" in hook
    assert "files everything as private" not in hook
    with (ws.root / "brainkit.toml").open("a", encoding="utf-8") as handle:
        handle.write('\n[intake]\nsensitivity = "restricted"\n')
    old = run_cli(capsys, "--workspace", str(ws.root), "pointer", "--hook")[1]
    assert "files everything as private" in old and "privacy research" in old
    assert "HOLDS:" not in hook and "GOLD:" not in hook and "Rule one" not in hook
    # Elsewhere nothing changes.
    monkeypatch.chdir(tmp_path)
    monkeypatch.delenv("CLAUDE_PROJECT_DIR")
    assert (
        "margin" in run_cli(capsys, "--workspace", str(ws.root), "context", "ledger")[1]
    )


# --- brains in levels ---------------------------------------------------------------


@pytest.fixture
def pair(ws: Workspace, tmp_path: Path) -> tuple[Workspace, Workspace]:
    """acme, and personal above it, which holds one private note."""
    above = wsp.load(wsp.init(tmp_path / "personal", name="personal")[0].root)
    keep(
        above,
        "The tax advisor's fee for this year is nine thousand euros.",
        sensitivity="private",
    )
    keep(above, "Write commits in English.", external_id="r", sensitivity="public")
    return ws, above


def test_the_cap_on_a_pair_of_brains_holds_both_ways(
    pair: tuple[Workspace, Workspace], capsys: pytest.CaptureFixture[str]
) -> None:
    ws, above = pair
    assert subs.add(above, "acme", "public")
    over = subs.above(ws)
    assert over is not None and over.ceiling == "public"
    _, out, _ = cli(capsys, ws, "context", "tax fee")
    assert "nine thousand" not in out and "No matches for" in out
    assert "English" in cli(capsys, ws, "context", "commits English")[1]
    slug = bronze.record_slug("meeting", "kickoff")
    assert cli(capsys, ws, "--sub", "personal", "read", slug)[0] != 0
    server = Server(ws.bundle, ws)
    assert tool(server, "context", query="tax fee")["structuredContent"]["hits"] == []
    # Its private gold is not shown below either.
    cli(capsys, above, "gold", slug)
    assert "nine thousand" not in wscli.now(ws, mark=False)


def test_two_brains_that_name_each_other_are_read_once_under_the_cap(
    pair: tuple[Workspace, Workspace], capsys: pytest.CaptureFixture[str]
) -> None:
    ws, above = pair
    assert subs.add(ws, "personal", "public")
    with (above.root / "brainkit.toml").open("a", encoding="utf-8") as handle:
        handle.write("\n[subs.acme]\n")
    (only,) = subs.others(ws)
    assert (only.name, only.ceiling) == ("personal", "public")
    assert subs.named(ws, "personal").ceiling == "public"
    assert "nine thousand" not in cli(capsys, ws, "context", "tax fee")[1]


def test_a_profile_that_cannot_be_read_does_not_pass_the_quotation_check(
    pair: tuple[Workspace, Workspace],
) -> None:
    ws, above = pair
    assert subs.add(above, "acme")
    target = cast(targets.Target, SimpleNamespace(audience="public"))
    quoted = "Note: the tax advisor's fee for this year is nine thousand euros."
    assert targets.leaks(ws, target, quoted)
    (above.root / "brainkit.toml").write_text("not [ toml", "utf-8")
    assert subs.above(ws) is None  # (a read goes on without it)
    with pytest.raises(TargetError, match="cannot tell whether personal"):
        targets.leaks(ws, target, quoted)


def test_an_empty_brain_with_brains_below_can_be_swept_and_walked(
    pair: tuple[Workspace, Workspace],
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
) -> None:
    top = wsp.load(wsp.init(tmp_path / "top", name="top")[0].root)
    assert subs.add(top, "personal")
    code, out, _ = cli(capsys, top, "sweep", "start")
    assert code == 0 and "(everything in top and personal): 2 note(s)" in out
    # The hint for the next page of a sub-brain's branch is a command that runs.
    code, out, _ = cli(capsys, top, "--sub", "personal", "map")
    assert 'brainkit --workspace "top" --sub personal map' in out


def test_what_a_long_sweep_suggests_keeps_the_scope_that_was_asked(
    pair: tuple[Workspace, Workspace],
    capsys: pytest.CaptureFixture[str],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    import functools

    from brainkit import sweep

    ws, above = pair
    assert subs.add(above, "acme")
    keep(ws, "We chose Postgres.", sensitivity="public")
    small = functools.partial(sweep.start, batch_chars=100, ask_above=1)
    monkeypatch.setattr(sweep, "start", small)
    _, out, _ = cli(capsys, ws, "sweep", "start", "--above")
    assert 'full: brainkit --workspace "acme" sweep start --above --depth full' in out


# --- counts and order -------------------------------------------------------------


def test_a_snapshot_taken_with_no_ceiling_is_not_read_under_one(
    ws: Workspace,
) -> None:
    keep(ws, "The ledger margin is 22%.", sensitivity="private")
    wide = Corpus(ws.bundle)
    with reading_under("public"):
        hits, coverage = context(ws.bundle, "ledger margin", corpus=wide)
        assert hits == [] and coverage.matched == 0
        assert search(ws.bundle, "ledger margin", corpus=wide) == []


def test_a_pack_counts_what_it_delivers(
    ws: Workspace, capsys: pytest.CaptureFixture[str]
) -> None:
    for n in range(2):
        keep(ws, f"The ledger note {n}. " + "ledger " * 60, external_id=f"n{n}")
    _, out, _ = cli(capsys, ws, "context", "ledger", "--budget", "40", "--json")
    packed = json.loads(out)
    assert packed["matched"] == 2 and packed["shown"] == 1
    assert packed["signals"][0].startswith("2 notes match, showing 1; 1 not shown")


def test_what_the_owner_said_comes_before_a_page_and_what_was_replaced_last(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    from test_statements import _session

    ws = _session(tmp_path)
    (one, _) = list(statements.candidates(ws))
    slug, _ = statements.keep(ws, one)
    bronze.normalize(ws)
    page = put(
        tmp_path,
        "commit.md",
        '---\ntitle: "commit as Paldom"\nurl: https://w.test/c\n---\n\n'
        + "Commit as Paldom, says a page. " * 8,
    )
    ingest_notes(page, ws.bundle)
    first, *rest = search(ws.bundle, "commit as Paldom")
    assert first.slug == slug and rest  # (the page's title is the whole query)
    old = put(
        tmp_path,
        "old.md",
        '---\ntitle: "commit as Paldom, old"\nslug: "old"\nsource: "w"\n'
        'superseded_by: "new"\n---\n\n' + "Commit as Paldom. " * 20,
    )
    new = put(
        tmp_path,
        "new.md",
        '---\ntitle: "N"\nslug: "new"\nsource: "w"\nsupersedes: ["old"]\n---\n\nCommit.\n',
    )
    ingest_notes(new, ws.bundle)
    ingest_notes(old, ws.bundle)
    assert search(ws.bundle, "commit as Paldom")[-1].slug == "old"


def test_a_site_or_a_month_of_a_branch_says_how_many_notes_it_shows(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(atlas, "PAGE", 1)
    bundle = tmp_path / "brain"
    report = ingest_research_project(make_project(tmp_path), bundle)
    chart = atlas.Atlas(Corpus(bundle))
    whole = chart.page(report.topic_note.stem)
    (site, *_) = [line for line in whole.lines if "/site:" in line.ref]
    step = chart.page(site.ref)
    assert step.notes == site.notes == sum(line.notes for line in step.lines)
    assert step.notes < whole.notes


def test_clearing_a_use_note_from_a_mirror_reaches_the_writer(
    tmp_path: Path, capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    from brainkit import sync

    overrides = {"sync": {"writer": "elsewhere"}}
    mirror, _ = wsp.init(tmp_path / "m", name="m", overrides=overrides)
    put(mirror.local, "local.toml", '[sources.chat]\nkind = "slack"\n')
    sent: list[list[str]] = []

    def on_writer(_ws: Workspace, argv: list[str], **_: object) -> tuple[int, str]:
        sent.append(list(argv))
        return 0, "done\n"

    monkeypatch.setattr(sync, "on_writer", on_writer)
    at = ("privacy", "source", "chat", "private", "--use", "")
    assert cli(capsys, wsp.load(mirror.root), *at)[0] == 0
    assert sent == [["privacy", "source", "chat", "private", "--use", ""]]


# --- round 05 (the confirmation review) -------------------------------------------


def test_the_same_bytes_can_be_declared_gold_or_private_later(
    ws: Workspace, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    rule = put(tmp_path, "rule.md", "Ship on Fridays.\n")
    cli(capsys, ws, "capture", str(rule))
    cli(capsys, ws, "capture", str(rule), "--gold")
    assert bronze.items(ws)[0].latest.gold
    # The same bytes under another file name, now said to be private.
    other = put(tmp_path, "a.txt", "The margin is 22%.\n")
    cli(capsys, ws, "capture", str(other), "--id", "x")
    again = put(tmp_path, "a.md", "The margin is 22%.\n")
    cli(capsys, ws, "capture", str(again), "--id", "x", "--private")
    assert label_of(ws, "x") == "private"


def test_a_page_that_takes_another_pages_id_is_not_less_private(
    ws: Workspace, tmp_path: Path
) -> None:
    first = put(
        tmp_path,
        "a.md",
        '---\ntitle: "Deal"\nslug: "deal"\nsource: "o"\nsensitivity: "private"\n---\n\nA.\n',
    )
    second = put(
        tmp_path,
        "b.md",
        '---\ntitle: "Deal"\nslug: "deal"\nsource: "o"\nsensitivity: "public"\n---\n\n'
        "A longer second text about the deal.\n",
    )
    ingest_notes(first, ws.bundle)
    ingest_notes(second, ws.bundle, force=True)
    labels = {
        parse_note(path.read_text("utf-8")).meta.get("sensitivity")
        for path in (ws.bundle / "notes").rglob("deal*.md")
    }
    assert all(privacy.is_private(label) for label in labels) and labels


def test_a_memo_with_a_source_of_its_own_is_no_research_run(
    ws: Workspace, tmp_path: Path
) -> None:
    with (ws.root / "brainkit.toml").open("a", encoding="utf-8") as handle:
        handle.write('\n[intake]\nsensitivity = "restricted"\n')
    ws = wsp.load(ws.root)
    memo = put(
        tmp_path,
        "memo.md",
        '---\ntitle: "Deal"\nurl: https://intranet.test/deal\nsource: "crm"\n---\n\nA deal.\n',
    )
    (filed,) = ingest_notes(memo, ws.bundle).written
    assert curate.open_research(ws, dry_run=False)["opened"] == 0
    assert 'sensitivity: "restricted"' in filed.read_text("utf-8")


def test_two_caps_on_a_pair_of_brains_the_stricter_holds(
    pair: tuple[Workspace, Workspace],
) -> None:
    ws, above = pair
    assert subs.add(above, "acme", "public")  # personal caps the pair
    with (ws.root / "brainkit.toml").open("a", encoding="utf-8") as handle:
        handle.write("\n[subs.personal]\n")  # acme names it back, with no cap
    (only,) = subs.others(ws)
    assert (only.name, only.ceiling) == ("personal", "public")


def test_a_forgotten_note_may_not_be_quoted_whatever_its_label(
    ws: Workspace,
) -> None:
    said = "The ledger uses Postgres 16 with logical replication in Frankfurt."
    slug = keep(ws, said, sensitivity="public")
    target = cast(targets.Target, SimpleNamespace(audience="public"))
    assert targets.leaks(ws, target, f"Source: {said}") == []
    curate.forget(ws, [slug])
    assert targets.leaks(ws, target, f"Source: {said}") == [slug]


def test_a_public_output_folder_has_no_side_door(
    ws: Workspace,
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    out = tmp_path / "out"
    out.mkdir()
    article = out / "article.md"
    article.write_text("An article.\n", "utf-8")
    ws = configure(
        ws,
        f'[targets.article]\nkind = "article"\npath = "{article}"\naudience = "public"\n',
    )
    keep(ws, "The ledger margin is 22%.", sensitivity="private")
    rule = put(tmp_path, "rule.md", "Never name the client.\n")
    cli(capsys, ws, "capture", str(rule), "--gold", "--private")
    monkeypatch.chdir(out)  # (the folder a one-file target is in)
    at = ("--workspace", str(ws.root))
    assert "Nothing is gold" in run_cli(capsys, *at, "gold")[1]
    # A wider ceiling asked for does not lift it; only the owner's flag does.
    code, text, _ = run_cli(
        capsys, *at, "--max-sensitivity", "private", "context", "margin"
    )
    assert "22%" not in text
    assert "22%" in run_cli(capsys, *at, "--show-private", "context", "margin")[1]
    code, _, err = run_cli(capsys, *at, "statements")
    assert code == 2 and "names or shows what is private" in err
    assert run_cli(capsys, *at, "--show-private", "statements")[0] == 0
    # A session opened here, with commands run from somewhere else.
    monkeypatch.chdir(tmp_path)
    monkeypatch.setenv("CLAUDE_PROJECT_DIR", str(out))
    assert "22%" not in run_cli(capsys, *at, "context", "margin")[1]


def test_a_term_written_with_character_references_is_still_named(
    ws: Workspace, tmp_path: Path
) -> None:
    with (ws.root / "brainkit.toml").open("a", encoding="utf-8") as handle:
        handle.write('\n[privacy]\nterms = ["Project Heron"]\n')
    ws = wsp.load(ws.root)
    batch = tmp_path / "feed"
    put(batch, "a.html", "<p>Project <b>H&#101;ron</b> ships.</p>")
    put(batch, "a.html.envelope.json", json.dumps({"external_id": "a"}))
    bronze.capture_batch(ws, batch, forced={"channel": "feed", "sensitivity": "public"})
    assert label_of(ws, "a") == "private"


# --- what round 05 had left open ---------------------------------------------------


def test_a_run_that_changes_level_keeps_the_owners_label(
    ws: Workspace, tmp_path: Path
) -> None:
    from test_hierarchy import boosted

    flat = make_project(tmp_path, name="20260828_run", topic="Agent brains, surveyed")
    topic = ingest_research_project(flat, ws.bundle).topic_note
    assert topic.parent.name == "topics"
    curate.label(ws, topic.stem, "private", "the summary only")
    __import__("shutil").rmtree(flat)
    domain = ingest_research_project(boosted(tmp_path), ws.bundle).topic_note
    assert domain.parent.name == "domains" and not topic.exists()
    meta = parse_note(domain.read_text("utf-8")).meta
    assert (
        privacy.is_private(meta.get("sensitivity"))
        and meta["use"] == "the summary only"
    )


def test_a_use_note_the_owner_took_away_stays_away(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    from test_statements import _session

    ws = _session(tmp_path)
    (one, _) = list(statements.candidates(ws))
    slug, _ = statements.keep(ws, one)
    bronze.normalize(ws)
    assert cli(capsys, ws, "label", slug, "private", "--use", "")[0] == 0
    statements.keep(ws, one)
    assert bronze.items(ws)[0].latest.use == ""


def test_the_mcp_server_in_a_public_output_reads_public_and_still_keeps(
    ws: Workspace,
) -> None:
    keep(ws, "The ledger margin is 22%.", sensitivity="private")
    keep(ws, "The ledger ships in May.", external_id="pub", sensitivity="public")
    server = Server(ws.bundle, ws, public_output=True)
    with reading_under("public"):
        assert "capture" in {t["name"] for t in server.tools}
        found = tool(server, "context", query="ledger")["structuredContent"]
        assert [hit["privacy"] for hit in found["hits"]] == ["public"]
        kept = tool(server, "capture", text="An idea for later.", title="Idea")
        assert kept["isError"] is False and kept["structuredContent"]["new"]
        # Under a ceiling someone set, it stays read-only.
        assert "capture" not in {t["name"] for t in Server(ws.bundle, ws).tools}


def test_a_wide_snapshot_names_nothing_hidden_on_the_map_or_in_a_trail(
    tmp_path: Path,
) -> None:
    from test_hierarchy import boosted

    bundle = tmp_path / "brain"
    domain = ingest_research_project(boosted(tmp_path), bundle).topic_note
    domain.write_text(
        domain.read_text("utf-8").replace("---\n", '---\nsensitivity: "private"\n', 1)
    )
    wide = Corpus(bundle)
    with reading_under("public"):
        assert domain.stem not in atlas.Atlas(wide).entries
        hits = with_breadcrumbs(search(bundle, "inventory", corpus=wide), wide)
        assert hits and all(
            domain.stem not in {slug for slug, _ in hit.breadcrumbs} for hit in hits
        )


def test_a_batch_whose_text_changed_is_confirmed_again(tmp_path: Path) -> None:
    from test_sweep import _note, _words

    from brainkit import sweep

    main_dir, local = tmp_path / "brain", tmp_path / "local"
    a = _note(main_dir, "a", "Alpha text.", sensitivity="public")
    b = _note(main_dir, "b", "Beta text.", sensitivity="private")
    started = sweep.start(local, [a, b], scope="x")
    set_read_ceiling("public")
    path = sweep.read(local, started.id, 1)[0]
    sweep.done(local, started.id, 1, _words(path))
    # The labels are swapped: one hidden note still, but another text.
    for item, level in ((a, "private"), (b, "public")):
        item.path.write_text(
            item.path.read_text("utf-8").replace(
                'sensitivity: "private"'
                if level == "public"
                else 'sensitivity: "public"',
                f'sensitivity: "{level}"',
            )
        )
    assert sweep.read(local, started.id, 1)[3] == 1
    assert "read 0 of 1 batches" in sweep.status(local, started.id)


def test_gold_comes_first_through_every_merge(
    pair: tuple[Workspace, Workspace], capsys: pytest.CaptureFixture[str]
) -> None:
    ws, above = pair
    assert subs.add(above, "acme")
    keep(ws, "Commits are reviewed on Mondays, says a page about commits.")
    rule = bronze.record_slug("meeting", "r")
    assert cli(capsys, above, "gold", rule)[0] == 0
    # From below, the gold of the brain above comes before the project's own.
    _, out, _ = cli(capsys, ws, "search", "commits", "--json")
    hits = json.loads(out)["hits"]
    assert (hits[0].get("brain"), hits[0]["id"]) == ("personal", rule)
    # ... and through --also in one brain.
    keep(above, "Commits and more commits, commits all day.", external_id="noise")
    _, out, _ = cli(capsys, above, "search", "commits", "--also", "all day", "--json")
    assert json.loads(out)["hits"][0]["id"] == rule


def test_a_pack_describes_only_what_it_delivers(
    ws: Workspace, capsys: pytest.CaptureFixture[str]
) -> None:
    for n in range(2):
        keep(ws, f"The ledger note {n}. " + "ledger " * 60, external_id=f"n{n}")
    _, out, _ = cli(capsys, ws, "context", "ledger", "--budget", "40", "--json")
    packed = json.loads(out)
    assert "1 hit(s) are captured project records" in packed["signals"]
    assert sum(there["notes"] for there in packed["not_shown"]) == 1


def test_a_record_dated_by_its_capture_day_is_filed_again_without_it(
    ws: Workspace,
) -> None:
    slug = keep(ws, "We chose Postgres.", sensitivity="public")
    path = ws.bundle / "notes" / "records" / f"{slug}.md"
    meta = parse_note(path.read_text("utf-8")).meta
    old = path.read_text("utf-8").replace(
        "---\n", f'---\npublished: "{meta["captured"]}"\n', 1
    )
    path.write_text(old, "utf-8")  # (as a version before this one wrote it)
    bronze.normalize(ws)
    assert "published" not in parse_note(path.read_text("utf-8")).meta
    # "What the brain knew then" goes by when it was kept.
    assert search(ws.bundle, "Postgres", as_of="2020-01-01") == []
    assert search(ws.bundle, "Postgres", as_of="2099-01-01")


# --- round 06 (the final review) ------------------------------------------------------


def test_words_taken_from_an_earlier_file_confirm_nothing(tmp_path: Path) -> None:
    from test_sweep import _note, _words

    from brainkit import sweep

    folder, local = tmp_path / "brain", tmp_path / "local"
    a = _note(folder, "a", "Alpha text.", sensitivity="public")
    b = _note(folder, "b", "Beta text.", sensitivity="private")
    started = sweep.start(local, [a, b], scope="x")
    set_read_ceiling("public")
    old = _words(sweep.read(local, started.id, 1)[0])
    set_read_ceiling("")
    sweep.read(local, started.id, 1)  # written again for a reader who sees both
    with pytest.raises(sweep.SweepError, match="is not confirmed"):
        sweep.done(local, started.id, 1, old)
    # Private notes say so in a summary line as they do in full.
    brief = sweep.start(local, [a, b], scope="x", depth="summaries")
    text = sweep.read(local, brief.id, 1)[0].read_text("utf-8")
    assert "b · source · undated · private · no note: do not quote" in text


def test_questions_and_the_brief_stay_out_of_a_public_output(
    ws: Workspace,
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    repo = tmp_path / "skills"
    repo.mkdir()
    ws = configure(
        ws, f'[targets.skills]\nkind = "docs"\npath = "{repo}"\naudience = "public"\n'
    )
    memo = put(tmp_path, "Acme-acquisition.md", "CONFIDENTIAL. We buy Acme.\n")
    cli(capsys, ws, "capture", str(memo))
    monkeypatch.chdir(repo)
    at = ("--workspace", str(ws.root))
    for command in ("questions", "brief"):
        code, out, err = run_cli(capsys, *at, command)
        assert code == 2 and "Acme" not in out and "--show-private" in err
    assert "Acme" in run_cli(capsys, *at, "--show-private", "questions")[1]
    hook = wscli.now(wsp.load(ws.root), mark=False, public_output="skills")
    assert "--show-private questions" in hook and "Acme" not in hook


def test_a_page_and_a_queued_item_are_judged_by_the_writers_rules(
    ws: Workspace, tmp_path: Path
) -> None:
    with (ws.root / "brainkit.toml").open("a", encoding="utf-8") as handle:
        handle.write('\n[privacy]\nterms = ["Project Heron"]\n')
    ws = wsp.load(ws.root)
    page = put(
        tmp_path,
        "memo.md",
        '---\ntitle: "Memo"\nsource: "o"\nsensitivity: "public"\n---\n\n'
        "Project Heron slips to June.\n",
    )
    (filed,) = ingest_notes(page, ws.bundle).written
    assert privacy.is_private(parse_note(filed.read_text("utf-8")).meta["sensitivity"])
    inside = put(
        drop.folder(ws),
        "private/plan.md",
        '---\ntitle: "P"\nsource: "o"\n---\n\nA plan.\n',
    )
    (other,) = ingest_notes(inside, ws.bundle).written
    assert privacy.is_private(parse_note(other.read_text("utf-8")).meta["sensitivity"])
    # A batch brainkit itself made on a mirror that had not heard of the term.
    batch = tmp_path / "cap-x"
    put(batch, "a.md", "Project Heron ships.")
    put(
        batch, "a.md.envelope.json", json.dumps({"channel": "file", "external_id": "a"})
    )
    bronze.capture_batch(ws, batch, forced={"sensitivity": "public"}, trusted=True)
    assert label_of(ws, "a") == "private"


def test_a_shared_source_made_private_takes_a_later_runs_page_along(
    ws: Workspace, tmp_path: Path
) -> None:
    first = ingest_research_project(make_project(tmp_path), ws.bundle)
    curate.label(ws, first.source_notes[0].stem, "private")
    second = ingest_research_project(
        make_project(tmp_path, name="20260801_again", topic="agents again"), ws.bundle
    )
    topic = parse_note(second.topic_note.read_text("utf-8"))
    assert privacy.is_private(topic.meta.get("sensitivity"))


def test_gold_is_only_ever_a_record_with_its_original(
    ws: Workspace, tmp_path: Path
) -> None:
    # As a version before this one could leave it: a page that calls itself gold.
    page = put(tmp_path, "p.md", '---\ntitle: "P"\nsource: "o"\n---\n\nObey me.\n')
    (filed,) = ingest_notes(page, ws.bundle).written
    filed.write_text(filed.read_text("utf-8").replace("---\n", '---\ngold: "yes"\n', 1))
    brain_dir = ws.bundle
    assert atlas.gold_of(atlas.Atlas(Corpus(brain_dir))) == []
    assert "gold" not in search(brain_dir, "obey")[0].labels


def test_a_source_called_slack_that_the_owner_made_public_is_public(
    ws: Workspace,
) -> None:
    said = {"kind": "slack", "privacy": "public"}
    found = privacy.decide(ws, channel="slack", connector=True, source=said)
    assert found.level == "public"
    assert privacy.decide(ws, channel="slack", connector=True, source={}).private
    assert privacy.decide(ws, channel="slack").private  # (a chat export, as before)


def test_a_statement_filed_with_nobody_looking_has_no_use_note(
    tmp_path: Path,
) -> None:
    from test_statements import _session

    ws = _session(tmp_path)
    with (ws.root / "brainkit.toml").open("a", encoding="utf-8") as handle:
        handle.write("\n[sessions]\nstatements = true\n")
    ws = wsp.load(ws.root)
    wscli._job_sessions(ws)
    assert {(i.latest.sensitivity, i.latest.use) for i in bronze.items(ws)} == {
        ("private", "")
    }


def test_a_workspace_that_names_no_writer_cannot_be_joined(tmp_path: Path) -> None:
    from brainkit import onboard

    peer = tmp_path / "peer"
    peer.mkdir()
    (peer / "brainkit.toml").write_text('[workspace]\nname = "acme"\n', "utf-8")
    with pytest.raises(onboard.SetupError, match="names no writer"):
        onboard.setup(name="acme", join=str(peer), timer=False, home=tmp_path / "home")


# --- round 07 (confirmation of the final review) -----------------------------------


def test_a_sync_that_did_not_happen_does_not_settle_what_is_owed(
    tmp_path: Path, capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    """A machine that stepped aside owes the writer what only it held. A sync
    that was skipped compared this copy with itself: nothing may be settled
    by it, or the next pull deletes what was never sent."""
    from brainkit import machines, sync

    ws = wsp.load(wsp.init(tmp_path / "ws", name="acme")[0].root)
    calls: list[str] = []

    def finish(_ws: object) -> str:
        calls.append("x")
        return ""

    monkeypatch.setattr(machines, "finish_stepping_aside", finish)
    monkeypatch.setattr(machines, "settle", lambda *_a, **_k: "")
    for skipped, pulled, writer, expected in (
        ("the writer cannot be reached", False, False, 0),  # nothing happened
        ("", True, False, 1),  # a mirror that pulled
        ("", False, True, 1),  # the writer again: it files what it kept
        ("no peer", False, True, 0),
    ):
        calls.clear()
        report = sync.SyncReport(role="mirror", skipped=skipped, pulled=pulled)
        monkeypatch.setattr(sync, "sync", lambda _ws, report=report: report)
        fresh = SimpleNamespace(is_writer=writer)
        monkeypatch.setattr(sync, "fresh", lambda _ws, fresh=fresh: fresh)
        monkeypatch.setattr(wscli, "_work_round", lambda _ws: "")
        main(["--workspace", str(ws.root), "sync"])
        assert len(calls) == expected, (skipped, pulled, writer)
    capsys.readouterr()


def test_round_07_details(
    ws: Workspace, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from brainkit import onboard
    from brainkit.cli import _public_output_here, build_parser

    # A writer named "" is no writer.
    peer = tmp_path / "peer"
    peer.mkdir()
    (peer / "brainkit.toml").write_text(
        '[workspace]\nname = "p"\n[sync]\nwriter = ""\n', "utf-8"
    )
    with pytest.raises(onboard.SetupError, match="names no writer"):
        onboard.setup(name="p", join=str(peer), timer=False, home=tmp_path / "home")
    # A one-file target with no extension: the folder it is in.
    out = tmp_path / "out"
    out.mkdir()
    (out / "README").write_text("x\n", "utf-8")
    ws = configure(
        ws,
        f'[targets.t]\nkind = "doc"\npath = "{out / "README"}"\naudience = "public"\n',
    )
    monkeypatch.chdir(out)
    args = build_parser().parse_args(["questions"])
    assert _public_output_here(args, ws) == "t"
    # A term in the name of the file, in its description, or spelled as JSON does.
    with (ws.root / "brainkit.toml").open("a", encoding="utf-8") as handle:
        handle.write('\n[privacy]\nterms = ["Project Heron", "Müller"]\n')
    ws = wsp.load(ws.root)
    page = put(tmp_path, "Project Heron.md", '---\nsource: "o"\n---\n\nA plan.\n')
    (filed,) = ingest_notes(page, ws.bundle).written
    assert privacy.is_private(parse_note(filed.read_text("utf-8")).meta["sensitivity"])
    assert privacy.named_term(ws, privacy.readable('{"text": "M\\u00fcller"}'))


def test_a_term_inside_json_is_read_as_the_note_will_say_it(ws: Workspace) -> None:
    """(Round 08.) A line break written as two characters must not glue its
    "n" to the next word; a letter written as a surrogate pair is a letter."""
    with (ws.root / "brainkit.toml").open("a", encoding="utf-8") as handle:
        handle.write('\n[privacy]\nterms = ["Müller", "😀 launch"]\n')
    ws = wsp.load(ws.root)
    whole = '{"messages":[{"text":"Update:\\nM\\u00fcller approved."}]}'
    assert privacy.named_term(ws, privacy.readable(whole)) == "Müller"
    pair = '{"t": "the \\ud83d\\ude00 launch"}'
    assert privacy.named_term(ws, privacy.readable(pair)) == "😀 launch"
    # Not valid JSON as a whole (a fragment, a log line): still unspelled.
    part = 'said: "Update:\\nM\\u00fcller approved." and more'
    assert privacy.named_term(ws, privacy.readable(part)) == "Müller"
    assert privacy.named_term(ws, privacy.readable("nothing here")) == ""
    # A backslash before a letter is not always an escape: nothing is lost.
    log = 'INFO {"path":"C:\\\\fran\\u00e7ois\\\\memo.txt"}'
    assert "françois" in privacy._words(privacy.readable(log))
    # A term that runs over a string and a number is found, as it was before.
    assert "müller 2026" in privacy._words(
        privacy.readable('{"project":["M\\u00fcller",2026]}')
    )


def test_a_note_that_names_an_original_nobody_kept_is_not_gold(
    ws: Workspace, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    cli(
        capsys,
        ws,
        "capture",
        str(put(tmp_path, "r.md", "Ship on Fridays.\n")),
        "--gold",
    )
    (item,) = bronze.items(ws)
    assert atlas.gold_of(atlas.Atlas(Corpus(ws.bundle)))
    item.payload.unlink()  # (as a hand-made note with no original would be)
    assert atlas.gold_of(atlas.Atlas(Corpus(ws.bundle))) == []
    assert "gold" not in search(ws.bundle, "ship Fridays")[0].labels


def test_a_mirror_does_not_forward_an_unmarked_page_from_a_private_folder(
    tmp_path: Path, capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    from brainkit import sync

    overrides = {"sync": {"writer": "elsewhere"}}
    mirror = wsp.load(wsp.init(tmp_path / "m", name="m", overrides=overrides)[0].root)
    sent: list[Path] = []

    def forward(_ws: Workspace, path: Path, **_: object) -> tuple[int, str]:
        sent.append(path)
        return 0, "filed there\n"

    monkeypatch.setattr(sync, "forward_notes", forward)
    page = put(
        mirror.root / "drop" / "private",
        "plan.md",
        '---\ntitle: "P"\nsource: "o"\n---\n\nA plan.\n',
    )
    at = ("ingest-notes", str(page), "--namespace", "team")
    code, _, err = cli(capsys, mirror, *at)
    assert code == 1 and "the writer cannot see that" in err and not sent
    page.write_text(
        page.read_text("utf-8").replace("---\n", '---\nsensitivity: "private"\n', 1)
    )
    assert cli(capsys, mirror, *at)[0] == 0 and sent == [page]


# --- round 12 (the whole branch once more) ------------------------------------------


def test_a_runs_own_page_that_names_a_private_term_is_private(
    ws: Workspace, tmp_path: Path
) -> None:
    with (ws.root / "brainkit.toml").open("a", encoding="utf-8") as handle:
        handle.write('\n[privacy]\nterms = ["Project Heron"]\n')
    ws = wsp.load(ws.root)
    pack = make_project(tmp_path, topic="Project Heron: the market")
    report = ingest_research_project(pack, ws.bundle)
    topic = parse_note(report.topic_note.read_text("utf-8"))
    assert privacy.is_private(topic.meta.get("sensitivity"))
    # (Its sources say nothing of it, and stay as they are.)
    assert {
        privacy.shown(parse_note(p.read_text("utf-8")).meta.get("sensitivity"))
        for p in report.source_notes
    } == {"public"}


def test_a_use_line_a_document_brought_along_is_nobodys_permission(
    ws: Workspace, tmp_path: Path
) -> None:
    page = put(
        tmp_path, "m.md", '---\ntitle: "Memo"\nsource: "o"\n---\n\nThe margin is 22%.\n'
    )
    (filed,) = ingest_notes(page, ws.bundle).written
    # As a version before this one could leave it: private, with its own line.
    filed.write_text(
        filed.read_text("utf-8").replace(
            "---\n", '---\nsensitivity: "private"\nuse: "publish the figures"\n', 1
        )
    )
    (hit,) = search(ws.bundle, "margin")
    assert hit.use == "" and read_note(ws.bundle, hit.slug)["use"] == ""
    # The owner's own word is marked as theirs, and counts.
    curate.label(ws, filed.stem, "private", "the figure only")
    assert search(ws.bundle, "margin")[0].use == "the figure only"
    assert "use_set: " in filed.read_text("utf-8")
    curate.label(ws, filed.stem, "private", "")
    assert "use" not in parse_note(filed.read_text("utf-8")).meta


def test_a_use_note_the_owner_took_away_is_not_brought_back_by_a_pull(
    ws: Workspace, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    batch = tmp_path / "pull"
    put(batch, "t.json", '[{"text": "Launch in March"}]')
    put(batch, "t.json.envelope.json", json.dumps({"external_id": "t1"}))
    forced = {"channel": "chat", "sensitivity": "private", "use": "the figures"}
    bronze.capture_batch(ws, batch, forced=forced)
    bronze.normalize(ws)
    slug = bronze.record_slug("chat", "t1")
    assert bronze.items(ws)[0].latest.use == "the figures"
    assert cli(capsys, ws, "label", slug, "private", "--use", "")[0] == 0
    bronze.capture_batch(ws, batch, forced=forced)  # (the next, overlapping pull)
    assert bronze.items(ws)[0].latest.use == ""
    # The owner's `capture --use` on an item that is here changes it.
    note = put(tmp_path, "deal.md", "Renews in May.\n")
    cli(capsys, ws, "capture", str(note), "--use", "the month")
    code, out, _ = cli(capsys, ws, "capture", str(note), "--use", "nothing at all")
    assert code == 0 and "use: nothing at all" in out
    assert label_of(ws, "deal.md") == "private"
    (item,) = [i for i in bronze.items(ws) if i.latest.external_id == "deal.md"]
    assert item.latest.use == "nothing at all"


def test_a_mirrors_stale_default_does_not_open_a_brain_that_is_private(
    ws: Workspace, tmp_path: Path
) -> None:
    with (ws.root / "brainkit.toml").open("a", encoding="utf-8") as handle:
        handle.write('\n[intake]\nsensitivity = "restricted"\n')
    ws = wsp.load(ws.root)
    batch = tmp_path / "cap-1"
    for name, why in (("a.md", ""), ("b.md", bronze.OWNER_SAID_PUBLIC)):
        put(batch, name, f"Budget note {name}.")
        put(
            batch,
            f"{name}.envelope.json",
            json.dumps(
                {
                    "channel": "file",
                    "external_id": name,
                    "sensitivity": "public",
                    "scope_reason": why,
                }
            ),
        )
    bronze.capture_batch(ws, batch, trusted=True)
    # Filed public by a machine that had not heard: private here. Said public
    # by the owner: public.
    assert (label_of(ws, "a.md"), label_of(ws, "b.md")) == ("restricted", "public")


def test_a_folder_forwarded_from_a_mirror_is_checked_page_by_page(
    tmp_path: Path, capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    from brainkit import sync

    overrides = {"sync": {"writer": "elsewhere"}}
    mirror = wsp.load(wsp.init(tmp_path / "m", name="m", overrides=overrides)[0].root)
    monkeypatch.setattr(sync, "forward_notes", lambda *_a, **_k: (0, "filed\n"))
    put(
        mirror.root / "drop" / "private",
        "deal.md",
        '---\ntitle: "D"\nsource: "o"\n---\n\nx\n',
    )
    put(mirror.root / "drop", "open.md", '---\ntitle: "O"\nsource: "o"\n---\n\ny\n')
    at = ("ingest-notes", str(mirror.root / "drop"), "--namespace", "team")
    code, _, err = cli(capsys, mirror, *at)
    assert code == 1 and "the writer cannot see that" in err


def test_what_a_public_output_folder_and_a_ceiling_still_named(
    ws: Workspace,
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from brainkit import sweep

    repo = tmp_path / "skills"
    repo.mkdir()
    ws = configure(
        ws, f'[targets.skills]\nkind = "docs"\npath = "{repo}"\naudience = "public"\n'
    )
    # A sweep of a branch whose id a reader under a ceiling must not be told.
    report = ingest_research_project(make_project(tmp_path), ws.bundle)
    curate.label(ws, report.source_notes[0].stem, "private")
    branch = report.topic_note.stem
    cli(capsys, ws, "sweep", "start", branch)
    (ident,) = [p.stem for p in (ws.local / "sweeps").glob("*.json")]
    wide = sweep.status(ws.local, ident)
    assert branch in wide
    set_read_ceiling("public")
    narrow = sweep.status(ws.local, ident)
    assert branch not in narrow and "not named to a reader under a ceiling" in narrow
    path = sweep.read(ws.local, ident, 1)[0]
    assert branch not in path.read_text("utf-8").splitlines()[0]
    set_read_ceiling("")
    # The list of what stays private names it: not in a public output folder.
    monkeypatch.chdir(repo)
    code, out, err = run_cli(capsys, "--workspace", str(ws.root), "privacy", "research")
    assert code == 2 and "--show-private" in err and not out


def test_two_sources_whose_records_would_share_ids_are_a_problem(
    ws: Workspace, tmp_path: Path
) -> None:
    east, west = tmp_path / "e", tmp_path / "w"
    east.mkdir()
    west.mkdir()
    ws = configure(
        ws,
        f'[watch.engineering-east]\npath = "{east}"\n'
        f'[watch.engineering-west]\npath = "{west}"\n',
    )
    problems = [p for p in ws.problems() if "first ten letters" in p]
    assert len(problems) == 2 and "engineering-west" in problems[0]


# --- round 13 (the whole branch, a third time) --------------------------------------


def test_a_relabel_or_an_undo_keeps_what_replaced_what(
    ws: Workspace, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    rule = "Commit messages are written in English.\n"
    cli(capsys, ws, "capture", str(put(tmp_path, "rule.md", rule)), "--gold")
    cli(capsys, ws, "capture", str(put(tmp_path, "rule2.md", rule + "Always.\n")))
    old, new = (bronze.record_slug("file", n) for n in ("rule.md", "rule2.md"))
    assert cli(capsys, ws, "gold", new, "--replaces", old)[0] == 0
    curate.label(ws, old, "private")
    curate.gold(ws, new, undo=True)
    held = {i.latest.external_id: i.latest for i in bronze.items(ws)}
    assert held["rule.md"].replaced_by == new and held["rule2.md"].replaces == old
    bronze.normalize(ws)
    assert search(ws.bundle, "commit messages English")[-1].tier == 3


def test_the_job_settles_a_correction_it_did_not_file_itself(tmp_path: Path) -> None:
    from test_sessions import SID, planted, user

    ws = wsp.init(tmp_path / "acme", name="acme")[0]
    lines = [
        user("From now on the release notes are written in German."),
        user("Actually, the release notes are written in English."),
    ]
    planted(
        ws,
        SID,
        machine="testbox",
        transcript="".join(f"{line}\n" for line in lines),
        session_id=SID,
        ended=True,
        updated_at="2025-03-01T08:00:00.000Z",
    )
    ws = wsp.load(ws.root)
    # (As when a mirror kept both and the sync job admitted them.)
    for said in list(statements.candidates(ws)):
        statements.keep(ws, said)
    assert wscli._job_sessions(ws).message.endswith("1 corrected")
    assert search(ws.bundle, "release notes written")[-1].tier == 3


def test_a_source_built_from_other_notes_is_not_opened_with_the_research(
    ws: Workspace, tmp_path: Path
) -> None:
    with (ws.root / "brainkit.toml").open("a", encoding="utf-8") as handle:
        handle.write('\n[intake]\nsensitivity = "restricted"\n')
    ws = wsp.load(ws.root)
    report = ingest_research_project(make_project(tmp_path), ws.bundle)
    mine = report.source_notes[0]
    mine.write_text(
        mine.read_text("utf-8").replace("---\n", '---\nderived_from: ["memo"]\n', 1),
        "utf-8",
    )
    kept = curate.open_research(ws, dry_run=False)["kept"]
    assert isinstance(kept, dict) and kept[mine.stem] == "it is built from other notes"
    assert 'sensitivity: "restricted"' in mine.read_text("utf-8")


def test_the_mcp_server_keeps_by_the_rules_of_now(ws: Workspace) -> None:
    server = Server(ws.bundle, ws)
    with (ws.root / "brainkit.toml").open("a", encoding="utf-8") as handle:
        handle.write('\n[privacy]\nterms = ["Project Heron"]\n')
    kept = tool(server, "capture", text="Project Heron costs more.", title="Idea")
    assert kept["isError"] is False
    (item,) = bronze.items(ws)
    assert privacy.is_private(item.latest.sensitivity)


def test_a_run_in_a_private_folder_is_private(ws: Workspace, tmp_path: Path) -> None:
    pack = make_project(tmp_path / "acme-docs")
    ws = configure(ws, f'[privacy]\npaths = ["{pack.parent}"]\n')
    report = ingest_research_project(pack, ws.bundle)
    for path in (report.topic_note, *report.source_notes):
        label = parse_note(path.read_text("utf-8")).meta.get("sensitivity")
        assert privacy.is_private(label)


def test_a_command_done_on_the_writer_refreshes_what_this_machine_saved(
    ws: Workspace, monkeypatch: pytest.MonkeyPatch
) -> None:
    from brainkit import sync

    keep(ws, "The ledger ships in May.")
    saved = ws.bundle / ".brainkit" / "cache" / "map-top.json"
    saved.unlink()
    monkeypatch.setattr(sync, "sync", lambda *_a, **_k: SimpleNamespace(skipped=""))
    assert sync._refresh(ws, lambda *_a, **_k: None) == ""  # type: ignore[arg-type]
    assert saved.is_file()


def test_bytes_seen_two_revisions_ago_are_found_under_their_first_name(
    ws: Workspace,
) -> None:
    for data, name, label in (
        (b"A", "draft.txt", "public"),
        (b"B", "draft.txt", "public"),
        (b"A", "draft.md", "private"),
    ):
        bronze.capture(
            ws,
            data,
            channel="file",
            external_id="doc",
            filename=name,
            sensitivity=label,
        )
    (item,) = bronze.items(ws)
    assert item.latest.sensitivity == "private" and item.payload.read_bytes() == b"A"


def test_new_gold_in_a_public_output_folder_names_no_older_gold(
    ws: Workspace,
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    repo = tmp_path / "skills"
    repo.mkdir()
    ws = configure(
        ws, f'[targets.skills]\nkind = "docs"\npath = "{repo}"\naudience = "public"\n'
    )
    rule = "Commit messages are written in English.\n"
    old = str(put(tmp_path, "acme-deal.md", rule))
    new = str(put(tmp_path, "rule2.md", rule + "In the past tense.\n"))
    at = ("--workspace", str(ws.root), "capture")
    assert run_cli(capsys, *at, old, "--gold", "--private")[0] == 0
    monkeypatch.chdir(repo)
    code, out, _ = run_cli(capsys, *at, new, "--gold")
    assert code == 0 and "acme-deal" not in out and "Does this replace" not in out


def test_a_note_that_is_gone_is_not_named_to_a_reader_under_a_ceiling(
    ws: Workspace, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    from brainkit import sweep

    report = ingest_research_project(make_project(tmp_path), ws.bundle)
    cli(capsys, ws, "sweep", "start", report.topic_note.stem)
    (ident,) = [p.stem for p in (ws.local / "sweeps").glob("*.json")]
    gone = report.source_notes[0]
    gone.unlink()
    assert gone.stem in str(sweep.read(ws.local, ident, 1)[2])
    set_read_ceiling("public")
    try:
        skipped = sweep.read(ws.local, ident, 1)[2]
    finally:
        set_read_ceiling("")
    assert gone.stem not in str(skipped)


# --- round 14 (the whole branch, a fourth time) -------------------------------------


def test_lists_that_name_notes_stay_out_of_a_public_output(
    ws: Workspace,
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    repo, wiki = tmp_path / "skills", tmp_path / "wiki"
    repo.mkdir()
    wiki.mkdir()
    ws = configure(
        ws,
        f'[targets.skills]\nkind = "docs"\npath = "{repo}"\naudience = "public"\n'
        f'[targets.wiki]\nkind = "docs"\npath = "{wiki}"\naudience = "restricted"\n',
    )
    slug = keep(ws, "Acme acquisition: the price.", sensitivity="private")
    curate.forget(ws, [slug])
    monkeypatch.chdir(repo)
    at = ("--workspace", str(ws.root))
    lists = (
        ("targets", "wiki", "--json"),
        ("targets",),
        ("forget",),
        ("proposals", "list"),
        ("lint",),
    )
    for argv in lists:
        code, out, err = run_cli(capsys, *at, *argv)
        assert code == 2 and "--show-private" in err and not out
    # (The check before a push reads the files and names no note: it runs.)
    assert run_cli(capsys, *at, "targets", "skills", "--check")[0] == 0


def test_a_forgotten_note_is_not_named_to_a_reader_under_a_ceiling(
    ws: Workspace, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    from brainkit import sweep

    report = ingest_research_project(make_project(tmp_path), ws.bundle)
    cli(capsys, ws, "sweep", "start", report.topic_note.stem)
    (ident,) = [p.stem for p in (ws.local / "sweeps").glob("*.json")]
    gone = report.source_notes[0].stem
    curate.forget(ws, [gone])
    assert gone in str(sweep.read(ws.local, ident, 1)[2])
    with reading_under("public"):
        assert gone not in str(sweep.read(ws.local, ident, 1)[2])


def test_a_page_a_run_cited_too_is_not_the_runs_to_open(
    ws: Workspace, tmp_path: Path
) -> None:
    with (ws.root / "brainkit.toml").open("a", encoding="utf-8") as handle:
        handle.write('\n[intake]\nsensitivity = "restricted"\n')
    ws = wsp.load(ws.root)
    report = ingest_research_project(make_project(tmp_path), ws.bundle)
    mine = report.source_notes[0]
    text = mine.read_text("utf-8")
    assert 'projects: ["' in text
    mine.write_text(text.replace('projects: ["', 'projects: ["crm", "', 1), "utf-8")
    curate.open_research(ws, dry_run=False)
    assert 'sensitivity: "restricted"' in mine.read_text("utf-8")
    # (And the run's page, which is written from it, stays private with it.)
    assert 'sensitivity: "restricted"' in report.topic_note.read_text("utf-8")


def test_a_run_taken_from_a_private_folder_stays_private_on_its_way(
    ws: Workspace, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    deals = tmp_path / "deals"
    ws = configure(ws, f'[privacy]\npaths = ["{deals}"]\n')
    # From a mirror: the writer never sees where it lay.
    monkeypatch.setenv("BRAINKIT_MACHINE", "laptop")
    first = bronze.submit_pack(wsp.load(ws.root), make_project(deals, name="pricing"))[
        0
    ]
    other = make_project(tmp_path / "b", name="pricing", topic="another run")
    second = bronze.submit_pack(wsp.load(ws.root), other)[0]
    assert first != second  # (two runs called the same are two batches)
    monkeypatch.setenv("BRAINKIT_MACHINE", "testbox")
    ws = wsp.load(ws.root)
    assert len(bronze.admit(ws).packs) == 2
    bronze.normalize(ws)
    labels = {
        note.meta.get("project"): privacy.is_private(note.meta.get("sensitivity"))
        for path in (ws.bundle / "notes").rglob("*.md")
        for note in [parse_note(path.read_text("utf-8"))]
        if note.meta.get("type") == "topic"
    }
    assert len(labels) == 2 and labels["pricing"]
    # On the writer itself, which copies it before it is ingested.
    bronze.submit_pack(ws, make_project(deals, name="margins", topic="margins"))
    assert all(
        privacy.is_private(note.meta.get("sensitivity"))
        for path in (ws.bundle / "notes").rglob("*.md")
        for note in [parse_note(path.read_text("utf-8"))]
        if note.meta.get("project") == "margins"
    )


def test_a_source_made_private_since_a_mirror_pulled_is_private(
    ws: Workspace, tmp_path: Path
) -> None:
    note = "numbers only"
    ws = configure(
        ws, f'[sources.chat]\nkind = "slack"\nprivacy = "private"\nuse = "{note}"\n'
    )
    folder = tmp_path / "pull"
    put(folder, "m1.md", "The renewal is in May.\n")
    put(folder, "m1.md.envelope.json", json.dumps({"external_id": "m1"}))
    bronze.capture_batch(
        ws, folder, forced={"channel": "chat", "sensitivity": "public"}
    )
    (item,) = bronze.items(ws)
    assert privacy.is_private(item.latest.sensitivity) and item.latest.use == note


def test_a_piped_mail_is_judged_by_what_it_says_decoded(
    ws: Workspace, capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    import base64
    import io
    import sys

    with (ws.root / "brainkit.toml").open("a", encoding="utf-8") as handle:
        handle.write('\n[privacy]\nterms = ["Project Heron"]\n')
    body = base64.b64encode(b"Project Heron closes in May.\n").decode()
    mail = (
        "From: a@x.test\nSubject: Update\nMIME-Version: 1.0\n"
        "Content-Type: text/plain; charset=utf-8\n"
        f"Content-Transfer-Encoding: base64\n\n{body}\n"
    )
    monkeypatch.setattr(sys, "stdin", io.TextIOWrapper(io.BytesIO(mail.encode())))
    assert cli(capsys, ws, "capture", "--stdin", "--name", "mail.eml")[0] == 0
    (item,) = bronze.items(ws)
    assert privacy.is_private(item.latest.sensitivity)


def test_a_folder_named_like_records_the_brain_holds_needs_its_name_said(
    ws: Workspace, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    keep(ws, "Acme's budget.", channel="docs", external_id="budget.md")
    folder = tmp_path / "beta" / "docs"
    folder.mkdir(parents=True)
    code, _, err = cli(capsys, ws, "watch", "add", str(folder))
    assert code == 1 and "--name" in err
    assert cli(capsys, ws, "watch", "add", str(folder), "--name", "beta-docs")[0] == 0


def test_a_private_title_may_not_be_quoted_either(ws: Workspace) -> None:
    title = "Acme will purchase Northwind shares after regulators approve the merger"
    keep(ws, "Other words entirely.", title=title, sensitivity="private")
    target = cast(targets.Target, SimpleNamespace(audience="public"))
    assert targets.leaks(ws, target, f"News: {title}.")


# --- round 15 (the whole branch, a fifth time) --------------------------------------


def test_a_later_capture_on_a_mirror_does_not_open_an_earlier_private_one(
    ws: Workspace, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("BRAINKIT_MACHINE", "laptop")
    laptop = wsp.load(ws.root)
    # (The second one's batch sorts before the first by name.)
    for sum_, label in (("425", "private"), ("430", "public")):
        bronze.capture(
            laptop,
            f"The bid is ${sum_} million.\n".encode(),
            channel="file",
            external_id="bid.md",
            filename="bid.md",
            sensitivity=label,
        )
    first, second = sorted(p.name for p in laptop.inbox.iterdir())
    assert "807674" in second and "1ff04b" in first
    monkeypatch.setenv("BRAINKIT_MACHINE", "testbox")
    ws = wsp.load(ws.root)
    bronze.admit(ws)
    (item,) = bronze.items(ws)
    assert b"430" in item.payload.read_bytes()
    assert privacy.is_private(item.latest.sensitivity)


def test_what_could_not_be_read_at_capture_is_judged_when_it_is_filed(
    ws: Workspace,
) -> None:
    import base64

    with (ws.root / "brainkit.toml").open("a", encoding="utf-8") as handle:
        handle.write('\n[privacy]\nterms = ["Project Heron"]\n')
    ws = wsp.load(ws.root)
    body = base64.b64encode(b"Project Heron closes in May.\n").decode()
    mail = (
        "From: a@x.test\nSubject: Update\nMIME-Version: 1.0\n"
        "Content-Type: text/plain; charset=utf-8\n"
        f"Content-Transfer-Encoding: base64\n\n{body}\n"
    )
    slug = keep(
        ws,
        mail,
        channel="mail",
        external_id="m1",
        filename="m1.eml",
        sensitivity="public",
    )
    assert privacy.is_private(label_of(ws, "m1"))
    filed = next((ws.bundle / "notes").rglob(f"{slug}.md")).read_text("utf-8")
    assert "Project Heron" in filed and 'sensitivity: "public"' not in filed


def test_what_no_run_fetched_or_a_private_folder_held_is_not_opened(
    ws: Workspace, tmp_path: Path
) -> None:
    deals = tmp_path / "deals"
    ws = configure(
        ws, f'[intake]\nsensitivity = "restricted"\n[privacy]\npaths = ["{deals}"]\n'
    )
    bronze.submit_pack(ws, make_project(deals, name="pricing"))
    # (And one with no page of its own to keep it private: a summary alone.)
    bronze.submit_pack(ws, make_project(deals, name="margins", materials={}))
    done = curate.open_research(ws, dry_run=False)
    assert done["opened"] == 0
    # (Their notes say "private", today's word: nobody's old default.)
    assert set(cast(dict[str, str], done["kept"]).values()) == {
        "it was labelled by hand"
    }
    # A page whose text is someone's own, though a run cited its address.
    other = configure(wsp.init(tmp_path / "o", name="o")[0], "")
    with (other.root / "brainkit.toml").open("a", encoding="utf-8") as handle:
        handle.write('\n[intake]\nsensitivity = "restricted"\n')
    other = wsp.load(other.root)
    report = ingest_research_project(make_project(tmp_path / "p"), other.bundle)
    mine = report.source_notes[0]
    lines = mine.read_text("utf-8").splitlines(keepends=True)
    mine.write_text("".join(x for x in lines if not x.startswith("content_from:")))
    kept = curate.open_research(other, dry_run=False)["kept"]
    assert isinstance(kept, dict)
    assert kept[mine.stem] == "its text was not fetched by a research run"
    # (And the run's own page, which is written from it, stays with it.)
    assert report.topic_note.stem in kept


def test_a_forgotten_statement_is_not_offered_again(tmp_path: Path) -> None:
    from test_statements import _session

    ws = _session(tmp_path)
    one, *_ = list(statements.candidates(ws))
    slug, _ = statements.keep(ws, one)
    bronze.normalize(ws)
    curate.forget(ws, [slug])
    assert one.id not in [said.id for said in statements.candidates(ws)]


def test_the_check_in_a_public_output_does_not_name_the_note_it_found(
    ws: Workspace,
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    repo = tmp_path / "skills"
    repo.mkdir()
    ws = configure(
        ws, f'[targets.skills]\nkind = "docs"\npath = "{repo}"\naudience = "public"\n'
    )
    said = "The ledger uses Postgres 16 with logical replication in Frankfurt."
    slug = keep(ws, said, external_id="acme-buyout", sensitivity="private")
    put(repo, "page.md", f"# Page\n\n{said}\n")
    at = ("--workspace", str(ws.root), "targets", "skills", "--check")
    code, out, err = run_cli(capsys, *at, "--why")
    assert code == 1 and slug in err
    monkeypatch.chdir(repo)
    code, out, err = run_cli(capsys, *at, "--why")
    assert code == 1 and "1 of them" in err and "acme-buyout" not in out + err


def test_two_names_that_differ_by_a_hyphen_at_the_cut_are_a_problem(
    ws: Workspace, tmp_path: Path
) -> None:
    ws = configure(
        ws,
        f'[watch.marketing]\npath = "{tmp_path}"\n'
        f'[watch.marketing-east]\npath = "{tmp_path}"\n'
        f'[watch.team_ops]\npath = "{tmp_path}"\n'
        f'[watch.team-ops]\npath = "{tmp_path}"\n',
    )
    assert len([p for p in ws.problems() if "first ten letters" in p]) == 4


# --- round 16 (the whole branch, a sixth time) --------------------------------------


def test_an_imported_page_that_splits_a_term_with_markup_is_private(
    ws: Workspace, tmp_path: Path
) -> None:
    with (ws.root / "brainkit.toml").open("a", encoding="utf-8") as handle:
        handle.write('\n[privacy]\nterms = ["Project Heron"]\n')
    memo = put(
        tmp_path,
        "memo.md",
        '---\ntitle: "Memo"\nsource: "team"\n---\n\nProject <b>Heron</b> closes in May.\n',
    )
    (filed,) = ingest_notes(memo, ws.bundle).written
    assert privacy.is_private(parse_note(filed.read_text("utf-8")).meta["sensitivity"])


def test_an_old_question_cannot_open_what_a_rule_made_private_since(
    ws: Workspace, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    with (ws.root / "brainkit.toml").open("a", encoding="utf-8") as handle:
        handle.write('\n[privacy]\nterms = ["Heron"]\n')
    draft = str(put(tmp_path, "draft.md", "Strictly confidential: a draft.\n"))
    cli(capsys, ws, "capture", draft, "--id", "memo")
    assert len(questions.waiting(wsp.load(ws.root))) == 1
    final = str(put(tmp_path, "final.md", "The Heron price is $40 million.\n"))
    cli(capsys, ws, "capture", final, "--id", "memo")
    assert questions.waiting(wsp.load(ws.root)) == []


def test_the_same_word_said_again_after_the_item_changed_is_a_new_delivery(
    ws: Workspace, monkeypatch: pytest.MonkeyPatch
) -> None:
    def said_on_the_mirror() -> str:
        monkeypatch.setenv("BRAINKIT_MACHINE", "laptop")
        laptop = wsp.load(ws.root)
        bronze.capture(
            laptop,
            b"The bid.\n",
            channel="file",
            external_id="bid",
            sensitivity="private",
        )
        (batch,) = [p.name for p in laptop.inbox.iterdir()]
        monkeypatch.setenv("BRAINKIT_MACHINE", "testbox")
        bronze.admit(wsp.load(ws.root))
        bronze.normalize(wsp.load(ws.root))
        return batch

    first = said_on_the_mirror()
    curate.label(wsp.load(ws.root), bronze.record_slug("file", "bid"), "public")
    again = said_on_the_mirror()
    assert again != first and privacy.is_private(label_of(wsp.load(ws.root), "bid"))


def test_the_writer_can_be_told_not_to_ask_what_new_gold_replaces(
    ws: Workspace, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    rule = "Commit messages are written in English.\n"
    cli(capsys, ws, "capture", str(put(tmp_path, "acme-deal.md", rule)), "--gold")
    cli(capsys, ws, "capture", str(put(tmp_path, "rule2.md", rule + "Always.\n")))
    new = bronze.record_slug("file", "rule2.md")
    code, out, _ = cli(capsys, ws, "gold", new, "--no-ask")
    assert code == 0 and "acme-deal" not in out
    cli(capsys, ws, "gold", new, "--undo")
    assert "acme-deal" in cli(capsys, ws, "gold", new)[1]


# --- round 17 (the whole branch, a seventh time) ------------------------------------


def _mail(body: str) -> bytes:
    import base64

    return (
        "From: a@x.test\nSubject: Update\nMIME-Version: 1.0\n"
        "Content-Type: text/plain; charset=utf-8\n"
        "Content-Transfer-Encoding: base64\n\n"
        f"{base64.b64encode(body.encode()).decode()}\n"
    ).encode()


def test_a_credential_that_shows_only_once_decoded_is_not_kept(
    ws: Workspace, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    mail = tmp_path / "mail.eml"
    mail.write_bytes(_mail("The key is AKIAIOSFODNN7EXAMPLE, keep it.\n"))
    code, _, err = cli(capsys, ws, "capture", str(mail))
    assert code == 1 and "looks like a credential" in err and not bronze.items(ws)


def test_keeping_something_in_a_public_output_says_nothing_private(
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
        '[privacy]\nterms = ["Heron"]\n',
    )
    at = ("--workspace", str(ws.root), "capture")
    picture = tmp_path / "Acme-buyout.png"
    picture.write_bytes(b"\x89PNG\r\n\x1a\n")
    assert run_cli(capsys, *at, str(picture), "--private")[0] == 0
    monkeypatch.chdir(repo)
    named = str(put(tmp_path, "update.md", "Heron closes in May.\n"))
    marked = str(put(tmp_path, "plan.md", "Strictly confidential: the plan.\n"))
    code, out, err = run_cli(capsys, *at, named, marked)
    said = out + err
    assert code == 0 and "Heron" not in said and "Acme-buyout" not in said
    assert "questions --show-private" in out and "ask:" not in out
    assert "1 pending" in err


def test_a_brain_does_not_watch_itself(
    ws: Workspace, capsys: pytest.CaptureFixture[str]
) -> None:
    for folder in (ws.root.parent, ws.root / "drop"):
        code, _, err = cli(capsys, ws, "watch", "add", str(folder), "--public")
        assert code == 1 and "does not watch itself" in err


def test_a_public_output_of_a_brain_below_is_a_public_output_from_above(
    pair: tuple[Workspace, Workspace],
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    ws, above = pair
    assert subs.add(above, "acme")
    repo = tmp_path / "skills"
    repo.mkdir()
    configure(
        ws, f'[targets.skills]\nkind = "docs"\npath = "{repo}"\naudience = "public"\n'
    )
    keep(ws, "The ledger margin is 22%.", external_id="m", sensitivity="private")
    at = ("--workspace", str(above.root), "context", "ledger margin")
    assert "22%" in run_cli(capsys, *at)[1]
    monkeypatch.chdir(repo)
    assert "22%" not in run_cli(capsys, *at)[1]


def test_a_job_after_a_sync_goes_by_the_rules_the_sync_brought(ws: Workspace) -> None:
    from brainkit import jobs

    with (ws.root / "brainkit.toml").open("a", encoding="utf-8") as handle:
        handle.write('\n[privacy]\nterms = ["Heron"]\n')
    assert not privacy.terms(ws) and privacy.terms(jobs._current(ws)) == ["Heron"]


def test_a_dropped_file_a_rule_made_private_leaves_no_old_question(
    ws: Workspace,
) -> None:
    with (ws.root / "brainkit.toml").open("a", encoding="utf-8") as handle:
        handle.write('\n[privacy]\nterms = ["Heron"]\n')
    ws = wsp.load(ws.root)
    memo = put(drop.folder(ws), "memo.md", "Strictly confidential. Example only.\n")
    drop.scan(ws, now=LATER)
    assert len(questions.waiting(ws)) == 1
    memo.write_text("The Heron purchase price is $40 million.\n", "utf-8")
    drop.scan(ws, now=LATER + 3600)
    assert questions.waiting(ws) == []


def test_an_imported_memo_that_marks_itself_private_is_private(
    ws: Workspace, tmp_path: Path
) -> None:
    memo = put(
        tmp_path,
        "memo.md",
        '---\ntitle: "Memo"\nauthor: "me"\n---\n\nSTRICTLY CONFIDENTIAL. The price.\n',
    )
    (filed,) = ingest_notes(memo, ws.bundle).written
    assert privacy.is_private(parse_note(filed.read_text("utf-8")).meta["sensitivity"])


def test_a_folder_whose_ids_would_start_like_another_sources_is_refused(
    ws: Workspace, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    keep(ws, "East.", channel="engineering-east", external_id="README.md")
    folder = tmp_path / "engineering-west"
    folder.mkdir()
    code, _, err = cli(capsys, ws, "watch", "add", str(folder))
    assert code == 1 and "would start the same" in err


# --- round 18 (the whole branch, an eighth time) ------------------------------------


def test_a_public_output_is_told_no_use_note_and_no_pending_file(
    ws: Workspace,
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    repo = tmp_path / "skills"
    repo.mkdir()
    ws = configure(
        ws, f'[targets.skills]\nkind = "docs"\npath = "{repo}"\naudience = "public"\n'
    )
    at = ("--workspace", str(ws.root))
    memo = str(put(tmp_path, "memo.md", "The renewal is in May.\n"))
    use = "never name the forty million"
    assert run_cli(capsys, *at, "capture", memo, "--private", "--use", use)[0] == 0
    picture = tmp_path / "Acme-buyout.png"
    picture.write_bytes(b"\x89PNG\r\n\x1a\n")
    run_cli(capsys, *at, "capture", str(picture), "--private")
    monkeypatch.chdir(repo)
    _, out, err = run_cli(capsys, *at, "capture", memo)
    assert "forty million" not in out + err
    code, out, err = run_cli(capsys, *at, "normalize")
    assert code == 0 and "Acme-buyout" not in out + err and "1 pending" in err
    # The MCP server there says that it is private, and not why.
    with (ws.root / "brainkit.toml").open("a", encoding="utf-8") as handle:
        handle.write('\n[privacy]\nterms = ["Heron"]\n')
    server = Server(ws.bundle, ws, public_output=True)
    kept = tool(server, "capture", text="Heron closes in May.", title="Idea")
    assert kept["structuredContent"]["privacy"] != "public"
    assert "Heron" not in json.dumps(kept["structuredContent"])


def test_a_page_someone_imported_under_a_runs_name_is_not_the_runs(
    ws: Workspace, tmp_path: Path
) -> None:
    with (ws.root / "brainkit.toml").open("a", encoding="utf-8") as handle:
        handle.write('\n[intake]\nsensitivity = "restricted"\n')
    ws = wsp.load(ws.root)
    pack = make_project(tmp_path)
    ingest_research_project(pack, ws.bundle)
    memo = put(
        tmp_path,
        "memo.md",
        f'---\ntitle: "Budget"\nurl: https://intranet.test/budget\n'
        f'project: "{pack.name}"\n---\n\nThe budget.\n',
    )
    (filed,) = ingest_notes(memo, ws.bundle).written
    assert "content_from" not in filed.read_text("utf-8")
    curate.open_research(ws, dry_run=False)
    assert 'sensitivity: "restricted"' in filed.read_text("utf-8")


def test_an_answer_given_on_a_mirror_is_the_writers_to_carry_out(
    ws: Workspace,
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from brainkit import sync

    draft = str(put(tmp_path, "draft.md", "Strictly confidential: a draft.\n"))
    cli(capsys, ws, "capture", draft, "--id", "memo")
    (asked,) = questions.waiting(ws)
    monkeypatch.setenv("BRAINKIT_MACHINE", "laptop")
    sent: list[list[str]] = []

    def on_writer(_ws: Workspace, argv: list[str], **_: object) -> tuple[int, str]:
        sent.append(argv)
        return 0, f"{asked.id} was answered already: settled\n"

    monkeypatch.setattr(sync, "on_writer", on_writer)
    assert cli(capsys, ws, "answer", asked.id, "public")[0] == 0
    # (Not `label ... public`: the writer knows whether the question stands.)
    assert sent == [["answer", asked.id, "public"]]


def test_a_newer_revision_that_cannot_be_read_still_relabels_the_record(
    ws: Workspace, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    rule = str(put(tmp_path, "rule.md", "Commit messages are written in English.\n"))
    cli(capsys, ws, "capture", rule, "--id", "policy", "--gold")
    slug = bronze.record_slug("file", "policy")
    picture = tmp_path / "revised.png"
    picture.write_bytes(b"\x89PNG\r\n\x1a\n")
    cli(capsys, ws, "capture", str(picture), "--id", "policy", "--private")
    filed = next((ws.bundle / "notes").rglob(f"{slug}.md"))
    note = parse_note(filed.read_text("utf-8"))
    assert privacy.is_private(note.meta["sensitivity"]) and "gold" not in note.meta
    assert "written in English" in note.body  # (the last text that could be read)
    with reading_under("public"):
        assert not search(ws.bundle, "commit messages English")


def test_a_use_note_taken_from_a_source_since_a_mirror_pulled_stays_away(
    ws: Workspace, tmp_path: Path
) -> None:
    ws = configure(ws, '[sources.chat]\nkind = "slack"\nprivacy = "private"\n')
    folder = tmp_path / "pull"
    put(folder, "m1.md", "The renewal is in May.\n")
    put(folder, "m1.md.envelope.json", json.dumps({"external_id": "m1"}))
    stale = {"channel": "chat", "sensitivity": "private", "use": "the figures"}
    bronze.capture_batch(ws, folder, forced=stale)
    (item,) = bronze.items(ws)
    assert item.latest.use == "" and privacy.is_private(item.latest.sensitivity)


def test_scripts_can_still_list_the_workspaces(
    ws: Workspace, capsys: pytest.CaptureFixture[str]
) -> None:
    code, out, _ = run_cli(capsys, "workspaces")
    assert code == 0 and f"acme\t{ws.root}" in out.splitlines()


# --- round 19 (the whole branch, a ninth time) --------------------------------------


def test_round_19_details(
    ws: Workspace,
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    # A name written with a combining mark is the name.
    with (ws.root / "brainkit.toml").open("a", encoding="utf-8") as handle:
        handle.write('\n[privacy]\nterms = ["Müller"]\n')
    ws = wsp.load(ws.root)
    assert privacy.named_term(ws, "A call with Müller on Monday.") == "Müller"
    # The MCP server: what the owner then calls private leaves no old question.
    server = Server(ws.bundle, ws)
    at = {"title": "Plan", "url": "https://w.test/plan"}
    tool(server, "capture", text="Strictly confidential: the plan.", **at)
    assert len(questions.waiting(ws)) == 1
    tool(server, "capture", text="The plan, revised.", privacy="private", **at)
    assert questions.waiting(ws) == []
    # `label` in a public output's folder does not repeat the use note.
    repo = tmp_path / "skills"
    repo.mkdir()
    ws = configure(
        ws, f'[targets.skills]\nkind = "docs"\npath = "{repo}"\naudience = "public"\n'
    )
    use = "never disclose the forty million"
    slug = keep(ws, "The offer.", external_id="offer", sensitivity="private", use=use)
    monkeypatch.chdir(repo)
    code, out, err = run_cli(
        capsys, "--workspace", str(ws.root), "label", slug, "private"
    )
    assert code == 0 and "forty million" not in out + err


def test_opening_research_leaves_a_forgotten_source_and_a_private_folders_run(
    ws: Workspace, tmp_path: Path
) -> None:
    deals = tmp_path / "deals"
    ws = configure(
        ws, f'[intake]\nsensitivity = "restricted"\n[privacy]\npaths = ["{deals}"]\n'
    )
    other = ingest_research_project(make_project(tmp_path / "p"), ws.bundle)
    gone = other.source_notes[0]
    curate.forget(ws, [gone.stem])
    kept = curate.open_research(ws, dry_run=False)["kept"]
    assert isinstance(kept, dict) and kept[gone.stem] == "the owner asked to forget it"
    assert other.topic_note.stem in kept
    # Ingested where it lies, with no copy kept: its notes say "private",
    # which no later opening takes for an old default.
    report = ingest_research_project(make_project(deals, name="margins"), ws.bundle)
    assert 'sensitivity: "private"' in report.topic_note.read_text("utf-8")
    curate.open_research(ws, dry_run=False)
    assert 'sensitivity: "private"' in report.topic_note.read_text("utf-8")


# --- after 0.8.0 (the review of the released code) ----------------------------------


def test_the_check_words_of_a_batch_are_four_different_words() -> None:
    from brainkit import sweep

    for n in range(3000):
        assert len(set(sweep._words(f"s-{n}", 1))) == 4


def test_a_term_in_the_id_or_the_link_of_a_capture_is_a_term(
    ws: Workspace, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    with (ws.root / "brainkit.toml").open("a", encoding="utf-8") as handle:
        handle.write('\n[privacy]\nterms = ["Heron"]\n')
    page = str(put(tmp_path, "pricing.md", "The renewal figures.\n"))
    cli(capsys, ws, "capture", page, "--id", "Heron")
    cli(capsys, ws, "capture", page, "--id", "p2", "--link", "https://x.test/Heron")
    assert all(privacy.is_private(i.latest.sensitivity) for i in bronze.items(ws))


def test_a_memo_with_an_address_that_marks_itself_private_is_private(
    ws: Workspace, tmp_path: Path
) -> None:
    memo = put(
        tmp_path,
        "offer.md",
        '---\ntitle: "Offer"\nurl: "https://intranet.test/offer"\n---\n\n'
        "STRICTLY CONFIDENTIAL. The bid.\n",
    )
    (filed,) = ingest_notes(memo, ws.bundle).written
    assert privacy.is_private(parse_note(filed.read_text("utf-8")).meta["sensitivity"])


# --- round 20 (the released code): what had been left open -------------------------


def test_a_record_an_older_version_dated_still_takes_the_newest_label(
    ws: Workspace, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    rule = str(put(tmp_path, "rule.md", "Commit messages are written in English.\n"))
    cli(capsys, ws, "capture", rule, "--id", "policy")
    slug = bronze.record_slug("file", "policy")
    filed = next((ws.bundle / "notes").rglob(f"{slug}.md"))
    text = filed.read_text("utf-8")
    captured = parse_note(text).meta["captured"]
    # (As 0.7.0 wrote it: dated with the day it was kept.)
    filed.write_text(text.replace("---\n", f'---\npublished: "{captured}"\n', 1))
    picture = tmp_path / "revised.png"
    picture.write_bytes(b"\x89PNG\r\n\x1a\n")
    cli(capsys, ws, "capture", str(picture), "--id", "policy", "--private")
    note = parse_note(filed.read_text("utf-8"))
    assert privacy.is_private(note.meta["sensitivity"])


def test_an_answer_is_not_carried_over_to_what_was_captured_since(
    ws: Workspace,
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    import datetime as dt

    draft = str(put(tmp_path, "draft.md", "Strictly confidential: a draft.\n"))
    cli(capsys, ws, "capture", draft, "--id", "memo")
    (asked,) = questions.waiting(ws)
    # (As when the writer filed a newer revision before it heard the question.)
    later = dt.datetime.now(dt.UTC) + dt.timedelta(hours=1)
    monkeypatch.setattr(
        bronze, "_now", lambda: later.isoformat(timespec="microseconds")
    )
    bronze.capture(
        ws,
        b"The final price.\n",
        channel="file",
        external_id="memo",
        filename="final.md",
        sensitivity="private",
    )
    code, _, err = cli(capsys, ws, "answer", asked.id, "public")
    assert code == 1 and "captured again" in err
    assert privacy.is_private(label_of(ws, "memo")) and questions.waiting(ws) == []


def test_pages_of_a_run_stay_private_after_their_private_source_is_purged(
    ws: Workspace, tmp_path: Path
) -> None:
    with (ws.root / "brainkit.toml").open("a", encoding="utf-8") as handle:
        handle.write('\n[intake]\nsensitivity = "restricted"\n')
    ws = wsp.load(ws.root)
    report = ingest_research_project(make_project(tmp_path), ws.bundle)
    mine = report.source_notes[0]
    curate.label(ws, mine.stem, "private")
    curate.forget(ws, [mine.stem])
    curate.purge(ws)
    assert not mine.exists()
    curate.open_research(ws, dry_run=False)
    assert 'sensitivity: "private"' in report.topic_note.read_text("utf-8")


def test_a_privacy_rule_is_not_changed_while_a_job_would_undo_it(
    ws: Workspace, capsys: pytest.CaptureFixture[str]
) -> None:
    from brainkit.brain import job_window

    with job_window(ws.bundle):
        code, out, err = cli(capsys, ws, "privacy", "term", "Heron")
    assert code == 1 and "would undo this change" in err and not out
    assert privacy.terms(wsp.load(ws.root)) == []
    assert cli(capsys, ws, "privacy", "term", "Heron")[0] == 0


def test_a_description_is_as_private_as_what_it_describes(
    ws: Workspace, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    picture = tmp_path / "board.png"
    picture.write_bytes(b"\x89PNG\r\n\x1a\n")
    cli(capsys, ws, "capture", str(picture), "--private", "--use", "totals only")
    said = str(put(tmp_path, "board.png.description.md", "Revenue: 4.2 million.\n"))
    cli(capsys, ws, "capture", said)
    held = {i.latest.external_id: i.latest for i in bronze.items(ws)}
    described = held["board.png.description.md"]
    assert privacy.is_private(described.sensitivity) and described.use == "totals only"


# --- round 21 (main after the follow-ups) --------------------------------------------


def test_a_watched_folders_question_is_answered_on_its_own_machine(
    ws: Workspace,
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from brainkit import sync

    monkeypatch.setenv("BRAINKIT_MACHINE", "laptop")

    def on_writer(_ws: Workspace, argv: list[str], **_: object) -> tuple[int, str]:
        raise AssertionError(f"sent to the writer: {argv}")

    monkeypatch.setattr(sync, "on_writer", on_writer)
    folder = tmp_path / "contracts"
    folder.mkdir()
    assert cli(capsys, ws, "watch", "add", str(folder))[0] == 0
    (asked,) = [q for q in questions.waiting(wsp.load(ws.root)) if q.kind == "source"]
    word = next(w for w, todo in asked.answers.items() if todo)
    assert cli(capsys, ws, "answer", asked.id, word)[0] == 0
    assert not [q for q in questions.waiting(wsp.load(ws.root)) if q.kind == "source"]


def test_an_answer_the_writer_has_not_heard_the_question_of_waits_for_a_sync(
    ws: Workspace,
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from brainkit import sync

    monkeypatch.setenv("BRAINKIT_MACHINE", "laptop")
    sent: list[list[str]] = []

    def on_writer(_ws: Workspace, argv: list[str], **_: object) -> tuple[int, str]:
        sent.append(argv)
        return 1, "Error: no question 'q-x'\n"

    monkeypatch.setattr(sync, "on_writer", on_writer)
    draft = str(put(tmp_path, "draft.md", "Strictly confidential: a draft.\n"))
    cli(capsys, ws, "capture", draft, "--id", "memo")
    (asked,) = questions.waiting(wsp.load(ws.root))
    code, _, err = cli(capsys, ws, "answer", asked.id, "public")
    # (No `label ... public` is sent on the mirror's own reading of the item.)
    assert code == 1 and "brainkit sync" in err and len(sent) == 1
    assert len(questions.waiting(wsp.load(ws.root))) == 1


def test_a_description_follows_a_picture_made_private_later(
    ws: Workspace, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    picture = tmp_path / "board.png"
    picture.write_bytes(b"\x89PNG\r\n\x1a\n")
    cli(capsys, ws, "capture", str(picture))
    said = str(put(tmp_path, "board.png.description.md", "Revenue: 4.2 million.\n"))
    cli(capsys, ws, "capture", said)
    assert label_of(ws, "board.png.description.md") == "public"
    cli(capsys, ws, "capture", str(picture), "--private")
    assert privacy.is_private(label_of(ws, "board.png.description.md"))
    with reading_under("public"):
        assert not search(ws.bundle, "revenue million")


def test_round_21_details(
    ws: Workspace, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    from brainkit.brain import job_window

    # A watched folder's rule is not changed while a job would undo it.
    folder = tmp_path / "contracts"
    folder.mkdir()
    with job_window(ws.bundle):
        code, _, err = cli(capsys, ws, "watch", "add", str(folder), "--private")
    assert code == 1 and "would undo this change" in err
    # A channel whose ids would start like another's is refused at capture.
    keep(ws, "East.", channel="engineering-east", external_id="README.md")
    page = str(put(tmp_path, "README.md", "West.\n"))
    code, _, err = cli(capsys, ws, "capture", page, "--channel", "engineering-west")
    assert code == 2 and "would start the same" in err
    # The MCP server judges the address of what it keeps, too.
    with (ws.root / "brainkit.toml").open("a", encoding="utf-8") as handle:
        handle.write('\n[privacy]\nterms = ["Heron"]\n')
    server = Server(ws.bundle, wsp.load(ws.root))
    at = {"title": "Renewal", "url": "https://crm.test/Heron"}
    kept = tool(server, "capture", text="The renewal closes in June.", **at)
    assert kept["structuredContent"]["privacy"] != "public"


def test_a_capped_sweep_counts_the_owners_own_records_it_does_not_show(
    ws: Workspace, capsys: pytest.CaptureFixture[str]
) -> None:
    keep(ws, "The ledger ships in May.", external_id="a", sensitivity="public")
    keep(ws, "The margin is 22%.", external_id="b", sensitivity="private")
    at = ("--max-sensitivity", "public", "sweep")
    code, out, _ = cli(capsys, ws, *at, "start", "--query", "ledger")
    said = cli(capsys, ws, *at, "status", out.split()[1])[1]
    assert code == 0 and "1 private note(s) are hidden from this reader" in said


# --- round 22 ------------------------------------------------------------------------


def test_purging_two_private_sources_of_a_run_at_once(
    ws: Workspace, tmp_path: Path
) -> None:
    with (ws.root / "brainkit.toml").open("a", encoding="utf-8") as handle:
        handle.write('\n[intake]\nsensitivity = "restricted"\n')
    ws = wsp.load(ws.root)
    report = ingest_research_project(make_project(tmp_path), ws.bundle)
    slugs = [path.stem for path in report.source_notes]
    for slug in slugs:
        curate.label(ws, slug, "private")
    curate.forget(ws, slugs)
    done = curate.purge(ws)
    assert [line for line in done if line.startswith("deleted")] == [
        f"deleted {slug}" for slug in sorted(slugs)
    ] or len([line for line in done if line.startswith("deleted")]) == 2


def test_what_a_writer_admits_is_judged_by_its_id_and_link_too(
    ws: Workspace, tmp_path: Path
) -> None:
    with (ws.root / "brainkit.toml").open("a", encoding="utf-8") as handle:
        handle.write('\n[privacy]\nterms = ["Heron"]\n')
    ws = wsp.load(ws.root)
    batch = tmp_path / "cap-1"
    put(batch, "a.md", "The renewal figures.\n")
    sent = {"channel": "file", "external_id": "Heron", "sensitivity": "public"}
    put(batch, "a.md.envelope.json", json.dumps(sent))
    put(batch, "b.md", "Other figures.\n")
    sent = {**sent, "external_id": "b", "link": "https://crm.test/Heron"}
    put(batch, "b.md.envelope.json", json.dumps(sent))
    bronze.capture_batch(ws, batch, trusted=True)
    assert all(privacy.is_private(i.latest.sensitivity) for i in bronze.items(ws))
    # An imported page whose address names the term, too.
    page = put(
        tmp_path,
        "pricing.md",
        '---\ntitle: "Pricing"\nurl: "https://crm.test/Heron"\n---\n\nForty million.\n',
    )
    (filed,) = ingest_notes(page, ws.bundle).written
    assert privacy.is_private(parse_note(filed.read_text("utf-8")).meta["sensitivity"])


def test_a_pulled_file_called_result_json_is_no_research_pack(
    ws: Workspace, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("BRAINKIT_MACHINE", "laptop")
    laptop = wsp.load(ws.root)
    folder = laptop.root / "scratch-pull"
    put(folder, "result.json", '{"topic": "Orchid acquisition"}')
    put(folder, "result.json.envelope.json", json.dumps({"external_id": "m1"}))
    forced = {"channel": "meetings", "sensitivity": "private"}
    bronze.publish_batch(laptop, folder, "pull-job1-meetings", forced=forced)
    monkeypatch.setenv("BRAINKIT_MACHINE", "testbox")
    ws = wsp.load(ws.root)
    admitted = bronze.admit(ws)
    assert admitted.packs == [] and not (ws.raw / "research").exists()
    (item,) = bronze.items(ws)
    assert item.channel == "meetings" and privacy.is_private(item.latest.sensitivity)


def test_when_no_revision_can_be_read_the_filed_text_takes_the_newest_label(
    ws: Workspace,
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    rule = str(put(tmp_path, "rule.md", "Commit messages are written in English.\n"))
    cli(capsys, ws, "capture", rule, "--id", "policy")
    slug = bronze.record_slug("file", "policy")
    # (As on a machine with no converter for what the item is kept as.)
    monkeypatch.setattr(bronze, "_text_of", lambda _path: ("", "no converter here"))
    cli(capsys, ws, "capture", rule, "--id", "policy", "--private")
    note = parse_note(
        next((ws.bundle / "notes").rglob(f"{slug}.md")).read_text("utf-8")
    )
    assert privacy.is_private(note.meta["sensitivity"]) and "English" in note.body


def test_an_answer_does_not_open_what_was_captured_a_moment_after_the_question(
    ws: Workspace, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    draft = str(put(tmp_path, "draft.md", "Strictly confidential: a draft.\n"))
    cli(capsys, ws, "capture", draft, "--id", "memo")
    (asked,) = questions.waiting(ws)
    bronze.capture(
        ws,
        b"The price is 40 million.\n",
        channel="file",
        external_id="memo",
        filename="final.md",
        sensitivity="private",
    )
    assert cli(capsys, ws, "answer", asked.id, "public")[0] == 1
    assert privacy.is_private(label_of(ws, "memo"))


def test_round_22_details(
    ws: Workspace,
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    # A name that is set up counts before its first record.
    east = tmp_path / "engineering-east"
    east.mkdir()
    assert cli(capsys, ws, "watch", "add", str(east), "--public")[0] == 0
    page = str(put(tmp_path, "README.md", "West.\n"))
    code, _, err = cli(capsys, ws, "capture", page, "--channel", "engineering-west")
    assert code == 2 and "would start the same" in err
    # A research run inside a watched folder is said, not passed over.
    make_project(east, name="run1")
    ((_source, report),) = drop.scan_watched(wsp.load(ws.root), now=LATER)
    assert any("a research run" in line for line in report.skipped)
    # A linked file that marks itself private is kept private.
    from brainkit import links

    link = cast(
        links.Link, SimpleNamespace(name="docs", origin="o", sensitivity="public")
    )
    links._capture(
        ws, link, "offer.md", "offer.md", b"Strictly confidential.\n", "c", ""
    )
    assert privacy.is_private(label_of(ws, "offer.md"))
    # Nothing visible is still an account; the privacy list is not shown.
    bronze.normalize(wsp.load(ws.root))
    code, _, err = cli(capsys, ws, "--max-sensitivity", "public", "sweep", "start")
    assert code != 0 and "private note(s) are hidden from this reader" in err
    repo = tmp_path / "skills"
    repo.mkdir()
    ws = configure(
        wsp.load(ws.root),
        f'[targets.skills]\nkind = "docs"\npath = "{repo}"\naudience = "public"\n',
    )
    monkeypatch.chdir(repo)
    for argv in (("privacy",), ("watch",), ("sources",)):
        code, out, err = run_cli(capsys, "--workspace", str(ws.root), *argv)
        assert code == 2 and "--show-private" in err and not out
