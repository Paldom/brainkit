"""Adversarial schedules for the shared work list, followed by reduced failures.

The oracle knows what was typed and which lines the editor actually replaced.
It never uses the edit log, a merge, or a retained backup as evidence of delivery.
"""

from __future__ import annotations

import os
import random
from pathlib import Path
from types import ModuleType

import pytest
from test_machines import Trio

from brainkit import bronze, machines, work, worklist, wscli
from brainkit.workspace import Workspace


@pytest.fixture
def trio(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Trio:
    return Trio(tmp_path, monkeypatch)


def _sync(trio: Trio, *names: str) -> None:
    for name in names:
        result = wscli._job_sync(trio.be(name))
        assert result.status == "ok", (name, result.message)
        assert "work list was left as it is" not in result.message, result.message


def _rounds(trio: Trio, count: int = 3) -> None:
    for _ in range(count):
        _sync(trio, *trio.roots)


def _force(trio: Trio, new: str) -> None:
    assert machines.take_over(trio.be(new), force=True, yes=True).done
    _sync(trio, new)
    machines.settle(trio.be("hub"))
    assert not trio.be("hub").is_writer


def _read(ws: Workspace) -> str:
    return work.list_path(ws).read_text(encoding="utf-8")


def _save(ws: Workspace, text: str) -> None:
    work.list_path(ws).write_text(text, encoding="utf-8")


def _insert(text: str, line: str, heading: str = "inbox") -> str:
    return text.replace(f"## {heading}\n", f"## {heading}\n{line}\n", 1)


def _shown(ws: Workspace) -> str:
    return _read(ws).rpartition("\n<!-- brainkit list ")[0]


def _records(ws: Workspace) -> list[bronze.Item]:
    return [item for item in bronze.items(ws) if item.channel == work.CHANNEL]


class PowerCut(Exception):
    pass


def _crash(ws: Workspace, module: ModuleType, method: str, call: int) -> None:
    original = getattr(module, method)

    def interrupt(*args: object, **kwargs: object) -> object:
        nonlocal call
        call -= 1
        if call == 0:
            raise PowerCut
        return original(*args, **kwargs)

    with pytest.MonkeyPatch.context() as patch:
        patch.setattr(module, method, interrupt)
        with pytest.raises(PowerCut):
            work.refresh(ws)


def _snapshot(trio: Trio, writer: str) -> dict[str, tuple[bytes, bytes]]:
    return {
        name: (
            b"".join(
                path.read_bytes()
                for path in (root / "state" / writer).glob(work.BOARD_PATTERN)
            ),
            (root / "work" / "todo.md").read_bytes(),
        )
        for name, root in trio.roots.items()
    }


def _edit(
    ws: Workspace,
    rng: random.Random,
    op: str,
    step: int,
    live: set[str],
    removed: set[str],
) -> None:
    buffer = _read(ws)
    if op in ("agent", "stale"):
        sent = f"agent-{step:02}"
        work.add(ws, rng.choice(["Plans", ""]), sent)
        live.add(sent)
        if op == "agent":
            return
        # The editor still holds the old text, including its original mark.
    line = f"owner-{step:02}"
    visible = [s for s in buffer.splitlines() if s in live]
    if op in ("replace", "delete") and visible:
        old = rng.choice(visible)
        removed.add(old)
        live.remove(old)
        if op == "delete":
            _save(ws, buffer.replace(old + "\n", "", 1))
            return
        buffer = buffer.replace(old + "\n", line + "\n", 1)
    else:
        headings = [s[3:] for s in buffer.splitlines() if s.startswith("## ")]
        buffer = _insert(buffer, line, rng.choice(headings))
    _save(ws, buffer)
    live.add(line)


@pytest.mark.parametrize("seed", [7, 18, 33, 44])
def test_shared_work_list(trio: Trio, seed: int) -> None:
    rng = random.Random(seed)
    successor, offline = rng.sample(["alpha", "beta"], 2)
    writer = "hub"
    hub = trio.be(writer)
    ref = work.open_thread(hub, "Launch").id
    work.add(hub, ref, "Run checks")
    question = work.ask(hub, ref, "Ship?", meanwhile="Hold release")
    work.open_thread(hub, "Plans")
    _rounds(trio, 1)

    # One mirror keeps working locally across the entire change of writer.
    away = trio.be(offline)
    work.tick(away, ref, "Run checks")
    work.note(away, ref, [("verified", "Checks passed")])
    work.set_next(away, ref, "Tag build")
    peer = trio.be(successor)
    work.set_next(peer, ref, "Post release")
    work.answer(peer, question.id, "Ship it")
    assert work.take(peer, question.id)[1] == "Ship it"
    work.rename(peer, ref, "Delivery")

    live: set[str] = set()
    removed: set[str] = set()
    crashes = dict(
        zip(
            rng.sample(range(32), 3),
            [(os, "replace"), (work, "_write"), (work, "_put")],
            strict=True,
        )
    )
    for step in range(32):
        if step == 16:
            if seed % 2:
                trio.hand_over(writer, successor)
            else:
                _force(trio, successor)
            writer = successor
        if step % 4 == 0:
            _sync(trio, *rng.sample(["hub", successor], 2))
        name = writer if step in crashes else rng.choice(list(trio.roots))
        ws = trio.be(name)
        op = rng.choice(["insert", "replace", "delete", "stale", "agent", "sync"])
        if step in crashes:
            op = "insert"
        if op == "sync" and name != offline:
            _sync(trio, name)
            continue

        _edit(ws, rng, op, step, live, removed)
        if step in crashes:
            module, method = crashes[step]
            _crash(ws, module, method, 1 if method == "_put" else rng.randint(1, 3))
        work.refresh(ws)

    _rounds(trio)
    taker = trio.be(successor)
    with pytest.raises(work.WorkError):
        work.take(taker, question.id)
    work.finish(trio.be(rng.choice(list(trio.roots))), ref, "Smoke tested")
    _rounds(trio)
    published = work.published(trio.be(writer))
    for name in trio.roots:
        ws = trio.be(name)
        assert _shown(ws) == published.text, name
        board = work.published(ws)
        thread = board.threads[ref]
        assert thread.status == "done" and thread.title == "Delivery"
        assert "Launch" in thread.was
        assert "- [x] Run checks" in thread.card
        assert [e.text for e in thread.entries if e.kind == "verified"] == [
            "Checks passed"
        ]
        ask = board.asks[question.id]
        assert ask.text == "Ship?" and ask.meanwhile == "Hold release"
        assert [a.text for a in ask.answers] == ["Ship it"]
        assert ask.taken is not None and ask.taken.machine == successor
        (record,) = _records(ws)
        assert record.latest.sensitivity == "private"
        assert record.latest.external_id == work.record_name(thread)
        payload = record.payload.read_text(encoding="utf-8")
        for fact in ("Smoke tested", "Checks passed", "Ship it", "Run checks"):
            assert fact in payload
        # A conflicting next step can survive as an entry. Count each fact once,
        # without counting its rendered copy in raw/ as a second application.
        stored = [board.text]
        for item in board.threads.values():
            stored.extend(item.card)
            stored.extend(entry.text for entry in item.entries)
        evidence = "\n".join(stored)
        for token in sorted(live | {"Tag build", "Post release"}):
            assert evidence.count(token) == 1, (name, token, evidence)
        for token in sorted(removed):
            assert evidence.count(token) <= 1, (name, token, evidence)

    settled = _snapshot(trio, writer)
    for _ in range(2):
        _rounds(trio, 1)
        assert _snapshot(trio, writer) == settled


# Reduced schedules. A local failure needs no transport to reproduce it.


def test_stale_buffer_loses_another_edit_with_the_same_mark(trio: Trio) -> None:
    ws = trio.be("hub")
    work.refresh(ws)
    old = _read(ws)
    _save(ws, _insert(old, "Book train"))
    work.add(ws, "", "Check timetable")
    _save(ws, _insert(old, "Book hotel"))
    assert "Book train" in work.refresh(ws).board.text


def test_old_buffer_loses_first_unseen_line_after_history_rolls_over(
    trio: Trio,
) -> None:
    ws = trio.be("hub")
    work.refresh(ws)
    old = _read(ws)
    for i in range(work._KEPT):
        work.add(ws, "", f"Task {i}")
    _save(ws, _insert(old, "New task"))
    assert "- Task 0" in work.refresh(ws).board.lines()


def test_atomic_editor_save_lost_during_list_swap(
    trio: Trio, monkeypatch: pytest.MonkeyPatch
) -> None:
    ws = trio.be("hub")
    work.refresh(ws)
    path = work.list_path(ws).resolve()
    editor = path.with_suffix(".save")
    editor.write_text(_insert(_read(ws), "Book train"), encoding="utf-8")
    rename = os.rename

    def swap(src: Path, dst: Path) -> None:
        if src == path and editor.exists():
            os.replace(editor, path)
        rename(src, dst)

    monkeypatch.setattr(os, "rename", swap)
    work.add(ws, "", "Check timetable")
    assert "Book train" in work.refresh(ws).board.text


def test_moving_a_line_up_loses_it_during_merge() -> None:
    base = ["# Work", "## Trip", "Book train", "Book hotel"]
    moved = [*base[:2], "Book hotel", "Book train"]
    result = worklist.merge(
        [*base, "Pack"], worklist.digest(base), worklist.diff(base, moved)
    )
    assert "Book hotel" in result.lines


def test_heading_on_first_line_loses_its_edit_to_the_preamble() -> None:
    base = ["## Trip"]
    result = worklist.merge(
        [*base, "Pack"],
        worklist.digest(base),
        worklist.diff(base, [*base, "Book train"]),
    )
    assert "Book train" in worklist.body(result.lines, "Trip")


def test_repeated_heading_loses_the_first_block_during_merge() -> None:
    base = ["# Work"]
    typed = [*base, "## Trip", "Book train", "## Trip", "Book hotel"]
    result = worklist.merge(
        [*base, "Pack"], worklist.digest(base), worklist.diff(base, typed)
    )
    assert "Book train" in result.lines


def test_tick_lost_under_second_copy_of_heading(trio: Trio) -> None:
    ws = trio.be("hub")
    work.refresh(ws)
    _save(ws, _insert(_read(ws), "## Trip\n## Trip\n- [ ] Pack"))
    assert work.tick(ws, "Trip", "Pack") == "Pack"
    assert "- [x] Pack" in work.published(ws).lines()


def test_crash_replays_conflicting_owner_line_twice(trio: Trio) -> None:
    work.add(trio.be("hub"), "", "Call Friday")
    _sync(trio, "alpha")
    for name, day in [("alpha", "Monday"), ("hub", "Tuesday")]:
        ws = trio.be(name)
        _save(ws, _read(ws).replace("Friday", day))
    _sync(trio, "alpha")
    hub = trio.be("hub")
    _crash(hub, work, "_write", 1)  # log durable, editor version still old
    assert work.refresh(hub).board.text.count("Call Tuesday") == 1


def test_inbox_loses_a_concurrent_next_line(trio: Trio) -> None:
    hub = trio.be("hub")
    work.refresh(hub)
    old = _read(hub)
    work.add(hub, "", "next: Pack")
    _save(hub, _insert(old, "next: Book train"))
    assert "Book train" in work.refresh(hub).board.text


def test_conflict_loses_all_but_last_typed_next_step(trio: Trio) -> None:
    ws = trio.be("hub")
    work.open_thread(ws, "Trip")
    old = _read(ws)
    work.set_next(ws, "Trip", "Pack")
    _save(ws, _insert(old, "next: Book train\nnext: Book hotel", "Trip"))
    board = work.refresh(ws).board
    assert "Book train" in board.text or any(
        entry.text == "Book train" for entry in board.threads["trip"].entries
    )


def test_conflict_loses_second_unseen_next_step_on_writer(trio: Trio) -> None:
    hub = trio.be("hub")
    work.open_thread(hub, "Trip")
    _sync(trio, "alpha")
    _save(hub, _insert(_read(hub), "next: Pack\nnext: Book train", "Trip"))
    _sync(trio, "hub")
    alpha = trio.be("alpha")
    _save(alpha, _insert(_read(alpha), "next: Book hotel", "Trip"))
    _sync(trio, "alpha", "hub")
    board = work.published(trio.be("hub"))
    assert "Book train" in board.text or any(
        entry.text == "Book train" for entry in board.threads["trip"].entries
    )


def test_concurrent_thread_ids_send_agent_line_to_wrong_heading(trio: Trio) -> None:
    work.open_thread(trio.be("hub"), "Draft plan")
    alpha = trio.be("alpha")
    work.open_thread(alpha, "Draft-plan")
    work.add(alpha, "Draft-plan", "Review")
    _rounds(trio)
    board = work.published(trio.be("hub"))
    assert "- [ ] Review" in worklist.body(board.lines(), "Draft-plan")


def test_takeover_loses_note_that_arrives_before_its_thread(trio: Trio) -> None:
    _sync(trio, "alpha")
    work.open_thread(trio.be("beta"), "Trip")
    _sync(trio, "beta")
    work.note(trio.be("hub"), "Trip", [("decided", "Take train")])
    _force(trio, "alpha")
    _sync(trio, "hub", "alpha")  # beta is still offline
    _rounds(trio)
    thread = work.published(trio.be("alpha")).threads["trip"]
    assert "Take train" in [entry.text for entry in thread.entries]


def test_takeover_loses_take_and_same_machine_uses_answer_twice(trio: Trio) -> None:
    work.open_thread(trio.be("hub"), "Trip")
    _rounds(trio, 1)
    beta = trio.be("beta")
    ask = work.ask(beta, "Trip", "Train?", meanwhile="Wait")
    work.answer(beta, ask.id, "Yes")
    _sync(trio, "beta")
    assert work.take(trio.be("hub"), ask.id)[1] == "Yes"
    _force(trio, "alpha")
    _sync(trio, "hub", "alpha")  # the take arrives before beta's ask
    _rounds(trio)
    with pytest.raises(work.WorkError):
        work.take(trio.be("hub"), ask.id)


def test_reopen_before_sync_loses_finished_card(trio: Trio) -> None:
    alpha = trio.be("alpha")
    work.open_thread(alpha, "Trip", step="Book train")
    work.finish(alpha, "Trip", "Booked")
    work.open_thread(alpha, "Trip")
    _rounds(trio)
    records = _records(trio.be("hub"))
    assert len(records) == 1
    assert "Book train" in records[0].payload.read_text(encoding="utf-8")


def test_a_thread_finished_twice_has_one_record_that_holds_both(trio: Trio) -> None:
    ws = trio.be("hub")
    for checked in ("Train booked", "Hotel booked"):
        work.open_thread(ws, "Trip")
        work.finish(ws, "Trip", checked)
    (record,) = _records(ws)
    assert len(record.revisions) == 2
    text = record.payload.read_text(encoding="utf-8")
    assert "Train booked" in text and "Hotel booked" in text


def test_same_size_publication_leaves_mirror_in_different_order(trio: Trio) -> None:
    # Seed both clocks in applied. The two additions together occupy exactly
    # the space of the removed line in JSON, including escaped newlines.
    hub = trio.be("hub")
    work.add(hub, "", "archive")
    work.add(trio.be("alpha"), "", "seed")
    _sync(trio, "alpha", "hub", "alpha", "beta")
    (board,) = hub.state.glob(work.BOARD_PATTERN)
    stamp = board.stat().st_mtime_ns
    work.add(trio.be("alpha"), "", "aa")
    hub = trio.be("hub")
    _save(hub, _read(hub).replace("- archive\n", ""))
    work.add(hub, "", "h")
    _sync(trio, "alpha", "hub")
    (board,) = hub.state.glob(work.BOARD_PATTERN)
    # Model two publications within the same rsync timestamp resolution.
    os.utime(board, ns=(stamp, stamp))
    _rounds(trio)
    assert _shown(trio.be("beta")) == _shown(trio.be("hub"))
