"""Work: the threads that are open in a brain, one list on every machine.

A *thread* is one line of work that spans sessions: a heading in the owner's
list, its next step, a few lines to tick, and behind it what was decided,
rejected and checked along the way.

    work/todo.md                 the list: typed in on any machine
    work/NOW.md                  the overview, generated
    state/<machine>/work.jsonl   every change made on that machine, in order
    state/<writer>/work-<n>.json the list as the writer published it last

**One list, published by the writer.** Whatever changes the list is first
written down by the machine it was made on, in its own log, which travels with
sync and which nobody else writes. The writer takes the changes of all logs in,
in order, and publishes the result. The others show that, with what is on its
way added (:func:`compose` is the one function both use), so a change is seen
at once where it was made and everywhere after the next sync. When the writer
role moves, the new writer goes on from the last list it received: a later term
is believed, then a later revision. A change it had not heard of is still in
the log it was written to, and is taken in when that log arrives.

**What the owner types is never lost.** The last line of the file says which
version of the list it is; what differs from that version is what was typed,
also when an editor saves an old version over a newer one. It is in the log
before the file is written again. A file that vanished or was emptied is put
back, never read as "delete everything", and every file that is replaced is
kept a while under ``.brainkit/work/``.

**Asks.** A question that holds a thread is stored before it is shown, with
what happens until it is answered. It gets a new id every time it is put, and
its answer is used once (:func:`take`): not when it was used already, not when
the file it was about has changed since.

**Finished** threads leave the list. Their card (what was decided, rejected,
checked, by whom) is filed by the writer as a private record.

All of it is private: nothing here is shown in the folder of a public output.
"""

from __future__ import annotations

import contextlib
import dataclasses
import datetime as dt
import difflib
import hashlib
import json
import os
import re
import secrets
import shutil
import subprocess
import time
import unicodedata
from collections.abc import Callable, Collection, Iterable, Iterator, Mapping, Sequence
from contextlib import contextmanager
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, TypeVar

from brainkit import (
    __version__,
    agentjob,
    bronze,
    jobs,
    questions,
    sessions,
    sync,
    targets,
    worklist,
    workspace,
)
from brainkit.brain import hidden
from brainkit.worklist import INBOX, key
from brainkit.workspace import STATE_DIRNAME, Workspace

DIRNAME = "work"
LIST_FILENAME = "todo.md"
_QUIET_SECONDS = 300
OVERVIEW_FILENAME = "NOW.md"
LOG_FILENAME = "work.jsonl"
# (Another name for every list that is published: a file that changes under one
# name, within a second and to the same size, is not sent again.)
BOARD_PATTERN = "work-*.json"
CHANNEL = "threads"  # what finished threads are filed under

STARTER = """\
# Work

Type here, on any machine: it is one list, and brainkit carries it to the others.
A heading is a thread, `next:` its next step, `- [ ]` a line to tick. `done` on a
line of its own finishes a thread. Loose lines go under inbox. What waits for you
and where everything stands is in NOW.md, next to this file.

## inbox
"""

STALE_DAYS = 14
# How long a finished thread stays in the overview (its record stays for good).
SHOWN_DAYS = 14
# How long a change stays in the log of the machine it was made on.
LOG_DAYS = 60
OWNER = "owner"
AGENT = "agent"
# What an agent notes on a thread, and how the overview calls it.
NOTE_KINDS = {
    "decided": "Decided",
    "rejected": "Rejected",
    "verified": "Verified",
    "note": "Note",
}
# Where a harness says which session a command runs in.
_SESSION_ENV = ("CODEX_THREAD_ID", "CLAUDE_CODE_SESSION_ID")
_KEPT = 40  # replaced files that are kept
_VERSIONS = 200  # texts of the list that an edit can be compared with
_MARK = re.compile(r"^\s*<!-- brainkit list ([0-9a-f]{8})\b.*-->\s*$")
_ANSWER = re.compile(
    r"^\s*(?:[-*]\s+)?answer\s+(w-[0-9a-f]{4,8})\s*:\s*(\S.*?)\s*$", re.I
)
_DONE = re.compile(r"^\s*(?:[-*]\s+)?done\s*[.!]?\s*$", re.I)
_WAS = re.compile(r"^\s*(?:[-*]\s+)?was:\s*(\S.*?)\s*$", re.I)


class WorkError(ValueError):
    """The list cannot be changed as asked; nothing was changed."""


# --- what is stored ----------------------------------------------------------


@dataclass
class Entry:
    """Something said about a thread, and who said it where."""

    kind: str = ""
    text: str = ""
    at: str = ""
    by: str = ""
    machine: str = ""
    session: str = ""
    cwd: str = ""
    repo: str = ""
    head: str = ""
    saw: int = 0  # for an answer: how many answers were there to see


@dataclass
class Thread:
    id: str = ""
    title: str = ""
    was: list[str] = field(default_factory=list)  # its former headings
    by: str = ""
    opened_at: str = ""
    touched_at: str = ""
    status: str = "open"  # "open" | "done" | "dropped"
    next_by: str = ""
    next_at: str = ""
    entries: list[Entry] = field(default_factory=list)
    finished: Entry | None = None
    card: list[str] = field(default_factory=list)  # its lines when it was finished
    filed: str = ""  # the record it was filed as
    sessions: list[str] = field(default_factory=list)


@dataclass
class Ask:
    id: str = ""
    thread: str = ""
    text: str = ""
    meanwhile: str = ""  # what happens until it is answered
    covers: str = ""  # the file it is about ("repo:path", or below the workspace)
    digest: str = ""
    asked: Entry = field(default_factory=Entry)
    answers: list[Entry] = field(default_factory=list)
    taken: Entry | None = None
    closed: Entry | None = None  # withdrawn, or overtaken by another ask


@dataclass
class Board:
    """The list as one machine knows it, and everything behind it."""

    term: int = 0
    revision: int = 0
    machine: str = ""
    at: str = ""
    text: str = STARTER
    threads: dict[str, Thread] = field(default_factory=dict)
    asks: dict[str, Ask] = field(default_factory=dict)
    aliases: dict[str, str] = field(default_factory=dict)
    applied: dict[str, str] = field(default_factory=dict)
    # Headings that may be another thread's new name: (new id, old id).
    unclear: list[list[str]] = field(default_factory=list)
    # Cards of threads that were taken up again before they could be filed.
    due: list[dict[str, str]] = field(default_factory=list)
    # Changes about a thread or a question that has not arrived here yet.
    later: list[dict[str, object]] = field(default_factory=list)

    def open_threads(self) -> list[Thread]:
        """In the order of the list."""
        held = {key(t.title): t for t in self.threads.values() if t.status == "open"}
        order = worklist.titles(self.lines())
        return [held[key(title)] for title in order if key(title) in held]

    def lines(self) -> list[str]:
        return worklist.split(self.text)

    def waiting(self) -> list[Ask]:
        """The asks that hold a thread, the oldest first."""
        return sorted(
            (
                a
                for a in self.asks.values()
                if not (a.closed or a.taken) and answer_of(a) is None
            ),
            key=lambda a: (a.asked.at, a.id),
        )


def answer_of(ask: Ask) -> Entry | None:
    """The answer that counts. None while there is none, and while two
    different ones were given on machines that could not see each other's."""
    if not ask.answers:
        return None
    last = ask.answers[-1]
    same = all(one.text == last.text for one in ask.answers)
    return last if same or last.saw >= len(ask.answers) - 1 else None


_T = TypeVar("_T")


def _fill(kind: type[_T], row: object) -> _T:
    """A stored object, field by field: what is missing or of another type
    keeps its default (a later brainkit may have written it)."""
    made = kind()
    if not isinstance(row, Mapping):
        return made
    for spec in dataclasses.fields(made):  # type: ignore[arg-type]
        value, held = row.get(spec.name), getattr(made, spec.name)
        if isinstance(value, bool) or value is None:
            continue
        if isinstance(held, (str, int)) and isinstance(value, type(held)):
            setattr(made, spec.name, value)
        elif spec.name in ("was", "card", "sessions") and isinstance(value, list):
            setattr(made, spec.name, [str(x) for x in value])
        elif spec.name in ("entries", "answers") and isinstance(value, list):
            setattr(made, spec.name, [_fill(Entry, x) for x in value])
        elif spec.name in ("finished", "asked", "taken", "closed"):
            setattr(made, spec.name, _fill(Entry, value))
        elif spec.name == "unclear" and isinstance(value, list):
            made.unclear = [  # type: ignore[attr-defined]
                [str(x) for x in pair] for pair in value if isinstance(pair, list)
            ]
        elif spec.name == "later" and isinstance(value, list):
            made.later = [dict(x) for x in value if isinstance(x, dict)]  # type: ignore[attr-defined]
        elif spec.name == "due" and isinstance(value, list):
            made.due = [  # type: ignore[attr-defined]
                {str(k): str(v) for k, v in x.items()}
                for x in value
                if isinstance(x, dict)
            ]
        elif spec.name in ("aliases", "applied") and isinstance(value, dict):
            setattr(made, spec.name, {str(k): str(v) for k, v in value.items()})
        elif spec.name in ("threads", "asks") and isinstance(value, dict):
            inner: type[Thread] | type[Ask] = Thread if spec.name == "threads" else Ask
            setattr(
                made, spec.name, {str(k): _fill(inner, v) for k, v in value.items()}
            )
    return made


@dataclass(frozen=True)
class Change:
    """One line of a machine's log."""

    op: str
    at: str
    machine: str
    by: str
    row: Mapping[str, object]

    def text(self, name: str) -> str:
        value = self.row.get(name)
        return value if isinstance(value, str) else ""

    def number(self, name: str) -> int:
        value = self.row.get(name)
        return value if isinstance(value, int) else 0

    def entry(self, kind: str, text: str, at: str) -> Entry:
        return Entry(
            kind=kind,
            text=text,
            at=at,
            by=self.by,
            machine=self.machine,
            session=self.text("session"),
            cwd=self.text("cwd"),
            repo=self.text("repo"),
            head=self.text("head"),
        )


# --- taking changes in ---------------------------------------------------------


def _slug(title: str) -> str:
    plain = unicodedata.normalize("NFKD", title).encode("ascii", "ignore").decode()
    slug = re.sub(r"[^a-z0-9]+", "-", plain.lower()).strip("-")[:40].strip("-")
    return slug or "t-" + hashlib.sha1(title.encode("utf-8")).hexdigest()[:8]


