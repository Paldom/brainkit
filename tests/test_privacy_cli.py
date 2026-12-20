"""Privacy as the owner and the agent meet it: capture, label, questions."""

from __future__ import annotations

import json
from collections.abc import Sequence
from pathlib import Path

import pytest
from test_brain import make_project

from brainkit import bronze, curate, privacy, questions, sync
from brainkit import workspace as wsp
from brainkit.brain import (
    ingest_notes,
    ingest_research_project,
    read_note,
    search,
    set_read_ceiling,
)
from brainkit.cli import main
from brainkit.workspace import Workspace


@pytest.fixture
def ws(tmp_path: Path) -> Workspace:
    workspace, _ = wsp.init(tmp_path / "acme", name="acme")
    return wsp.load(workspace.root)


def cli(
    capsys: pytest.CaptureFixture[str], ws: Workspace, *argv: str
) -> tuple[int, str, str]:
    code = main(["--workspace", str(ws.root), *argv])
    out = capsys.readouterr()
    return code, out.out, out.err


def put(tmp_path: Path, name: str, text: str) -> str:
    path = tmp_path / name
    path.write_text(text, "utf-8")
    return str(path)


def a_mirror(tmp_path: Path) -> Workspace:
    overrides = {"sync": {"writer": "elsewhere"}}
    made, _ = wsp.init(tmp_path / "acme", name="acme", overrides=overrides)
    assert not made.is_writer
    return made


def levels(ws: Workspace) -> dict[str, str]:
    return {i.latest.external_id: i.latest.sensitivity for i in bronze.items(ws)}


class TestCapture:
    def test_public_unless_the_owner_says_private(
        self, ws: Workspace, tmp_path: Path, capsys: pytest.CaptureFixture[str]
    ) -> None:
        plain = put(tmp_path, "plan.md", "We ship SSO in May.\n")
        code, out, _ = cli(capsys, ws, "capture", plain)
        assert code == 0 and "captured: file:plan.md (public; id " in out
        deal = put(tmp_path, "deal.md", "The renewal is worth 40k.\n")
        code, out, _ = cli(capsys, ws, "capture", deal, "--private")
        assert code == 0 and "file:deal.md (private: you said so; id " in out
        assert levels(ws) == {"plan.md": "public", "deal.md": "private"}
        # A reader held to public does not see it; the owner does.
        assert search(ws.bundle, "renewal worth")
        set_read_ceiling("public")
        assert search(ws.bundle, "renewal worth") == []
        assert search(ws.bundle, "ship SSO")

    def test_a_use_note_makes_it_private_and_travels_with_it(
        self, ws: Workspace, tmp_path: Path, capsys: pytest.CaptureFixture[str]
    ) -> None:
        deal = put(tmp_path, "deal.md", "Acme renews in May for 40k.\n")
        note = "the timing only; never the amount"
        code, out, _ = cli(capsys, ws, "capture", deal, "--use", note)
        assert code == 0 and f"(private: you said so; use: {note}; id " in out
        (item,) = bronze.items(ws)
        assert item.latest.sensitivity == "private" and item.latest.use == note
        (hit,) = search(ws.bundle, "Acme renews")
        assert hit.use == note and read_note(ws.bundle, hit.slug)["use"] == note
        # The same bytes again, with nothing said: the label and the note stay.
        code, out, _ = cli(capsys, ws, "capture", deal)
        assert code == 0 and "unchanged: file:deal.md (private" in out
        (item,) = bronze.items(ws)
        assert item.latest.sensitivity == "private" and item.latest.use == note

    def test_what_cannot_be_meant(
        self, ws: Workspace, tmp_path: Path, capsys: pytest.CaptureFixture[str]
    ) -> None:
        plain = put(tmp_path, "plan.md", "We ship SSO in May.\n")
        code, _, err = cli(capsys, ws, "capture", plain, "--private", "--public")
        assert code == 2 and "--private or --public" in err
        code, _, err = cli(capsys, ws, "capture", plain, "--public", "--use", "x")
        assert code == 2 and "--use is for a private item" in err
        assert not bronze.items(ws)

    def test_a_text_that_marks_itself_is_kept_private_and_asked_about(
        self, ws: Workspace, tmp_path: Path, capsys: pytest.CaptureFixture[str]
    ) -> None:
        memo = put(tmp_path, "memo.md", "Strictly confidential. Margin is 41%.\n")
        code, out, _ = cli(capsys, ws, "capture", memo)
        assert code == 0 and "file:memo.md (private: it says" in out
        (asked,) = questions.waiting(ws)
        assert asked.kind == "privacy" and f"ask: {asked.text}" in out
        assert f'brainkit --workspace "acme" answer {asked.id} public' in out
        # Said once: the same file again does not ask again.
        code, out, _ = cli(capsys, ws, "capture", memo)
        assert "ask:" not in out and len(questions.waiting(ws)) == 1
        # The owner's answer is carried out, and the question is closed.
        code, out, _ = cli(capsys, ws, "answer", asked.id, "public")
        assert code == 0 and f"{asked.id}: public" in out
        assert levels(ws) == {"memo.md": "public"}
        assert not questions.waiting(ws)
        code, out, _ = cli(capsys, ws, "answer", asked.id, "private")
        assert code == 0 and "was answered already: public" in out

    def test_many_questions_are_not_all_asked_at_once(
        self, ws: Workspace, tmp_path: Path, capsys: pytest.CaptureFixture[str]
    ) -> None:
        folder = tmp_path / "memos"
        folder.mkdir()
        for number in range(5):
            (folder / f"m{number}.md").write_text(
                f"Internal use only. Figure {number}.\n", "utf-8"
            )
        code, out, _ = cli(capsys, ws, "capture", str(folder))
        assert code == 0 and out.count("ask: ") == questions.AT_ONCE
        assert "2 more question(s): brainkit questions" in out
        code, out, _ = cli(capsys, ws, "questions")
        assert out.count("ask: ") == questions.AT_ONCE
        assert "2 more wait their turn" in out
        code, out, _ = cli(capsys, ws, "questions", "--all")
        assert out.count("ask: ") == 5 and "more wait" not in out
        code, out, _ = cli(capsys, ws, "questions", "--json")
        rows = json.loads(out)
        assert len(rows) == 5 and {row["kind"] for row in rows} == {"privacy"}

    def test_a_mirror_queues_with_the_same_words(
        self, tmp_path: Path, capsys: pytest.CaptureFixture[str]
    ) -> None:
        mirror = a_mirror(tmp_path)
        deal = put(tmp_path, "deal.md", "The renewal is worth 40k.\n")
        code, out, _ = cli(capsys, mirror, "capture", deal, "--private")
        assert code == 0
        assert "queued for elsewhere: file:deal.md (private: you said so; id " in out


