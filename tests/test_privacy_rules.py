"""The privacy decision: public unless something says otherwise."""

from __future__ import annotations

from pathlib import Path

import pytest

from brainkit import privacy
from brainkit import workspace as wsp
from brainkit.privacy import Decision
from brainkit.workspace import Workspace


def _ws(tmp_path: Path, extra: str = "") -> Workspace:
    ws, _ = wsp.init(tmp_path / "acme")
    if extra:
        with (ws.root / "brainkit.toml").open("a", encoding="utf-8") as handle:
            handle.write("\n" + extra)
    return wsp.load(ws.root)


def test_nothing_says_otherwise_so_it_is_public(tmp_path: Path) -> None:
    ws = _ws(tmp_path)
    found = privacy.decide(ws, channel="file", name="kickoff.md", text="We ship SSO.")
    assert found == Decision("public")
    assert not found.private and not found.guess


def test_the_owners_word_decides_first(tmp_path: Path) -> None:
    ws = _ws(tmp_path, '[intake]\nsensitivity = "restricted"\n')
    assert privacy.decide(ws, said="public", channel="slack").level == "public"
    said = privacy.decide(ws, said="Private", text="nothing special")
    assert (said.level, said.reason, said.guess) == ("private", "you said so", False)


@pytest.mark.parametrize("channel", ["sessions", "slack", "email", "tickets"])
def test_what_was_said_between_people_is_private_by_channel(
    tmp_path: Path, channel: str
) -> None:
    found = privacy.decide(_ws(tmp_path), channel=channel, text="hello")
    assert found.level == "private" and channel in found.reason and not found.guess


def test_the_profile_can_name_more_private_channels(tmp_path: Path) -> None:
    ws = _ws(tmp_path, '[privacy]\nchannels = ["standup"]\n')
    assert privacy.decide(ws, channel="standup").private
    assert not privacy.decide(ws, channel="web").private


def test_a_connector_source_is_private_unless_it_says_public(tmp_path: Path) -> None:
    ws = _ws(tmp_path)
    pulled = privacy.decide(ws, channel="team-chat", connector=True, source={})
    assert pulled.level == "private" and "connector" in pulled.reason
    noted = privacy.decide(
        ws,
        channel="team-chat",
        connector=True,
        source={"privacy": "private", "use": "decisions and  dates; no names"},
    )
    assert noted.use == "decisions and dates; no names"
    opened = privacy.decide(
        ws, channel="status-page", connector=True, source={"privacy": "public"}
    )
    assert opened.level == "public"


def test_a_watched_folder_is_private_until_it_is_asked_about(tmp_path: Path) -> None:
    ws = _ws(tmp_path)
    new = privacy.decide(ws, channel="acme-drive", source={"path": "~/Drive/Acme"})
    assert new.level == "private" and "not been asked about" in new.reason
    marked = privacy.decide(
        ws, channel="acme-drive", source={"privacy": "private", "use": "the dates"}
    )
    assert (marked.level, marked.use) == ("private", "the dates")
    # An older link table said it with `sensitivity`; that is still its answer.
    old = privacy.decide(ws, channel="docs", source={"sensitivity": "internal"})
    assert old.level == "internal"
    # Marked public, a file in it is still judged by what it says.
    public = {"privacy": "public"}
    assert privacy.decide(ws, channel="docs", source=public).level == "public"
    marked_itself = privacy.decide(
        ws, channel="docs", source=public, text="STRICTLY CONFIDENTIAL\nQ3 numbers"
    )
    assert marked_itself.level == "private" and marked_itself.guess


def test_a_private_path_and_a_private_term(tmp_path: Path) -> None:
    folder = tmp_path / "Documents" / "Acme"
    (folder / "deep").mkdir(parents=True)
    ws = _ws(
        tmp_path,
        f'[privacy]\nterms = ["Acme Corp", "Project Falcon"]\npaths = ["{folder}"]\n',
    )
    under = privacy.decide(ws, channel="file", path=folder / "deep" / "x.md")
    assert under.private and str(folder) in under.reason and not under.guess
    assert not privacy.decide(ws, channel="file", path=tmp_path / "other.md").private
    named = privacy.decide(ws, channel="file", text="Call with ACME-corp on Monday.")
    assert named.private and named.found == "Acme Corp" and not named.guess
    assert 'names "Acme Corp"' in named.reason
    by_name = privacy.decide(ws, channel="file", name="project_falcon-notes.md")
    assert by_name.found == "Project Falcon"
    assert not privacy.decide(ws, channel="file", text="An acme of skill.").private


