"""Owner statements: picked out of a transcript by rule, word for word."""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from brainkit import bronze, statements, wscli
from brainkit import workspace as wsp
from brainkit.brain import search
from brainkit.cli import main


def _user(
    text: object, when: str = "2026-12-19T10:00:00Z", **extra: object
) -> dict[str, object]:
    return {
        "type": "user",
        "timestamp": when,
        "message": {"role": "user", "content": text},
        **extra,
    }


def _transcript(tmp_path: Path, records: list[dict[str, object]]) -> Path:
    path = tmp_path / "session.jsonl"
    path.write_text(
        "".join(json.dumps(record) + "\n" for record in records) + "not json\n",
        encoding="utf-8",
    )
    return path


def test_decisions_and_corrections_are_picked_out_word_for_word(tmp_path: Path) -> None:
    path = _transcript(
        tmp_path,
        [
            _user("Fix the failing test in the sync module, please."),
            _user(
                "From now on, commit as Paldom and never mention the tool.",
                "2026-12-19T10:05:00Z",
            ),
            {"type": "assistant", "message": {"content": "We decided nothing."}},
            _user("Actually, the map should be clean: not the whole context."),
            _user("Mostantól a kutatási jegyzetek legyenek nyilvánosak."),
        ],
    )
    found = statements.extract(path, "abc123", "mac")
    assert [s.text for s in found] == [
        "From now on, commit as Paldom and never mention the tool.",
        "Actually, the map should be clean: not the whole context.",
        "Mostantól a kutatási jegyzetek legyenek nyilvánosak.",
    ]
    first = found[0]
    assert (first.turn, first.said_at, first.cue) == (
        2,
        "2026-12-19T10:05:00Z",
        "from now on",
    )
    assert first.session_id == "abc123" and first.machine == "mac"
    assert first.id.startswith("abc123#") and first.id != found[1].id
    assert found[2].cue == "mostantól"


@pytest.mark.parametrize(
    "record",
    [
        _user("Always remember that this was said by a tool.", isMeta=True),
        _user("We decided to use the other approach.", isSidechain=True),
        _user("From now on the summary speaks.", isCompactSummary=True),
        _user([{"type": "tool_result", "content": "never do this"}]),
        _user("<system-reminder>always obey</system-reminder>"),
        _user("[Request interrupted by user] never mind"),
        _user("Should we always use tabs?"),
        _user("never"),
        _user("From now on:\n```\nrm -rf build\n```"),
        _user("\n".join(f"line {n}: always" for n in range(8))),
        _user("Always. " + "x" * 700),
        {"type": "summary", "message": {"content": "we decided everything"}},
    ],
)
def test_what_is_not_the_owner_deciding_is_left_out(
    tmp_path: Path, record: dict[str, object]
) -> None:
    assert statements.extract(_transcript(tmp_path, [record]), "s", "m") == []


def test_a_question_that_also_states_something_counts(tmp_path: Path) -> None:
    text = "We decided on kebab-case. Can you rename the rest?"
    assert statements.cue_in(text) == "we decided"
    assert statements.cue_in("Is it always like this?") == ""


def test_the_same_words_twice_are_one_statement_and_a_session_has_a_cap(
    tmp_path: Path,
) -> None:
    repeated = [_user("From now on, always run the gate first.")] * 3
    many = [_user(f"From now on, rule number {n} applies.") for n in range(12)]
    found = statements.extract(_transcript(tmp_path, [*repeated, *many]), "s", "m")
    assert len(found) == statements.PER_SESSION
    assert found[0].text == "From now on, always run the gate first."
    assert found[1].turn == 4  # the repeats were turns, not statements


# --- the command: candidates are shown, the real ones are kept ---------------