def _by_id(board: Board, ref: str) -> Thread | None:
    seen: set[str] = set()
    while ref in board.aliases and ref not in seen:
        seen.add(ref)
        ref = board.aliases[ref]
    return board.threads.get(ref)


def titled(board: Board, title: str) -> Thread | None:
    """The thread with this heading, now or once; an open one first."""
    wanted = key(title)
    ranked = sorted(board.threads.values(), key=lambda t: t.status != "open")
    return next(
        (t for t in ranked if key(t.title) == wanted),
        next((t for t in ranked if wanted in map(key, t.was)), None),
    )


def find(board: Board, ref: str) -> Thread | None:
    """The thread ``ref`` names: its id, or its heading."""
    return _by_id(board, ref.strip()) or titled(board, ref)


class _NotYet(Exception):
    """A change about something this machine has not heard of. It was made on a
    machine that had, so it waits for that to arrive (a machine that took over
    by force can hear of the answer before the question)."""


def compose(board: Board, changes: Iterable[Change], now: str) -> Board:
    """``board`` with ``changes`` taken in. The same function on the writer,
    which publishes the result, and on the others, which only show it."""
    out = _fill(Board, dataclasses.asdict(board))
    waited, out.later = [_change(str(r.get("machine")), r) for r in out.later], []
    for change in sorted([*waited, *changes], key=lambda c: (c.at, c.machine)):
        handler = _HANDLERS.get(change.op)
        if handler is not None:
            try:
                # (A clock that runs ahead must not win every comparison to come.)
                handler(out, change, min(change.at, now))
                _met(out, change)
            except _NotYet:
                out.later.append({**change.row, "machine": change.machine})
            except Exception:
                # Not something this brainkit understands. It is passed over: one
                # line of a log must never stop the list for good. What was typed
                # is kept, whatever went wrong with it.
                typed = [x for x in _new_lines(change) if x.strip()]
                if typed:
                    out.text = worklist.join(worklist.add(out.lines(), INBOX, typed))
        out.applied[change.machine] = max(
            change.at, out.applied.get(change.machine, "")
        )
    return out


def _new_lines(change: Change) -> list[str]:
    rows = change.row.get("hunks")
    return [
        str(line)
        for hunk in (rows if isinstance(rows, list) else [])
        if isinstance(hunk, dict) and isinstance(hunk.get("new"), list)
        for line in hunk["new"]
    ]


def _change(machine: str, row: Mapping[str, object]) -> Change:
    by = OWNER if row.get("by") == OWNER else AGENT
    return Change(str(row.get("op")), str(row.get("at")), machine, by, row)


def _known(board: Board, change: Change) -> Thread:
    """The thread a change is about. Its heading decides where the id does not:
    the machine it was made on may have taken a new name for a new thread."""
    ref, name = change.text("thread"), change.text("name")
    thread = _by_id(board, ref)
    if name and (
        thread is None or key(name) not in map(key, [thread.title, *thread.was])
    ):
        thread = titled(board, name) or thread
    thread = thread or (titled(board, ref) if ref else None)
    if thread is None:
        raise _NotYet
    return thread


def _known_ask(board: Board, change: Change) -> Ask:
    ask = board.asks.get(change.text("ask"))
    if ask is None:
        raise _NotYet
    return ask


def _met(board: Board, change: Change) -> None:
    """Remember the session that worked on a thread."""
    asked = board.asks.get(change.text("ask") or change.text("id"))
    names = [change.text(name) for name in ("thread", "name", "title")]
    ref = asked.thread if asked else next(filter(None, names), "")
    thread, session = find(board, ref), change.text("session")
    if thread is not None and session:
        rest = [one for one in thread.sessions if one != session]
        thread.sessions = [*rest, session][-20:]


def _touch(thread: Thread, at: str) -> None:
    thread.touched_at = max(thread.touched_at, at)


def _log(thread: Thread, entry: Entry) -> None:
    same = (entry.kind, entry.text, entry.at, entry.machine)
    if same not in [(e.kind, e.text, e.at, e.machine) for e in thread.entries]:
        thread.entries.append(entry)
        thread.entries.sort(key=lambda e: e.at)
        if thread.status == "done":
            thread.filed = ""  # its record is filed again, with this in it


def _start(board: Board, title: str, change: Change, at: str) -> Thread:
    """The open thread of this heading: a new one, or one that was finished or
    dropped and is taken up again under its id."""
    held = next((t for t in board.threads.values() if key(t.title) == key(title)), None)
    if held is None:
        base = thread_id = _slug(title)
        n = 2
        while thread_id in board.threads or thread_id in board.aliases:
            thread_id, n = f"{base}-{n}", n + 1
        held = Thread(id=thread_id, title=title, by=change.by, opened_at=at)
        board.threads[thread_id] = held
    elif held.status != "open":
        _again(board, held, change, at)
    held.title = title
    _touch(held, at)
    return held


def _again(board: Board, thread: Thread, change: Change, at: str) -> None:
    """Open a thread that was finished or dropped. What it was then stays in
    its history, and a card that was not filed yet still will be."""
    end = thread.finished
    if end is not None and not thread.filed:
        board.due.append(_filing(board, thread))
    what = f"finished ({end.text or 'by the owner'})" if end else "dropped"
    lines = "; ".join(line.strip() for line in thread.card if line.strip())
    text = f"Taken up again after it was {what}."
    text += f" Its lines then: {lines}" if lines else ""
    _log(thread, change.entry("note", text, at))
    thread.status, thread.finished, thread.card, thread.filed = "open", None, [], ""


def _place(board: Board, thread: Thread, lines: Sequence[str]) -> None:
    board.text = worklist.join(worklist.add(board.lines(), thread.title, lines))


def _in_list(board: Board, change: Change, at: str) -> Thread:
    """The thread a change names, open in the list: one that was finished or
    dropped meanwhile is taken up again, because there is more to do."""
    thread = _known(board, change)
    if thread.status != "open":
        thread = _start(board, thread.title, change, at)
        _place(board, thread, [])
    _touch(thread, at)
    return thread


def _edit(board: Board, change: Change, at: str) -> None:
    """What the owner typed into the file."""
    rows = change.row.get("hunks")
    hunks = [
        worklist.hunk_from(row) for row in (rows if isinstance(rows, list) else [])
    ]
    before = board.lines()
    exact = worklist.digest(before) == change.text("base")
    if not exact:
        known = {
            key(title)
            for hunk in hunks
            for i, line in enumerate(hunk.old, hunk.at)
            if (title := worklist.heading_in(line, i))
        }
        hunks = [_renamed(board, before, hunk, known) for hunk in hunks]
    merged = worklist.merge(
        before, change.text("base"), hunks, f"{change.machine}, {at[5:10]}"
    )
    lines = merged.lines
    for title, typed in merged.homeless:
        # Typed into a thread that left the list meanwhile. A tick needs no
        # thread to come back for; anything else does.
        boxes = [worklist.box(line) for line in typed]
        thread = titled(board, title)
        if all(b is not None and b[0] for b in boxes) and thread is not None:
            text = "; ".join(b[1] for b in boxes if b is not None)
            _log(thread, change.entry("note", f"Ticked after it left: {text}", at))
            continue
        lines = worklist.add(lines, title or INBOX, typed)
    lines = worklist.joined(lines)
    board.text = worklist.join(lines)
    _reconcile(board, before, lines, change, at)
    for title, text in merged.nexts:
        thread = titled(board, title)
        if thread is not None and thread.status == "open":
            _next(board, thread, text, change, at)
        elif thread is not None:
            _log(thread, change.entry("next", text, at))


def _renamed(
    board: Board, lines: Sequence[str], hunk: worklist.Hunk, known: Collection[str]
) -> worklist.Hunk:
    """A hunk with the headings it knows by a former name under the present one.
    ``known`` are those the edit took out: one it puts in again was moved."""

    def now(title: str) -> str:
        if not title or worklist.section(lines, title) is not None:
            return title
        thread = titled(board, title)
        return thread.title if thread is not None else title

    def renamed(rows: Sequence[str]) -> tuple[str, ...]:
        titles = [worklist.heading_in(x, i) for i, x in enumerate(rows, hunk.at)]
        return tuple(
            f"## {now(title)}" if title and key(title) in known else line
            for title, line in zip(titles, rows, strict=True)
        )

    return dataclasses.replace(
        hunk,
        section=now(hunk.section),
        old=renamed(hunk.old),
        new=renamed(hunk.new),
    )


def _said(lines: Iterable[str]) -> set[str]:
    return {line.strip() for line in lines if line.strip()}


def _reconcile(
    board: Board,
    before: Sequence[str],
    after: Sequence[str],
    change: Change,
    at: str,
) -> None:
    """The threads after an edit of the text: which are new, gone, renamed."""
    had = {key(t.title): t for t in board.threads.values() if t.status == "open"}
    was, now = worklist.titles(before), worklist.titles(after)
    gone = [title for title in was if key(title) not in set(map(key, now))]
    fresh = [title for title in now if key(title) not in had]
    for title in list(fresh):
        old = _same_thread(had, was, now, gone, fresh, before, after, title)
        thread = had.get(key(old)) if old else None
        if thread is None or old is None:
            continue
        gone.remove(old)
        fresh.remove(title)
        thread.was = [*[x for x in thread.was if key(x) != key(title)], thread.title]
        thread.title = title
        _touch(thread, at)
        steps = [
            worklist.field_of(worklist.body(text, name), "next")
            for text, name in ((before, old), (after, title))
        ]
        if steps[0] != steps[1]:
            thread.next_by, thread.next_at = change.by, at
    pairs = list(zip(fresh, gone, strict=False))
    for title in gone:
        thread = had.get(key(title))
        if thread is not None:
            thread.status, thread.card = "dropped", worklist.remove(before, title)[1]
            _touch(thread, at)
    for title in fresh:
        thread = _start(board, title, change, at)
        if worklist.field_of(worklist.body(after, title), "next"):
            thread.next_by, thread.next_at = change.by, at
    for title, old in pairs:
        new_id, old_id = titled(board, title), had.get(key(old))
        if new_id is not None and old_id is not None:
            board.unclear.append([new_id.id, old_id.id])
    for title in now:
        thread = had.get(key(title))
        if thread is None or title in fresh:
            continue
        one, two = worklist.body(before, title), worklist.body(after, title)
        if _said(one) != _said(two):
            _touch(thread, at)
        if worklist.field_of(one, "next") != worklist.field_of(two, "next"):
            thread.next_by, thread.next_at = change.by, at


