"""Sweep: every note in scope, in batches, with an account that cannot lie."""

from __future__ import annotations

import re
from pathlib import Path

import pytest

from brainkit import sweep
from brainkit.brain import _frontmatter, set_read_ceiling
from brainkit.sweep import Item, SweepError


def _note(brain: Path, slug: str, body: str, **meta: object) -> Item:
    path = brain / "notes" / "sources" / f"{slug}.md"
    path.parent.mkdir(parents=True, exist_ok=True)
    front = _frontmatter(
        {"title": f"Title of {slug}", "slug": slug, "type": "source", **meta}
    )
    path.write_text(f"{front}\n\n{body}\n", encoding="utf-8")
    return Item("", brain, slug, path)


def _words(path: Path) -> list[str]:
    """The check words a reader finds by reading the whole file."""
    text = path.read_text(encoding="utf-8")
    found = re.findall(r"\[sweep check \d of \d: ([a-z]+-\d\d)\]", text)
    last = re.search(r"\[sweep check, the last of \d: ([^\]]+)\]", text)
    assert last is not None
    return [*found, *last.group(1).split()]


@pytest.fixture
def scope(tmp_path: Path) -> tuple[Path, list[Item]]:
    brain = tmp_path / "brain"
    items = [
        _note(
            brain,
            f"n{n:02d}",
            f"Body of note {n}. " + "word " * 400,
            url=f"https://x.test/{n}",
            published="2026-11-02",
        )
        for n in range(10)
    ]
    return tmp_path / "local", items


def test_a_scope_is_cut_between_notes_into_batches(
    scope: tuple[Path, list[Item]],
) -> None:
    local, items = scope
    started = sweep.start(local, items, scope="everything", batch_chars=5000)
    assert started.notes == 10 and len(started.batches) == 5
    assert [len(batch.entries) for batch in started.batches] == [2, 2, 2, 2, 2]
    assert all(batch.chars <= 5000 for batch in started.batches)
    assert sweep.load(local, started.id).to_json() == started.to_json()
    assert sweep.load(local, started.id[:4]).id == started.id
    assert sweep.status(local, started.id) == (
        f"sweep {started.id} (everything): read 0 of 5 batches, 0 of 10 notes, "
        "0 skipped; not read yet: batch 1, 2, 3, 4, 5"
    )


def test_a_note_longer_than_a_batch_is_a_batch_of_its_own(tmp_path: Path) -> None:
    brain = tmp_path / "brain"
    items = [
        _note(brain, "small", "A few words."),
        _note(brain, "huge", "long " * 3000),
        _note(brain, "after", "A few words."),
    ]
    started = sweep.start(tmp_path / "local", items, scope="x", batch_chars=2000)
    assert [[e.id for e in batch.entries] for batch in started.batches] == [
        ["small"],
        ["huge"],
        ["after"],
    ]


def test_a_batch_is_a_file_and_only_its_check_words_confirm_it(
    scope: tuple[Path, list[Item]],
) -> None:
    local, items = scope
    started = sweep.start(local, items, scope="everything", batch_chars=12_000)
    assert len(started.batches) == 2
    with pytest.raises(SweepError, match="was not written yet: brainkit sweep read"):
        sweep.done(local, started.id, 1, ["amber-10"])
    path, lines, skipped, _ = sweep.read(local, started.id, 1)
    text = path.read_text(encoding="utf-8")
    assert not skipped and lines == text.count("\n") + 1
    assert text.startswith(f"Batch 1 of 2 of sweep {started.id} (everything; full)")
    assert "=== n00 ===\ntitle: Title of n00\nkind: source · date: 2026-11-02" in text
    assert "Body of note 0." in text and "Body of note 4." in text
    assert "Body of note 5." not in text
    words = _words(path)
    assert len(words) == 4 and words == sweep.load(local, started.id).batches[0].words
    # The words are spread through the file: the first is not at its end.
    assert text.index(words[0]) < len(text) / 2 < text.index(words[3])
    with pytest.raises(SweepError, match="2 of its 4 check words are missing"):
        sweep.done(local, started.id, 1, words[:2])
    assert "read 0 of 2 batches" in sweep.status(local, started.id)
    said = sweep.done(local, started.id, 1, [f"{words[0]},", *words[1:], "extra"])
    assert (
        "read 1 of 2 batches, 5 of 10 notes, 0 skipped; not read yet: batch 2" in said
    )
    path, _lines, _, _ = sweep.read(local, started.id, 2)
    assert sweep.done(local, started.id, 2, _words(path)).endswith(
        "read 2 of 2 batches, 10 of 10 notes, 0 skipped"
    )
    with pytest.raises(SweepError, match="has batches 1 to 2, not 3"):
        sweep.read(local, started.id, 3)


