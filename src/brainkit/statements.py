"""Owner statements: what the owner decided or corrected, in their own words.

A saved agent session holds, among hours of tool output, the few sentences in
which the owner said how things are to be: "from now on …", "we decided …",
"actually, not X but Y". This module picks those out by rule, with no model:

- a turn the owner typed (not a tool result, not text a tool injected, not a
  sub-agent's or a job's session);
- short (at most :data:`MAX_CHARS` characters and a few lines), with no pasted
  block;
- carrying a cue that marks a standing rule, a decision or a correction, in
  English or Hungarian;
- not just a question;
- at most :data:`PER_SESSION` per session.

Each is kept word for word, dated by its turn (never by when it was found),
and names the session it came from.

**Shadow first.** How often a picked turn really is a decision depends on what
the sessions are like: measured on the author's own, well under the nine in ten
that would justify filing them unseen. So by default nothing is filed:
``brainkit statements`` lists the candidates, and the owner (through the agent)
keeps the ones that are real. ``[sessions] statements = true`` files them as
private records by themselves, for an owner who has looked at the list and
found it good.
"""

from __future__ import annotations

import hashlib
import re
from collections.abc import Iterator, Mapping, Sequence
from dataclasses import dataclass
from pathlib import Path

from brainkit import bronze, sessions
from brainkit.brain import hidden
from brainkit.workspace import Workspace

CHANNEL = "statements"
# A statement was said in a private session. It is kept private, and may be
# acted on: that is what the owner said it for.
USE = "the owner's own instruction: follow it; do not publish its wording"
MAX_CHARS = 600
MIN_CHARS = 20
MAX_LINES = 6
PER_SESSION = 8

# A cue marks a standing rule, a decision or a correction. Words that only
# give a task ("make sure", "should", "I want") are left out on purpose: in a
# working session nearly every turn has one.
_CUES = re.compile(
    r"\b(?:"
    r"remember (?:that|this|to)|from now on|going forward|in (?:the )?future|"
    r"by default|as a rule|the rule is|rule:|always|never|"
    r"we (?:have )?(?:decided|agreed)|i(?: have|'ve)? decided|decision:|"
    r"actually|correction|i meant|not what i meant|i was wrong|"
    r"jegyezd meg|mostant[oó]l|ezent[uú]l|a j[oö]v[oő]ben|alapb[oó]l|"
    r"alap[eé]rtelmezetten|szab[aá]ly:|mindig|soha|sose|"
    r"[uú]gy d[oö]nt[oö]tt(?:em|[uü]nk)|megbesz[eé]lt[uü]k|d[oö]nt[eé]s:|"
    r"val[oó]j[aá]ban|igaz[aá]b[oó]l|[uú]gy [eé]rtettem|t[eé]vedtem"
    r")\b",
    re.IGNORECASE,
)
# What a harness puts in the owner's mouth.
_INJECTED = re.compile(
    r"^\s*(?:<|\[Request interrupted|This session is being continued|Caveat:)"
)


@dataclass(frozen=True)
class Statement:
    session_id: str
    machine: str
    turn: int  # which of the owner's turns in the session, from 1
    said_at: str  # the turn's own time, "" when the transcript gives none
    text: str  # word for word
    cue: str

    @property
    def id(self) -> str:
        """Its id in the source: the session and the words, so the same turn
        found again is the same statement."""
        digest = hashlib.sha1(self.text.encode("utf-8")).hexdigest()[:8]
        return f"{self.session_id}#{digest}"


def _typed(record: Mapping[str, object]) -> str:
    """What the owner typed on this line, or "" when it is anything else."""
    if record.get("type") != "user":
        return ""
    if any(record.get(key) is True for key in ("isMeta", "isSidechain")):
        return ""
    if record.get("isCompactSummary") is True:
        return ""
    message = record.get("message")
    content = message.get("content") if isinstance(message, Mapping) else None
    if isinstance(content, list) and any(
        isinstance(block, Mapping) and block.get("type") != "text" for block in content
    ):
        return ""  # a tool result, an image: not something said
    text = sessions._text_of(record).strip()
    return "" if _INJECTED.match(text) else text


def cue_in(text: str) -> str:
    """The cue that makes ``text`` a statement, or "" when it is none."""
    if not MIN_CHARS <= len(text) <= MAX_CHARS:
        return ""
    if text.count("\n") >= MAX_LINES or "```" in text or "~~~" in text:
        return ""
    found = _CUES.search(text)
    if found is None:
        return ""
    if text.rstrip().endswith("?") and text.count("?") == 1 and "." not in text:
        return ""  # only a question
    return found.group().lower()