def _same_thread(
    had: Mapping[str, Thread],
    was: Sequence[str],
    now: Sequence[str],
    gone: Sequence[str],
    fresh: Sequence[str],
    before: Sequence[str],
    after: Sequence[str],
    title: str,
) -> str | None:
    """The thread that ``title`` is the new name of, by rule, or None: the one
    with the same lines under it, or the one whose heading is gone from the
    place where the new one stands. A heading that shares neither its words nor
    its lines with the other is not taken for it."""
    body = _said(worklist.body(after, title))
    alike = [old for old in gone if body and _said(worklist.body(before, old)) == body]
    if len(alike) == 1:
        return alike[0]

    def after_what(order: Sequence[str], name: str, new: Sequence[str]) -> str:
        """The heading before it that is in both texts."""
        above = [t for t in order[: order.index(name)] if t not in new]
        return key(above[-1]) if above else ""

    place = after_what(now, title, fresh)
    fits = []
    for old in gone:
        thread = had.get(key(old))
        names = [old, *(thread.was if thread is not None else [])]
        near = body & _said(worklist.body(before, old)) or any(
            _close(name, title) for name in names
        )
        if near and after_what(was, old, gone) == place:
            fits.append(old)
    return fits[0] if len(fits) == 1 else None


def _close(one: str, other: str) -> bool:
    a, b = key(one), key(other)
    return a in b or b in a or difflib.SequenceMatcher(None, a, b).ratio() >= 0.5


def _open(board: Board, change: Change, at: str) -> None:
    title = worklist.heading(f"## {' '.join(change.text('title').split())}")
    if not title or key(title) == INBOX:
        return
    held = titled(board, title)
    if held is not None and held.status == "open":
        _touch(held, at)
        thread = held
    else:
        thread = _start(board, held.title if held is not None else title, change, at)
        if worklist.section(board.lines(), thread.title) is None:
            _place(board, thread, [])
    if change.text("target") and not worklist.field_of(
        worklist.body(board.lines(), thread.title), "target"
    ):
        lines = board.lines()
        s = worklist.section(lines, thread.title)
        if s is not None:
            lines.insert(s.start + 1, f"target: {change.text('target')}")
            board.text = worklist.join(lines)
    if change.text("next"):
        _next(board, thread, change.text("next"), change, at)


def _add(board: Board, change: Change, at: str) -> None:
    text = change.text("text")
    if not change.text("thread"):
        board.text = worklist.join(worklist.add(board.lines(), INBOX, [f"- {text}"]))
        return
    thread = _in_list(board, change, at)
    held = [worklist.box(x) for x in worklist.body(board.lines(), thread.title)]
    if text not in [b[1] for b in held if b is not None]:
        _place(board, thread, [f"- [ ] {text}"])


def _tick(board: Board, change: Change, at: str) -> None:
    thread = _known(board, change)
    lines = worklist.tick(board.lines(), thread.title, change.text("text"))
    if lines is not None:
        board.text = worklist.join(lines)
        _touch(thread, at)
    elif thread.status != "open":
        text = f"Ticked after it left: {change.text('text')}"
        _log(thread, change.entry("note", text, at))


def _set_next(board: Board, change: Change, at: str) -> None:
    _next(board, _in_list(board, change, at), change.text("text"), change, at)


def _next(board: Board, thread: Thread, text: str, change: Change, at: str) -> None:
    """A next step. One that was set by somebody who saw the present one takes
    its place. Of two that were set apart, the owner's counts before an
    agent's, then the newest; the other is kept as a note."""
    steps = [
        step
        for step in map(worklist.next_of, worklist.body(board.lines(), thread.title))
        if step
    ]
    now = steps[0] if steps else ""
    if now == text:
        return
    if now and change.row.get("saw") != now:
        mine, theirs = change.by == OWNER, thread.next_by == OWNER
        if (theirs and not mine) or (mine == theirs and at < thread.next_at):
            _log(thread, change.entry("next", text, at))
            return
        lost = Entry("next", now, thread.next_at, thread.next_by)
        _log(thread, lost)
    for other in steps[1:]:  # (a second one goes with the first)
        _log(thread, Entry("next", other, thread.next_at, thread.next_by))
    board.text = worklist.join(worklist.set_next(board.lines(), thread.title, text))
    thread.next_by, thread.next_at = change.by, at
    _touch(thread, at)


def _note(board: Board, change: Change, at: str) -> None:
    thread, kind = _known(board, change), change.text("kind")
    if kind not in NOTE_KINDS:
        return
    _log(thread, change.entry(kind, change.text("text"), at))
    _touch(thread, at)


def _ask(board: Board, change: Change, at: str) -> None:
    thread = _in_list(board, change, at)
    if change.text("id") in board.asks:
        return
    board.asks[change.text("id")] = Ask(
        id=change.text("id"),
        thread=thread.id,
        text=change.text("text"),
        meanwhile=change.text("meanwhile"),
        covers=change.text("covers"),
        digest=change.text("digest"),
        asked=change.entry("ask", "", at),
    )
    old = board.asks.get(change.text("instead"))
    if old is not None and old.closed is None:
        old.closed = change.entry("closed", f"asked again as {change.text('id')}", at)


def _answer(board: Board, change: Change, at: str) -> None:
    ask = _known_ask(board, change)
    entry = change.entry("answer", change.text("text"), at)
    entry.saw = change.number("saw")
    thread = board.threads.get(ask.thread)
    if ask.taken or ask.closed:
        if thread is not None:
            _log(thread, entry)  # too late to decide anything; still said
        return
    held = answer_of(ask)
    if held is None or held.text != entry.text:
        ask.answers.append(entry)
    if thread is not None:
        _touch(thread, at)


def _take(board: Board, change: Change, at: str) -> None:
    ask = _known_ask(board, change)
    thread, said = board.threads.get(ask.thread), answer_of(ask)
    if ask.taken or ask.closed:
        if ask.taken and thread is not None and ask.taken.machine != change.machine:
            text = f"The answer to {ask.id} was used on two machines: {ask.text}"
            _log(thread, change.entry("note", text, at))
        return
    ask.taken = change.entry("taken", "", at)
    used = change.text("text") or (said.text if said is not None else "")
    if thread is not None and said is not None and said.text == used:
        text = f"{ask.text} -> {said.text}"
        _log(thread, dataclasses.replace(said, kind="answer", text=text))
    elif thread is not None:
        # (It was used where the other answer had not been heard of yet.)
        others = "; ".join(a.text for a in ask.answers if a.text != used)
        text = f"{ask.text} -> {used or '?'} was used; also answered: {others}"
        _log(thread, change.entry("note", text, at))


def _withdraw(board: Board, change: Change, at: str) -> None:
    ask = _known_ask(board, change)
    if not ask.closed:
        ask.closed = change.entry("closed", change.text("text"), at)


def _boxes_left(board: Board, thread: Thread) -> list[str]:
    boxes = [worklist.box(x) for x in worklist.body(board.lines(), thread.title)]
    return [b[1] for b in boxes if b is not None and not b[0]]


def _left(board: Board, thread: Thread) -> set[str]:
    body = worklist.body(board.lines(), thread.title)
    return {x.strip() for x in body if (b := worklist.box(x)) and not b[0]}


def _holding(board: Board, thread: Thread) -> list[Ask]:
    return [a for a in board.waiting() if a.thread == thread.id]


def _finish(board: Board, change: Change, at: str) -> None:
    thread = _known(board, change)
    if thread.status != "open":
        if change.text("text"):  # (what was checked is still worth knowing)
            _log(thread, change.entry("verified", change.text("text"), at))
        return
    if change.by == OWNER:
        for ask in _holding(board, thread):
            ask.closed = change.entry("closed", "the owner finished the thread", at)
    else:
        left = len(_boxes_left(board, thread)) + len(_holding(board, thread))
        saw, body = change.row.get("saw"), worklist.body(board.lines(), thread.title)
        if isinstance(saw, list):
            left += len(
                _said(body) - {str(line) for line in saw} - _left(board, thread)
            )
        if left:
            # Somebody added to it while the agent was finishing it.
            said = f"An agent said done ({change.text('text')}); {left} still open"
            _log(thread, change.entry("note", said, at))
            _touch(thread, at)
            return
    rest, thread.card = worklist.remove(board.lines(), thread.title)
    board.text = worklist.join(rest)
    thread.status = "done"
    thread.finished = change.entry("done", change.text("text"), at)
    thread.filed = ""
    _touch(thread, at)


def _rename(board: Board, change: Change, at: str) -> None:
    thread = _known(board, change)
    title = " ".join(change.text("title").split())
    other = titled(board, title)
    if not title or key(title) == INBOX:
        return
    if other is not None and other is not thread and other.status == "open":
        return
    board.text = worklist.join(worklist.retitle(board.lines(), thread.title, title))
    thread.was, thread.title = [*thread.was, thread.title], title
    _touch(thread, at)


def _same(board: Board, change: Change, at: str) -> None:
    """A heading that turned out to be an older thread under a new name."""
    new, old = _known(board, change), find(board, change.text("old"))
    if old is None:
        raise _NotYet
    if new is old or new.status != "open":
        return
    if old.status == "open" and worklist.section(board.lines(), old.title):
        return  # both stand in the list: they are two
    if old.status != "open":
        _again(board, old, change, at)
    was = [*old.was, old.title]
    kept = dataclasses.replace(
        old,
        title=new.title,
        was=[x for x in was if key(x) != key(new.title)],
        next_by=new.next_by,
        next_at=new.next_at,
        entries=sorted([*old.entries, *new.entries], key=lambda e: e.at),
    )
    _touch(kept, at)
    board.threads[old.id] = kept
    del board.threads[new.id]
    board.aliases[new.id] = old.id
    for ask in board.asks.values():
        if ask.thread == new.id:
            ask.thread = old.id
    board.unclear = [pair for pair in board.unclear if new.id not in pair]