def test_a_brain_that_is_private_as_a_whole(tmp_path: Path) -> None:
    ws = _ws(tmp_path, '[intake]\nsensitivity = "restricted"\n')
    assert privacy.brain_default(ws) == "restricted"
    found = privacy.decide(ws, channel="file", text="Anything.")
    # The profile's own word is kept: an old audience still means what it meant.
    assert (found.level, found.guess) == ("restricted", False)
    assert "private as a whole" in found.reason
    assert privacy.decide(ws, channel="slack").level == "restricted"
    assert (
        privacy.brain_default(_ws(tmp_path / "b", '[intake]\nsensitivity = "public"\n'))
        == ""
    )


@pytest.mark.parametrize(
    ("text", "words"),
    [
        ("CONFIDENTIAL\n\nBoard pack", "CONFIDENTIAL"),
        ("This is strictly confidential.", "strictly confidential"),
        ("Shared under NDA with the vendor.", "under NDA"),
        ("For internal use only", "For internal use only"),
        ("Please do not forward.", "do not forward"),
        ("Szigorúan bizalmas anyag", "bizalmas"),
        ("Belső használatra készült.", "Belső használatra"),
    ],
)
def test_a_text_that_marks_itself_is_a_guess_the_owner_is_asked_about(
    tmp_path: Path, text: str, words: str
) -> None:
    found = privacy.decide(_ws(tmp_path), channel="file", text=text)
    assert (found.level, found.guess, found.found) == ("private", True, words)
    assert words in found.reason


@pytest.mark.parametrize(
    "text",
    [
        "Confidential computing protects data in use.",
        "A survey of NDA templates on the public web.",
        "The internal combustion engine.",
        "How to keep a secret: a short history.",
    ],
)
def test_a_text_about_such_things_is_not_marked(tmp_path: Path, text: str) -> None:
    assert privacy.marker(text) == ""
    assert privacy.decide(_ws(tmp_path), channel="web", text=text) == Decision("public")


def test_labels_as_a_person_reads_them() -> None:
    for old in ("client", "internal", "restricted", "private", "Confidential?"):
        assert privacy.is_private(old) and privacy.shown(old) == "private"
    for none in ("public", "", None):
        assert not privacy.is_private(none) and privacy.shown(none) == "public"
    assert privacy.use_line("public", "anything") == ""
    assert privacy.use_line("restricted", "") == (
        "private · no note: do not quote or reuse; ask first"
    )
    assert privacy.use_line("private", " the numbers;\n never name the client ") == (
        "private · use: the numbers; never name the client"
    )


def test_a_source_rule_that_is_not_a_table_says_nothing() -> None:
    assert privacy.source_rule(None) == ("", "")
    assert privacy.source_rule({"privacy": "Private", "use": 3}) == ("private", "")


def test_private_is_a_word_everything_that_takes_a_label_takes(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    from brainkit import bronze
    from brainkit.brain import (
        read_ceiling,
        reading_under,
        search,
        sensitivity_rank,
        set_read_ceiling,
    )
    from brainkit.cli import main

    assert sensitivity_rank("private") == sensitivity_rank("restricted")
    assert sensitivity_rank("private") > sensitivity_rank("internal")
    ws = _ws(
        tmp_path,
        '[targets.notes]\nkind = "notes"\npath = "out"\naudience = "private"\n',
    )
    assert not ws.problems()
    bronze.capture(
        ws,
        b"The renewal is worth 40k.",
        channel="file",
        external_id="deal",
        filename="deal.md",
        sensitivity="private",
    )
    bronze.normalize(ws)
    # As a ceiling it hides nothing; under a lower one a private note is gone.
    set_read_ceiling("private")
    assert read_ceiling() == "private" and search(ws.bundle, "renewal worth")
    with reading_under("internal"):
        assert search(ws.bundle, "renewal worth") == []
    set_read_ceiling("")
    argv = ["--workspace", str(ws.root), "--max-sensitivity"]
    assert main([*argv, "private", "search", "renewal worth"]) == 0
    assert "private" in capsys.readouterr().out
    main([*argv, "public", "search", "renewal worth"])
    assert "40k" not in capsys.readouterr().out
    with pytest.raises(ValueError, match="bad sensitivity 'secret'"):
        set_read_ceiling("secret")
