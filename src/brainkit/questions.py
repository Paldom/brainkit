"""Questions for the owner that nobody was there to hear.

Code decides what it can. What it cannot decide it puts as a question, and
while the question is open the safe choice is in force (the question says
which). In a session the question is printed at once (``ask:``). When nobody
is there (the drop folder, a watched folder, a scheduled pull) it waits here:
the next session starts by saying how many wait, and the agent asks them in
one message.

    state/<machine>/questions.json

Every machine keeps its own file, as it does for forgotten notes: it travels
with sync and needs no writer to be reachable. A question that any machine has
closed is closed on all of them, and is never opened again: no clock is asked
which word came later.

A question is asked once. Its id is made from what it is about, so the same
finding on the next pass is the same question, open or already answered.
"""

from __future__ import annotations

import datetime as dt
import hashlib
import json
import os
from collections.abc import Iterator, Mapping, Sequence
from contextlib import contextmanager
from dataclasses import dataclass, field

from brainkit.workspace import STATE_DIRNAME, Workspace

FILENAME = "questions.json"
# How many are put to the owner at once; the rest wait their turn.
AT_ONCE = 3


class QuestionError(ValueError):
    """No such question, or no such answer to it."""


@dataclass(frozen=True)
class Question:
    id: str
    kind: str  # what sort of thing is asked: "privacy", "source", "replaces", ...
    subject: str  # what it is about: a note id, a source's name
    text: str  # the question, in words the agent can say as they are
    default: str  # what is in force until it is answered
    # Each answer the owner can give -> the brainkit arguments that carry it
    # out. An answer that needs nothing done maps to no arguments.
    answers: Mapping[str, Sequence[str]] = field(default_factory=dict)
    asked_at: str = ""
    open: bool = True
    answer: str = ""

    def to_json(self) -> dict[str, object]:
        return {
            "kind": self.kind,
            "subject": self.subject,
            "text": self.text,
            "default": self.default,
            "answers": {word: list(argv) for word, argv in self.answers.items()},
            "asked_at": self.asked_at,
            "open": self.open,
            "answer": self.answer,
            "at": _now(),
        }


def _now() -> str:
    return dt.datetime.now(dt.UTC).isoformat(timespec="microseconds")


def question_id(kind: str, subject: str) -> str:
    digest = hashlib.sha1(f"{kind}\0{subject}".encode()).hexdigest()[:8]
    return f"q-{digest}"


def _own(ws: Workspace) -> dict[str, dict[str, object]]:
    try:
        rows = json.loads((ws.state / FILENAME).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    if not isinstance(rows, dict):
        return {}
    return {str(k): dict(v) for k, v in rows.items() if isinstance(v, dict)}


def _save(ws: Workspace, rows: Mapping[str, Mapping[str, object]]) -> None:
    path = ws.state / FILENAME
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(f".{path.name}.tmp-{os.getpid()}")
    tmp.write_text(
        json.dumps(rows, ensure_ascii=False, indent=1, sort_keys=True) + "\n",
        encoding="utf-8",
    )
    os.replace(tmp, path)


@contextmanager
def _locked(ws: Workspace) -> Iterator[None]:
    """Held while this machine's file is read and written back: two commands
    that each add or close a question must not undo one another."""
    # Imported here so the package still imports where fcntl does not exist.
    import fcntl

    path = ws.local / "locks" / "questions.lock"
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("a") as handle:
        fcntl.flock(handle, fcntl.LOCK_EX)
        yield


def _read(qid: str, row: Mapping[str, object]) -> Question:
    answers = row.get("answers")
    return Question(
        id=qid,
        kind=str(row.get("kind") or ""),
        subject=str(row.get("subject") or ""),
        text=str(row.get("text") or ""),
        default=str(row.get("default") or ""),
        answers={
            str(word): [str(part) for part in argv]
            for word, argv in (answers.items() if isinstance(answers, dict) else ())
            if isinstance(argv, list)
        },
        asked_at=str(row.get("asked_at") or ""),
        open=row.get("open") is not False,
        answer=str(row.get("answer") or ""),
    )


def every(ws: Workspace) -> dict[str, Question]:
    """Each question any machine recorded. Closed anywhere is closed."""
    found: dict[str, Mapping[str, object]] = {}
    for path in sorted((ws.root / STATE_DIRNAME).glob(f"*/{FILENAME}")):
        try:
            rows = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            continue
        for qid, row in rows.items() if isinstance(rows, dict) else ():
            if not isinstance(row, dict):
                continue
            held = found.get(qid)
            if held is None or (
                held.get("open") is not False and row.get("open") is False
            ):
                found[qid] = row
    return {qid: _read(qid, row) for qid, row in found.items()}


def waiting(ws: Workspace) -> list[Question]:
    """The open questions, the oldest first."""
    return sorted(
        (q for q in every(ws).values() if q.open), key=lambda q: (q.asked_at, q.id)
    )


def add(
    ws: Workspace,
    *,
    kind: str,
    subject: str,
    text: str,
    default: str,
    answers: Mapping[str, Sequence[str]] | None = None,
) -> Question | None:
    """Put a question, unless it was put before (open or answered: a question
    is asked once). Returns it when it is new."""
    qid = question_id(kind, subject)
    with _locked(ws):
        if qid in every(ws):
            return None
        asked = Question(
            id=qid,
            kind=kind,
            subject=subject,
            text=" ".join(text.split()),
            default=default,
            answers=dict(answers or {}),
            asked_at=_now(),
        )
        _save(ws, {**_own(ws), qid: asked.to_json()})
    return asked


def find(ws: Workspace, ref: str) -> Question:
    """The question ``ref`` names: its id, or a unique start of it."""
    known = every(ws)
    matches = [q for qid, q in known.items() if qid == ref] or [
        q for qid, q in known.items() if ref and qid.startswith(ref)
    ]
    if len(matches) != 1:
        raise QuestionError(
            f"no question {ref!r}" if not matches else f"{ref!r} names several"
        )
    return matches[0]


def close(ws: Workspace, ref: str, answer: str = "") -> Question:
    """Record that the question was answered (or needs no answer any more)."""
    asked = find(ws, ref)
    closed = Question(
        id=asked.id,
        kind=asked.kind,
        subject=asked.subject,
        text=asked.text,
        default=asked.default,
        answers=asked.answers,
        asked_at=asked.asked_at,
        open=False,
        answer=answer,
    )
    with _locked(ws):
        _save(ws, {**_own(ws), asked.id: closed.to_json()})
    return closed


def close_about(ws: Workspace, kind: str, subject: str) -> bool:
    """Close the open question of ``kind`` about ``subject``, if there is one:
    the owner settled it another way (relabelled the note, say)."""
    asked = every(ws).get(question_id(kind, subject))
    if asked is None or not asked.open:
        return False
    close(ws, asked.id, "settled")
    return True


def render(asked: Question, command: str = "brainkit") -> list[str]:
    """One question as the lines an agent reads: what to ask, what is in force
    meanwhile, and what to run for each answer."""
    lines = [f"ask: {asked.text}", f"     until answered: {asked.default}"]
    for word in asked.answers:
        lines.append(f"     {word}: {command} answer {asked.id} {word}")
    return lines