_HANDLERS: dict[str, Callable[[Board, Change, str], None]] = {
    "edit": _edit,
    "open": _open,
    "add": _add,
    "tick": _tick,
    "next": _set_next,
    "note": _note,
    "ask": _ask,
    "answer": _answer,
    "take": _take,
    "withdraw": _withdraw,
    "done": _finish,
    "rename": _rename,
    "same": _same,
}


# --- files -------------------------------------------------------------------


def _stamp(after: str = "") -> str:
    """The time, later than ``after`` whatever the clock says: a machine's
    changes are taken in once, in the order they were made."""
    now = dt.datetime.now(dt.UTC)
    with contextlib.suppress(ValueError):
        now = max(now, dt.datetime.fromisoformat(after) + dt.timedelta(microseconds=1))
    return now.isoformat(timespec="microseconds")


def list_path(ws: Workspace) -> Path:
    return ws.root / DIRNAME / LIST_FILENAME


def overview_path(ws: Workspace) -> Path:
    return ws.root / DIRNAME / OVERVIEW_FILENAME


def _own(ws: Workspace, name: str) -> Path:
    return ws.local / DIRNAME / name


def _write(path: Path, text: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(f".{path.name}.tmp-{os.getpid()}")
    tmp.write_text(text, encoding="utf-8")
    os.replace(tmp, path)


def _read(path: Path) -> str | None:
    """A text file, None when it is not there. Raises for one that is there
    and cannot be read: it is not to be written over."""
    try:
        return path.read_text(encoding="utf-8-sig")
    except FileNotFoundError:
        return None
    except UnicodeDecodeError as e:
        raise WorkError(f"{path} is not a text file; it was left as it is") from e


@contextmanager
def _locked(ws: Workspace) -> Iterator[None]:
    # Imported here so the package still imports where fcntl does not exist.
    import fcntl

    path = ws.local / "locks" / "work.lock"
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("a") as handle:
        fcntl.flock(handle, fcntl.LOCK_EX)
        yield


def _json(path: Path) -> Mapping[str, object]:
    try:
        row = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError, RecursionError):
        return {}
    return row if isinstance(row, dict) else {}


def published(ws: Workspace) -> Board:
    """The last list any writer published, as far as this machine has heard:
    the later term, then the later revision. A copy is kept, so that a file
    that is lost or damaged never brings an older list back."""
    found = [*sorted((ws.root / STATE_DIRNAME).glob(f"*/{BOARD_PATTERN}"))]
    boards = [_fill(Board, _json(path)) for path in (*found, _own(ws, "last.json"))]
    best = max(boards, key=lambda b: (b.term, b.revision))
    return best if best.revision else Board()


def _rows(path: Path) -> list[tuple[str, dict[str, object]]]:
    """The changes in one log, each with its time. A line that was cut short
    is passed over: the next sync brings it whole."""
    out: list[tuple[str, dict[str, object]]] = []
    try:
        text = path.read_text(encoding="utf-8", errors="replace")
    except OSError:
        return out
    for line in text.split("\n"):
        try:
            row = json.loads(line)
            at = str(row["at"])
            dt.datetime.fromisoformat(at)
        except (ValueError, TypeError, KeyError, RecursionError):
            continue
        out.append((at, row))
    return out


def changes(ws: Workspace, board: Board) -> list[Change]:
    """What the machines wrote down and ``board`` has not taken in."""
    out: list[Change] = []
    for path in sorted((ws.root / STATE_DIRNAME).glob(f"*/{LOG_FILENAME}")):
        machine = path.parent.name
        since = board.applied.get(machine, "")
        for at, row in _rows(path):
            if at > since:
                out.append(_change(machine, row))
    return out


def _record(ws: Workspace, board: Board, rows: Sequence[Mapping[str, object]]) -> None:
    """Write changes down in this machine's log, before anything shows them."""
    if not rows:
        return
    path = ws.state / LOG_FILENAME
    path.parent.mkdir(parents=True, exist_ok=True)
    held = path.read_bytes() if path.is_file() else b""
    last = max((at for at, _row in _rows(path)), default="")
    last = max(last, board.applied.get(ws.machine, ""))
    text = "" if not held or held.endswith(b"\n") else "\n"
    for row in rows:
        last = _stamp(last)
        text += json.dumps({**row, "at": last}, ensure_ascii=False) + "\n"
    with path.open("a", encoding="utf-8") as handle:
        handle.write(text)
        handle.flush()
        os.fsync(handle.fileno())


def _forget_old_changes(ws: Workspace, board: Board) -> None:
    """Drop from this machine's log what a writer took in long ago. (Not at
    once: a machine that takes over may not have heard of it yet.)"""
    path = ws.state / LOG_FILENAME
    limit = min(_days_ago(LOG_DAYS), board.applied.get(ws.machine, ""))
    rows = _rows(path)
    kept = [row for at, row in rows if at > limit]
    if len(kept) < len(rows):
        _write(path, "".join(json.dumps(r, ensure_ascii=False) + "\n" for r in kept))


def _days_ago(days: int) -> str:
    then = dt.datetime.now(dt.UTC) - dt.timedelta(days=days)
    return then.isoformat(timespec="microseconds")


# --- the owner's file ----------------------------------------------------------


@dataclass
class View:
    """The list as :func:`refresh` left it."""

    board: Board
    said: list[str] = field(default_factory=list)  # what the owner should hear
    pending: int = 0  # changes the writer has not published yet


def _marked(text: str, mark: str) -> str:
    return (
        f"{worklist.join(worklist.split(text))}\n"
        f"<!-- brainkit list {mark}: says which version you typed into, leave it -->\n"
    )


def _unmarked(text: str) -> tuple[list[str], str]:
    """The typed lines, and the mark of the version they were typed into."""
    mark = ""
    out: list[str] = []
    for line in worklist.split(text):
        found = _MARK.match(line)
        if found:
            mark = found.group(1)
        else:
            out.append(line)
    return worklist.split("\n".join(out)), mark


@dataclass(frozen=True)
class _Version:
    """The list as it stood in the owner's file: every line, the ones among
    them that were instructions and have been carried out, and the text
    without those."""

    number: int
    mark: str
    raw: list[str]
    said: frozenset[int]
    lines: list[str]


def _versions(ws: Workspace) -> list[_Version]:
    """The texts of the list this machine showed, the newest first: under each
    mark the one it was written with, and what was typed into it since."""
    out = []
    for path in sorted(_own(ws, "versions").glob("*.json"), reverse=True):
        number, _, mark = path.stem.partition("-")
        row = _json(path)
        raw, text, said = row.get("raw"), row.get("text"), row.get("said")
        if isinstance(raw, str) and isinstance(text, str) and isinstance(said, list):
            done = frozenset(i for i in said if isinstance(i, int))
            lines = worklist.split(text)
            out.append(_Version(int(number), mark, worklist.split(raw), done, lines))
    return out


def _remember(ws: Workspace, mark: str, row: Mapping[str, object]) -> None:
    known = _versions(ws)
    number = known[0].number + 1 if known else 1
    folder = _own(ws, "versions")
    _write(folder / f"{number:010}-{mark}.json", json.dumps(row, ensure_ascii=False))
    for old in sorted(folder.glob("*.json"), reverse=True)[_VERSIONS:]:
        old.unlink(missing_ok=True)


def _typed_into(
    known: Sequence[_Version], lines: Sequence[str], mark: str
) -> tuple[_Version | None, bool]:
    """The version ``lines`` were typed into, and whether that is certain. None
    when brainkit never wrote this file.

    It is the last text under the mark the file carries. An earlier mark says
    that an editor held an old version; that may be another window, which never
    had the lines that were added since: then it is the version before those,
    and they stay. (Of two texts for one line the last save counts, and a save
    that only takes lines away takes them away.) The mark of a
    version that is not kept any more says only that: nothing is taken for
    deleted. A file without a mark was typed into what it is nearest to."""
    own = [v for v in known if mark and v.mark == mark]
    if own:
        here = _words(lines)
        saved, last = _said(lines), _said(own[0].raw)
        for old in reversed(own if own[0] is not known[0] else []):
            was, now = _words(old.raw), _words(own[0].raw)
            if was < now and not (now - was) & here and not saved <= last:
                return old, True
        return own[0], True
    nearest = min(known, key=lambda v: _distance(v.raw, lines), default=None)
    return nearest, not mark or nearest is None


def _words(lines: Iterable[str]) -> set[str]:
    """What stands in the lines, ticked or not."""
    boxes = [(worklist.box(line), line.strip()) for line in lines]
    return {box[1] if box is not None else line for box, line in boxes if line}


def _only_added(hunks: Sequence[worklist.Hunk]) -> list[worklist.Hunk]:
    """The hunks without what they take away, except a line that was ticked."""
    out = []
    for hunk in hunks:
        done = {b[1] for b in map(worklist.box, hunk.new) if b is not None and b[0]}
        old = [x for x in hunk.old if (b := worklist.box(x)) and b[1] in done]
        if hunk.new:
            out.append(dataclasses.replace(hunk, old=tuple(old)))
    return out


def _distance(old: Sequence[str], new: Sequence[str]) -> int:
    return sum(len(h.old) + len(h.new) for h in worklist.diff(old, new))


def _instructions(lines: Sequence[str]) -> dict[int, tuple[str, str]]:
    """The lines that can say something to brainkit, by number, each with the
    thread it is about (an answer names its question itself)."""
    out: dict[int, tuple[str, str]] = {}
    title = ""
    starts = {s.start: s.title for s in worklist.sections(lines)}
    for i, line in enumerate(lines):
        title = starts.get(i, title)
        if _ANSWER.match(line):
            out[i] = ("", line.strip())
        elif _DONE.match(line) or _WAS.match(line):
            out[i] = (key(title), line.strip())
    return out


