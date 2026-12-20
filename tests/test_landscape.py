"""A field's landscape is a short section of the run's own note.

researchkit's ledger names every tool, standard and artifact its sources
mention. The run's note lists them by category, the most-cited first. No page
is written per category or per name: those were four notes in ten of a real
brain, and outranked the sources they pointed at.
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import pytest

from brainkit import parse_note
from brainkit.brain import ingest_research_project, lint, search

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


def test_the_landscape_is_a_section_of_the_runs_note(tmp_path: Path) -> None:
    brain = tmp_path / "brain"
    report = ingest_research_project(make_project(tmp_path), brain)
    topic = report.topic_note.read_text(encoding="utf-8")
    assert topic.index("## Landscape") < topic.index("## Sources")
    # By category, the largest first; the artifacts a field produces last.
    # The most-cited name first, with how many sources carry it.
    assert "- **Graph platforms** (2): Stardog (2), Fuseki\n" in topic
    assert "- **Standards** (1): SHACL (2)\n" in topic
    assert topic.index("Graph platforms") < topic.index("Individual artifacts")
    assert "Gone" not in topic  # no archived source: nothing to stand on
    # No page per category or per name.
    assert not _notes(brain, "categories") and not _notes(brain, "entities")
    index = (brain / "index.md").read_text(encoding="utf-8")
    assert "categories" not in index and "entities" not in index
    assert not lint(brain)
    # A name is found by search, in the sources that carry it.
    assert {hit.kind for hit in search(brain, "Fuseki")} <= {"source", "topic"}


def test_a_long_category_names_its_most_cited_and_counts_the_rest(
    tmp_path: Path,
) -> None:
    many = [_entity(f"Tool{i:02d}", "Graph platforms", [U1, U2]) for i in range(25)]
    brain = tmp_path / "brain"
    report = ingest_research_project(make_project(tmp_path, entities=many), brain)
    topic = report.topic_note.read_text(encoding="utf-8")
    assert "- **Graph platforms** (25): Tool00 (2), " in topic
    assert "Tool19 (2), and 5 more" in topic and "Tool20" not in topic


def test_pages_an_earlier_version_wrote_for_the_run_are_removed(
    tmp_path: Path,
) -> None:
    brain = tmp_path / "brain"
    project = make_project(tmp_path)
    report = ingest_research_project(project, brain)
    # As 0.7.0 left it: a category and an entity page of this run, and one
    # of another run.
    stem = report.topic_note.stem
    prefix = next(iter(_run_prefixes(brain, project)))
    for level, name in (("categories", "standards"), ("entities", "shacl")):
        folder = brain / "notes" / level
        folder.mkdir(parents=True, exist_ok=True)
        for owner in (prefix, "other-run-00000000"):
            (folder / f"{owner}--{name}.md").write_text(
                f'---\ntitle: "{name}"\ntype: "{level[:-1]}"\nparent: "{stem}"\n---\n\nx\n'
            )
    (project / "result.json").write_text(
        json.dumps({"topic": "Ontology", "meta_summary": "A field summary, again."})
    )
    ingest_research_project(project, brain)
    assert list(_notes(brain, "categories")) == ["other-run-00000000--standards.md"]
    assert list(_notes(brain, "entities")) == ["other-run-00000000--shacl.md"]
    # A second, identical ingest writes nothing.
    assert ingest_research_project(project, brain).changed == 0


def _run_prefixes(brain: Path, project: Path) -> set[str]:
    import hashlib

    from brainkit import slugify

    name = project.name
    digest = hashlib.sha1(name.encode("utf-8")).hexdigest()[:8]
    return {f"{slugify(name)[:40] or 'run'}-{digest}"}


def test_a_pack_without_a_landscape_is_ingested_as_before(tmp_path: Path) -> None:
    brain = tmp_path / "brain"
    report = ingest_research_project(make_project(tmp_path, entities=None), brain)
    assert "## Landscape" not in report.topic_note.read_text(encoding="utf-8")
    assert not _notes(brain, "categories") and not _notes(brain, "entities")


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
    assert "list.md" not in parse_note(source).meta["description"]
    assert not [f for f in lint(brain) if "dead-link" in str(f)]


def test_rebuild_files_kept_runs_again_and_the_old_pages_go(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    from brainkit import bronze
    from brainkit import workspace as wsp
    from brainkit.cli import main

    ws = wsp.load(wsp.init(tmp_path / "ws", name="acme")[0].root)
    project = make_project(tmp_path)
    bronze.submit_pack(ws, project)
    (prefix,) = _run_prefixes(ws.bundle, project)
    for level, name in (("categories", "standards"), ("entities", "shacl")):
        folder = ws.bundle / "notes" / level
        folder.mkdir(parents=True, exist_ok=True)
        (folder / f"{prefix}--{name}.md").write_text(
            f'---\ntitle: "{name}"\ntype: "{level[:-1]}"\nproject: "x"\n---\n\nx\n'
        )
    assert bronze.old_landscape_pages(ws) == 2
    assert main(["--workspace", str(ws.root), "rebuild"]) == 0
    out = capsys.readouterr().out
    assert "1 research run(s) filed again: 2 category and entity page(s) removed" in out
    assert bronze.old_landscape_pages(ws) == 0
    assert main(["--workspace", str(ws.root), "rebuild"]) == 0
    assert "filed again" not in capsys.readouterr().out
