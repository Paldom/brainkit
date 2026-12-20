"""Sensitivity: a label fails closed, a page inherits, a ceiling hides."""

from __future__ import annotations

from pathlib import Path
from typing import Any

import pytest

from brainkit import parse_note
from brainkit.brain import (
    build_index,
    ingest_notes,
    search,
    sensitivity_rank,
    set_read_ceiling,
)
from brainkit.mcp import Server


def page(folder: Path, slug: str, front: str = "", body: str = "") -> Path:
    path = folder / f"{slug}.md"
    path.parent.mkdir(parents=True, exist_ok=True)
    text = body or f"What we know about {slug} and the ledger."
    path.write_text(
        f'---\ntitle: "{slug}"\nauthor: "owner"\n{front}---\n\n{text}\n', "utf-8"
    )
    return path


def label(brain: Path, slug: str) -> str:
    (found,) = list((brain / "notes").rglob(f"{slug}.md"))
    return parse_note(found.read_text("utf-8")).meta.get("sensitivity", "")


@pytest.fixture
def brain(tmp_path: Path) -> Path:
    brain = tmp_path / "brain"
    build_index(brain)
    return brain


def test_an_unknown_label_ranks_above_every_known_one() -> None:
    assert [sensitivity_rank(x) for x in ("", None, "public", "restricted")] == [
        -1,
        -1,
        0,
        3,
    ]
    assert sensitivity_rank(" Restricted ") == 3  # spelling is not a loophole
    assert sensitivity_rank("confidential") == 4
    assert sensitivity_rank("resticted") == 4


def test_the_gate_stores_a_label_it_can_enforce(brain: Path, tmp_path: Path) -> None:
    src = tmp_path / "in"
    report = ingest_notes(
        page(src, "deal", 'sensitivity: "Confidential"\n'), brain, namespace="gold"
    )
    assert label(brain, "deal") == "restricted"
    assert report.warnings == [
        "deal.md: unknown sensitivity 'Confidential' is treated as restricted"
    ]
    ingest_notes(
        page(src, "memo", 'sensitivity: "Internal"\n'), brain, namespace="gold"
    )
    assert label(brain, "memo") == "internal"


def test_a_page_keeps_its_label_when_refiled_without_one(
    brain: Path, tmp_path: Path
) -> None:
    src = tmp_path / "in"
    ingest_notes(
        page(src, "deal", 'sensitivity: "restricted"\n'), brain, namespace="gold"
    )
    ingest_notes(
        page(src, "deal", body="What we know about deal, in a longer second draft."),
        brain,
        namespace="gold",
    )
    assert label(brain, "deal") == "restricted"
    # Stating a lower one does not lower it: what a file says of itself never
    # makes a page less private (`brainkit label` does, on the owner's word).
    ingest_notes(
        page(src, "deal", 'sensitivity: "client"\n', "A third draft of the deal note."),
        brain,
        namespace="gold",
        force=True,
    )
    assert label(brain, "deal") == "restricted"


@pytest.mark.parametrize(
    "derived",
    [
        '["secret-a", "open-b"]',
        "[secret-a, open-b]",
        '"secret-a, open-b"',
        '["[[secret-a]]", "open-b.md"]',
        '["notes/imported/secret-a.md", "open-b"]',
    ],
)
def test_inheritance_reads_every_way_a_note_is_named(
    brain: Path, tmp_path: Path, derived: str
) -> None:
    src = tmp_path / "in"
    ingest_notes(
        page(src, "secret-a", 'sensitivity: "restricted"\n'), brain, namespace="gold"
    )
    ingest_notes(page(src, "open-b"), brain, namespace="gold")
    ingest_notes(
        page(tmp_path / "next", "summary", f"derived_from: {derived}\n"),
        brain,
        namespace="gold",
    )
    assert label(brain, "summary") == "restricted"


def test_inheritance_holds_inside_one_batch_in_any_order(
    brain: Path, tmp_path: Path
) -> None:
    src = tmp_path / "in"
    # "a-…" is filed before the page it derives from, "z-…" after it, and one
    # derives from the other: the label still reaches all three.
    page(src, "m-source", 'sensitivity: "internal"\n')
    page(src, "a-early", 'derived_from: ["m-source"]\n')
    page(src, "z-late", 'derived_from: ["a-early"]\n')
    page(src, "plain")
    ingest_notes(src, brain, namespace="gold")
    assert [label(brain, s) for s in ("m-source", "a-early", "z-late", "plain")] == [
        "internal",
        "internal",
        "internal",
        "",
    ]


def test_a_ceiling_hides_a_mislabelled_note_and_the_index(
    brain: Path, tmp_path: Path
) -> None:
    src = tmp_path / "in"
    ingest_notes(
        page(src, "deal", 'sensitivity: "Confidential"\n'), brain, namespace="gold"
    )
    ingest_notes(page(src, "open"), brain, namespace="gold")
    server = Server(brain)
    read: dict[str, Any] = {
        "jsonrpc": "2.0",
        "id": 1,
        "method": "resources/read",
        "params": {"uri": "brain://index"},
    }
    everything: Any = server.handle(read)
    assert "result" in everything
    assert {hit.slug for hit in search(brain, "ledger")} == {"deal", "open"}

    set_read_ceiling("internal")
    assert {hit.slug for hit in search(brain, "ledger")} == {"open"}
    # The index is a file that names every page: it is not served at all.
    refused: Any = server.handle(read)
    assert "sensitivity ceiling" in refused["error"]["message"]