def _spoken(
    lines: Sequence[str],
    board: Board,
    seen: Mapping[str, object],
    base: _Version | None = None,
) -> tuple[list[str], list[dict[str, object]], list[int]]:
    """The typed text without the lines that say something to brainkit, what
    they say, and which lines those are. One that names nothing known stays
    where it was typed. One that was carried out in the version this was typed
    into says nothing a second time. ``seen`` is how many answers to each
    question the owner had been shown."""
    over: set[int] = set()
    if base is not None and base.said:
        same = difflib.SequenceMatcher(None, base.raw, lines, autojunk=False)
        left = set(base.said)
        were, are = _instructions(base.raw), _instructions(lines)
        stood = {key(s.title) for s in worklist.sections(base.raw)}
        for a, b, size in same.get_matching_blocks():
            for k in range(size):
                about = are.get(b + k, ("", ""))[0]
                # (Under a heading that stood there too it is about another
                # thread; under a new one, about a thread with a new name.)
                if a + k in left and (
                    about not in stood or about == were.get(a + k, ("", ""))[0]
                ):
                    over.add(b + k)
                    left.discard(a + k)
        # (And in a section that was moved: the same words about the same thread.)
        for i in left:
            again = [j for j, said_of in are.items() if j not in over]
            over |= set([j for j in again if are[j] == were.get(i)][:1])
    out: list[str] = []
    said: list[dict[str, object]] = []
    taken: list[int] = []
    title, gap = "", False
    starts = {s.start: s.title for s in worklist.sections(lines) if s.title}
    heads = set(map(key, starts.values()))  # (one that still stands there is another)
    for i, line in enumerate(lines):
        title = starts.get(i, title)
        thread = "" if key(title) == INBOX else title
        answer, was = _ANSWER.match(line), _WAS.match(line)
        ask = board.asks.get(answer.group(1).lower()) if answer else None
        old = (titled(board, was[1]) or find(board, was[1])) if was else None
        row: dict[str, object] | None = None
        if answer and ask is not None:
            count = seen.get(ask.id)
            row = {"op": "answer", "ask": ask.id, "text": answer.group(2)}
            row["saw"] = count if isinstance(count, int) else 0
        elif was and thread and old is not None and key(old.title) not in heads:
            row = {"op": "same", "name": thread, "old": old.id}
        elif thread and _DONE.match(line):
            row = {"op": "done", "name": thread, "text": ""}
        if row is None and i not in over:
            if line.strip() or not gap:
                out.append(line)
            gap = False
            continue
        gap = bool(out) and not out[-1].strip()  # (not two blank lines for one)
        taken.append(i)
        if row is not None and i not in over:
            said.append({**row, "by": OWNER})
    # (Renames first: what else is said of a thread is said of the old one.)
    said.sort(key=lambda row: row["op"] != "same")
    return out, said, taken


def _take_in(ws: Workspace, view: View, typed: str) -> None:
    """Write down what the owner typed since brainkit last wrote the file."""
    lines, mark = _unmarked(typed)
    base, certain = _typed_into(_versions(ws), lines, mark)
    seen = _json(_own(ws, "seen.json"))
    text, said, taken = _spoken(lines, view.board, seen, base)
    # (A line can say something that was not known where it was typed: an answer
    # whose question came with a later sync. The writer hears it then.)
    if base is not None and lines == base.raw and not (said and ws.is_writer):
        return
    if not any(line.strip() for line in lines):
        if base is not None:
            view.said.append(f"{DIRNAME}/{LIST_FILENAME} was empty: it was put back.")
        return
    # (With each heading once, as the list has them: see worklist.joined.)
    # (A list of the owner's own can have a title; ours gives way to it.)
    top = STARTER.splitlines()[0] if text[0].startswith("# ") else ""
    before = worklist.joined(base.lines) if base is not None else [top]
    hunks = worklist.diff(before, worklist.joined(text))
    if not certain:
        hunks = _only_added(hunks)
    rows: list[dict[str, object]] = []
    if hunks:
        rows.append(
            {
                "op": "edit",
                "by": OWNER,
                "base": worklist.digest(before) if certain else "",
                "hunks": [hunk.to_json() for hunk in hunks],
            }
        )
    rows += said
    # What is typed next is typed into this text. That is noted before the log
    # is written, and done after it: :func:`_finish_save` completes it when
    # brainkit is stopped in between, and nothing is taken in twice.
    save = secrets.token_hex(8)
    rows = [{**row, "save": save} for row in rows]
    version = {"raw": worklist.join(lines), "text": worklist.join(text), "said": taken}
    note = {"save": save, "mark": mark, "rows": rows, **version}
    _write(_own(ws, "save.json"), json.dumps(note, ensure_ascii=False))
    _record(ws, view.board, rows)
    _finish_save(ws, view.board)


def _finish_save(ws: Workspace, board: Board) -> None:
    """Complete a save that was noted. One of which nothing is in the log yet
    is let go: the owner's file still holds it."""
    path = _own(ws, "save.json")
    note = _json(path)
    rows = note.get("rows")
    if note and isinstance(rows, list):
        log = _rows(ws.state / LOG_FILENAME)
        count = sum(row.get("save") == note.get("save") for _at, row in log)
        if count or not rows:
            _record(ws, board, rows[count:])  # (what a stop in mid write cut off)
            version = {name: note.get(name) for name in ("raw", "text", "said")}
            _remember(ws, str(note.get("mark") or ""), version)
    path.unlink(missing_ok=True)


def _settled(path: Path) -> str | None:
    """The file as it is once nobody is in the middle of writing it: some
    editors empty a file before they fill it again."""
    text = _read(path)
    for _ in range(4):
        try:
            age = time.time() - path.stat().st_mtime
        except FileNotFoundError:
            return None
        whole = text is not None and _MARK.search(text.rstrip().rpartition("\n")[2])
        if whole or not 0 <= age < 1:
            break
        time.sleep(0.3)
        text = _read(path)
    return text


def _aside(path: Path) -> Path:
    return path.with_name(f".{path.name}.brainkit")


def _recover(path: Path) -> None:
    """Put back the owner's file when brainkit was stopped in mid swap."""
    with contextlib.suppress(OSError):
        if _aside(path).exists() and not path.exists():
            os.rename(_aside(path), path)


def _put(ws: Workspace, text: str, seen: str | None) -> list[str] | None:
    """Show ``text`` as the list; None when it is shown. ``seen`` is the file
    as it was taken in. When the owner saved something since, their file stays
    or is given back here, to be taken in first: nothing is written over that
    was not read."""
    path = list_path(ws).resolve()  # (a list kept in another folder stays there)
    there = _read(path)
    if there != seen:
        return []
    if there is not None:
        lines, mark = _unmarked(there)
        known = _versions(ws)
        shown = bool(mark and known) and known[0].mark == mark
        if shown and lines == worklist.split(text):
            # As it is. (Once nobody typed for a while it gets a mark of its
            # own: another window may still hold what it was before.)
            typed = len(known) > 1 and known[1].mark == mark
            age = time.time() - path.stat().st_mtime
            if not (typed and age > _QUIET_SECONDS):
                return None
    mark = secrets.token_hex(4)
    _remember(ws, mark, {"raw": text, "text": text, "said": []})
    path.parent.mkdir(parents=True, exist_ok=True)
    fresh = path.with_name(f".{path.name}.tmp-{os.getpid()}")
    fresh.write_text(_marked(text, mark), encoding="utf-8")
    # The file steps aside, whatever it is by now, and the new one takes its
    # place only if nobody else did.
    held = None
    if there is not None:
        with contextlib.suppress(FileNotFoundError):
            os.rename(path, _aside(path))
            held = _read(_aside(path))
            shutil.move(_aside(path), _kept(ws, LIST_FILENAME))
    late = [held] if held is not None and held != seen else []
    try:
        os.link(fresh, path)
        fresh.unlink()
    except FileExistsError:
        fresh.unlink()
        return late
    except OSError:  # (a disk that knows no second names)
        os.rename(fresh, path)
    return late or None


def _kept(ws: Workspace, name: str) -> Path:
    """Where a replaced file is kept; the oldest ones make room."""
    folder = _own(ws, "kept")
    folder.mkdir(parents=True, exist_ok=True)
    for old in sorted(folder.glob("*.md"))[: -_KEPT + 1]:
        old.unlink(missing_ok=True)
    stamp = dt.datetime.now(dt.UTC).strftime("%Y%m%dT%H%M%S%f")
    return folder / f"{stamp}-{name}"


def _put_overview(ws: Workspace, view: View) -> None:
    path = overview_path(ws)
    there, last = _read(path), _read(_own(ws, OVERVIEW_FILENAME))
    if there is not None and there.strip() and there != last:
        kept = _kept(ws, OVERVIEW_FILENAME)
        _write(kept, there)
        view.said.append(
            f"{DIRNAME}/{OVERVIEW_FILENAME} was edited by hand. It is generated, so "
            f"the edit is not in the list; it is kept in {kept.relative_to(ws.root)}. "
            f"Type in {DIRNAME}/{LIST_FILENAME} instead."
        )
    text = "\n".join([*overview(ws, view), "", "<!-- brainkit overview -->"]) + "\n"
    if last != text:
        _write(_own(ws, OVERVIEW_FILENAME), text)
    if there != text:
        _write(path, text)
    # How many answers to each question the owner has been shown by now.
    seen = {a.id: len(a.answers) for a in view.board.asks.values() if a.answers}
    if _json(_own(ws, "seen.json")) != seen:
        _write(_own(ws, "seen.json"), json.dumps(seen) + "\n")


def _not_in_public(ws: Workspace) -> None:
    """Refuse to write the list into an output that anyone can read."""
    with contextlib.suppress(workspace.ConfigError, targets.TargetError):
        for target in targets.load(ws):
            if target.audience != "public" or target.root is None:
                continue
            root = target.root.resolve()
            root = root.parent if target.single_file else root
            for path in (list_path(ws).resolve(), overview_path(ws).resolve()):
                if not path.is_relative_to(root):
                    continue
                # (Around the whole workspace, its .gitignore keeps the list out.)
                around = ws.root.resolve().is_relative_to(root)
                inside = path.relative_to(root).as_posix()
                if not around or path == root or targets._in_scope(target, inside):
                    raise WorkError(
                        f"{path} is in the public output {target.name!r}, and the "
                        "work list is private: it is not written there"
                    )


# --- bringing it together -------------------------------------------------------

Make = Callable[[Board], Sequence[Mapping[str, object]]]


