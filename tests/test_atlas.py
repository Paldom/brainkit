"""The map: every note is reachable, and no step is longer than a page."""

from __future__ import annotations

from pathlib import Path

import pytest

from brainkit.atlas import PAGE, Atlas, MapError, render
from brainkit.brain import Corpus, _frontmatter, set_read_ceiling


def _note(
    brain: Path, level: str, slug: str, body: str = "Text.", **meta: object
) -> None:
    path = brain / "notes" / level / f"{slug}.md"
    path.parent.mkdir(parents=True, exist_ok=True)
    front = _frontmatter({"title": meta.pop("title", slug), "slug": slug, **meta})
    path.write_text(f"{front}\n\n{body}\n", encoding="utf-8")


@pytest.fixture
def brain(tmp_path: Path) -> Path:
    """A domain over two topics. One topic is small; the other has 130 sources
    from three sites over three months. Plus records, a page, and strays."""
    root = tmp_path / "brain"
    _note(root, "domains", "field", type="domain", project="run", title="The field")
    _note(root, "topics", "small", type="topic", project="run/a", parent="field")
    _note(root, "topics", "big", type="topic", project="run/b", parent="field",
          title="A long   topic title\nthat nobody may shorten")  # fmt: skip
    _note(root, "reports", "small-findings", type="report", project="run/a")
    for n in range(3):
        _note(root, "sources", f"s{n}", type="source", projects=["run/a"],
              url=f"https://docs.one.test/{n}", published=f"2026-10-0{n + 1}")  # fmt: skip
    sites = ("docs.one.test", "blog.two.test", "three.test")
    for n in range(130):
        site = sites[0] if n < 100 else sites[1 + n % 2]
        month = ("2026-09", "2026-10", "2026-11")[n % 3]
        _note(root, "sources", f"b{n:03d}", type="source", projects=["run/b"],
              url=f"https://{site}/p{n}", published=f"{month}-{n % 27 + 1:02d}")  # fmt: skip
    _note(root, "sources", "shared", type="source", projects=["run/a", "run/b"],
          url="https://three.test/shared")  # fmt: skip
    _note(root, "categories", "tools", type="category", parent="big", project="run/b")
    _note(root, "entities", "okf", type="entity", parent="tools", project="run/b")
    for n in range(3):
        _note(root, "records", f"drop-{n}", type="record", channel="drop",
              published=f"2026-12-1{n}")  # fmt: skip
    _note(root, "records", "sess-1", type="record", channel="sessions")
    _note(root, "records", "gone", type="record", channel="drop", status="tombstoned")
    _note(root, "imported", "house-rules", type="note", url="https://x.test/rules")
    _note(root, "sources", "stray", type="source", url="https://lost.test/1")
    _note(root, "reports", "orphan-report", type="report", project="no-such-run")
    _note(root, "entities", "lonely", type="entity", parent="no-such-category")
    _note(root, "imported", "odd", type="something-else")
    return root


def _visible(corpus: Corpus) -> set[str]:
    return {
        slug
        for slug, (_p, note) in corpus.by_slug.items()
        if note.meta.get("status") != "tombstoned"
    }


def test_every_note_is_reachable_and_no_step_is_longer_than_a_page(brain: Path) -> None:
    corpus = Corpus(brain)
    atlas = Atlas(corpus)
    assert atlas.reachable() == _visible(corpus)
    todo, seen = [""], set()
    while todo:
        ref = todo.pop()
        number, pages = 1, 1
        while number <= pages:
            step = atlas.page(ref, number)
            assert len(step.lines) <= PAGE
            pages = step.pages
            number += 1
            for line in step.lines:
                if not line.leaf and line.ref not in seen:
                    seen.add(line.ref)
                    todo.append(line.ref)


def test_the_top_is_yours_then_the_research_then_what_is_left(brain: Path) -> None:
    top = Atlas(Corpus(brain)).top()
    assert [(line.ref, line.notes) for line in top] == [
        ("yours", 4),
        ("field", 140),
        ("pages", 1),
        ("unfiled", 4),
    ]
    assert top[0].newest == "2026-12-12"
    text = "\n".join(render(Atlas(Corpus(brain)).page()))
    assert "- The field: 140 note(s), newest 2026-11-27  (map field)" in text
    assert "(map yours)" in text and "tombstoned" not in text