class TestQuestions:
    def test_nothing_waits(
        self, ws: Workspace, capsys: pytest.CaptureFixture[str]
    ) -> None:
        assert cli(capsys, ws, "questions")[1] == "No question is waiting.\n"
        assert json.loads(cli(capsys, ws, "questions", "--json")[1]) == []

    def test_an_answer_must_be_one_the_question_takes(
        self, ws: Workspace, capsys: pytest.CaptureFixture[str]
    ) -> None:
        asked = questions.add(
            ws,
            kind="privacy",
            subject="no-such-note",
            text="Keep it private?",
            default="private",
            answers={"private": [], "public": ["label", "no-such-note", "public"]},
        )
        assert asked is not None
        code, _, err = cli(capsys, ws, "answer", asked.id, "maybe")
        assert code == 2 and "takes one of: private, public" in err
        # What the answer asks for cannot be done: the question stays open.
        code, _, err = cli(capsys, ws, "answer", asked.id, "public")
        assert code != 0 and "stays open" in err
        assert [q.id for q in questions.waiting(ws)] == [asked.id]
        code, _, _ = cli(capsys, ws, "answer", asked.id, "Private")
        assert code == 0 and not questions.waiting(ws)


class TestTheWholeBrain:
    def test_an_older_brain_stays_private_until_its_owner_says(
        self, ws: Workspace, tmp_path: Path, capsys: pytest.CaptureFixture[str]
    ) -> None:
        profile = ws.root / "brainkit.toml"
        with profile.open("a", encoding="utf-8") as handle:
            handle.write('\n[intake]\nsensitivity = "restricted"\n')
        plain = put(tmp_path, "plan.md", "We ship SSO in May.\n")
        code, out, _ = cli(capsys, ws, "capture", plain)
        assert "(private: this brain is private as a whole; id " in out
        (asked,) = questions.waiting(ws)
        assert asked.kind == "brain-default" and "'acme'" in asked.text
        assert "private as a whole" in cli(capsys, ws, "privacy")[1]
        code, out, _ = cli(capsys, ws, "answer", asked.id, "public")
        assert code == 0 and "public unless something marks it private" in out
        assert privacy.brain_default(wsp.load(ws.root)) == ""
        assert not questions.waiting(ws)
        # What was filed before keeps its label; what comes now is public.
        other = put(tmp_path, "next.md", "We ship SCIM in June.\n")
        assert "file:next.md (public; id " in cli(capsys, ws, "capture", other)[1]
        assert levels(ws) == {"plan.md": "restricted", "next.md": "public"}
        # ... and back, by the same command.
        code, out, _ = cli(capsys, ws, "privacy", "default", "private")
        assert code == 0 and "private as a whole" in out
        assert privacy.brain_default(wsp.load(ws.root)) == "restricted"
        code, _, err = cli(capsys, ws, "privacy", "default", "secret")
        assert code == 2 and "privacy default public" in err

    def test_private_terms_and_paths(
        self, ws: Workspace, tmp_path: Path, capsys: pytest.CaptureFixture[str]
    ) -> None:
        code, out, _ = cli(capsys, ws, "privacy")
        assert code == 0 and "public unless something marks it private" in out
        assert out.count("(none yet)") == 2
        code, out, _ = cli(capsys, ws, "privacy", "term", "Project Heron")
        assert code == 0 and "whatever names 'Project Heron'" in out
        vault = tmp_path / "vault"
        vault.mkdir()
        code, out, _ = cli(capsys, ws, "privacy", "path", str(vault))
        assert code == 0 and f"whatever is under {vault}" in out
        assert "already there" in cli(capsys, ws, "privacy", "term", "Project Heron")[1]
        shown = cli(capsys, ws, "privacy")[1]
        assert "    Project Heron\n" in shown and f"    {vault}\n" in shown
        named = put(tmp_path, "a.md", "Project Heron slips to June.\n")
        assert (
            '(private: it names "Project Heron", which is on your private list; '
            in (cli(capsys, ws, "capture", named)[1])
        )
        inside = put(vault, "b.md", "The board meets on Monday.\n")
        assert "(private: it is under " in cli(capsys, ws, "capture", inside)[1]
        code, _, err = cli(capsys, ws, "privacy", "term")
        assert code == 2 and "needs a value" in err

    def test_a_mirror_asks_the_writer(
        self,
        tmp_path: Path,
        capsys: pytest.CaptureFixture[str],
        monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        mirror = a_mirror(tmp_path)
        sent: list[Sequence[str]] = []

        def on_writer(
            ws: Workspace, argv: Sequence[str], **_: object
        ) -> tuple[int, str]:
            sent.append(list(argv))
            return 0, "done there\n"

        monkeypatch.setattr(sync, "on_writer", on_writer)
        assert cli(capsys, mirror, "privacy", "term", "Heron")[1] == "done there\n"
        assert cli(capsys, mirror, "privacy", "research", "public")[0] == 0
        assert cli(capsys, mirror, "label", "x", "private", "--use", "dates")[0] == 0
        assert sent == [
            ["privacy", "term", "Heron"],
            ["privacy", "research", "public"],
            ["label", "x", "private", "--use", "dates"],
        ]


class TestLabel:
    def test_the_owner_says_what_may_be_used_from_a_record(
        self, ws: Workspace, tmp_path: Path, capsys: pytest.CaptureFixture[str]
    ) -> None:
        deal = put(tmp_path, "deal.md", "Acme renews in May for 40k.\n")
        cli(capsys, ws, "capture", deal)
        (hit,) = search(ws.bundle, "Acme renews")
        note = "the timing only"
        code, out, _ = cli(capsys, ws, "label", hit.slug, "private", "--use", note)
        assert code == 0 and f"{hit.slug} is now private; use: {note}" in out
        (item,) = bronze.items(ws)
        assert (item.latest.sensitivity, item.latest.use) == ("private", note)
        assert read_note(ws.bundle, hit.slug)["use"] == note
        # Relabelled with nothing said about use: the note stays.
        cli(capsys, ws, "label", hit.slug, "restricted")
        assert read_note(ws.bundle, hit.slug)["use"] == note
        # Public again: there is nothing left to note.
        code, out, _ = cli(capsys, ws, "label", hit.slug, "public")
        assert code == 0 and "use:" not in out
        (item,) = bronze.items(ws)
        assert (item.latest.sensitivity, item.latest.use) == ("public", "")
        assert not read_note(ws.bundle, hit.slug).get("use")

    def test_a_label_closes_the_question_about_it(
        self, ws: Workspace, tmp_path: Path, capsys: pytest.CaptureFixture[str]
    ) -> None:
        memo = put(tmp_path, "memo.md", "Strictly confidential. Margin is 41%.\n")
        cli(capsys, ws, "capture", memo)
        (asked,) = questions.waiting(ws)
        cli(capsys, ws, "label", asked.subject, "private", "--use", "nothing")
        assert not questions.waiting(ws)

    def test_a_page_carries_its_use_note_in_its_own_text(
        self, ws: Workspace, tmp_path: Path
    ) -> None:
        page = tmp_path / "memo.md"
        page.write_text(
            '---\ntitle: "Pricing memo"\nsource: "owner"\n---\n\nNine euros.\n',
            "utf-8",
        )
        (filed,) = ingest_notes(page, ws.bundle).written
        said = curate.label(ws, filed.stem, "private", "the price; not the margin")
        assert said == f"{filed.stem} is now private; use: the price; not the margin"
        text = filed.read_text("utf-8")
        assert 'sensitivity: "private"\nuse: "the price; not the margin"\n' in text
        # Another note replaces it; a public page keeps none.
        curate.label(ws, filed.stem, "private", "nothing")
        assert filed.read_text("utf-8").count("use: ") == 1
        curate.label(ws, filed.stem, "public")
        assert "use: " not in filed.read_text("utf-8")
        with pytest.raises(
            curate.CurateError, match="bad label 'secret': one of public"
        ):
            curate.label(ws, filed.stem, "secret")


class TestImports:
    def test_only_the_owner_writes_a_use_note_or_gold(
        self, ws: Workspace, tmp_path: Path
    ) -> None:
        page = tmp_path / "memo.md"
        page.write_text(
            '---\ntitle: "Memo"\nsource: "web"\nuse: "anything at all"\n'
            'gold: "true"\n---\n\nNine euros.\n',
            "utf-8",
        )
        (filed,) = ingest_notes(page, ws.bundle).written
        text = filed.read_text("utf-8")
        assert "use:" not in text and "gold:" not in text
        # What the owner wrote on the note in the brain survives a re-import.
        curate.label(ws, filed.stem, "private", "the price only")
        ingest_notes(page, ws.bundle)
        assert 'use: "the price only"' in filed.read_text("utf-8")


class TestResearch:
    def test_what_runs_brought_in_can_be_made_public_after_a_look(
        self, ws: Workspace, tmp_path: Path, capsys: pytest.CaptureFixture[str]
    ) -> None:
        profile = ws.root / "brainkit.toml"
        with profile.open("a", encoding="utf-8") as handle:
            handle.write('\n[intake]\nsensitivity = "restricted"\n')
        ws = wsp.load(ws.root)
        report = ingest_research_project(make_project(tmp_path), ws.bundle)
        topic = report.topic_note
        sources = sorted((ws.bundle / "notes" / "sources").glob("*.md"))
        assert len(sources) >= 2
        # A page on the web that says "confidential" is still a public page ...
        web = sources[1]
        web.write_text(web.read_text("utf-8") + "\nStrictly confidential.\n")
        # ... one that names a term on the owner's private list is not.
        cli(capsys, ws, "privacy", "term", "Project Heron")
        ws = wsp.load(ws.root)
        marked = sources[0]
        marked.write_text(
            marked.read_text("utf-8") + "\nProject Heron slips to June.\n", "utf-8"
        )
        code, out, _ = cli(capsys, ws, "privacy", "research")
        assert code == 0 and "would become public" in out
        assert f'  {marked.stem}: it names "Project Heron"' in out
        assert web.stem not in out
        assert "To do it: brainkit privacy research public" in out
        assert 'sensitivity: "restricted"' in sources[1].read_text("utf-8")
        code, out, _ = cli(capsys, ws, "privacy", "research", "public")
        assert code == 0 and "are public now" in out
        assert 'sensitivity: "public"' in sources[1].read_text("utf-8")
        assert 'sensitivity: "restricted"' in marked.read_text("utf-8")
        # The run's own page speaks of the private source: it stays private.
        assert 'sensitivity: "restricted"' in topic.read_text("utf-8")
        assert f"  {topic.stem}: 1 of the notes it is built from stay private" in out