def refresh(ws: Workspace, make: Make | None = None) -> View:
    """Take in what was typed here and what arrived, publish it when this
    machine is the writer, and show the result. ``make`` is asked, with the
    list as it is now, for the changes a command makes; it raises
    :class:`WorkError` when they cannot be made."""
    _not_in_public(ws)
    with _locked(ws):
        workspace.write_ignore(ws.root, ws.bundle.name, ws.nested())
        path = list_path(ws)
        _recover(path.resolve())
        last = published(ws)
        _finish_save(ws, last)
        view = View(_now_as(ws, last))
        late: list[str] | None = []
        refused: WorkError | None = None
        for _ in range(5):
            seen = _settled(path)
            for typed in [*(late or []), *([] if seen is None else [seen])]:
                _take_in(ws, view, typed)
                view.board = _now_as(ws, last)
            if make is not None:
                try:
                    _record(ws, view.board, make(view.board))
                except WorkError as e:
                    refused = e  # (what was typed is still taken in and shown)
                make, view.board = None, _now_as(ws, last)
            last = _publish(ws, last, view)
            late = _put(ws, view.board.text, seen)
            if late is None:
                break
        for typed in late or []:  # (somebody saves again and again: shown next time)
            _take_in(ws, view, typed)
        view.pending = len(changes(ws, last))
        _put_overview(ws, view)
        if refused is not None:
            raise refused
        return view


def _now_as(ws: Workspace, last: Board) -> Board:
    return compose(last, changes(ws, last), _stamp())


def _publish(ws: Workspace, last: Board, view: View) -> Board:
    """On the writer: file what was finished, and publish the list when it is
    not what was published last. Returns the last published list."""
    board = view.board
    with workspace.writing(ws) as writer:
        if writer:
            term = workspace.load(ws.root).term
            _ask_about_names(ws, board)
            _file(ws, view)
            _clear(board)
            changed = dataclasses.replace(board, **_ISSUE) != dataclasses.replace(
                last, **_ISSUE
            )
            if changed or last.term != term or last.machine != ws.machine:
                board.term, board.machine, board.at = term, ws.machine, _stamp()
                board.revision = max(last.revision + 1, int(time.time() * 1000))
                # (What it is, for whoever captures a copy: see brainkit.privacy.)
                held = {"what": "<!-- brainkit list -->", **dataclasses.asdict(board)}
                text = json.dumps(held, ensure_ascii=False)
                path = ws.state / BOARD_PATTERN.replace("*", str(board.revision))
                _write(path, text + "\n")
                for old in ws.state.glob(BOARD_PATTERN):
                    if old != path:
                        old.unlink(missing_ok=True)
                last = _fill(Board, json.loads(text))
            _forget_old_changes(ws, last)
        elif last.revision:
            _forget_old_changes(ws, last)
    if last.revision and _json(_own(ws, "last.json")).get("revision") != last.revision:
        text = json.dumps(dataclasses.asdict(last), ensure_ascii=False)
        _write(_own(ws, "last.json"), text + "\n")
    return last


_ISSUE: dict[str, Any] = {"term": 0, "revision": 0, "machine": "", "at": ""}


def _ask_about_names(ws: Workspace, board: Board) -> None:
    """Put the renames that no rule can settle to the owner."""
    for new_id, old_id, *_ in board.unclear:
        new, old = board.threads.get(new_id), board.threads.get(old_id)
        if new is None or old is None:
            continue
        questions.add(
            ws,
            kind="thread",
            subject=f"{new_id} {old_id} {new.opened_at}",
            text=f"In the work list, is '{new.title}' the thread that was '{old.title}'?",
            default=f"'{new.title}' is a new thread and '{old.title}' is off the list",
            answers={"same": ["work", "same", new_id, old_id], "new": []},
        )
    board.unclear = []


def _clear(board: Board) -> None:
    """Let go of what left the list a while ago: a finished thread that was
    filed (its record stays), and one that was dropped."""
    limit = _days_ago(SHOWN_DAYS)
    for thread in list(board.threads.values()):
        over = thread.status == "dropped" or (thread.status == "done" and thread.filed)
        if over and thread.touched_at < limit:
            del board.threads[thread.id]
            for ask in [a for a in board.asks.values() if a.thread == thread.id]:
                del board.asks[ask.id]
    board.aliases = {k: v for k, v in board.aliases.items() if v in board.threads}
    # What was said about something that never arrived ends up in the inbox.
    late = _days_ago(LOG_DAYS)
    lost = [_change("", row) for row in board.later if str(row.get("at")) < late]
    board.later = [row for row in board.later if str(row.get("at")) >= late]
    lines = [f"- {c.text('thread') or c.text('ask')}: {c.text('text')}" for c in lost]
    if lines:
        board.text = worklist.join(worklist.add(board.lines(), INBOX, lines))


# --- finished threads -------------------------------------------------------------


def record_name(thread: Thread) -> str:
    """What a thread's record is filed under. Finished again, it is a new
    revision of that record, which holds the whole history."""
    return f"{thread.id} {thread.opened_at[:10]}"


def _filing(board: Board, thread: Thread) -> dict[str, str]:
    end = thread.finished or Entry()
    text = card(board, thread)
    return {
        "name": record_name(thread),
        "title": thread.title,
        "at": end.at,
        "text": text,
    }


def _file(ws: Workspace, view: View) -> None:
    """File the card of each finished thread as a private record. Filing the
    same card again changes nothing; one that fails is tried at the next
    round, and the overview says so meanwhile."""
    board = view.board
    board.due = [one for one in board.due if not _capture(ws, view, one)]
    for thread in board.threads.values():
        ready = thread.status == "done" and not thread.filed
        if ready and _capture(ws, view, _filing(board, thread)):
            thread.filed = bronze.record_slug(CHANNEL, record_name(thread))


def _capture(ws: Workspace, view: View, one: Mapping[str, str]) -> bool:
    """File one card; whether there is nothing left to do about it."""
    if bronze.record_slug(CHANNEL, one.get("name", "")) in hidden(ws.bundle):
        view.said.append(
            f"'{one.get('title')}' was not filed: the owner had its record forgotten."
        )
        return True
    try:
        bronze.capture(
            ws,
            one["text"].encode("utf-8"),
            channel=CHANNEL,
            external_id=one["name"],
            filename="thread.md",
            title=one["title"],
            occurred=one["at"],
            sensitivity="private",
            scope_reason="finished work: private by default",
        )
    except (OSError, ValueError, KeyError) as e:
        view.said.append(f"'{one.get('title')}' could not be filed yet: {e}")
        return False
    return True


def card(board: Board, thread: Thread) -> str:
    """Everything about a finished thread, as its record."""
    end = thread.finished or Entry()
    lines = [
        f"# {thread.title}",
        "",
        f"Work thread, opened {thread.opened_at[:10]} by {_who(thread.by)}, "
        f"finished {end.at[:10]} by {_who(end.by)} on {end.machine}.",
    ]
    if end.text:
        lines.append(f"Checked: {end.text}{_at_commit(end)}")
    if thread.was:
        lines.append(f"Earlier headings: {'; '.join(thread.was)}")
    if thread.entries:
        lines += ["", "## Along the way", ""]
        lines += [_told(entry) for entry in thread.entries]
    asks = [a for a in board.asks.values() if a.thread == thread.id]
    if asks:
        lines += ["", "## Questions", ""]
    for ask in sorted(asks, key=lambda a: a.asked.at):
        lines.append(f"- {ask.asked.at[:10]} {ask.text}")
        lines += [f"  {a.at[:10]} answer: {a.text}" for a in ask.answers]
        if ask.closed:
            lines.append(f"  {ask.closed.at[:10]} closed: {ask.closed.text}")
    if thread.card:
        lines += ["", "## Its lines when it was finished", "", *thread.card]
    if thread.sessions:
        lines += ["", f"Sessions: {', '.join(thread.sessions)}"]
    return "\n".join(lines) + "\n"


def _told(entry: Entry) -> str:
    name = {**NOTE_KINDS, "next": "Next step set aside", "answer": "Answered"}
    return (
        f"- {entry.at[:10]} {name.get(entry.kind, entry.kind)}: {entry.text}"
        f"{_at_commit(entry)}"
    )


def _at_commit(entry: Entry) -> str:
    return f" (at {entry.repo or 'workspace'} {entry.head[:8]})" if entry.head else ""


def _who(by: str) -> str:
    return "the owner" if by == OWNER else "an agent"


# --- what is shown -----------------------------------------------------------------

_FULL = 5  # threads the overview shows in full; the others are only named


def _age(at: str) -> str:
    try:
        days = (dt.datetime.now(dt.UTC) - dt.datetime.fromisoformat(at)).days
    except (ValueError, TypeError):
        return ""
    return "today" if days < 1 else f"{days} day{'' if days == 1 else 's'} ago"


def stale(thread: Thread) -> bool:
    return thread.touched_at < _days_ago(STALE_DAYS)


def _moved(ws: Workspace, thread: Thread) -> str:
    """How far the repository a thread was last worked on in has moved since,
    when it is on this machine."""
    last = next((e for e in reversed(thread.entries) if e.repo and e.head), None)
    path = ws.repos().get(last.repo) if last is not None else None
    if last is None or path is None:
        return ""
    try:
        asked = ["git", "-C", str(path), "rev-list", "--count", f"{last.head}..HEAD"]
        done = subprocess.run(
            asked, capture_output=True, text=True, timeout=1, check=False
        )
    except (OSError, subprocess.SubprocessError):
        return ""
    count = done.stdout.strip()
    if done.returncode != 0 or count in ("", "0"):
        return ""
    return f"{last.repo} moved {count} commit(s) since {last.head[:8]}"


def _ask_lines(board: Board, ask: Ask) -> list[str]:
    thread = board.threads.get(ask.thread)
    where = thread.title if thread is not None else ask.thread
    lines = [f"- {ask.id} · {where} · asked {_age(ask.asked.at)}", f"  {ask.text}"]
    if ask.meanwhile:
        lines.append(f"  Until answered: {ask.meanwhile}")
    if ask.answers:
        lines.append("  Two different answers were given; say which one counts:")
        lines += [f"  · {a.machine}, {a.at[5:10]}: {a.text}" for a in ask.answers]
    lines.append(f"  To answer, type in {LIST_FILENAME}:  answer {ask.id}: ...")
    return lines