def test_a_step_down_lists_branches_first_and_keeps_full_titles(brain: Path) -> None:
    atlas = Atlas(Corpus(brain))
    step = atlas.page("field")
    assert (step.title, step.notes) == ("The field", 139)
    assert [line.ref for line in step.lines] == ["big", "small"]
    assert step.lines[0].title == "A long topic title that nobody may shorten"
    small = atlas.page("small")
    assert [line.ref for line in small.lines] == [
        "s2",
        "s1",
        "s0",
        "small-findings",
        "shared",
    ]
    assert all(line.leaf for line in small.lines)
    assert "(read s2)" in render(small)[1] and "[2026-10-03]" in render(small)[1]


def test_a_large_group_is_split_by_site_then_by_month_then_into_pages(
    brain: Path,
) -> None:
    atlas = Atlas(Corpus(brain))
    big = atlas.page("big")
    assert [(line.ref, line.notes) for line in big.lines] == [
        ("tools", 2),
        ("big/site:one.test", 100),
        ("big/site:three.test", 16),
        ("big/site:two.test", 15),
    ]
    site = atlas.page("big/site:one.test")
    assert [(line.ref, line.notes) for line in site.lines] == [
        ("big/site:one.test/2026-11", 33),
        ("big/site:one.test/2026-10", 33),
        ("big/site:one.test/2026-09", 34),
    ]
    month = atlas.page("big/site:one.test/2026-09")
    assert len(month.lines) == 34 and all(line.leaf for line in month.lines)
    assert atlas.page("big/site:three.test").lines[0].leaf  # few enough to list
    assert [line.ref for line in atlas.page("tools").lines] == ["okf"]
    # Counted under both topics that cite it, listed under each.
    assert "shared" in atlas.notes_under("small")
    assert "shared" in atlas.notes_under("big")
    assert len(atlas.notes_under("big")) == 134
    assert len(atlas.notes_under("")) == len(_visible(Corpus(brain)))


def test_one_site_in_one_month_is_paged(tmp_path: Path) -> None:
    root = tmp_path / "brain"
    _note(root, "topics", "t", type="topic", project="run")
    for n in range(120):
        _note(root, "sources", f"n{n:03d}", type="source", projects=["run"],
              url=f"https://one.test/{n}", published="2026-10-05")  # fmt: skip
    atlas = Atlas(Corpus(root))
    first = atlas.page("t")
    assert (first.total, first.pages, len(first.lines)) == (120, 3, PAGE)
    assert render(first)[-1] == "page 1 of 3 (120 lines): brainkit map t --page 2"
    assert len(atlas.page("t", 3).lines) == 20
    with pytest.raises(MapError, match="has 3 page"):
        atlas.page("t", 4)
    assert len(atlas.notes_under("t")) == 121


def test_yours_by_channel_and_what_has_no_place(brain: Path) -> None:
    atlas = Atlas(Corpus(brain))
    yours = atlas.page("yours")
    assert [(line.ref, line.notes) for line in yours.lines] == [
        ("yours/drop", 3),
        ("yours/sessions", 1),
    ]
    assert [line.ref for line in atlas.page("yours/drop").lines] == [
        "drop-2",
        "drop-1",
        "drop-0",
    ]
    assert [line.ref for line in atlas.page("pages").lines] == ["house-rules"]
    assert {line.ref for line in atlas.page("unfiled").lines} == {
        "stray",
        "orphan-report",
        "lonely",
        "odd",
    }


def test_refs_that_name_nothing(brain: Path) -> None:
    atlas = Atlas(Corpus(brain))
    for ref in ("nope", "yours/nope", "big/site:nowhere.test", "big/1999-01"):
        with pytest.raises(MapError, match="no branch"):
            atlas.page(ref)
    with pytest.raises(MapError, match="single note: read it"):
        atlas.page("s0")
    empty = Atlas(Corpus(brain.parent / "nothing-here"))
    assert empty.top() == [] and render(empty.page()) == ["(nothing here)"]


def test_the_map_shows_only_what_the_reader_may_see(brain: Path) -> None:
    _note(brain, "records", "secret", type="record", channel="drop",
          sensitivity="private", title="Acme margin")  # fmt: skip
    _note(brain, "sources", "b000", type="source", projects=["run/b"],
          url="https://one.test/p0", sensitivity="restricted")  # fmt: skip
    everything = Atlas(Corpus(brain))
    assert {"secret", "b000"} <= everything.reachable()
    set_read_ceiling("public")
    public = Atlas(Corpus(brain))
    assert not {"secret", "b000"} & public.reachable()
    assert "Acme margin" not in "\n".join(render(public.page("yours/drop")))
    assert public.page("yours").lines[0].notes == 3