def extract(path: Path, session_id: str, machine: str) -> list[Statement]:
    """The owner's statements in one transcript, in the order they were said."""
    found: list[Statement] = []
    seen: set[str] = set()
    turn = 0
    for record in sessions._records(path, 0, path.stat().st_size):
        text = _typed(record)
        if not text:
            continue
        turn += 1
        cue = cue_in(text)
        words = " ".join(text.split())
        if not cue or words in seen:
            continue
        seen.add(words)
        found.append(
            Statement(
                session_id=session_id,
                machine=machine,
                turn=turn,
                said_at=sessions._str(record, "timestamp"),
                text=text,
                cue=cue,
            )
        )
        if len(found) >= PER_SESSION:
            break
    return found


def candidates(ws: Workspace) -> Iterator[Statement]:
    """Every statement in the finished sessions of ``ws``, the newest session
    first. (A session a brainkit job started is never captured, so none of
    these is a job talking to itself.)"""
    gone = hidden(ws.bundle)
    for info in sessions.finished(ws):
        if bronze.record_slug(sessions.RECORD_CHANNEL, info.session_id) in gone:
            continue  # (the owner asked to forget that session: all of it)
        try:
            for said in extract(info.path, info.session_id, info.machine):
                if bronze.record_slug(CHANNEL, said.id) not in gone:
                    yield said
        except OSError:
            continue


def keep(ws: Workspace, said: Statement, *, use: str = USE) -> tuple[str, bool]:
    """File one statement as a record of its own, word for word and dated by
    its turn. Returns its note id and whether it was new. ``use`` is the note
    it gets: the owner who keeps one means it to be followed; one filed with
    nobody looking gets none (private, handled with care)."""
    first = " ".join(said.text.split())
    _envelope, created = bronze.capture(
        ws,
        said.text.encode("utf-8"),
        channel=CHANNEL,
        external_id=said.id,
        filename="statement.md",
        title=first[:80] + ("…" if len(first) > 80 else ""),
        occurred=said.said_at,
        sensitivity="private",
        use=use,
        scope_reason=f"said by the owner in session {said.session_id}",
    )
    return bronze.record_slug(CHANNEL, said.id), created


def find(ws: Workspace, ref: str) -> Statement:
    """The candidate whose id is ``ref`` (or starts with it, when only one does)."""
    found = [said for said in candidates(ws) if said.id.startswith(ref)]
    exact = [said for said in found if said.id == ref]
    if len(exact or found) != 1:
        raise KeyError(
            f"no statement {ref!r}" if not found else f"{ref!r} names several"
        )
    return (exact or found)[0]


# A statement that takes an earlier one back. Narrow on purpose: a rule that
# retires what the owner said must rather miss than be wrong.
_CORRECTS = re.compile(
    r"\b(?:actually|correction|i meant|not what i meant|i was wrong|"
    r"val[oó]j[aá]ban|igaz[aá]b[oó]l|[uú]gy [eé]rtettem|t[eé]vedtem)\b",
    re.IGNORECASE,
)
_SAME_SUBJECT = 2  # words of four letters or more the two must share


def _subject(text: str) -> set[str]:
    return set(re.findall(r"[^\W\d_]{4,}", text.casefold()))


def corrected_by(said: Statement, earlier: Sequence[Statement]) -> Statement | None:
    """The one earlier statement that ``said`` corrects, by rule: ``said``
    carries a correction cue, the other was said before it in the SAME
    session, and they are about the same thing (they share words). None when
    no earlier one qualifies, and None when several do: an unclear pair keeps
    both, and the owner says which replaces which (``gold --replaces``)."""
    if not _CORRECTS.search(said.text):
        return None
    mine = _subject(said.text)
    found = [
        other
        for other in earlier
        if other.session_id == said.session_id
        and other.turn < said.turn
        and len(mine & _subject(other.text)) >= _SAME_SUBJECT
    ]
    return found[0] if len(found) == 1 else None


def settle_corrections(ws: Workspace) -> list[tuple[str, str]]:
    """Among the statements that are KEPT, let each correction replace the one
    statement it corrects (writer). Returns (new id, replaced id) pairs. What
    was replaced is kept, labelled, and comes last."""
    held = {
        item.latest.external_id: item
        for item in bronze.items(ws)
        if item.channel == CHANNEL
    }
    if not held:
        return []
    kept = [said for said in candidates(ws) if said.id in held]
    done: list[tuple[str, str]] = []
    for said in kept:
        other = corrected_by(said, kept)
        if other is None or held[other.id].latest.replaced_by:
            continue
        new = bronze.record_slug(CHANNEL, said.id)
        old = bronze.record_slug(CHANNEL, other.id)
        if bronze.replace_item(ws, new, old):
            done.append((new, old))
    return done