def _thread_lines(
    ws: Workspace, board: Board, thread: Thread, plans: Collection[str]
) -> list[str]:
    body = worklist.body(board.lines(), thread.title)
    head = [
        f"- {thread.title} [{thread.id}]",
        f"last touched {_age(thread.touched_at)}",
    ]
    if stale(thread):
        head.append("STALE")
    moved = _moved(ws, thread)
    if moved:
        head.append(moved)
    if thread.by != OWNER:
        head.append("opened by an agent")
    lines = [" · ".join(head)]
    step = worklist.field_of(body, "next")
    if step:
        by = "you" if thread.next_by == OWNER else "an agent"
        lines.append(f"  Next ({by}, {thread.next_at[5:10]}): {step}")
    latest: dict[str, Entry] = {e.kind: e for e in thread.entries}
    for kind, name in NOTE_KINDS.items():
        if kind in latest:
            entry = latest[kind]
            lines.append(f"  {name} {entry.at[5:10]}: {entry.text}{_at_commit(entry)}")
    for ask in board.asks.values():
        said = answer_of(ask)
        if ask.thread == thread.id and said and not ask.taken and not ask.closed:
            lines.append(f"  Answered {said.at[5:10]}, not acted on yet: {said.text}")
    boxes = [b for b in map(worklist.box, body) if b is not None]
    facts = []
    if boxes:
        facts.append(f"{sum(not b[0] for b in boxes)} of {len(boxes)} lines open")
    if thread.sessions:
        count = len(thread.sessions)
        facts.append(f"{count} session(s), last {thread.sessions[-1][:8]}")
    target = worklist.field_of(body, "target")
    if target:
        facts.append(_target_line(ws, target, plans))
    if facts:
        lines.append(f"  {' · '.join(facts)}")
    return lines


def _target_line(ws: Workspace, name: str, plans: Collection[str]) -> str:
    """What is on file about the output a thread is for."""
    if name not in ws.table("targets"):
        return f"target {name}: not set up here"
    # (Outputs are kept by the writer: it is its record that is asked.)
    kept = ws.root / STATE_DIRNAME / ws.writer / "targets" / f"{name}.json"
    plan = str(_json(kept).get("plan_job") or "")
    if plan in plans:
        return f"target {name}, a plan waits for you ({plan})"
    return f"target {name}"


def _elsewhere(ws: Workspace, plans: Collection[str]) -> list[str]:
    """What else waits for the owner in this brain: named, not repeated."""
    lines = []
    asked = len(questions.waiting(ws))
    if asked:
        lines.append(f"- {asked} question(s) from the brain: ask an agent for them")
    if plans:
        lines.append(f"- {len(plans)} drafted update(s) to approve: {', '.join(plans)}")
    failing = [
        str(row["name"])
        for row in jobs.status(ws)
        if row["enabled"] and row["eligible"] and jobs._count(row["failures"]) >= 3
    ]
    if failing:
        lines.append(f"- job(s) that keep failing here: {', '.join(failing)}")
    return lines


def _plans(ws: Workspace) -> list[str]:
    """The drafted updates that wait for the owner."""
    retired = workspace.RETIRED_JOB_KINDS
    runs = agentjob.runs(ws)
    return [j.id for j in runs if j.status == "proposed" and j.kind not in retired]


def overview(ws: Workspace, view: View) -> list[str]:
    """The overview: what waits for the owner, what is open and where it
    stands, what was finished lately. Every status with its age."""
    board = view.board
    threads = board.open_threads()
    plans = _plans(ws)
    asks, more = board.waiting(), _elsewhere(ws, plans)
    lines = [
        f"# {ws.name}: work",
        "",
        f"Generated: do not edit. Your list is {DIRNAME}/{LIST_FILENAME}, next to this.",
        "If this and a repository disagree, trust the repository and say so.",
    ]
    if not ws.is_writer:
        lines.append(_writer_line(ws, view))
    lines += [f"NOTE: {text}" for text in view.said]
    lines += ["", f"## Waiting on you ({len(asks) + len(more)})", ""]
    for ask in asks[: questions.AT_ONCE]:
        lines += _ask_lines(board, ask)
    if len(asks) > questions.AT_ONCE:
        lines.append(f"- {len(asks) - questions.AT_ONCE} more question(s) after these")
    lines += more or ([] if asks else ["Nothing."])
    lines += ["", f"## Open ({len(threads)})", ""]
    ranked = sorted(threads, key=lambda t: t.touched_at, reverse=True)
    for thread in ranked[:_FULL]:
        lines += _thread_lines(ws, board, thread, plans)
    if ranked[_FULL:]:
        rest = "; ".join(f"{t.title} ({_age(t.touched_at)})" for t in ranked[_FULL:])
        lines.append(f"- {len(ranked) - _FULL} more, untouched for longer: {rest}")
    loose = [x for x in worklist.body(board.lines(), INBOX) if x.strip()]
    if loose:
        lines.append(f"- inbox: {len(loose)} loose line(s)")
    if not (threads or loose):
        lines.append("Nothing.")
    done = sorted(
        (t for t in board.threads.values() if t.status == "done" and t.finished),
        key=lambda t: t.touched_at,
        reverse=True,
    )
    if done:
        lines += ["", f"## Finished in the last {SHOWN_DAYS} days ({len(done)})", ""]
    for thread in done[:_FULL]:
        end = thread.finished or Entry()
        by = "you" if end.by == OWNER else "an agent"
        checked = f" · checked: {end.text}" if end.text else ""
        filed = "" if thread.filed else " · being filed"
        lines.append(f"- {thread.title} · {end.at[5:10]} by {by}{checked}{filed}")
    if done:
        lines.append("  To take one up again, type its heading in the list.")
    return lines


def _writer_line(ws: Workspace, view: View) -> str:
    """On a mirror: whose list this is, how old it is, and what is not in it."""
    board = view.board
    if not board.revision:
        text = f"{ws.writer} writes the list and has not published one yet"
        there = sync.read_card(ws.root / STATE_DIRNAME / ws.writer / sync.CARD_FILENAME)
        if there is not None and there.version != __version__:
            text += f" (it runs brainkit {there.version}, this machine {__version__})"
    else:
        text = f"The list as {board.machine} published it {board.at[:16]} UTC"
    if view.pending:
        text += f"; {view.pending} change(s) are on their way to it"
    return text + "."


def line(ws: Workspace) -> str:
    """The counts for the start of a session, or "" when there is no work.
    Never the words of a next step: an old one would be followed even where
    the code has moved on."""
    board = refresh(ws).board
    threads, asks = board.open_threads(), board.waiting()
    if not threads and not asks:
        return ""
    old = [t for t in threads if stale(t)]
    text = f"WORK: {len(threads)} open thread(s)"
    if old:
        oldest = min(t.touched_at for t in old)
        text += f" ({len(old)} stale, the oldest untouched since {oldest[:10]})"
    if asks:
        text += f", {len(asks)} question(s) of theirs wait for the owner"
    ready = [
        a
        for a in board.asks.values()
        if answer_of(a) is not None and not a.taken and not a.closed
    ]
    if ready:
        text += f", {len(ready)} answered and not acted on"
    return (
        f'{text}. Read `brainkit --workspace "{ws.name}" work` before you continue '
        "one. If it and a repository disagree, trust the repository and say so."
    )


def show(ws: Workspace, ref: str) -> str:
    """One thread with everything behind it, for whoever takes it up."""
    board = refresh(ws).board
    thread = _named(board, ref)
    lines = [f"# {thread.title} [{thread.id}] · {thread.status}", ""]
    lines += [x for x in worklist.body(board.lines(), thread.title) if x.strip()]
    if thread.status != "open":
        lines += thread.card
    plans = _plans(ws)
    lines += ["", *_thread_lines(ws, board, thread, plans)[:1]]
    target = worklist.field_of(worklist.body(board.lines(), thread.title), "target")
    if target in ws.table("targets"):
        as_writer = dataclasses.replace(ws, machine=ws.writer)
        behind = targets.pending(as_writer, targets.get(as_writer, target)).notes
        lines.append(
            f"  {_target_line(ws, target, plans)}: {len(behind)} note(s) behind"
        )
    if thread.entries:
        lines += ["", "## Along the way", "", *map(_told, thread.entries)]
    asks = [a for a in board.asks.values() if a.thread == thread.id]
    if asks:
        lines += ["", "## Questions", ""]
    for ask in sorted(asks, key=lambda a: a.asked.at):
        said = answer_of(ask)
        state = (
            f"closed: {ask.closed.text}"
            if ask.closed
            else f"used {ask.taken.at[:10]} on {ask.taken.machine}"
            if ask.taken
            else f"answered: act on it with `work take {ask.id}`"
            if said
            else "waits for the owner"
        )
        lines += [f"- {ask.id} · {ask.text} ({state})"]
        lines += [f"  {a.at[:10]} {a.machine}: {a.text}" for a in ask.answers]
    if thread.sessions:
        lines += ["", "Sessions (`session brief <id>`): " + ", ".join(thread.sessions)]
    if thread.filed:
        lines += ["", f"Filed as {thread.filed}"]
    return "\n".join(lines)


# --- what a command does --------------------------------------------------------------


def _named(board: Board, ref: str, *, open_only: bool = False) -> Thread:
    thread = find(board, ref)
    if thread is None:
        starts = [t for t in board.threads.values() if t.id.startswith(ref.casefold())]
        thread = starts[0] if ref and len(starts) == 1 else None
    if thread is None:
        known = ", ".join(t.id for t in board.open_threads()) or "none"
        raise WorkError(f"no thread {ref!r} (open: {known})")
    if open_only and thread.status != "open":
        raise WorkError(
            f"{thread.id} is {thread.status}: `work open` takes it up again first"
        )
    return thread


def _asked(board: Board, ref: str) -> Ask:
    ask = board.asks.get(ref.strip().lower())
    if ask is None:
        known = ", ".join(a.id for a in board.waiting()) or "none"
        raise WorkError(f"no question {ref!r} (waiting: {known})")
    return ask


def _line(text: str, what: str) -> str:
    """One line of the owner's file: a line break in it would be a second one."""
    text = " ".join(text.split())
    if not text:
        raise WorkError(f"{what} is empty")
    return text


def _about(thread: Thread) -> dict[str, object]:
    return {"thread": thread.id, "name": thread.title}