def test_a_short_batch_still_has_all_its_check_words(tmp_path: Path) -> None:
    brain = tmp_path / "brain"
    local = tmp_path / "local"
    started = sweep.start(local, [_note(brain, "only", "One note.")], scope="x")
    path, _lines, _, _ = sweep.read(local, started.id, 1)
    assert sorted(_words(path)) == sorted(
        sweep.load(local, started.id).batches[0].words
    )
    assert "read 1 of 1 batches, 1 of 1 notes" in sweep.done(
        local, started.id, 1, _words(path)
    )


def test_what_changed_or_went_away_is_skipped_by_name(
    scope: tuple[Path, list[Item]],
) -> None:
    local, items = scope
    started = sweep.start(local, items, scope="everything", batch_chars=100_000)
    items[2].path.write_text(
        items[2].path.read_text(encoding="utf-8") + "\nAdded later.\n", "utf-8"
    )
    items[7].path.unlink()
    path, _lines, skipped, _ = sweep.read(local, started.id, 1)
    assert skipped == ["n02", "n07"]
    text = path.read_text(encoding="utf-8")
    assert "=== n02 ===" not in text and "Added later." not in text
    said = sweep.done(local, started.id, 1, _words(path))
    assert said.endswith("read 1 of 1 batches, 8 of 10 notes, 2 skipped (n02, n07)")


def test_no_line_is_longer_than_a_reading_tool_shows(tmp_path: Path) -> None:
    brain = tmp_path / "brain"
    local = tmp_path / "local"
    long_line = " ".join(f"w{n}" for n in range(2000)) + " " + "x" * 4000
    started = sweep.start(local, [_note(brain, "wide", long_line)], scope="x")
    path, _lines, _, _ = sweep.read(local, started.id, 1)
    text = path.read_text(encoding="utf-8")
    assert max(len(line) for line in text.split("\n")) <= 1500
    # Nothing was dropped: the words are all there, in order.
    assert "".join(text.split()).count("".join(long_line.split())) == 1


def test_summaries_are_one_line_a_note(scope: tuple[Path, list[Item]]) -> None:
    local, items = scope
    started = sweep.start(local, items, scope="everything", depth="summaries")
    assert len(started.batches) == 1
    path, _lines, _, _ = sweep.read(local, started.id, 1)
    text = path.read_text(encoding="utf-8")
    assert "n03 · source · 2026-11-02 · Title of n03 — Body of note 3." in text
    assert "=== n03 ===" not in text
    assert "10 of 10 summaries" in sweep.done(local, started.id, 1, _words(path))
    with pytest.raises(SweepError, match="unknown depth"):
        sweep.start(local, items, scope="x", depth="skim")


