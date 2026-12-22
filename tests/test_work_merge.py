"""Edits made apart, taken in in any order: a fuzz of ``work.compose`` alone.

Three machines type, tick, rename, delete and finish without hearing of each
other for a while; their logs then arrive in a random order. Every word is
unique, so what is missing at the end was lost.
"""

from __future__ import annotations

import dataclasses
import datetime as dt
import json
import random
import re

import pytest

from brainkit import work, worklist

MACHINES = ("hub", "alpha", "beta")
WORD = re.compile(r"word\d+")


class Table:
    """What each machine wrote down, has heard of, and shows."""

    def __init__(self, seed: int) -> None:
        self.rng = random.Random(seed)
        self.clock = dt.datetime(2026, 12, 1, tzinfo=dt.UTC)
        self.logs: dict[str, list[work.Change]] = {m: [] for m in MACHINES}
        self.heard = {m: dict.fromkeys(MACHINES, 0) for m in MACHINES}
        first = work.Board(revision=1)
        self.published = dict.fromkeys(MACHINES, first)
        self.count = 0
        self.said: set[str] = set()
        self.taken_back: set[str] = set()

    def word(self) -> str:
        self.count += 1
        return f"word{self.count}"

    def view(self, me: str) -> work.Board:
        board = self.published[me]
        known = [
            change
            for m in MACHINES
            for change in self.logs[m][: None if m == me else self.heard[me][m]]
            if change.at > board.applied.get(m, "")
        ]
        return work.compose(board, known, "9999")

    def log(self, me: str, op: str, by: str, **row: object) -> None:
        self.clock += dt.timedelta(minutes=1)
        self.said |= {*WORD.findall(json.dumps(row))}
        at = self.clock.isoformat(timespec="microseconds")
        self.logs[me].append(work._change(me, {"op": op, "by": by, "at": at, **row}))

    def sync(self, me: str) -> None:
        if me == "hub":
            board = self.view(me)
            board.revision += 1
            self.published[me] = board
            return
        self.heard["hub"][me] = len(self.logs[me])
        for m in MACHINES:
            self.heard[me][m] = (
                len(self.logs[m]) if m in ("hub", me) else self.heard["hub"][m]
            )
        self.published[me] = self.published["hub"]

    def owner(self, me: str) -> None:
        """A few changes to the file, saved at once."""
        rng, board = self.rng, self.view(me)
        before, lines = board.lines(), board.lines()
        for _ in range(rng.randint(1, 3)):
            spots = [i for i, x in enumerate(lines) if i > 7 and x.strip()]
            spots = [i for i in spots if worklist.heading(lines[i]) != "inbox"]
            what = rng.random()
            if what < 0.35 or not spots:
                mark = rng.choice(["- [ ] ", "- ", ""])
                lines.insert(rng.randint(8, len(lines)), mark + self.word())
            elif what < 0.5:
                heads = [i for i, x in enumerate(lines) if worklist.heading(x)]
                at = rng.choice(heads)
                lines[at:at] = [f"## {self.word()}", ""]
            elif what < 0.65:
                at = rng.choice(spots)
                lines[at] = lines[at].replace("- [ ]", "- [x]")
            elif what < 0.8:
                lines[rng.choice(spots)] += f" {self.word()}"
            elif what < 0.9:
                del lines[rng.choice(spots)]
            elif worklist.titles(lines):
                title = rng.choice(worklist.titles(lines))
                lines = worklist.set_next(lines, title, self.word())
        self.taken_back |= {*WORD.findall("\n".join(before))} - {
            *WORD.findall("\n".join(lines))
        }
        hunks = [
            json.loads(json.dumps(h.to_json())) for h in worklist.diff(before, lines)
        ]
        if hunks:
            base = worklist.digest(before)
            self.log(me, "edit", work.OWNER, base=base, hunks=hunks)

    def agent(self, me: str) -> None:
        board, what = self.view(me), self.rng.random()
        threads = board.open_threads()
        if what < 0.3 or not threads:
            self.log(me, "open", work.AGENT, title=self.word())
            return
        thread = self.rng.choice(threads)
        about = work._about(thread)
        step = worklist.field_of(worklist.body(board.lines(), thread.title), "next")
        if what < 0.55:
            self.log(me, "add", work.AGENT, **about, text=self.word())
        elif what < 0.7:
            self.taken_back |= {*WORD.findall(step)}
            self.log(me, "next", work.AGENT, **about, text=self.word(), saw=step)
        elif what < 0.8:
            self.log(me, "note", work.AGENT, **about, kind="decided", text=self.word())
        elif what < 0.9:
            self.log(me, "rename", work.AGENT, **about, title=self.word())
        elif not work._boxes_left(board, thread):
            self.log(me, "done", work.AGENT, **about, text=self.word())


@pytest.mark.parametrize("start", range(0, 1000, 100))
def test_nothing_is_lost_whatever_arrives_first(start: int) -> None:
    for seed in range(start, start + 100):
        table = Table(seed)
        for _ in range(table.rng.randint(5, 25)):
            act = table.rng.choice(
                [table.owner, table.owner, table.agent, table.sync, table.sync]
            )
            act(table.rng.choice(MACHINES))
        for me in ("alpha", "beta", "hub", "alpha", "beta") * 2:
            table.sync(me)
        board = table.published["hub"]
        assert {table.view(me).text for me in MACHINES} == {board.text}, seed
        assert not board.later, seed
        kept = {*WORD.findall(json.dumps(dataclasses.asdict(board)))}
        assert table.said - table.taken_back <= kept, seed
        boxes = [x for x in board.lines() if worklist.box(x)]
        assert len(boxes) == len(set(boxes)), seed
        heads = {worklist.key(t) for t in worklist.titles(board.lines())}
        assert heads == {worklist.key(t.title) for t in board.open_threads()}, seed