def _doing(ws: Workspace, by: str) -> dict[str, object]:
    """Who makes a change, and where: the session a harness says it runs in,
    the folder, and the commit its repository is at."""
    row: dict[str, object] = {"by": by, "cwd": str(Path.cwd())}
    session = next((os.environ[n] for n in _SESSION_ENV if os.environ.get(n)), "")
    if session:
        row["session"] = session
    here = sessions._in_workspace(ws, Path.cwd())
    if here is not None:
        row["repo"] = here.repo
        with contextlib.suppress(OSError):
            done = subprocess.run(
                ["git", "rev-parse", "HEAD"],
                capture_output=True,
                text=True,
                check=False,
            )
            if done.returncode == 0:
                row["head"] = done.stdout.strip()
    return row


def _heading(title: str) -> str:
    """A heading that reads back as it was given."""
    title = _line(title.strip().lstrip("#"), "the heading")
    if worklist.heading(f"## {title}") != title:
        raise WorkError(f"{title!r} cannot be a heading: it ends in ' #'")
    return title


def open_thread(
    ws: Workspace, title: str, *, step: str = "", target: str = "", by: str = AGENT
) -> Thread:
    title = _heading(title)
    if key(title) == INBOX:
        raise WorkError("'inbox' is where loose lines go; name the thread")
    row = {"op": "open", "next": " ".join(step.split()), "saw": ""}
    if target:
        row["target"] = _line(target, "the target")
    named: list[str] = []

    def make(board: Board) -> list[dict[str, object]]:
        # (One that is known can be named by its id too.)
        known = titled(board, title) or _by_id(board, title)
        named.append(known.title if known is not None else title)
        return [{**row, "title": named[0], **_doing(ws, by)}]

    board = refresh(ws, make).board
    thread = titled(board, named[0])
    if thread is None:
        raise WorkError(f"{title!r} could not be opened")
    return thread


def add(ws: Workspace, ref: str, text: str, *, by: str = AGENT) -> str:
    text = _line(text, "the line")

    def make(board: Board) -> list[dict[str, object]]:
        about = _about(_named(board, ref, open_only=True)) if ref else {}
        return [{"op": "add", **about, "text": text, **_doing(ws, by)}]

    refresh(ws, make)
    return text


def tick(ws: Workspace, ref: str, words: str, *, by: str = AGENT) -> str:
    found: list[str] = []

    def make(board: Board) -> list[dict[str, object]]:
        thread = _named(board, ref, open_only=True)
        left = _boxes_left(board, thread)
        exact = [x for x in left if key(x) == key(words)]
        found[:] = exact[:1] or [x for x in left if key(words) in key(x)]
        if len(found) != 1:
            what = "names several lines" if found else "is on no open line"
            raise WorkError(f"{words!r} {what} of {thread.id}: {'; '.join(left)}")
        return [{"op": "tick", **_about(thread), "text": found[0], **_doing(ws, by)}]

    refresh(ws, make)
    return found[0]


def set_next(ws: Workspace, ref: str, text: str, *, by: str = AGENT) -> str:
    text = _line(text, "the next step")

    def make(board: Board) -> list[dict[str, object]]:
        thread = _named(board, ref, open_only=True)
        saw = worklist.field_of(worklist.body(board.lines(), thread.title), "next")
        row = {"op": "next", **_about(thread), "text": text, "saw": saw}
        return [{**row, **_doing(ws, by)}]

    refresh(ws, make)
    return text


def note(
    ws: Workspace, ref: str, said: Sequence[tuple[str, str]], *, by: str = AGENT
) -> int:
    """What was decided, rejected or checked: ``(kind, text)`` each."""
    rows = [(kind, _line(text, kind)) for kind, text in said if text]
    if not rows:
        raise WorkError("nothing to note: say what was decided, rejected or checked")

    def make(board: Board) -> list[dict[str, object]]:
        thread, doing = _named(board, ref), _doing(ws, by)
        return [
            {"op": "note", **_about(thread), "kind": kind, "text": text, **doing}
            for kind, text in rows
        ]

    refresh(ws, make)
    return len(rows)


def _subject(ws: Workspace, path: Path) -> str:
    """The file an ask is about, named so that every machine can find it."""
    path = path.resolve()
    if not path.is_file():
        raise WorkError(f"{path} is not a file")
    here = sessions._in_workspace(ws, path)
    if here is None:
        raise WorkError(f"{path} is not in the workspace or one of its repositories")
    return f"{here.repo}:{here.rel}"


def _digest_of(ws: Workspace, covers: str) -> str:
    """The digest of the file an ask is about, as it is on this machine."""
    repo, _, rel = covers.partition(":")
    root = ws.repos().get(repo) if repo else ws.root
    if root is None:
        raise WorkError(
            f"{repo} is not on this machine, so it cannot be checked whether "
            f"{rel} is still what the owner was asked about"
        )
    try:
        return hashlib.sha256((root / rel).read_bytes()).hexdigest()
    except OSError:
        return "gone"


def ask(
    ws: Workspace,
    ref: str,
    text: str,
    *,
    meanwhile: str,
    covers: Path | None = None,
    instead: str = "",
) -> Ask:
    """Put a question that holds a thread. It is stored before it is shown."""
    text = _line(text, "the question")
    meanwhile = _line(meanwhile, "what happens until it is answered")
    ask_id = f"w-{secrets.token_hex(3)}"
    about = _subject(ws, covers) if covers is not None else ""

    def make(board: Board) -> list[dict[str, object]]:
        thread = _named(board, ref, open_only=True)
        row: dict[str, object] = {
            "op": "ask",
            "id": ask_id,
            **_about(thread),
            "text": text,
            "meanwhile": meanwhile,
        }
        if about:
            row |= {"covers": about, "digest": _digest_of(ws, about)}
        if instead:
            row["instead"] = _asked(board, instead).id
        return [{**row, **_doing(ws, AGENT)}]

    return refresh(ws, make).board.asks[ask_id]


def answer(ws: Workspace, ref: str, text: str) -> Ask:
    """Record the owner's answer, in their words."""
    text = _line(text, "the answer")

    def make(board: Board) -> list[dict[str, object]]:
        asked = _asked(board, ref)
        if asked.closed:
            raise WorkError(f"{asked.id} was closed: {asked.closed.text}")
        if asked.taken:
            raise WorkError(f"{asked.id} was answered and acted on already")
        shown = _json(_own(ws, "seen.json")).get(asked.id, 0)
        row = {"op": "answer", "ask": asked.id, "text": text, "saw": shown}
        return [{**row, **_doing(ws, OWNER)}]

    return _asked(refresh(ws, make).board, ref)


def take(ws: Workspace, ref: str) -> tuple[Ask, str]:
    """Use an answer, once. Refused when there is none, when it was used, and
    when the file it was about is not what it was when the owner was asked."""
    said: list[str] = []

    def make(board: Board) -> list[dict[str, object]]:
        asked = _asked(board, ref)
        given = answer_of(asked)
        if asked.closed:
            raise WorkError(f"{asked.id} was closed: {asked.closed.text}")
        if asked.taken:
            raise WorkError(
                f"the answer to {asked.id} was used on {asked.taken.at[:10]} on "
                f"{asked.taken.machine}; it counts once. Ask again"
            )
        if given is None:
            why = "has two different answers" if asked.answers else "is not answered"
            raise WorkError(f"{asked.id} {why} yet: {asked.meanwhile}")
        if asked.covers and _digest_of(ws, asked.covers) != asked.digest:
            raise WorkError(
                f"{asked.covers.lstrip(':')} changed since the owner was asked, so "
                f"the answer to {asked.id} does not cover it. Ask again, about what "
                f"it says now: work ask {asked.thread} ... --instead {asked.id}"
            )
        said.append(given.text)
        row = {"op": "take", "ask": asked.id, "text": given.text}
        return [{**row, **_doing(ws, AGENT)}]

    board = refresh(ws, make).board
    return _asked(board, ref), said[0]


def withdraw(ws: Workspace, ref: str, why: str) -> Ask:
    why = _line(why, "the reason")

    def make(board: Board) -> list[dict[str, object]]:
        asked = _asked(board, ref)
        return [{"op": "withdraw", "ask": asked.id, "text": why, **_doing(ws, AGENT)}]

    return _asked(refresh(ws, make).board, ref)


def finish(ws: Workspace, ref: str, checked: str = "", *, by: str = AGENT) -> Thread:
    """Finish a thread. An agent says what it checked, and leaves nothing
    open; the owner just says so."""
    checked = " ".join(checked.split())
    named: list[str] = []

    def make(board: Board) -> list[dict[str, object]]:
        thread = _named(board, ref, open_only=True)
        named.append(thread.id)
        if by != OWNER:
            if not checked:
                raise WorkError(
                    "say what you checked: --verified 'command -> result'. A thread "
                    "nobody checked is not finished"
                )
            held = _holding(board, thread)
            if held:
                raise WorkError(
                    f"{held[0].id} still waits for the owner: {held[0].text}"
                )
            left = _boxes_left(board, thread)
            if left:
                raise WorkError(f"still open in {thread.id}: {'; '.join(left)}")
        # (What stood in it when it was checked: more to do keeps it open.)
        saw = sorted(_said(worklist.body(board.lines(), thread.title)))
        row = {"op": "done", **_about(thread), "text": checked, "saw": saw}
        return [{**row, **_doing(ws, by)}]

    return _named(refresh(ws, make).board, named[0] if named else ref)


def rename(ws: Workspace, ref: str, title: str, *, by: str = AGENT) -> Thread:
    title = _heading(title)

    def make(board: Board) -> list[dict[str, object]]:
        thread, other = _named(board, ref, open_only=True), titled(board, title)
        if key(title) == INBOX or (
            other is not None and other is not thread and other.status == "open"
        ):
            raise WorkError(f"there is a {title!r} already")
        row = {"op": "rename", **_about(thread), "title": title}
        return [{**row, **_doing(ws, by)}]

    return _named(refresh(ws, make).board, title)


def same(ws: Workspace, new: str, old: str) -> Thread:
    """The owner says a new heading is an older thread, renamed."""

    def make(board: Board) -> list[dict[str, object]]:
        one, other = _named(board, new, open_only=True), _named(board, old)
        if one is other:
            return []
        if other.status == "open":
            raise WorkError(f"{one.title!r} and {other.title!r} are both in the list")
        row = {"op": "same", **_about(one), "old": other.id}
        return [{**row, **_doing(ws, OWNER)}]

    return _named(refresh(ws, make).board, old)