def test_private_notes_say_how_they_may_be_used_and_a_ceiling_hides_them(
    tmp_path: Path,
) -> None:
    brain = tmp_path / "brain"
    local = tmp_path / "local"
    items = [
        _note(brain, "open", "Public text."),
        _note(
            brain,
            "noted",
            "Margin is 22%.",
            sensitivity="private",
            use="the numbers; never name the client",
            use_set="2026-12-20",  # (as the owner's `label --use` leaves it)
        ),
        _note(brain, "bare", "No note here.", sensitivity="restricted"),
    ]
    started = sweep.start(local, items, scope="x", out_of_scope=0)
    path, _lines, _, _ = sweep.read(local, started.id, 1)
    text = path.read_text(encoding="utf-8")
    assert "private · use: the numbers; never name the client" in text
    assert "private · no note: do not quote or reuse; ask first" in text
    # Started without a ceiling, read under one: the private notes are skipped.
    set_read_ceiling("public")
    path, _lines, skipped, unseen = sweep.read(local, started.id, 1)
    # (Counted, never named: a reader under a ceiling learns no id from it.)
    assert (skipped, unseen) == ([], 2)
    assert "Margin" not in path.read_text(encoding="utf-8")
    assert "noted" not in path.read_text(encoding="utf-8")
    said = sweep.done(local, started.id, 1, _words(path))
    assert said.endswith(
        "1 of 3 notes, 0 skipped; 2 private note(s) are hidden from this reader "
        "and were not read"
    )
    # Read again by someone who may see all of it: the batch holds other notes
    # than the one that was confirmed, so it counts again only when re-read.
    set_read_ceiling("")
    path, _lines, _, unseen = sweep.read(local, started.id, 1)
    assert unseen == 0 and "read 0 of 1 batches" in sweep.status(local, started.id)
    assert "3 of 3 notes" in sweep.done(local, started.id, 1, _words(path))
    counted = sweep.start(local, items[:1], scope="x", out_of_scope=2)
    path, _lines, _, _ = sweep.read(local, counted.id, 1)
    assert sweep.done(local, counted.id, 1, _words(path)).endswith(
        "0 skipped; 2 private note(s) are hidden from this reader and were not read"
    )


def test_a_cap_set_since_the_sweep_began_holds_when_a_batch_is_read(
    tmp_path: Path,
) -> None:
    main, other = tmp_path / "main", tmp_path / "other"
    local = tmp_path / "local"
    items = [_note(main, "mine", "Our own note.")]
    theirs = _note(other, "deal", "The margin is 22%.", sensitivity="private")
    items.append(Item("other", other, "deal", theirs.path))
    started = sweep.start(local, items, scope="x")
    # The other brain was capped at public after the sweep began ...
    path, _lines, skipped, unseen = sweep.read(
        local, started.id, 1, {"other": "public"}
    )
    assert (skipped, unseen) == ([], 1)
    assert "margin" not in path.read_text(encoding="utf-8")
    # ... or is no longer read at all.
    assert sweep.read(local, started.id, 1, {})[3] == 1
    assert "margin" in sweep.read(local, started.id, 1, {"other": ""})[0].read_text()


def test_two_readers_confirming_at_once_both_count(tmp_path: Path) -> None:
    import threading

    brain, local = tmp_path / "brain", tmp_path / "local"
    items = [_note(brain, f"n{n}", "word " * 300) for n in range(6)]
    started = sweep.start(local, items, scope="x", batch_chars=1600)
    count = len(started.batches)
    assert count >= 3

    def reader(number: int) -> None:
        path = sweep.read(local, started.id, number)[0]
        sweep.done(local, started.id, number, _words(path))

    threads = [threading.Thread(target=reader, args=(n,)) for n in range(1, count + 1)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join()
    assert f"read {count} of {count} batches, 6 of 6 notes" in (
        sweep.status(local, started.id)
    )


def test_a_note_that_left_its_brain_is_not_read(tmp_path: Path) -> None:
    brain = tmp_path / "brain"
    local = tmp_path / "local"
    item = _note(brain, "inside", "Fine.")
    started = sweep.start(local, [item], scope="x")
    outside = tmp_path / "elsewhere.md"
    outside.write_text(item.path.read_text(encoding="utf-8"), encoding="utf-8")
    item.path.unlink()
    item.path.symlink_to(outside)
    assert sweep.read(local, started.id, 1)[2] == ["inside"]


def test_sweeps_that_cannot_be_found_or_read(tmp_path: Path) -> None:
    local = tmp_path / "local"
    with pytest.raises(SweepError, match="no sweep 's-nope'"):
        sweep.load(local, "s-nope")
    (local / "sweeps").mkdir(parents=True)
    (local / "sweeps" / "s-aaaaaa.json").write_text("{}", encoding="utf-8")
    (local / "sweeps" / "s-aaabbb.json").write_text("{}", encoding="utf-8")
    with pytest.raises(SweepError, match="names several"):
        sweep.load(local, "s-aaa")
    with pytest.raises(SweepError, match="cannot be read"):
        sweep.load(local, "s-aaaaaa")