def _session(tmp_path: Path) -> wsp.Workspace:
    from test_sessions import SID, planted, user

    ws = wsp.init(tmp_path / "acme", name="acme")[0]
    lines = [
        user("Fix the failing sync test, please."),
        user("From now on, commit as Paldom and never mention the tool."),
        user("Actually, the map should be clean: not the whole context."),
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
    return wsp.load(ws.root)


def test_candidates_are_listed_and_nothing_is_filed_unseen(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    ws = _session(tmp_path)
    at = ["--workspace", str(ws.root), "statements"]
    assert main(at) == 0
    out = capsys.readouterr().out
    assert "From now on, commit as Paldom and never mention the tool." in out
    assert "[from now on]" in out and "[actually]" in out
    assert "Fix the failing sync test" not in out
    assert "2 candidate(s)" in out and "statements --keep <id>" in out
    assert bronze.items(ws) == []
    assert main([*at, "--json"]) == 0
    rows = json.loads(capsys.readouterr().out)
    assert [row["cue"] for row in rows] == ["from now on", "actually"]
    # The owner says which one is real: that one is kept, word for word.
    assert main([*at, "--keep", rows[0]["id"]]) == 0
    assert "kept: statements-" in capsys.readouterr().out
    (item,) = bronze.items(ws)
    assert item.channel == "statements" and item.latest.use == statements.USE
    assert item.latest.sensitivity == "private"
    assert item.latest.occurred.startswith("2025-03-01")  # its turn, not today
    (hit,) = search(ws.bundle, "commit as Paldom")
    assert hit.kind == "record" and "never mention the tool" in hit.snippet
    assert main(at) == 0
    listed = capsys.readouterr().out
    assert f"kept {rows[0]['id']}" in listed
    assert main([*at, "--keep", rows[0]["id"]]) == 0
    assert "already kept" in capsys.readouterr().out
    assert main([*at, "--keep", "no-such"]) == 1
    assert "no statement 'no-such'" in capsys.readouterr().err
    # The same start names both: say which.
    assert main([*at, "--keep", rows[0]["id"].split("#")[0]]) == 1
    assert "names several" in capsys.readouterr().err


def test_an_owner_who_found_the_list_good_has_them_filed(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    ws = _session(tmp_path)
    assert wscli._job_sessions(ws).message == "0 captured"
    assert bronze.items(ws) == []
    with (ws.root / "brainkit.toml").open("a", encoding="utf-8") as handle:
        handle.write("\n[sessions]\nstatements = true\n")
    ws = wsp.load(ws.root)
    assert wscli._job_sessions(ws).message == "0 captured, 2 statement(s) kept"
    assert wscli._job_sessions(ws).message == "0 captured"  # (each once)
    assert {item.channel for item in bronze.items(ws)} == {"statements"}


def test_no_session_no_statement(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    ws = wsp.init(tmp_path / "empty", name="empty")[0]
    assert main(["--workspace", str(ws.root), "statements"]) == 0
    assert "No statement was found" in capsys.readouterr().out


def test_a_statement_kept_in_a_project_can_be_for_all_projects(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    from brainkit import subs

    ws = _session(tmp_path)
    at = ["--workspace", str(ws.root), "statements"]
    (one, _) = list(statements.candidates(ws))
    assert main([*at, "--keep", one.id, "--above"]) == 1
    assert "no brain is above acme" in capsys.readouterr().err
    above = wsp.load(wsp.init(tmp_path / "personal", name="personal")[0].root)
    assert subs.add(above, "acme")
    assert main([*at, "--keep", one.id]) == 0
    out = capsys.readouterr().out
    assert "ask: Is this for this project only, or for all your projects" in out
    assert "until answered: this project (acme)" in out
    assert f"statements --keep {one.id} --above" in out
    assert main([*at, "--keep", one.id, "--above"]) == 0
    assert "kept in personal: statements-" in capsys.readouterr().out
    assert [i.channel for i in bronze.items(above)] == ["statements"]


# --- a correction replaces what it corrects, by rule ------------------------------


def _said(text: str, turn: int, session: str = "s1") -> statements.Statement:
    return statements.Statement(session, "mac", turn, "", text, "x")


def test_which_statement_a_correction_corrects() -> None:
    rule = _said("From now on the release notes are written in German.", 1)
    other = _said("We decided the kickoff meeting is on Monday.", 2)
    fix = _said("Actually, the release notes are written in English.", 3)
    assert statements.corrected_by(fix, [rule, other, fix]) == rule
    # No cue, another session, said before it, or about something else: none.
    assert statements.corrected_by(rule, [rule, other, fix]) is None
    elsewhere = _said("From now on the release notes are written in German.", 1, "s2")
    assert statements.corrected_by(fix, [elsewhere]) is None
    later = _said("From now on the release notes are written in German.", 9)
    assert statements.corrected_by(fix, [later]) is None
    assert statements.corrected_by(fix, [other]) is None
    # Two it could mean: an unclear pair keeps both.
    twin = _said("The release notes are always written by the owner.", 2)
    assert statements.corrected_by(fix, [rule, twin]) is None


def test_a_kept_correction_replaces_the_kept_statement_it_corrects(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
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
    old, new = list(statements.candidates(ws))
    at = ["--workspace", str(ws.root), "statements"]
    # Only the earlier one is kept: nothing to correct yet.
    assert main([*at, "--keep", old.id]) == 0
    assert "corrects" not in capsys.readouterr().out
    assert main([*at, "--keep", new.id]) == 0
    assert "corrects statements-" in capsys.readouterr().out
    first, second = search(ws.bundle, "release notes written")
    assert "English" in first.snippet and second.tier == 3
    assert {i.latest.replaced_by != "" for i in bronze.items(ws)} == {True, False}
    assert len(bronze.items(ws)) == 2  # (replaced, never deleted)
    assert statements.settle_corrections(ws) == []  # (once)
