"""Work: one list of threads, typed in on any machine, published by the writer.

The machines are the three folders of ``test_machines.Trio``: every transfer is
a real rsync, and a round is what the scheduler runs.
"""

from __future__ import annotations

import json
import os
import subprocess
from pathlib import Path

import pytest
from test_machines import Trio

from brainkit import (
    bronze,
    machines,
    parse_note,
    questions,
    sync,
    targets,
    work,
    worklist,
    wscli,
)
from brainkit import workspace as wsp
from brainkit.brain import job_window
from brainkit.cli import main
from brainkit.privacy import is_private
from brainkit.workspace import Workspace


@pytest.fixture(autouse=True)
def no_session(monkeypatch: pytest.MonkeyPatch) -> None:
    for name in work._SESSION_ENV:
        monkeypatch.delenv(name, raising=False)


@pytest.fixture
def trio(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Trio:
    return Trio(tmp_path, monkeypatch)


@pytest.fixture
def ws(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Workspace:
    monkeypatch.setenv("BRAINKIT_MACHINE", "hub")
    return wsp.init(tmp_path / "ws", name="acme")[0]


def shown(ws: Workspace) -> str:
    """The list as the owner sees it, without the mark."""
    lines, _mark = work._unmarked(work.list_path(ws).read_text(encoding="utf-8"))
    return "\n".join(lines) + "\n"


def typed(ws: Workspace, old: str, new: str) -> None:
    """The owner replaces ``old`` in the file by ``new`` (and saves)."""
    path = work.list_path(ws)
    text = path.read_text(encoding="utf-8")
    assert old in text, text
    path.write_text(text.replace(old, new, 1), encoding="utf-8")


def rounds(trio: Trio, *names: str) -> None:
    for name in names or ("alpha", "beta", "hub", "alpha", "beta"):
        done = wscli._job_sync(trio.be(name))
        assert done.status == "ok", done


SSO = """\
## SSO login
target: docs
next: Decide between SAML and OIDC.
- [ ] read the old contract
- [ ] docs still show the SAML paragraph

## inbox
"""


# --- the text -----------------------------------------------------------------


def test_the_parts_of_a_list() -> None:
    lines = worklist.split("# Work\nhello\n\n## One\nnext: a\n- [x] b\n# Two\n\n## ")
    assert [s.title for s in worklist.sections(lines)] == ["", "", "One", "Two"]
    assert worklist.titles(lines) == ["One", "Two"]
    assert worklist.field_of(worklist.body(lines, " one "), "next") == "a"
    assert worklist.box("- [x] b") == (True, "b")
    assert worklist.box("* [ ]  c ") == (False, "c")
    assert worklist.box("- b") is None


def test_an_edit_of_the_same_text_gives_back_what_was_typed() -> None:
    old = worklist.split("# Work\n\n## A\n- [ ] x\n\n## B\n- y\n\n## inbox")
    new = worklist.split(
        "# Work\n\n## B\n- y\n- z\n\n\n## A2\n- [x] x\n\n## inbox\n- q"
    )
    hunks = [worklist.hunk_from(h.to_json()) for h in worklist.diff(old, new)]
    merged = worklist.merge(old, worklist.digest(old), hunks)
    assert merged.exact and merged.lines == new
    for bad in (None, {}, {"at": 1, "section": "", "before": [1]}):
        with pytest.raises(ValueError, match="not a hunk"):
            worklist.hunk_from(bad)


def merged(base: str, mine: str, theirs: str) -> str:
    """``mine`` typed into ``base`` while the list became ``theirs``."""
    old = worklist.split(base)
    hunks = worklist.diff(old, worklist.split(mine))
    done = worklist.merge(
        worklist.split(theirs), worklist.digest(old), hunks, "laptop, 12-17"
    )
    assert not done.exact and not done.homeless and not done.nexts
    return "\n".join(done.lines)


@pytest.mark.parametrize(
    ("base", "mine", "theirs", "expected"),
    [
        # Each adds a line to the same thread.
        ("## A\n- x", "## A\n- x\n- m", "## A\n- x\n- t", "## A\n- x\n- m\n- t"),
        # Both tick the same line.
        (
            "## A\n- [ ] x\n",
            "## A\n- [x] x\n",
            "## A\n- [x] x\n- t",
            "## A\n- [x] x\n- t",
        ),
        # Both change one line: both stay, and the later says where it is from.
        (
            "## A\n- call Anna",
            "## A\n- call Anna on Monday",
            "## A\n- call Anna by noon",
            "## A\n- call Anna by noon\n- call Anna on Monday  (laptop, 12-17)",
        ),
        # A thread is taken out while a line is added to it: that line stays.
        (
            "## A\n- x\n\n## B\n- y",
            "## B\n- y",
            "## A\n- x\n- t\n\n## B\n- y",
            "## A\n- t\n\n## B\n- y",
        ),
        # A thread is moved while a line is added to it.
        (
            "## A\n- x\n\n## B\n- y\n- z",
            "## B\n- y\n- z\n\n## A\n- x",
            "## A\n- x\n- t\n\n## B\n- y\n- z",
            "## A\n- x\n- t\n\n## B\n- y\n- z",
        ),
        # One line is gone on both sides, and one that stands there is typed again.
        (
            "## A\n- pay rent\n- call Anna",
            "## A\n- pay rent\n- pay rent",
            "## A\n- pay rent",
            "## A\n- pay rent\n- pay rent",
        ),
        # A line is moved on one side and deleted on the other: it is still wanted.
        (
            "## A\n- pay\n- file\n- walk",
            "## A\n- file\n- walk\n- pay",
            "## A\n- file\n- walk",
            "## A\n- file\n- walk\n- pay",
        ),
        # A heading is reworded while a line is added under it.
        ("## A\n- x", "## A new\n- x", "## A\n- x\n- t", "## A new\n- x\n- t"),
        # Only the heading is deleted: nothing under it goes with it.
        ("## B\n- y\n## A\n- x", "## B\n- y\n- x", "## B\n- y\n## A\n- x\n- t", None),
        # A new thread goes before the inbox.
        (
            "## inbox\n- q",
            "## N\n- n\n\n## inbox\n- q",
            "## inbox\n- q\n- t",
            "## N\n- n\n\n## inbox\n- q\n- t",
        ),
    ],
)
def test_two_edits_made_apart(
    base: str, mine: str, theirs: str, expected: str | None
) -> None:
    text = merged(base, mine, theirs)
    if expected is not None:
        assert text == expected
    for line in {*mine.split("\n"), *theirs.split("\n")} - set(base.split("\n")):
        assert line in text or "t" not in line


def test_a_line_for_a_thread_that_left_is_not_lost() -> None:
    old = worklist.split("## A\n- x")
    hunks = worklist.diff(old, worklist.split("## A\n- x\n- more"))
    done = worklist.merge(["## B"], worklist.digest(old), hunks)
    assert done.homeless == [("A", ["- more"])]


# --- one machine ----------------------------------------------------------------


def test_the_file_is_made_and_kept_out_of_git(ws: Workspace) -> None:
    assert work.line(ws) == ""
    assert shown(ws) == work.STARTER
    ignored = (ws.root / ".gitignore").read_text(encoding="utf-8")
    assert "/work/todo.md\n/work/.todo.md.*\n/work/NOW.md\n" in ignored
    assert "Your list is work/todo.md" in work.overview_path(ws).read_text("utf-8")


def test_a_list_that_was_committed_before_is_not_any_more(ws: Workspace) -> None:
    local = ws.root / ".brainkit" / "local.toml"
    local.write_text('[git]\nmode = "local"\n', encoding="utf-8")
    ws = wsp.load(ws.root)

    def git(*args: str) -> str:
        return subprocess.run(
            ["git", "-C", str(ws.root), *args],
            capture_output=True,
            text=True,
            check=True,
        ).stdout

    git("init", "-q")
    git("config", "user.name", "a")
    git("config", "user.email", "a@b")
    work.list_path(ws).parent.mkdir()
    work.list_path(ws).write_text("## House\n", encoding="utf-8")
    git("add", "-f", "work/todo.md")
    git("commit", "-q", "-m", "before")
    work.add(ws, "House", "paint")
    sync.commit(ws, "after")
    assert "work/" not in git("ls-files")
    assert "- [ ] paint" in shown(ws)


def test_what_the_owner_types_becomes_threads(ws: Workspace) -> None:
    work.refresh(ws)
    typed(ws, "## inbox\n", SSO + "- ask Anna\n")
    before = work.list_path(ws).read_bytes()
    board = work.refresh(ws).board
    # Nothing came from elsewhere: the file is as it was saved.
    assert work.list_path(ws).read_bytes() == before
    (thread,) = board.open_threads()
    assert (thread.id, thread.by, thread.next_by) == ("sso-login", "owner", "owner")
    text = "\n".join(work.overview(ws, work.refresh(ws)))
    assert "Next (you, " in text and "2 of 2 lines open" in text
    assert "inbox: 1 loose line(s)" in text
    assert "target docs: not set up here" in text
    assert work.line(ws).startswith("WORK: 1 open thread(s). Read ")
    # What it says next is typed into what is there now, not into the first text.
    typed(ws, "- [ ] read", "- [x] read")
    assert "- [x] read the old contract" in work.refresh(ws).board.text
    assert "1 of 2 lines open" in work.overview_path(ws).read_text("utf-8")


def test_renames(ws: Workspace) -> None:
    work.refresh(ws)
    typed(
        ws, "## inbox\n", "## SSO login\n- [ ] a\n\n## Billing\n- [ ] b\n\n## inbox\n"
    )
    work.refresh(ws)
    # One heading gone and one in its place: the same thread.
    typed(ws, "## SSO login", "## Login")
    board = work.refresh(ws).board
    assert [t.id for t in board.open_threads()] == ["sso-login", "billing"]
    assert board.threads["sso-login"].was == ["SSO login"]
    # Another subject in its place is not taken for it, and the owner is asked.
    typed(ws, "## Billing\n- [ ] b\n", "## Holiday plans\n- [ ] c\n")
    board = work.refresh(ws).board
    assert board.threads["billing"].status == "dropped"
    (asked,) = questions.waiting(ws)
    assert "is 'Holiday plans' the thread that was 'Billing'?" in asked.text
    assert main(["--workspace", str(ws.root), "answer", asked.id, "same"]) == 0
    board = work.refresh(ws).board
    assert [t.id for t in board.open_threads()] == ["sso-login", "billing"]
    assert board.threads["billing"].title == "Holiday plans"
    assert work.find(board, "holiday-plans") is board.threads["billing"]
    # The owner can say it in the list.
    typed(ws, "## Login\n- [ ] a\n", "")
    work.refresh(ws)
    typed(ws, "## inbox\n", "## Identity\nwas: Login\n- [ ] z\n\n## inbox\n")
    board = work.refresh(ws).board
    assert board.threads["sso-login"].title == "Identity"
    assert "was:" not in shown(ws)
    assert not questions.waiting(ws)


def test_the_owner_finishes_a_thread_by_typing(ws: Workspace) -> None:
    work.refresh(ws)
    typed(ws, "## inbox\n", SSO)
    work.refresh(ws)
    work.note(
        ws, "sso-login", [("decided", "OIDC only"), ("rejected", "SAML: two paths")]
    )
    typed(ws, "- [ ] docs still", "done\n- [ ] docs still")
    board = work.refresh(ws).board
    assert not board.open_threads() and "SSO" not in shown(ws)
    thread = board.threads["sso-login"]
    assert thread.filed.startswith("threads-sso-login")
    (item,) = [i for i in bronze.items(ws) if i.channel == work.CHANNEL]
    assert item.latest.sensitivity == "private"
    text = item.payload.read_text("utf-8")
    assert "Decided: OIDC only" in text and "Rejected: SAML: two paths" in text
    assert "- [ ] docs still show the SAML paragraph" in text
    assert "SSO login · " in work.overview_path(ws).read_text("utf-8")
    # Its record can be found, and it is the owner's alone.
    bronze.normalize(ws)
    record = ws.bundle / "notes" / "records" / f"{thread.filed}.md"
    assert is_private(parse_note(record.read_text("utf-8")).meta["sensitivity"])
    # Typed again, it is taken up again, with what is known of it.
    typed(ws, "## inbox\n", "## sso login\n- [ ] one more thing\n\n## inbox\n")
    board = work.refresh(ws).board
    assert [t.id for t in board.open_threads()] == ["sso-login"]
    assert any(e.text == "OIDC only" for e in board.threads["sso-login"].entries)
    work.finish(ws, "sso-login", by=work.OWNER)
    (item,) = [i for i in bronze.items(ws) if i.channel == work.CHANNEL]
    assert len(item.revisions) == 2


def test_an_emptied_or_lost_file_is_put_back(ws: Workspace) -> None:
    work.refresh(ws)
    typed(ws, "## inbox\n", SSO)
    text = work.refresh(ws).board.text
    path = work.list_path(ws)
    path.write_text("", encoding="utf-8")
    os.utime(path, (1, 1))
    assert "was put back" in work.refresh(ws).said[0]
    assert shown(ws) == text
    path.unlink()
    assert not work.refresh(ws).said
    assert shown(ws) == text
    # A list that is not text is left alone.
    path.write_bytes(b"\xff\xfe\x00")
    with pytest.raises(work.WorkError, match="left as it is"):
        work.refresh(ws)
    assert path.read_bytes() == b"\xff\xfe\x00"
    assert "the work list was left as it is" in wscli._work_round(ws)


def test_an_old_buffer_saved_over_a_newer_list(ws: Workspace) -> None:
    work.refresh(ws)
    typed(ws, "## inbox\n", SSO)
    work.refresh(ws)
    work.add(ws, "sso-login", "from an agent, before")
    buffer = work.list_path(ws).read_text("utf-8")
    work.open_thread(ws, "Billing", step="read the invoice")
    work.add(ws, "sso-login", "from an agent, after")
    work.list_path(ws).write_text(
        buffer.replace("- [ ] read", "- [ ] typed late\n- [x] read"), encoding="utf-8"
    )
    board = work.refresh(ws).board
    for line in ("typed late", "from an agent, before", "from an agent, after"):
        assert f"- [ ] {line}" in board.text
    assert "- [x] read the old contract" in board.text
    assert [t.id for t in board.open_threads()] == ["sso-login", "billing"]


def test_a_list_without_its_mark_is_compared_with_the_nearest_version(
    ws: Workspace,
) -> None:
    work.refresh(ws)
    typed(ws, "## inbox\n", SSO)
    work.refresh(ws)
    work.add(ws, "sso-login", "from an agent")
    path = work.list_path(ws)
    path.write_text(shown(ws).replace("- [ ] read", "- [x] read"), encoding="utf-8")
    os.utime(path, (1, 1))
    board = work.refresh(ws).board
    assert "from an agent" in board.text and "- [x] read" in board.text
    assert "<!-- brainkit list" in path.read_text("utf-8")


def test_a_save_in_the_middle_of_a_write_is_taken_in(
    ws: Workspace, monkeypatch: pytest.MonkeyPatch
) -> None:
    work.refresh(ws)
    typed(ws, "## inbox\n", SSO)
    work.refresh(ws)
    path = work.list_path(ws).resolve()
    rename, link, times = os.rename, os.link, {"before": 0, "between": 0}

    def before(one: Path, two: Path) -> None:
        if one == path and times["before"] == 0:  # just before it steps aside
            times["before"] += 1
            typed(ws, "- [ ] ", "- [ ] saved before\n- [ ] ")
        rename(one, two)

    def between(one: Path, two: Path) -> None:
        if two == path and times["between"] == 0:  # while there is no file
            times["between"] += 1
            newest = max((ws.local / "work" / "kept").glob("*-todo.md"))
            path.write_text(
                newest.read_text("utf-8").replace(
                    "- [ ] ", "- [ ] saved between\n- [ ] ", 1
                ),
                encoding="utf-8",
            )
        link(one, two)

    monkeypatch.setattr(os, "rename", before)
    monkeypatch.setattr(os, "link", between)
    work.add(ws, "sso-login", "from an agent")
    text = shown(ws)
    for line in ("saved before", "saved between", "from an agent"):
        assert text.count(f"- [ ] {line}\n") == 1, text
    assert times == {"before": 1, "between": 1}


def test_a_disk_without_second_names_and_a_swap_that_was_cut_short(
    ws: Workspace, monkeypatch: pytest.MonkeyPatch
) -> None:
    work.refresh(ws)

    def no_link(*_a: object) -> None:
        raise OSError("not supported")

    monkeypatch.setattr(os, "link", no_link)
    work.open_thread(ws, "Login")
    assert "## Login" in shown(ws)
    # Stopped after the owner's file stepped aside: it is put back and read.
    typed(ws, "## Login\n", "## Login\n- [ ] just typed\n")
    path = work.list_path(ws)
    path.rename(work._aside(path))
    assert "- [ ] just typed" in work.refresh(ws).board.text
    assert "- [ ] just typed" in shown(ws)


def test_the_overview_is_not_a_place_to_type(ws: Workspace) -> None:
    work.refresh(ws)
    path = work.overview_path(ws)
    path.write_text(path.read_text("utf-8") + "- my own line\n", encoding="utf-8")
    (said,) = work.refresh(ws).said
    assert "was edited by hand" in said
    (kept,) = (ws.local / "work" / "kept").glob("*-NOW.md")
    assert "- my own line" in kept.read_text("utf-8")
    assert "NOTE: work/NOW.md was edited" in path.read_text("utf-8")
    assert not work.refresh(ws).said


def test_a_lost_or_damaged_publication_does_not_bring_an_old_list_back(
    ws: Workspace,
) -> None:
    work.refresh(ws)
    typed(ws, "## inbox\n", SSO)
    text = work.refresh(ws).board.text
    (board,) = ws.state.glob(work.BOARD_PATTERN)
    board.write_text("{", encoding="utf-8")
    (ws.state / work.LOG_FILENAME).unlink()
    assert work.refresh(ws).board.text == text
    work.add(ws, "sso-login", "goes on")
    assert "goes on" in shown(ws)


def test_a_list_the_owner_had_before(ws: Workspace) -> None:
    path = work.list_path(ws)
    path.parent.mkdir()
    path.write_text("my things\r\n\r\n## House\r\n- paint\r\n", encoding="utf-8")
    os.utime(path, (1, 1))
    board = work.refresh(ws).board
    assert [t.title for t in board.open_threads()] == ["House"]
    assert "my things" in shown(ws) and "- paint" in shown(ws)


def test_a_list_that_is_a_link_stays_one(ws: Workspace, tmp_path: Path) -> None:
    work.refresh(ws)
    vault = tmp_path / "vault.md"
    work.list_path(ws).rename(vault)
    work.list_path(ws).symlink_to(vault)
    work.open_thread(ws, "Billing")
    assert work.list_path(ws).is_symlink()
    assert "## Billing" in vault.read_text("utf-8")


# --- agents -----------------------------------------------------------------------


def run(ws: Workspace, capsys: pytest.CaptureFixture[str], *args: str) -> str:
    capsys.readouterr()
    code = main(["--workspace", str(ws.root), "work", *args])
    out = capsys.readouterr()
    assert code == 0, out.err
    return out.out


def refused(ws: Workspace, capsys: pytest.CaptureFixture[str], *args: str) -> str:
    capsys.readouterr()
    assert main(["--workspace", str(ws.root), "work", *args]) != 0
    return capsys.readouterr().err


def test_an_agent_works_a_thread(
    ws: Workspace, capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("CLAUDE_CODE_SESSION_ID", "9c01-session")
    assert "sso-login: open" in run(
        ws, capsys, "open", "SSO login", "--next", "read", "--target", "docs"
    )
    run(ws, capsys, "open", "sso login")  # there already
    run(ws, capsys, "add", "sso-login", "read the contract")
    run(ws, capsys, "add", "sso", "write it up")
    run(ws, capsys, "inbox", "ask Anna")
    assert "ticked: read the contract" in run(
        ws, capsys, "tick", "sso-login", "contract"
    )
    run(ws, capsys, "next", "sso-login", "write the summary")
    run(
        ws,
        capsys,
        "note",
        "sso-login",
        "--decided",
        "OIDC",
        "--verified",
        "pytest -> ok",
    )
    text = shown(ws)
    assert (
        "## SSO login\ntarget: docs\nnext: write the summary\n"
        "- [x] read the contract\n- [ ] write it up\n" in text
    )
    assert text.endswith("## inbox\n- ask Anna\n")
    said = run(ws, capsys)
    assert "opened by an agent" in said and "1 session(s), last 9c01-ses" in said
    assert "Decided " in said and "Verified " in said
    assert "9c01-session" in run(ws, capsys, "show", "sso-login")
    # Not finished while something is open, nor unchecked.
    assert "say what you checked" in refused(ws, capsys, "done", "sso-login")
    done = ("done", "sso-login", "--verified", "pytest -> 41 passed")
    assert "still open in sso-login: write it up" in refused(ws, capsys, *done)
    run(ws, capsys, "tick", "sso-login", "write it up")
    assert "finished, filed as threads-sso-login" in run(ws, capsys, *done)
    said = run(ws, capsys)
    assert "by an agent · checked: pytest -> 41 passed" in said
    assert "Filed as threads-sso" in run(ws, capsys, "show", "sso-login")
    assert "is done" in refused(ws, capsys, "next", "sso-login", "x")


def test_what_a_command_refuses(
    ws: Workspace, capsys: pytest.CaptureFixture[str]
) -> None:
    run(ws, capsys, "open", "Billing")
    run(ws, capsys, "open", "Login")
    run(ws, capsys, "add", "billing", "pay one")
    run(ws, capsys, "add", "billing", "pay two")
    for args, why in (
        (("show", "nothing"), "no thread 'nothing' (open: billing, login)"),
        (("open", "inbox"), "where loose lines go"),
        (("open", "##"), "the heading is empty"),
        (("add", "billing", " "), "the line is empty"),
        (("tick", "billing", "pay"), "names several lines"),
        (("tick", "billing", "sleep"), "is on no open line"),
        (("note", "billing"), "nothing to note"),
        (("rename", "billing", "login"), "there is a 'login' already"),
        (("same", "billing", "login"), "are both in the list"),
        (("answer", "w-000000", "yes"), "no question"),
    ):
        assert why in refused(ws, capsys, *args), args
    run(ws, capsys, "rename", "billing", "# Invoices")
    assert "## Invoices\n- [ ] pay one" in shown(ws)
    assert "'Invoices'" in run(ws, capsys, "same", "Invoices", "billing")


def test_an_agents_next_step_does_not_take_the_owners_place(ws: Workspace) -> None:
    """Of two that were set apart the owner's counts; one that was set by
    somebody who saw the present one replaces it."""
    work.open_thread(ws, "Login", step="agent one")
    board = work.refresh(ws).board
    apart = {"op": "next", "thread": "login", "text": "agent two", "saw": "agent one"}
    typed(ws, "next: agent one", "next: mine")
    work.refresh(ws)
    work._record(ws, board, [{**apart, "by": "agent"}])
    board = work.refresh(ws).board
    assert "next: mine" in board.text
    assert [e.text for e in board.threads["login"].entries] == ["agent two"]
    work.set_next(ws, "login", "agent three")
    assert "next: agent three" in shown(ws)


def test_a_question_holds_a_thread_and_its_answer_counts_once(
    ws: Workspace, capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    plan = ws.root / "plan.md"
    plan.write_text("one\n", encoding="utf-8")
    run(ws, capsys, "open", "SSO login")
    asking = ("ask", "sso-login", "Ship it?", "--if-unanswered", "nothing ships")
    said = run(ws, capsys, *asking, "--covers", str(plan))
    (ask,) = work.refresh(ws).board.waiting()
    assert ask.id in said and ask.covers == ":plan.md"
    text = work.overview_path(ws).read_text("utf-8")
    assert "## Waiting on you (1)" in text and "Until answered: nothing ships" in text
    assert "1 question(s) of theirs wait for the owner" in work.line(ws)
    assert "is not answered yet: nothing ships" in refused(ws, capsys, "take", ask.id)
    held = ("done", "sso-login", "--verified", "x -> ok")
    assert "still waits for the owner" in refused(ws, capsys, *held)
    # The owner types it. A line for a question nobody asked stays.
    typed(
        ws,
        "## inbox\n",
        f"answer {ask.id}: yes, ship\nanswer w-ffffff: no\n\n## inbox\n",
    )
    board = work.refresh(ws).board
    assert not board.waiting()
    assert "yes, ship" not in board.text and "answer w-ffffff: no" in board.text
    assert "1 answered and not acted on" in work.line(ws)
    assert "Answered " in work.overview_path(ws).read_text("utf-8")
    # The plan changed since: the answer is not about what it says now.
    plan.write_text("two\n", encoding="utf-8")
    assert "changed since the owner was asked" in refused(ws, capsys, "take", ask.id)
    plan.unlink()
    assert "changed since" in refused(ws, capsys, "take", ask.id)
    plan.write_text("one\n", encoding="utf-8")
    assert f"{ask.id}: yes, ship" in run(ws, capsys, "take", ask.id)
    assert "it counts once" in refused(ws, capsys, "take", ask.id)
    assert "acted on already" in refused(ws, capsys, "answer", ask.id, "no")
    assert "Ship it? -> yes, ship" in run(ws, capsys, "show", "sso-login")
    # Asked again, the old one is closed.
    run(ws, capsys, *asking)
    (second,) = work.refresh(ws).board.waiting()
    run(ws, capsys, *asking, "--instead", second.id)
    (third,) = work.refresh(ws).board.waiting()
    assert "was closed: asked again as" in refused(ws, capsys, "answer", second.id, "y")
    assert "was closed" in refused(ws, capsys, "take", second.id)
    run(ws, capsys, "withdraw", third.id, "found out")
    assert not work.refresh(ws).board.waiting()
    # What it is about must be a file every machine can find.
    monkeypatch.chdir(ws.root)
    assert "is not a file" in refused(ws, capsys, *asking, "--covers", "nothing.md")
    other = ws.root.parent / "other.md"
    other.write_text("x", encoding="utf-8")
    assert "is not in the workspace" in refused(
        ws, capsys, *asking, "--covers", str(other)
    )
    # The owner finishes a thread: what it still asked is closed.
    run(ws, capsys, *asking)
    run(ws, capsys, "done", "sso-login", "--owner")
    assert not work.refresh(ws).board.waiting()


def test_a_subject_in_a_repository(ws: Workspace, tmp_path: Path) -> None:
    repo = tmp_path / "api"
    repo.mkdir()
    for args in (
        ("init", "-q"),
        (
            "-c",
            "user.name=a",
            "-c",
            "user.email=a@b",
            "commit",
            "-q",
            "--allow-empty",
            "-m",
            "1",
        ),
    ):
        subprocess.run(["git", "-C", str(repo), *args], check=True)
    (repo / "plan.md").write_text("p", encoding="utf-8")
    local = ws.root / ".brainkit" / "local.toml"
    local.write_text(f"[repos.api]\npath = {json.dumps(str(repo))}\n", encoding="utf-8")
    ws = wsp.load(ws.root)
    work.open_thread(ws, "API")
    ask = work.ask(ws, "api", "Go?", meanwhile="wait", covers=repo / "plan.md")
    assert ask.covers == "api:plan.md"
    old = Path.cwd()
    os.chdir(repo)
    try:
        work.note(ws, "api", [("decided", "go on")])
    finally:
        os.chdir(old)
    subprocess.run(
        [
            "git",
            "-C",
            str(repo),
            "-c",
            "user.name=a",
            "-c",
            "user.email=a@b",
            "commit",
            "-q",
            "--allow-empty",
            "-m",
            "2",
        ],
        check=True,
    )
    work.refresh(ws)
    text = work.overview_path(ws).read_text("utf-8")
    assert "api moved 1 commit(s) since" in text
    local.unlink()
    with pytest.raises(work.WorkError, match="api is not on this machine"):
        work._digest_of(wsp.load(ws.root), "api:plan.md")


def test_old_work_is_said_to_be_old(
    ws: Workspace, monkeypatch: pytest.MonkeyPatch
) -> None:
    for i in range(8):
        work.open_thread(ws, f"Thread {i}")
        if i < 4:
            work.ask(ws, f"thread-{i}", "Yes?", meanwhile="waits")
    work.open_thread(ws, "Gone")
    work.finish(ws, "gone", "looked -> fine")
    real = work._days_ago
    monkeypatch.setattr(work, "_days_ago", lambda days: real(days - 60))
    said = work.line(ws)
    assert "8 stale, the oldest untouched since" in said
    text = work.overview_path(ws).read_text("utf-8")
    assert "STALE" in text and "1 more question(s) after these" in text
    # What was filed a while ago leaves the list for good; its record stays.
    assert "gone" not in work.refresh(ws).board.threads
    assert [i for i in bronze.items(ws) if i.channel == work.CHANNEL]
    assert not work._rows(ws.state / work.LOG_FILENAME)


def test_filing_that_fails_is_tried_again(
    ws: Workspace, monkeypatch: pytest.MonkeyPatch
) -> None:
    work.open_thread(ws, "Login")
    with monkeypatch.context() as broken:

        def fail(*_a: object, **_k: object) -> None:
            raise OSError("disk full")

        broken.setattr(bronze, "capture", fail)
        thread = work.finish(ws, "login", "x -> ok")
        assert not thread.filed
        assert "being filed" in work.overview_path(ws).read_text("utf-8")
        assert "could not be filed yet: disk full" in work.refresh(ws).said[0]
    assert work.refresh(ws).board.threads["login"].filed
    work.refresh(ws)
    (item,) = [i for i in bronze.items(ws) if i.channel == work.CHANNEL]
    assert len(item.revisions) == 1
    # A word about it afterwards goes into its record.
    work.note(ws, "login", [("note", "it held")])
    (item,) = [i for i in bronze.items(ws) if i.channel == work.CHANNEL]
    assert "it held" in item.payload.read_text("utf-8")


def test_nothing_of_it_in_a_public_output(
    ws: Workspace,
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    out = tmp_path / "site"
    out.mkdir()
    with (ws.root / wsp.PROFILE_FILENAME).open("a", encoding="utf-8") as profile:
        profile.write(
            f'\n[targets.site]\nrepo = "site"\naudience = "public"\n'
            f"[repos.site]\npath = {json.dumps(str(out))}\n"
        )
    ws = wsp.load(ws.root)
    work.open_thread(ws, "Secret merger")
    monkeypatch.chdir(out)
    assert main(["--workspace", str(ws.root), "work"]) == 2
    assert "Secret" not in capsys.readouterr().out
    assert main(["--workspace", str(ws.root), "--show-private", "work"]) == 0
    assert "Secret merger" in capsys.readouterr().out
    assert "WORK:" not in wscli.now(ws, public_output="site")
    assert "WORK: 1 open thread(s)" in wscli.now(ws)
    assert "Secret" not in wscli.now(ws)


def test_a_session_start_survives_a_list_that_cannot_be_read(
    ws: Workspace,
) -> None:
    work.refresh(ws)
    work.list_path(ws).write_bytes(b"\xff\xfe\x00")
    assert "The brain now" in wscli.now(ws)


# --- several machines ----------------------------------------------------------------


def test_one_list_on_every_machine(trio: Trio) -> None:
    rounds(trio)
    typed(trio.be("alpha"), "## inbox\n", SSO)
    ws = trio.be("alpha")
    assert "WORK: 1 open thread(s)" in work.line(ws)  # at once, here
    assert "change(s) are on their way" in work.overview_path(ws).read_text("utf-8")
    rounds(trio)
    texts = {name: shown(trio.be(name)) for name in ("hub", "alpha", "beta")}
    assert len(set(texts.values())) == 1 and "## SSO login" in texts["beta"]
    assert "The list as hub published it" in work.overview_path(
        trio.be("beta")
    ).read_text("utf-8")
    # Nothing changes any more: nothing is written any more.
    paths = [work.list_path(trio.be(name)) for name in ("hub", "alpha", "beta")]
    paths += (trio.roots["hub"] / "state" / "hub").glob(work.BOARD_PATTERN)
    before = [(p.read_bytes(), p.stat().st_mtime_ns) for p in paths]
    rounds(trio)
    assert before == [(p.read_bytes(), p.stat().st_mtime_ns) for p in paths]


def test_two_machines_change_one_thread_apart(trio: Trio) -> None:
    rounds(trio)
    typed(trio.be("hub"), "## inbox\n", SSO)
    rounds(trio, "hub", "alpha", "beta")
    alpha, beta = trio.be("alpha"), trio.be("beta")
    typed(alpha, "next: Decide between SAML and OIDC.", "next: Ask Anna.")
    typed(alpha, "- [ ] read the old", "- [x] read the old")
    typed(alpha, "## inbox\n", "## inbox\n- from alpha\n")
    trio.be("alpha")
    work.refresh(alpha)
    trio.be("beta")
    typed(beta, "next: Decide between SAML and OIDC.", "next: Write it down.")
    typed(beta, "- [ ] docs still", "- [ ] typed on beta\n- [ ] docs still")
    work.refresh(beta)
    hub = trio.be("hub")
    work.add(hub, "sso-login", "from an agent")
    rounds(trio)
    text = shown(trio.be("alpha"))
    assert text == shown(trio.be("beta")) == shown(trio.be("hub"))
    for line in ("- [x] read the old contract", "- [ ] typed on beta", "- from alpha"):
        assert text.count(line) == 1
    assert "- [ ] from an agent" in text
    # The newest next step counts; the other is not lost.
    assert text.count("\nnext:") == 1 and "next: Write it down." in text
    entries = work.published(hub).threads["sso-login"].entries
    assert [e.text for e in entries if e.kind == "next"] == ["Ask Anna."]


def test_typing_into_a_thread_an_agent_finished_meanwhile(trio: Trio) -> None:
    rounds(trio)
    work.open_thread(trio.be("hub"), "Login")
    work.open_thread(trio.be("hub"), "Billing")
    work.add(trio.be("hub"), "billing", "pay")
    rounds(trio, "alpha")
    alpha = trio.be("alpha")
    typed(alpha, "## Login\n", "## Login\n- [ ] not done yet\n")
    typed(alpha, "- [ ] pay", "- [x] pay")
    hub = trio.be("hub")
    work.finish(hub, "login", "x -> ok")
    work.tick(hub, "billing", "pay")
    work.finish(hub, "billing", "y -> ok")
    rounds(trio)
    board = work.published(trio.be("hub"))
    assert [t.id for t in board.open_threads()] == ["login"]
    assert "- [ ] not done yet" in board.text
    assert "pay" not in board.text


def test_an_agent_does_not_finish_what_was_added_to_meanwhile(trio: Trio) -> None:
    rounds(trio)
    work.open_thread(trio.be("hub"), "Login")
    rounds(trio, "hub", "alpha")
    work.finish(trio.be("alpha"), "login", "x -> ok")
    typed(trio.be("hub"), "## Login\n", "## Login\n- [ ] one more\n")
    work.refresh(trio.be("hub"))
    rounds(trio)
    board = work.published(trio.be("hub"))
    (thread,) = board.open_threads()
    assert "An agent said done (x -> ok); 1 still open" in thread.entries[-1].text


def test_two_answers_given_apart_hold_the_thread(trio: Trio) -> None:
    rounds(trio)
    work.open_thread(trio.be("hub"), "Login")
    ask = work.ask(trio.be("hub"), "login", "Ship?", meanwhile="waits")
    rounds(trio, "hub", "alpha", "beta")
    work.answer(trio.be("alpha"), ask.id, "yes")
    work.answer(trio.be("beta"), ask.id, "no")
    rounds(trio)
    hub = trio.be("hub")
    with pytest.raises(work.WorkError, match="has two different answers"):
        work.take(hub, ask.id)
    text = work.overview_path(hub).read_text("utf-8")
    assert "alpha, " in text and "beta, " in text
    work.answer(hub, ask.id, "no")
    assert work.take(hub, ask.id)[1] == "no"


def test_the_list_follows_the_writer(trio: Trio) -> None:
    rounds(trio)
    typed(trio.be("alpha"), "## inbox\n", SSO)
    rounds(trio)
    typed(trio.be("hub"), "## inbox\n", "## inbox\n- typed as the writer\n")
    trio.hand_over("hub", "alpha")
    assert wscli._job_sync(trio.be("alpha")).status == "ok"
    board = work.published(trio.be("alpha"))
    assert (board.machine, board.term) == ("alpha", trio.be("alpha").term)
    rounds(trio, "hub", "beta", "alpha", "hub", "beta")
    text = shown(trio.be("alpha"))
    assert text == shown(trio.be("hub")) == shown(trio.be("beta"))
    assert text.count("- typed as the writer") == 1


def test_a_forced_change_of_writer_loses_nothing(trio: Trio) -> None:
    rounds(trio)
    typed(trio.be("hub"), "## inbox\n", SSO)
    rounds(trio, "hub", "alpha", "beta")
    # The writer goes on alone, and nobody hears of it.
    hub = trio.be("hub")
    work.open_thread(hub, "Billing")
    work.add(hub, "sso-login", "only the hub knew")
    work.finish(hub, "billing", "x -> ok")
    alpha = trio.be("alpha")
    machines._force(alpha, True)
    work.add(trio.be("alpha"), "sso-login", "from the new writer")
    machines.settle(trio.be("hub"), force=True)
    rounds(trio, "hub", "beta", "alpha", "hub", "beta")
    alpha = trio.be("alpha")
    board = work.published(alpha)
    assert board.machine == "alpha"
    assert board.text.count("only the hub knew") == 1
    assert board.text.count("from the new writer") == 1
    assert board.threads["billing"].status == "done"
    bronze.admit(alpha)
    items = [i for i in bronze.items(alpha) if i.channel == work.CHANNEL]
    assert len(items) == 1
    assert shown(alpha) == shown(trio.be("hub"))


def test_a_clock_that_runs_ahead_does_not_win_for_good(
    trio: Trio, monkeypatch: pytest.MonkeyPatch
) -> None:
    rounds(trio)
    work.open_thread(trio.be("hub"), "Login", step="one", by=work.OWNER)
    rounds(trio, "hub", "alpha", "beta")
    alpha = trio.be("alpha")
    real = work._stamp
    with monkeypatch.context() as ahead:
        ahead.setattr(
            work,
            "_stamp",
            lambda after="": max(real(after), "2099-01-01T00:00:00+00:00"),
        )
        work.set_next(alpha, "login", "two", by=work.OWNER)
    rounds(trio)
    typed(trio.be("beta"), "next: two", "next: three")
    rounds(trio)
    assert "next: three" in shown(trio.be("hub"))
    work.set_next(trio.be("alpha"), "login", "four")  # its log goes on in order
    rounds(trio)
    assert "next: four" in shown(trio.be("beta"))


def test_a_writer_with_an_older_brainkit_is_named(trio: Trio) -> None:
    alpha = trio.be("alpha")
    trio.sync("alpha")
    card = trio.roots["alpha"] / "state" / "hub" / "machine.json"
    if not card.is_file():
        trio.sync("hub")
        trio.sync("alpha")
    row = json.loads(card.read_text("utf-8"))
    card.write_text(json.dumps({**row, "version": "0.7.0"}), encoding="utf-8")
    work.open_thread(alpha, "Login")
    text = work.overview_path(alpha).read_text("utf-8")
    assert "hub writes the list and has not published one yet (it runs brainkit" in text


def test_filing_waits_while_an_agent_job_runs(trio: Trio) -> None:
    hub = trio.be("hub")
    work.open_thread(hub, "Login")
    with job_window(hub.bundle):
        work.finish(hub, "login", "x -> ok")
        assert not [i for i in bronze.items(hub) if i.channel == work.CHANNEL]
    rounds(trio, "hub")
    assert [i for i in bronze.items(hub) if i.channel == work.CHANNEL]


# --- what reviews found ----------------------------------------------------------------


def test_an_old_buffer_does_not_say_its_instructions_again(ws: Workspace) -> None:
    work.open_thread(ws, "Login")
    work.open_thread(ws, "Billing")
    ask = work.ask(ws, "login", "Ship?", meanwhile="waits")
    typed(ws, "## Login\n", f"## Login\nanswer {ask.id}: yes\n")
    typed(ws, "## Billing\n", "## Billing\ndone\n")
    buffer = work.list_path(ws).read_text("utf-8")
    work.refresh(ws)
    work.answer(ws, ask.id, "no")
    work.open_thread(ws, "Billing")
    work.list_path(ws).write_text(
        buffer.replace("## Login\n", "## Login\n- [ ] more\n"), encoding="utf-8"
    )
    board = work.refresh(ws).board
    assert [a.text for a in board.asks[ask.id].answers] == ["yes", "no"]
    assert [t.id for t in board.open_threads()] == ["login", "billing"]
    assert "- [ ] more" in board.text and "answer w-" not in board.text


def test_two_windows_with_one_version(
    ws: Workspace, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Once nobody typed for a while the file gets a mark of its own, so that
    a second window with the text before it is known for what it is."""
    work.refresh(ws)
    second = work.list_path(ws).read_text("utf-8")
    typed(ws, "## inbox\n", "## inbox\n- book the train\n")
    work.refresh(ws)
    monkeypatch.setattr(work, "_QUIET_SECONDS", -1)
    work.refresh(ws)
    work.list_path(ws).write_text(
        second.replace("## inbox\n", "## inbox\n- book the hotel\n"), encoding="utf-8"
    )
    text = work.refresh(ws).board.text
    assert "- book the train" in text and "- book the hotel" in text


def test_an_overview_that_was_there_before_is_kept(ws: Workspace) -> None:
    path = work.overview_path(ws)
    path.parent.mkdir()
    path.write_text("my own notes\n", encoding="utf-8")
    assert "was edited by hand" in work.refresh(ws).said[0]
    (kept,) = (ws.local / "work" / "kept").glob("*-NOW.md")
    assert kept.read_text("utf-8") == "my own notes\n"


def test_the_same_words_twice_in_one_thread(ws: Workspace) -> None:
    work.refresh(ws)
    typed(
        ws,
        "## inbox\n",
        "## App\n### Android\n- [x] Verify\n### iPhone\n- [ ] Verify\n\n## inbox\n",
    )
    work.refresh(ws)
    buffer = work.list_path(ws).read_text("utf-8")
    work.add(ws, "", "something else")
    work.list_path(ws).write_text(
        buffer.replace("- [ ] Verify", "- [x] Verify"), encoding="utf-8"
    )
    text = work.refresh(ws).board.text
    assert "### Android\n- [x] Verify\n### iPhone\n- [x] Verify\n" in text


def test_an_answer_typed_before_the_other_was_shown_does_not_overrule_it(
    trio: Trio,
) -> None:
    rounds(trio)
    work.open_thread(trio.be("hub"), "Login")
    ask = work.ask(trio.be("hub"), "login", "Ship?", meanwhile="waits")
    rounds(trio, "hub", "alpha")
    typed(trio.be("hub"), "## inbox\n", f"## inbox\nanswer {ask.id}: yes\n")
    typed(trio.be("alpha"), "## inbox\n", f"## inbox\nanswer {ask.id}: no\n")
    rounds(trio, "alpha", "hub")
    hub = trio.be("hub")
    with pytest.raises(work.WorkError, match="two different answers"):
        work.take(hub, ask.id)
    typed(hub, "## inbox\n", f"## inbox\nanswer {ask.id}: no\n")
    assert work.take(hub, ask.id)[1] == "no"


def test_a_finished_thread_that_is_renamed_before_it_was_filed(trio: Trio) -> None:
    rounds(trio)
    alpha = trio.be("alpha")
    typed(alpha, "## inbox\n", "## Trip\n- costs 127\ndone\n\n## inbox\n")
    work.refresh(alpha)
    typed(alpha, "## inbox\n", "## Vacation\nwas: Trip\n\n## inbox\n")
    rounds(trio)
    hub = trio.be("hub")
    (thread,) = work.published(hub).open_threads()
    assert (thread.id, thread.title) == ("trip", "Vacation")
    (item,) = [i for i in bronze.items(hub) if i.channel == work.CHANNEL]
    assert "costs 127" in item.payload.read_text("utf-8")


def test_a_copy_of_the_list_is_private_wherever_it_is_captured(
    ws: Workspace, capsys: pytest.CaptureFixture[str]
) -> None:
    work.open_thread(ws, "IndigoMerger")
    assert main(["--workspace", str(ws.root), "capture", str(ws.root / "work")]) == 0
    bronze.normalize(ws)
    held = [i for i in bronze.items(ws) if i.channel != work.CHANNEL]
    assert len(held) == 2
    assert all(is_private(i.latest.sensitivity) for i in held)
    capsys.readouterr()
    at = ("--workspace", str(ws.root), "--max-sensitivity", "public")
    main([*at, "search", "IndigoMerger"])
    assert "IndigoMerger" not in capsys.readouterr().out


def test_the_list_is_not_written_into_a_public_output(ws: Workspace) -> None:
    with (ws.root / wsp.PROFILE_FILENAME).open("a", encoding="utf-8") as profile:
        profile.write('\n[targets.site]\npath = "work"\naudience = "public"\n')
    ws = wsp.load(ws.root)
    with pytest.raises(work.WorkError, match="is in the public output 'site'"):
        work.open_thread(ws, "Secret")
    assert not work.list_path(ws).exists()
    assert "The brain now" in wscli.now(ws)


def test_a_linked_list_inside_the_workspace_stays_out_of_git(ws: Workspace) -> None:
    work.list_path(ws).parent.mkdir()
    (ws.root / "journal.md").write_text("## House\n", encoding="utf-8")
    work.list_path(ws).symlink_to(ws.root / "journal.md")
    work.refresh(ws)
    ignored = (ws.root / ".gitignore").read_text("utf-8").splitlines()
    assert "/journal.md" in ignored and "/.journal.md.*" in ignored


def test_headings_that_end_in_a_hash(ws: Workspace) -> None:
    work.refresh(ws)
    typed(ws, "## inbox\n", "## C\n- c\n\n## C#\n- sharp\ndone\n\n## inbox\n")
    board = work.refresh(ws).board
    assert [t.title for t in board.open_threads()] == ["C"]
    assert board.threads["c-2"].card == ["- sharp"]
    assert work.open_thread(ws, "F#", target="docs").title == "F#"
    with pytest.raises(work.WorkError, match="cannot be a heading"):
        work.open_thread(ws, "F #")
    # A line of a log that no brainkit can use stops nothing.
    work._record(ws, work.published(ws), [{"op": "edit", "hunks": 3}, {"op": "open"}])
    assert "F#" in shown(ws)
    assert work.refresh(ws).board.threads


def test_an_answer_typed_before_its_question_arrived(trio: Trio) -> None:
    rounds(trio)
    hub = trio.be("hub")
    work.open_thread(hub, "Login")
    ask = work.ask(hub, "login", "Ship?", meanwhile="waits")
    typed(trio.be("alpha"), "## inbox\n", f"## inbox\nanswer {ask.id}: yes\n")
    rounds(trio)
    rounds(trio, "hub", "alpha")
    board = work.published(trio.be("hub"))
    assert [a.text for a in board.asks[ask.id].answers] == ["yes"]
    assert "answer w-" not in board.text


def test_a_stop_between_a_command_and_the_file(
    ws: Workspace, monkeypatch: pytest.MonkeyPatch
) -> None:
    work.open_thread(ws, "Login")
    typed(ws, "## Login\n", "## Login\n- [ ] once\n")
    with monkeypatch.context() as cut:

        def stop(*_a: object, **_k: object) -> None:
            raise RuntimeError("power")

        cut.setattr(work, "_remember", stop)
        with pytest.raises(RuntimeError):
            work.add(ws, "login", "from an agent")
    work._record(ws, work.published(ws), [{"op": "add", "text": "a command"}])
    work.refresh(ws)
    edits = [r for _at, r in work._rows(ws.state / work.LOG_FILENAME) if "save" in r]
    assert len(edits) == 1
    assert shown(ws).count("- [ ] once") == 1


def test_a_record_the_owner_had_forgotten_stays_forgotten(ws: Workspace) -> None:
    work.open_thread(ws, "Login")
    slug = work.finish(ws, "login", "x -> ok").filed
    bronze.normalize(ws)
    at = ("--workspace", str(ws.root), "forget")
    assert main([*at, slug]) == 0
    assert main([*at, slug, "--purge", "--yes"]) == 0
    work.open_thread(ws, "Login")
    work.finish(ws, "login", "y -> ok")
    assert "had its record forgotten" in work.overview_path(ws).read_text("utf-8")
    assert not [i for i in bronze.items(ws) if i.channel == work.CHANNEL]
    assert not work.refresh(ws).said


def test_a_public_output_hears_nothing_of_new_private_records(ws: Workspace) -> None:
    wscli.now(ws)
    work.open_thread(ws, "Login")
    work.finish(ws, "login", "x -> ok")
    bronze.normalize(ws)
    assert "threads" not in wscli.now(ws, mark=False, public_output="site")
    assert "threads 1" in wscli.now(ws)


def saved(ws: Workspace, text: str) -> work.Board:
    work.list_path(ws).write_text(text, encoding="utf-8")
    return work.refresh(ws).board


def test_an_old_buffer_with_another_heading_does_not_answer_again(
    ws: Workspace,
) -> None:
    work.open_thread(ws, "Trip")
    ask = work.ask(ws, "trip", "Go?", meanwhile="waits")
    typed(ws, "## Trip\n", f"## Trip\nanswer {ask.id}: yes\n")
    buffer = work.list_path(ws).read_text("utf-8")
    work.refresh(ws)
    work.answer(ws, ask.id, "no")
    board = saved(ws, buffer.replace("## Trip\n", "## Trip plans\n"))
    assert [a.text for a in board.asks[ask.id].answers] == ["yes", "no"]
    assert board.threads["trip"].title == "Trip plans"


def test_lines_that_move_and_stand_there_twice(ws: Workspace) -> None:
    work.refresh(ws)
    typed(ws, "## inbox\n", "## Trip\n- [ ] F\n- [ ] H\n- [ ] H\n\n## inbox\n")
    work.refresh(ws)
    buffer = work.list_path(ws).read_text("utf-8")
    work.add(ws, "", "from an agent")
    board = saved(
        ws,
        buffer.replace("- [ ] F\n- [ ] H\n- [ ] H\n", "- [ ] visa\n- [ ] H\n- [ ] F\n"),
    )
    assert "- [ ] visa" in board.text and "- [ ] F" in board.text


def test_an_edit_that_cannot_be_placed_ends_up_in_the_inbox(
    ws: Workspace, monkeypatch: pytest.MonkeyPatch
) -> None:
    work.open_thread(ws, "Trip")

    def broken(*_a: object, **_k: object) -> None:
        raise RuntimeError("a bug")

    monkeypatch.setattr(worklist, "merge", broken)
    typed(ws, "## Trip\n", "## Trip\n- [ ] visa\n")
    text = work.refresh(ws).board.text
    assert text.index("- [ ] visa") > text.index("## inbox")


def test_an_editor_that_never_reloads(
    ws: Workspace, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Its text is older than the list, and it knows of everything that was
    typed into it: a tick that is taken back is taken back."""
    monkeypatch.setattr(work, "_QUIET_SECONDS", -1)
    work.refresh(ws)
    text = work.list_path(ws).read_text("utf-8")
    first = text.replace("## inbox\n", "## inbox\n- [ ] passport\n")
    saved(ws, first)
    mark = work._unmarked(first)[1]
    assert mark != work._unmarked(work.list_path(ws).read_text("utf-8"))[1]
    saved(ws, first.replace("- [ ] passport", "- [x] passport"))
    work.add(ws, "", "from an agent")
    board = saved(ws, first)
    assert board.text.count("passport") == 1 and "- [ ] passport" in board.text
    assert "from an agent" in board.text


def test_done_is_about_the_section_it_stands_in(ws: Workspace) -> None:
    work.refresh(ws)
    typed(
        ws,
        "## inbox\n",
        "## Draft plan\n- [ ] draft\n\n## draft-plan\n- [ ] send\ndone\n\n## inbox\n",
    )
    board = work.refresh(ws).board
    assert [t.title for t in board.open_threads()] == ["Draft plan"]
    assert board.threads["draft-plan-2"].card == ["- [ ] send"]


def test_two_sections_with_one_heading_become_one(ws: Workspace) -> None:
    work.refresh(ws)
    typed(ws, "## inbox\n", "## Trip\n- [ ] F\n\n## Trip\n- [ ] H\n\n## inbox\n- a\n")
    buffer = work.list_path(ws).read_text("utf-8")
    text = work.refresh(ws).board.text
    assert text.count("## Trip") == 1 and "## Trip\n- [ ] F\n- [ ] H\n" in text
    text = saved(ws, buffer.replace("- [ ] H", "- [x] H")).text
    assert "## Trip\n- [ ] F\n- [x] H\n" in text


def test_a_stop_and_then_another_save(
    ws: Workspace, monkeypatch: pytest.MonkeyPatch
) -> None:
    work.refresh(ws)
    typed(ws, "## inbox\n", "## Trip\n- [x] pack\ndone\n\n## inbox\n")
    with monkeypatch.context() as cut:

        def stop(*_a: object, **_k: object) -> None:
            raise RuntimeError("power")

        cut.setattr(work, "_remember", stop)
        with pytest.raises(RuntimeError):
            work.refresh(ws)
    typed(ws, "## inbox\n", "## inbox\n- one more\n")
    board = work.refresh(ws).board
    assert "- one more" in board.text and "Trip" not in board.text
    thread = board.threads["trip"]
    assert thread.status == "done" and not thread.entries
    (item,) = [i for i in bronze.items(ws) if i.channel == work.CHANNEL]
    assert len(item.revisions) == 1


def test_answers_that_differ_in_case_are_two(trio: Trio) -> None:
    rounds(trio)
    work.open_thread(trio.be("hub"), "Login")
    ask = work.ask(trio.be("hub"), "login", "Which branch?", meanwhile="waits")
    rounds(trio, "hub", "alpha", "beta")
    work.answer(trio.be("alpha"), ask.id, "Release")
    work.answer(trio.be("beta"), ask.id, "release")
    rounds(trio)
    with pytest.raises(work.WorkError, match="two different answers"):
        work.take(trio.be("hub"), ask.id)


def test_brainkits_own_files_are_private_when_they_are_captured(
    ws: Workspace,
) -> None:
    work.open_thread(ws, "IndigoMerger")
    (board,) = ws.state.glob(work.BOARD_PATTERN)
    (ws.root.parent / "copy.json").write_bytes(board.read_bytes())
    main(["--workspace", str(ws.root), "capture", str(ws.root.parent / "copy.json")])
    main(["--workspace", str(ws.root), "capture", str(ws.state)])
    held = [i for i in bronze.items(ws) if i.channel != work.CHANNEL]
    assert held and all(is_private(i.latest.sensitivity) for i in held)


def test_a_copy_of_the_list_is_not_committed_under_any_name(ws: Workspace) -> None:
    local = ws.root / ".brainkit" / "local.toml"
    local.write_text('[git]\nmode = "local"\n', encoding="utf-8")
    ws = wsp.load(ws.root)
    work.open_thread(ws, "IndigoMerger")
    (ws.root / "journal.md").write_bytes(work.list_path(ws).read_bytes())
    (ws.root / "now-old.md").write_bytes(work.overview_path(ws).read_bytes())
    sync.commit(ws, "all")
    listed = subprocess.run(
        ["git", "-C", str(ws.root), "ls-files"], capture_output=True, text=True
    ).stdout.split()
    assert "brainkit.toml" in listed
    assert not {"journal.md", "now-old.md", "work/todo.md"} & set(listed)


def test_a_public_repository_in_the_work_folder(ws: Workspace) -> None:
    with (ws.root / wsp.PROFILE_FILENAME).open("a", encoding="utf-8") as profile:
        profile.write(
            '\n[repos.site]\npath = "work"\n[targets.site]\nrepo = "site"\n'
            'paths = ["docs/**"]\naudience = "public"\n'
        )
    with pytest.raises(work.WorkError, match="is in the public output 'site'"):
        work.open_thread(wsp.load(ws.root), "Secret")


def test_a_next_step_that_is_taken_back_in_an_old_window(
    ws: Workspace, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(work, "_QUIET_SECONDS", -1)
    work.open_thread(ws, "Ship", step="Hold")
    text = work.list_path(ws).read_text("utf-8")
    saved(ws, text.replace("next: Hold", "next: Go"))
    work.add(ws, "", "from an agent")
    board = saved(ws, text.replace("## inbox\n", "## inbox\n- remind me\n"))
    assert "next: Hold" in board.text and "next: Go" not in board.text
    assert "- remind me" in board.text and "from an agent" in board.text


def test_what_is_said_after_a_thread_was_filed_goes_into_its_record(
    trio: Trio,
) -> None:
    rounds(trio)
    work.open_thread(trio.be("hub"), "Refund")
    ask = work.ask(trio.be("hub"), "refund", "Pay?", meanwhile="waits")
    rounds(trio, "hub", "alpha")
    typed(
        trio.be("alpha"),
        "## Refund\n",
        f"## Refund\n- [x] reference R3902\nanswer {ask.id}: by bank\n",
    )
    work.finish(trio.be("hub"), "refund", by=work.OWNER)
    rounds(trio)
    hub = trio.be("hub")
    (item,) = [i for i in bronze.items(hub) if i.channel == work.CHANNEL]
    text = item.payload.read_text("utf-8")
    assert "reference R3902" in text and "by bank" in text


def test_an_instruction_in_a_section_that_moved_is_not_said_again(
    ws: Workspace,
) -> None:
    work.open_thread(ws, "Trip")
    work.open_thread(ws, "House")
    work.add(ws, "house", "paint")
    work.add(ws, "house", "sweep")
    ask = work.ask(ws, "trip", "Go?", meanwhile="waits")
    typed(ws, "## Trip\n", f"## Trip\nanswer {ask.id}: yes\n")
    buffer = work.list_path(ws).read_text("utf-8")
    work.refresh(ws)
    work.answer(ws, ask.id, "no")
    section = f"## Trip\nanswer {ask.id}: yes\n\n"
    assert section in buffer
    moved = buffer.replace(section, "").replace("## inbox\n", f"{section}## inbox\n")
    board = saved(ws, moved)
    assert [a.text for a in board.asks[ask.id].answers] == ["yes", "no"]


def test_a_second_heading_that_is_corrected_later(ws: Workspace) -> None:
    work.refresh(ws)
    typed(ws, "## inbox\n", "## Trip\n- flights\n\n## Trip\n- hotel\n\n## inbox\n")
    buffer = work.list_path(ws).read_text("utf-8")
    work.refresh(ws)
    fixed = buffer.replace("## Trip\n- hotel\n", "## Hotel\n- hotel\ndone\n")
    board = saved(ws, fixed)
    assert [t.title for t in board.open_threads()] == ["Trip"]
    assert "- flights" in board.text and "- hotel" not in board.text
    assert board.threads["hotel"].card == ["- hotel"]


def test_records_captured_from_another_brain_are_private(
    ws: Workspace, tmp_path: Path
) -> None:
    work.open_thread(ws, "IndigoMerger")
    work.finish(ws, "indigomerger", "x -> ok")
    bronze.normalize(ws)
    other = wsp.init(tmp_path / "other", name="other")[0]
    with (other.root / wsp.PROFILE_FILENAME).open("a", encoding="utf-8") as profile:
        profile.write(
            f'\n[links.acme]\npath = "{ws.root}"\ninclude = ["**/*.md"]\n'
            'sensitivity = "public"\n'
        )
    other = wsp.load(other.root)
    assert main(["--workspace", str(other.root), "capture", str(ws.root)]) == 0
    assert main(["--workspace", str(other.root), "links", "scan"]) == 0
    named = [i for i in bronze.items(other) if "Indigo" in i.payload.read_text("utf-8")]
    assert named and all(is_private(i.latest.sensitivity) for i in named)


def test_a_public_file_in_the_work_folder(ws: Workspace) -> None:
    with (ws.root / wsp.PROFILE_FILENAME).open("a", encoding="utf-8") as profile:
        profile.write(
            '\n[targets.post]\npath = "work/release.md"\naudience = "public"\n'
        )
    with pytest.raises(work.WorkError, match="is in the public output 'post'"):
        work.open_thread(wsp.load(ws.root), "Secret")


def test_an_older_done_does_not_close_newer_work(trio: Trio) -> None:
    rounds(trio)
    work.open_thread(trio.be("hub"), "Login")
    rounds(trio, "hub", "alpha")
    work.finish(trio.be("alpha"), "login", "x -> ok")
    typed(trio.be("hub"), "## Login\n", "## Login\nnext: one more\n- and this\n")
    work.refresh(trio.be("hub"))
    rounds(trio)
    board = work.published(trio.be("hub"))
    assert [t.id for t in board.open_threads()] == ["login"]
    assert "next: one more\n- and this" in board.text


def test_a_next_step_that_differs_in_case(ws: Workspace) -> None:
    work.open_thread(ws, "Ship", step="Deploy release")
    work.set_next(ws, "ship", "Deploy Release")
    assert "next: Deploy Release" in shown(ws)


def test_a_log_that_was_cut_in_the_middle_of_a_save(
    ws: Workspace, monkeypatch: pytest.MonkeyPatch
) -> None:
    work.open_thread(ws, "Trip")
    ask = work.ask(ws, "trip", "Go?", meanwhile="waits")
    typed(ws, "## Trip\n", f"## Trip\n- [x] pack\nanswer {ask.id}: yes\ndone\n")
    log = ws.state / work.LOG_FILENAME
    before = log.read_bytes()
    with monkeypatch.context() as cut:

        def stop(*_a: object, **_k: object) -> None:
            raise RuntimeError("power")

        cut.setattr(work, "_remember", stop)
        with pytest.raises(RuntimeError):
            work.refresh(ws)
    added = log.read_bytes()[len(before) :].split(b"\n")
    log.write_bytes(before + added[0] + b"\n" + added[1][:40])
    board = work.refresh(ws).board
    assert board.threads["trip"].status == "done"
    assert [a.text for a in board.asks[ask.id].answers] == ["yes"]
    assert board.threads["trip"].card == ["- [x] pack"]


def test_was_names_a_thread_that_is_still_there(ws: Workspace) -> None:
    work.open_thread(ws, "Trip")
    typed(ws, "## inbox\n", "## Hotel\nwas: Trip\n\n## inbox\n")
    board = work.refresh(ws).board
    assert [t.title for t in board.open_threads()] == ["Trip", "Hotel"]
    assert "was: Trip" in board.text  # nothing was done with it, so it stays


def test_a_public_update_does_not_carry_the_list(ws: Workspace) -> None:
    work.open_thread(ws, "Secret")
    with (ws.root / wsp.PROFILE_FILENAME).open("a", encoding="utf-8") as profile:
        profile.write('\n[targets.site]\npath = "site"\naudience = "public"\n')
    ws = wsp.load(ws.root)
    copy = work.list_path(ws).read_text("utf-8")
    problems = targets._content_problems(ws, targets.get(ws, "site"), copy)
    assert any("copy of the work list" in problem for problem in problems)


def test_a_line_that_is_deleted_in_a_window_that_stayed_open(
    ws: Workspace, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(work, "_QUIET_SECONDS", -1)
    work.refresh(ws)
    text = work.list_path(ws).read_text("utf-8")
    saved(ws, text.replace("## inbox\n", "## inbox\n- buy milk\n"))
    work.add(ws, "", "from an agent")
    board = saved(ws, text)
    assert "buy milk" not in board.text and "from an agent" in board.text


# --- round 4 --------------------------------------------------------------------


def apart(base: str, *edits: str) -> work.Board:
    """Each of ``edits`` typed into ``base`` on a machine of its own, unheard of
    by the others; the first is the oldest."""

    def edit(me: str, day: int, old: str, new: str) -> work.Change:
        before = worklist.split(old)
        hunks = worklist.diff(before, worklist.split(new))
        row = {
            "op": "edit",
            "by": work.OWNER,
            "at": f"2026-12-{day:02}T10:00:00.000000+00:00",
            "base": worklist.digest(before),
            "hunks": [hunk.to_json() for hunk in hunks],
        }
        return work._change(me, row)

    board = work.compose(work.Board(text=""), [edit("hub", 1, "", base)], "9999")
    assert board.text.strip() == base.strip()
    changes = [
        edit(f"m{n}", 2 + n, board.text, new) for n, new in enumerate(edits, start=1)
    ]
    return work.compose(board, changes, "9999")


TWO = "# Work\n\n## Alpha\n- [ ] a1\n\n## Beta\n- [ ] b1\n\n## inbox\n"


def test_done_under_another_heading_is_not_taken_for_the_old_one(
    ws: Workspace,
) -> None:
    work.refresh(ws)
    saved(ws, "# Work\n\n## Alpha\n- [ ] a1\n\n## Beta\n- [ ] b1\n## inbox\n")
    typed(ws, "- [ ] a1\n", "- [ ] a1\ndone\n")
    buffer = work.list_path(ws).read_text("utf-8")
    assert [t.title for t in work.refresh(ws).board.open_threads()] == ["Beta"]
    stale = buffer.replace("## Alpha\n- [ ] a1\ndone\n\n", "")
    board = saved(ws, stale.replace("- [ ] b1\n", "- [ ] b1\ndone\n\n"))
    assert not board.open_threads()


def test_a_quoted_or_published_copy_of_the_list_is_known_too(ws: Workspace) -> None:
    local = ws.root / ".brainkit" / "local.toml"
    local.write_text('[git]\nmode = "local"\n', encoding="utf-8")
    with (ws.root / wsp.PROFILE_FILENAME).open("a", encoding="utf-8") as profile:
        profile.write('\n[targets.site]\npath = "site"\naudience = "public"\n')
    ws = wsp.load(ws.root)
    work.open_thread(ws, "IndigoMerger")
    (board,) = ws.state.glob(work.BOARD_PATTERN)
    quoted = "".join(
        f"> {line}\n" for line in work.list_path(ws).read_text("utf-8").splitlines()
    )
    (ws.root / "old.json").write_bytes(board.read_bytes())
    (ws.root / "mail.md").write_text(quoted, encoding="utf-8")
    sync.commit(ws, "all")
    listed = subprocess.run(
        ["git", "-C", str(ws.root), "ls-files"], capture_output=True, text=True
    ).stdout.split()
    assert "brainkit.toml" in listed and not {"old.json", "mail.md"} & set(listed)
    site = targets.get(ws, "site")
    for added, said in ((quoted, ""), (board.read_text("utf-8"), ""), ("x", quoted)):
        problems = targets._content_problems(ws, site, added, said)
        assert any("copy of the work list" in problem for problem in problems)


def test_the_list_is_private_also_without_its_mark(ws: Workspace) -> None:
    path = work.list_path(ws)
    path.parent.mkdir()
    path.write_text("## IndigoMerger\n- call the bank\n", encoding="utf-8")
    assert main(["--workspace", str(ws.root), "capture", str(path)]) == 0
    assert [is_private(i.latest.sensitivity) for i in bronze.items(ws)] == [True]


def test_the_title_of_the_list_is_not_a_thread(ws: Workspace) -> None:
    path = work.list_path(ws)
    path.parent.mkdir()
    path.write_text("# Work\n\nWeekly notes.\n\n## Launch\n- [ ] Ship\n", "utf-8")
    board = work.refresh(ws).board
    assert [t.title for t in board.open_threads()] == ["Launch"]
    assert "Weekly notes." in board.text and board.text.count("# Work") == 1
    renamed = TWO.replace("# Work", "# My work")
    board = apart(TWO, TWO.replace("a1", "a1, today"), renamed)
    assert [t.title for t in board.open_threads()] == ["Alpha", "Beta"]


def test_a_line_that_moved_and_was_deleted_stands_elsewhere_too() -> None:
    beta = "\n## Beta\n- [ ] tests\n"
    board = apart(
        f"## Alpha\n- [ ] tests\n- [ ] ship\n- [ ] pack\n{beta}",
        f"## Alpha\n- [ ] ship\n- [ ] pack\n{beta}",
        f"## Alpha\n- [ ] ship\n- [ ] pack\n- [ ] tests\n{beta}",
    )
    assert "- [ ] tests" in worklist.body(board.lines(), "Alpha")
    assert "- [ ] tests" in worklist.body(board.lines(), "Beta")


@pytest.mark.parametrize("more", ["", "- [ ] a2\n"])
def test_a_thread_renamed_here_and_moved_there_is_one_thread(more: str) -> None:
    alpha, beta = "## Alpha\n- [ ] a1\n\n", "## Beta\n- [ ] b1\n- [ ] b2\n- [ ] b3\n\n"
    board = apart(
        f"{alpha}{beta}## inbox\n",
        f"## Alpha v2\n- [ ] a1\n{more}\n{beta}## inbox\n",
        f"{beta}{alpha}## inbox\n",
    )
    assert {t.title for t in board.open_threads()} == {"Alpha v2", "Beta"}
    body = worklist.body(board.lines(), "Alpha v2")
    assert "- [ ] a1" in body and (not more or "- [ ] a2" in body)


def test_a_rename_to_a_name_that_was_given_elsewhere_meanwhile() -> None:
    base = "# Work\n\n## Alpha\n- [ ] a1\n\n## inbox\n"
    board = apart(
        base,
        base.replace("## inbox", "## Beta\n- [ ] b1\n\n## inbox"),
        base.replace("## Alpha", "## Beta"),
    )
    assert worklist.titles(board.lines()).count("Beta") == 1
    body = worklist.body(board.lines(), "Beta")
    assert "- [ ] a1" in body and "- [ ] b1" in body


def test_an_answer_that_was_used_while_another_was_given_is_told(trio: Trio) -> None:
    rounds(trio)
    work.open_thread(trio.be("hub"), "Login")
    ask = work.ask(trio.be("hub"), "login", "Where?", meanwhile="waits")
    rounds(trio, "hub", "alpha", "beta")
    work.answer(trio.be("alpha"), ask.id, "staging")
    work.answer(trio.be("beta"), ask.id, "production")
    assert work.take(trio.be("alpha"), ask.id)[1] == "staging"
    rounds(trio)
    (thread,) = work.published(trio.be("hub")).open_threads()
    told = " ".join(entry.text for entry in thread.entries)
    assert "staging" in told and "production" in told


def test_a_new_name_and_a_new_step_in_one_save() -> None:
    base = "## Alpha\nnext: agent step\n- [ ] a1\n"
    board = apart(base, base.replace("Alpha", "Alpha v2").replace("agent", "my own"))
    (thread,) = board.open_threads()
    assert thread.title == "Alpha v2" and thread.next_at.startswith("2026-12-03")


def test_a_tick_in_a_second_window_keeps_what_the_first_added(ws: Workspace) -> None:
    work.refresh(ws)
    saved(ws, "## Trip\n- [ ] pack\n\n## inbox\n")
    second = work.list_path(ws).read_text("utf-8")
    typed(ws, "- [ ] pack\n", "- [ ] pack\n- [ ] book the train\n")
    work.refresh(ws)
    work.add(ws, "trip", "from an agent")
    board = saved(ws, second.replace("- [ ] pack", "- [x] pack"))
    assert "- [x] pack" in board.text and "book the train" in board.text
    assert "from an agent" in board.text


def test_the_same_word_under_a_heading_that_stood_there_too() -> None:
    """The comparison of two texts can pair a ``done`` with one of another
    thread: what it is about decides."""
    raw = ["## Alpha", "- a1", "done", "", "## Beta", "- b1", "## inbox"]
    base = work._Version(1, "m1", raw, frozenset({2}), [x for x in raw if x != "done"])
    board = work.Board(text="## Beta\n- b1\n\n## inbox\n")
    lines = ["## Beta", "- b1", "done", "", "## inbox"]
    text, said, _taken = work._spoken(lines, board, {}, base)
    assert [(row["op"], row["name"]) for row in said] == [("done", "Beta")]
    assert "done" not in text
