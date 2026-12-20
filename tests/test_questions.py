"""Questions that wait for the owner."""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from brainkit import questions
from brainkit import workspace as wsp
from brainkit.questions import QuestionError


def _ws(tmp_path: Path) -> wsp.Workspace:
    return wsp.init(tmp_path / "acme")[0]


def test_a_question_is_asked_once_and_waits(tmp_path: Path) -> None:
    ws = _ws(tmp_path)
    asked = questions.add(
        ws,
        kind="privacy",
        subject="file-kickoff-1a2b",
        text='This looks private:  it says\n"confidential". Keep it private?',
        default="private, no use note",
        answers={"private": ["label", "file-kickoff-1a2b", "private"], "public": []},
    )
    assert asked is not None and asked.id == questions.question_id(
        "privacy", "file-kickoff-1a2b"
    )
    # Said in one line, however it was written.
    assert asked.text == 'This looks private: it says "confidential". Keep it private?'
    # The same finding on the next pass is the same question.
    assert (
        questions.add(
            ws, kind="privacy", subject="file-kickoff-1a2b", text="x", default="y"
        )
        is None
    )
    assert [q.id for q in questions.waiting(ws)] == [asked.id]
    assert questions.render(asked) == [
        f"ask: {asked.text}",
        "     until answered: private, no use note",
        f"     private: brainkit answer {asked.id} private",
        f"     public: brainkit answer {asked.id} public",
    ]


def test_an_answer_closes_it_and_it_is_not_asked_again(tmp_path: Path) -> None:
    ws = _ws(tmp_path)
    one = questions.add(
        ws, kind="source", subject="acme-drive", text="All private?", default="private"
    )
    two = questions.add(
        ws, kind="source", subject="team-chat", text="All private?", default="private"
    )
    assert one is not None and two is not None
    closed = questions.close(ws, one.id[:5], "private")
    assert (closed.open, closed.answer) == (False, "private")
    assert [q.subject for q in questions.waiting(ws)] == ["team-chat"]
    assert (
        questions.add(
            ws, kind="source", subject="acme-drive", text="again?", default="x"
        )
        is None
    )
    assert questions.close_about(ws, "source", "team-chat")
    assert not questions.close_about(ws, "source", "team-chat")  # closed already
    assert not questions.close_about(ws, "source", "never-asked")
    assert questions.waiting(ws) == []
    assert questions.every(ws)[two.id].answer == "settled"


def test_a_question_is_found_by_id_or_its_unique_start(tmp_path: Path) -> None:
    ws = _ws(tmp_path)
    asked = questions.add(ws, kind="k", subject="s", text="t?", default="d")
    assert asked is not None
    assert questions.find(ws, asked.id) == questions.find(ws, asked.id[:4])
    with pytest.raises(QuestionError, match="no question 'q-zzzz'"):
        questions.find(ws, "q-zzzz")
    questions.add(ws, kind="k", subject="other", text="t?", default="d")
    with pytest.raises(QuestionError, match="names several"):
        questions.find(ws, "q-")
    with pytest.raises(QuestionError, match="no question ''"):
        questions.find(ws, "")


def test_the_latest_word_on_any_machine_wins(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    ws = _ws(tmp_path)
    asked = questions.add(ws, kind="k", subject="s", text="t?", default="d")
    assert asked is not None
    # Another machine's file, arrived by sync, says it was answered later.
    row = {
        **asked.to_json(),
        "open": False,
        "answer": "yes",
        "at": "2999-01-01T00:00:00+00:00",
    }
    other = ws.root / "state" / "laptop" / questions.FILENAME
    other.parent.mkdir(parents=True)
    other.write_text(
        json.dumps({asked.id: row, "q-bad": "not a row"}), encoding="utf-8"
    )
    assert questions.waiting(ws) == []
    assert questions.every(ws)[asked.id].answer == "yes"
    # A damaged file says nothing, and takes nothing away.
    other.write_text("{not json", encoding="utf-8")
    assert [q.id for q in questions.waiting(ws)] == [asked.id]
    (ws.state / questions.FILENAME).write_text("[]", encoding="utf-8")
    assert questions.waiting(ws) == []
