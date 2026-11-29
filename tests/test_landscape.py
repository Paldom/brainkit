"""A field's landscape becomes category and entity pages a reader can descend.

researchkit's ledger names every tool, standard and artifact its sources
mention. A flat list of several hundred source notes is past what an index
can navigate, so the run's topic note gets a Landscape section: category
pages one level down, an entity page for every name two or more sources
carry, and the source notes below that.
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

from brainkit import parse_note
from brainkit.brain import ingest_research_project, lint

U1, U2, U3 = "https://a.test/kg", "https://b.test/graphs", "https://c.test/tools"


def _material(title: str, url: str, body: str) -> str:
    return (
        f"---\ntitle: {title}\nurl: {url}\nsource_type: web\n"
        f"providers: grok\ntopic: t\nfetched_at: 2026-11-29\n---\n\n{body}\n"
    )


def _entity(name: str, category: str, urls: list[str]) -> dict[str, Any]:
    return {"name": name, "category": category, "what": f"{name} thing", "urls": urls}


ENTITIES: list[Any] = [
    _entity("Stardog", "Graph platforms", [U1, U2]) | {"aliases": ["Stardog Union"]},
    _entity("Fuseki", "Graph platforms", [U2]),
    _entity("SHACL", "Standards", [U1, U3]) | {"kind": "standard"},
    _entity("FIBO", "Finance ontologies", [U3, U1]) | {"kind": "instance"},
    _entity("Gone | Co", "Graph platforms", ["https://never.archived/x"]),
    {"name": "", "urls": [U1]},
    "not a row",
]


def make_project(tmp_path: Path, entities: list[Any] | None = ENTITIES) -> Path:
    project = tmp_path / "20261129_ontology"
    (project / "materials").mkdir(parents=True, exist_ok=True)
    result: dict[str, Any] = {"topic": "Ontology", "meta_summary": "A field summary."}
    if entities is not None:
        result["publication"] = {"landscape": {"entities": entities}}
    (project / "result.json").write_text(json.dumps(result), encoding="utf-8")
    for name, text in {
        "001-a.md": _material("Knowledge graphs", U1, "Stardog and SHACL and FIBO."),
        "002-b.md": _material("Graph stores", U2, "Stardog and Fuseki compared."),
        "003-c.md": _material("Tooling", U3, "SHACL validates. FIBO models finance."),
    }.items():
        (project / "materials" / name).write_text(text, encoding="utf-8")
    return project


def _notes(brain: Path, level: str) -> dict[str, str]:
    return {
        p.name: p.read_text(encoding="utf-8")
        for p in sorted((brain / "notes" / level).glob("*.md"))
        if p.name != "index.md"
    }


def test_landscape_becomes_category_and_entity_pages(tmp_path: Path) -> None:
    brain = tmp_path / "brain"
    report = ingest_research_project(make_project(tmp_path), brain)

    categories = _notes(brain, "categories")
    entities = _notes(brain, "entities")
    # Two tool-and-standard categories, and the artifacts the field produces.
    titles = sorted(parse_note(text).title for text in categories.values())
    assert titles == [
        "Graph platforms (Ontology)",
        "Individual artifacts (Ontology)",
        "Standards (Ontology)",
    ]
    # A name two sources carry earns a page; a single mention stays a row.
    assert sorted(parse_note(t).title for t in entities.values()) == [
        "FIBO",
        "SHACL",
        "Stardog",
    ]

    topic = report.topic_note.read_text(encoding="utf-8")
    assert "## Landscape" in topic
    assert topic.count("](../categories/") == 3
    assert topic.index("## Landscape") < topic.index("## Sources")

    graph = next(t for t in categories.values() if "Graph platforms" in t)
    assert parse_note(graph).meta["type"] == "category"
    assert "| [Stardog](../entities/" in graph  # promoted: links to its page
    assert "| Fuseki | Fuseki thing | [1](../sources/" in graph  # one source
    assert "Gone" not in graph  # no archived source: nothing to stand on
    assert graph.index("Stardog") < graph.index("Fuseki")  # most-cited first

    stardog = next(t for t in entities.values() if 'title: "Stardog"' in t)
    note = parse_note(stardog)
    assert note.meta["type"] == "entity" and note.meta["source_count"] == "2"
    assert "Stardog Union" in stardog and "Stardog thing" in stardog
    assert stardog.count("](../sources/") == 2
    # The way back up is the parent chain, not a link in the body: entity ->
    # category -> the run's topic note.
    category = next(n for n, t in categories.items() if "Graph platforms" in t)
    assert note.meta["parent"] == category.removesuffix(".md")
    assert parse_note(graph).meta["parent"] == report.topic_note.stem
    assert "](../categories/" not in stardog

    index = (brain / "index.md").read_text(encoding="utf-8")
    assert "3 categories" in index and "3 entities" in index
    # Every new page is reachable by descending from the topic note, and the
    # generated pages raise nothing of their own.
    assert not lint(brain)


def test_descriptions_carry_no_link_syntax(tmp_path: Path) -> None:
    """A description is shown on other pages; a relative link inside it would
    resolve against that page and read as a dead link there."""
    project = make_project(tmp_path)
    (project / "materials" / "001-a.md").write_text(
        _material(
            "Knowledge graphs",
            U1,
            "See [the list](list.md) of Stardog and SHACL and FIBO.",
        ),
        encoding="utf-8",
    )
    brain = tmp_path / "brain"
    ingest_research_project(project, brain)
    source = next(
        t for t in _notes(brain, "sources").values() if "Knowledge graphs" in t
    )
    assert parse_note(source).meta["description"] == (
        "See the list of Stardog and SHACL and FIBO."
    )
    listing = (brain / "notes" / "sources" / "index.md").read_text(encoding="utf-8")
    assert "list.md" not in listing and "See the list of Stardog" in listing
    assert not [f for f in lint(brain) if "dead-link" in str(f)]


def test_a_source_naming_many_entities_is_not_a_gravity_well(tmp_path: Path) -> None:
    many = [_entity(f"Tool{i}", "Graph platforms", [U1, U2]) for i in range(14)]
    brain = tmp_path / "brain"
    ingest_research_project(make_project(tmp_path, entities=many), brain)
    assert len(_notes(brain, "entities")) == 14
    assert not [f for f in lint(brain) if "gravity-well" in str(f)]


def test_re_ingest_prunes_pages_the_run_no_longer_has(tmp_path: Path) -> None:
    brain = tmp_path / "brain"
    project = make_project(tmp_path)
    ingest_research_project(project, brain)
    assert len(_notes(brain, "entities")) == 3

    kept = [e for e in ENTITIES if isinstance(e, dict) and e.get("name") == "Stardog"]
    (project / "result.json").write_text(
        json.dumps(
            {
                "topic": "Ontology",
                "meta_summary": "A field summary.",
                "publication": {"landscape": {"entities": kept}},
            }
        ),
        encoding="utf-8",
    )
    ingest_research_project(project, brain)
    assert [parse_note(t).title for t in _notes(brain, "entities").values()] == [
        "Stardog"
    ]
    assert len(_notes(brain, "categories")) == 1

    # A second, identical ingest writes nothing new.
    before = _notes(brain, "categories")
    report = ingest_research_project(project, brain)
    assert _notes(brain, "categories") == before and report.changed == 0


def test_a_pack_without_a_landscape_is_ingested_as_before(tmp_path: Path) -> None:
    brain = tmp_path / "brain"
    report = ingest_research_project(make_project(tmp_path, entities=None), brain)
    assert "## Landscape" not in report.topic_note.read_text(encoding="utf-8")
    assert not _notes(brain, "categories") and not _notes(brain, "entities")
    index = (brain / "index.md").read_text(encoding="utf-8")
    assert "categories" not in index and "entities" not in index


def test_same_named_entities_get_distinct_pages(tmp_path: Path) -> None:
    twins = [
        _entity("Atlas", "Graph platforms", [U1, U2]),
        _entity("ATLAS", "Standards", [U1, U3]),
    ]
    brain = tmp_path / "brain"
    ingest_research_project(make_project(tmp_path, entities=twins), brain)
    assert len(_notes(brain, "entities")) == 2
