"""Tests for brain ingestion, indexing, and retrieval."""

from __future__ import annotations

import json
import re
from pathlib import Path

import pytest
from conftest import notes_in

from brainkit import parse_note
from brainkit.brain import (
    IngestReport,
    _description,
    _own_body,
    build_index,
    ingest_research_project,
    search,
)
from brainkit.cli import main


def _material(title: str, url: str, body: str, providers: str = "openai") -> str:
    return (
        f"---\ntitle: {title}\nurl: {url}\nsource_type: web\n"
        f"providers: {providers}\ntopic: t\nfetched_at: 2026-07-05\n---\n\n{body}\n"
    )


def make_project(
    tmp_path: Path,
    name: str = "20260705_ai_agents",
    topic: str = "ai agents",
    summary: str = "Agents are eating software. Reddit debates runtime safety.",
    materials: dict[str, str] | None = None,
) -> Path:
    project = tmp_path / name
    (project / "materials").mkdir(parents=True, exist_ok=True)
    (project / "result.json").write_text(
        json.dumps({"topic": topic, "meta_summary": summary}), encoding="utf-8"
    )
    if materials is None:
        materials = {
            "001-reddit-com-agents.md": _material(
                "Agents thread",
                "https://reddit.test/r/agents",
                "Reddit says agents rock.",
            ),
            "002-arxiv-org-paper.md": _material(
                "Agent safety paper",
                "https://arxiv.test/abs/1",
                "Formal analysis of agent runtime safety and sandboxing.",
            ),
        }
    for filename, content in materials.items():
        (project / "materials" / filename).write_text(content, encoding="utf-8")
    return project


class TestIngest:
    def test_ingest_creates_topic_and_source_notes(self, tmp_path: Path) -> None:
        project = make_project(tmp_path)
        brain = tmp_path / "brain"
        report = ingest_research_project(project, brain)

        assert isinstance(report, IngestReport)
        assert report.topic == "ai agents"
        assert report.topic_note.is_file()
        assert len(report.source_notes) == 2
        assert report.skipped_sources == 0

        topic_text = report.topic_note.read_text(encoding="utf-8")
        assert parse_note(topic_text).meta["type"] == "topic"
        assert "Agents are eating software" in topic_text
        assert "](../sources/" in topic_text  # OKF §6.1 links to sources

        source_meta = parse_note(
            report.source_notes[0].read_text(encoding="utf-8")
        ).meta
        assert source_meta["type"] == "source"
        assert source_meta["url"].startswith("https://")
        assert json.loads(source_meta["topics"]) == ["ai agents"]

        # the root index is the map: levels and their notes, no source dump
        index = (brain / "index.md").read_text(encoding="utf-8")
        assert "## Topics" in index
        assert "ai agents" in index
        assert "https://arxiv.test/abs/1" not in index  # sources live one hop down
        assert "Agent safety paper" not in index
        # ... and are walked with the map, not read from a listing file.
        assert "`notes/sources/` — 2 notes" in index
        assert not (brain / "notes" / "sources" / "index.md").exists()

    def test_reingest_is_idempotent(self, tmp_path: Path) -> None:
        project = make_project(tmp_path)
        brain = tmp_path / "brain"
        first = ingest_research_project(project, brain)
        second = ingest_research_project(project, brain)
        assert [p.name for p in first.source_notes] == [
            p.name for p in second.source_notes
        ]
        sources = notes_in(brain / "notes" / "sources")
        assert len(sources) == 2

    def test_shared_source_accumulates_topics(self, tmp_path: Path) -> None:
        shared = _material(
            "Shared doc", "https://shared.test/doc", "Common knowledge body."
        )
        p1 = make_project(
            tmp_path, "p1", topic="topic one", materials={"001-shared.md": shared}
        )
        p2 = make_project(
            tmp_path, "p2", topic="topic two", materials={"001-shared.md": shared}
        )
        brain = tmp_path / "brain"
        ingest_research_project(p1, brain)
        ingest_research_project(p2, brain)

        sources = notes_in(brain / "notes" / "sources")
        assert len(sources) == 1  # same URL -> one note
        meta = parse_note(sources[0].read_text(encoding="utf-8")).meta
        assert json.loads(meta["topics"]) == ["topic one", "topic two"]

        # one note, claimed by both topics via its frontmatter
        assert "Shared doc" in sources[0].read_text(encoding="utf-8")

    def test_material_without_url_or_body_is_skipped(self, tmp_path: Path) -> None:
        materials = {
            "001-nourl.md": "---\ntitle: No URL\n---\n\nBody without provenance.\n",
            "002-empty.md": _material("Empty", "https://e.test/x", ""),
            "003-good.md": _material("Good", "https://g.test/y", "Real body."),
        }
        project = make_project(tmp_path, materials=materials)
        report = ingest_research_project(project, tmp_path / "brain")
        assert len(report.source_notes) == 1
        assert report.skipped_sources == 2

    def test_project_without_materials_dir(self, tmp_path: Path) -> None:
        project = tmp_path / "bare"
        project.mkdir()
        (project / "result.json").write_text(
            json.dumps({"topic": "bare topic", "meta_summary": "s"}), encoding="utf-8"
        )
        report = ingest_research_project(project, tmp_path / "brain")
        assert report.source_notes == []
        assert "(none downloaded)" in report.topic_note.read_text(encoding="utf-8")

    def test_missing_result_json_raises_with_absolute_path(
        self, tmp_path: Path
    ) -> None:
        project = tmp_path / "unrun"
        project.mkdir()
        with pytest.raises(FileNotFoundError, match="looked for: /") as exc:
            ingest_research_project(project, tmp_path / "brain")
        assert str(project / "result.json") in str(exc.value)

    def test_non_object_result_json_raises(self, tmp_path: Path) -> None:
        project = tmp_path / "weird"
        project.mkdir()
        (project / "result.json").write_text("[1, 2]", encoding="utf-8")
        with pytest.raises(ValueError, match="JSON object"):
            ingest_research_project(project, tmp_path / "brain")


class TestIndexAndSearch:
    def test_index_on_empty_brain(self, tmp_path: Path) -> None:
        index = build_index(tmp_path / "brain")
        assert "0 domains · 0 topics" in index.read_text(encoding="utf-8")

    def test_index_describes_each_source(self, tmp_path: Path) -> None:
        project = make_project(tmp_path)
        brain = tmp_path / "brain"
        ingest_research_project(project, brain)
        said = {
            _description(_own_body(parse_note(path.read_text(encoding="utf-8"))))
            for path in notes_in(brain / "notes" / "sources")
        }
        assert "Reddit says agents rock." in said
        assert any(
            d.startswith("Formal analysis of agent runtime safety") for d in said
        )

    def test_index_description_skips_headings_images_and_truncates(
        self, tmp_path: Path
    ) -> None:
        prose = "word " * 60  # well past the 160-char cap
        materials = {
            "001-noisy.md": _material(
                "Noisy page",
                "https://n.test/1",
                f"# Page heading\n\n![banner](x.png)\n\n{prose}",
            ),
            "002-heading-only.md": _material(
                "Heading only", "https://n.test/2", "# Nothing but a heading"
            ),
        }
        project = make_project(tmp_path, materials=materials)
        brain = tmp_path / "brain"
        ingest_research_project(project, brain)
        described = {
            note.title: _description(_own_body(note))
            for note in (
                parse_note(path.read_text(encoding="utf-8"))
                for path in notes_in(brain / "notes" / "sources")
            )
        }
        noisy_line = described["Noisy page"]
        assert "Page heading" not in noisy_line
        assert "![banner]" not in noisy_line
        assert noisy_line.startswith("word word")
        assert noisy_line.endswith("…")
        assert described["Heading only"] == ""  # no prose -> no description

    def test_search_ranks_and_cites(self, tmp_path: Path) -> None:
        project = make_project(tmp_path)
        brain = tmp_path / "brain"
        ingest_research_project(project, brain)

        hits = search(brain, "runtime safety sandboxing")
        assert hits
        top = hits[0]
        assert top.title == "Agent safety paper"
        assert top.url == "https://arxiv.test/abs/1"
        assert "safety" in top.snippet.lower()

    def test_title_match_outranks_body_match(self, tmp_path: Path) -> None:
        materials = {
            "001-title.md": _material(
                "Kubernetes guide", "https://k.test/1", "content here"
            ),
            "002-body.md": _material(
                "Other doc", "https://k.test/2", "kubernetes mentioned once in body"
            ),
        }
        project = make_project(tmp_path, materials=materials)
        brain = tmp_path / "brain"
        ingest_research_project(project, brain)
        hits = search(brain, "kubernetes")
        assert hits[0].url == "https://k.test/1"

    def test_equal_scores_break_by_recency(self, tmp_path: Path) -> None:
        # Deterministic freshness: same relevance -> the fresher `published`
        # wins; a note with no parseable date ranks last.
        body = "quantum widget"
        materials = {
            "001-old.md": _material("Old take", "https://f.test/old", body).replace(
                "fetched_at: 2026-07-05", "published: 2024-01-01"
            ),
            "002-new.md": _material("New take", "https://f.test/new", body).replace(
                "fetched_at: 2026-07-05", "published: 2026-06-30T12:00:00"
            ),
            "003-undated.md": _material("Undated take", "https://f.test/na", body),
        }
        project = make_project(tmp_path, materials=materials)
        brain = tmp_path / "brain"
        ingest_research_project(project, brain)
        hits = [h for h in search(brain, "quantum widget") if h.url]
        # Content-date tie-break only: the undated note ranks last — it must
        # not borrow freshness from its ingest time.
        assert [h.url for h in hits] == [
            "https://f.test/new",
            "https://f.test/old",
            "https://f.test/na",
        ]
        assert hits[0].published.startswith("2026-06-30")
        assert hits[-1].published == ""  # unknown content date shows no date
        assert hits[0].source_type == "web"  # trust tier surfaced on hits

    def test_recency_rank_parses_and_defaults(self) -> None:
        from brainkit.brain import _recency_rank

        newer = _recency_rank("2026-06-30T12:00:00")
        older = _recency_rank("2024-01-01")
        ancient = _recency_rank("1969-12-31")  # pre-epoch: still a real date
        assert newer < older < ancient < float("inf")
        assert _recency_rank("") == float("inf")
        assert _recency_rank(None) == float("inf")
        assert _recency_rank("not a date") == float("inf")
        assert _recency_rank("July 2026") == float("inf")  # non-ISO -> unknown

    def test_search_empty_query_and_no_match(self, tmp_path: Path) -> None:
        brain = tmp_path / "brain"
        ingest_research_project(make_project(tmp_path), brain)
        assert search(brain, "!!!") == []
        assert search(brain, "zzzunfindable") == []

    def test_search_limit(self, tmp_path: Path) -> None:
        brain = tmp_path / "brain"
        ingest_research_project(make_project(tmp_path), brain)
        assert len(search(brain, "agents reddit safety", limit=1)) == 1


class TestCli:
    def test_ingest_search_list_index_flow(
        self, tmp_path: Path, capsys: pytest.CaptureFixture[str]
    ) -> None:
        project = make_project(tmp_path)
        brain = str(tmp_path / "brain")

        assert main(["--brain", brain, "ingest", str(project)]) == 0
        out = capsys.readouterr().out
        assert "Ingested 'ai agents'" in out and "2 source notes" in out

        assert main(["--brain", brain, "search", "sandboxing"]) == 0
        out = capsys.readouterr().out
        assert "<https://arxiv.test/abs/1>" in out

        assert main(["--brain", brain, "map"]) == 0
        out = capsys.readouterr().out
        assert "3 note(s)" in out and "- ai agents: 3 note(s)" in out

        assert main(["--brain", brain, "rebuild"]) == 0
        assert (tmp_path / "brain" / "index.md").is_file()

    def test_cli_error_paths(
        self, tmp_path: Path, capsys: pytest.CaptureFixture[str]
    ) -> None:
        brain = str(tmp_path / "brain")
        assert main(["--brain", brain, "ingest", str(tmp_path / "missing")]) == 1
        assert "Error:" in capsys.readouterr().err

        # Searching a brain directory that does not exist is a path mistake,
        # not an empty result — fail loudly (exit 2) rather than "No matches",
        # so a wrong/relative --brain can't masquerade as an empty brain.
        assert main(["--brain", brain, "search", "anything"]) == 2
        assert "not found" in capsys.readouterr().err

        # A real, populated brain with no hit for the query IS "No matches".
        project = make_project(tmp_path)
        assert main(["--brain", brain, "ingest", str(project)]) == 0
        capsys.readouterr()
        assert main(["--brain", brain, "search", "zzz-nonexistent-term"]) == 1
        assert "No matches" in capsys.readouterr().out

        assert main(["--brain", brain]) == 0  # no command -> help
        assert "usage:" in capsys.readouterr().out

    def test_brain_default_from_env(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        monkeypatch.setenv("BRAINKIT_DIR", str(tmp_path / "envbrain"))
        monkeypatch.chdir(tmp_path)
        project = make_project(tmp_path)
        assert main(["ingest", str(project)]) == 0
        assert (tmp_path / "envbrain" / "index.md").is_file()


class TestSlugDrift:
    def test_same_url_different_titles_stays_one_note(self, tmp_path: Path) -> None:
        # The citation title (and hence researchkit's filename stem) can
        # change between runs; the URL is the identity.
        m1 = _material("Old Title", "https://drift.test/doc", "Body one.")
        m2 = _material("Renamed Title!", "https://drift.test/doc", "Body two.")
        p1 = make_project(
            tmp_path, "p1", topic="t one", materials={"001-old-title.md": m1}
        )
        p2 = make_project(
            tmp_path, "p2", topic="t two", materials={"007-renamed-title.md": m2}
        )
        brain = tmp_path / "brain"
        ingest_research_project(p1, brain)
        ingest_research_project(p2, brain)

        sources = notes_in(brain / "notes" / "sources")
        assert len(sources) == 1
        text = sources[0].read_text(encoding="utf-8")
        assert json.loads(parse_note(text).meta["topics"]) == ["t one", "t two"]

    def test_digest_prefix_collision_falls_back_to_full_digest(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        import brainkit.brain as brain_mod

        sources_dir = tmp_path / "sources"
        sources_dir.mkdir()
        (sources_dir / "deadbeef-other.md").write_text(
            "---\nurl: https://other.test/x\n---\n\nbody\n", encoding="utf-8"
        )
        monkeypatch.setattr(
            brain_mod, "_source_slug", lambda url, stem: "deadbeef-mine"
        )
        path = brain_mod._source_note_path(
            sources_dir, "https://mine.test/y", "001-mine"
        )
        assert path.name != "deadbeef-other.md"
        assert len(path.stem) == 40  # full sha1


class TestManifestDrivenIngest:
    def test_stale_file_not_in_manifest_is_ignored(self, tmp_path: Path) -> None:
        project = make_project(tmp_path)
        manifest = {
            "entries": [
                {"status": "fetched", "file": "001-reddit-com-agents.md"},
                {"status": "failed", "url": "https://dead.test/x"},
            ]
        }
        (project / "materials" / "index.json").write_text(
            json.dumps(manifest), encoding="utf-8"
        )
        # 002-arxiv... exists on disk but is NOT in the current manifest
        report = ingest_research_project(project, tmp_path / "brain")
        assert len(report.source_notes) == 1
        assert "reddit" in report.source_notes[0].name

    def test_manifest_entry_with_missing_file_fails_closed(
        self, tmp_path: Path
    ) -> None:
        # A listed-but-missing material means the project dir is corrupt;
        # ingesting a partial set would wrongly prune still-cited sources.
        project = make_project(tmp_path)
        manifest = {
            "entries": [
                {"status": "fetched", "file": "001-reddit-com-agents.md"},
                {"status": "fetched", "file": "999-vanished.md"},
            ]
        }
        (project / "materials" / "index.json").write_text(
            json.dumps(manifest), encoding="utf-8"
        )
        with pytest.raises(ValueError, match="missing from"):
            ingest_research_project(project, tmp_path / "brain")

    def test_manifest_rejects_malformed_entries(self, tmp_path: Path) -> None:
        project = make_project(tmp_path)
        for bad in ([42], [{"status": "fetched", "file": 123}]):
            (project / "materials" / "index.json").write_text(
                json.dumps({"entries": bad}), encoding="utf-8"
            )
            with pytest.raises(ValueError):
                ingest_research_project(project, tmp_path / "brain")

    def test_malformed_manifest_fails_closed(self, tmp_path: Path) -> None:
        project = make_project(tmp_path)
        (project / "materials" / "index.json").write_text("not json", encoding="utf-8")
        with pytest.raises(ValueError, match="not a valid materials manifest"):
            ingest_research_project(project, tmp_path / "brain")

    def test_manifest_file_entries_cannot_escape_materials_dir(
        self, tmp_path: Path
    ) -> None:
        project = make_project(tmp_path)
        secret = tmp_path / "secret.md"
        secret.write_text(
            "---\ntitle: Secret\nurl: https://s.test/x\n---\n\nclassified\n",
            encoding="utf-8",
        )
        for traversal in ("../../secret.md", "..\\..\\secret.md"):
            manifest = {"entries": [{"status": "fetched", "file": traversal}]}
            (project / "materials" / "index.json").write_text(
                json.dumps(manifest), encoding="utf-8"
            )
            # basename containment maps to materials/secret.md, which does
            # not exist -> fail closed, and never reads outside materials/
            with pytest.raises(ValueError, match="missing from"):
                ingest_research_project(project, tmp_path / "brain")


class TestCitationFallback:
    def test_topic_hits_cite_the_research_run(
        self, tmp_path: Path, capsys: pytest.CaptureFixture[str]
    ) -> None:
        brain = tmp_path / "brain"
        ingest_research_project(make_project(tmp_path), brain)
        # "software" only appears in the topic note's meta-summary
        assert main(["--brain", str(brain), "search", "eating software"]) == 0
        out = capsys.readouterr().out
        assert "(research run: 20260705_ai_agents)" in out


class TestReingestReconciliation:
    def test_dropped_citation_is_pruned_from_brain(self, tmp_path: Path) -> None:
        brain = tmp_path / "brain"
        project = make_project(tmp_path)  # cites reddit + arxiv
        first = ingest_research_project(project, brain)
        assert len(first.source_notes) == 2

        # The re-run project no longer cites arxiv
        (project / "materials" / "002-arxiv-org-paper.md").unlink()
        second = ingest_research_project(project, brain)
        assert len(second.source_notes) == 1
        assert second.pruned_sources == 1
        remaining = [p.name for p in notes_in(brain / "notes" / "sources")]
        assert len(remaining) == 1
        assert "reddit" in remaining[0]

    def test_prune_spares_sources_still_cited_by_other_projects(
        self, tmp_path: Path
    ) -> None:
        shared = _material("Shared", "https://shared.test/doc", "Common body.")
        p1 = make_project(tmp_path, "p1", topic="t one", materials={"001-a.md": shared})
        p2 = make_project(tmp_path, "p2", topic="t two", materials={"001-a.md": shared})
        brain = tmp_path / "brain"
        ingest_research_project(p1, brain)
        ingest_research_project(p2, brain)

        # p1 re-runs and drops the shared source
        (p1 / "materials" / "001-a.md").unlink()
        report = ingest_research_project(p1, brain)
        assert report.pruned_sources == 0  # p2 still cites it
        sources = notes_in(brain / "notes" / "sources")
        assert len(sources) == 1
        text = sources[0].read_text(encoding="utf-8")
        assert json.loads(parse_note(text).meta["projects"]) == ["p2"]


class TestMetadataPassthrough:
    def test_source_note_carries_research_metadata(self, tmp_path: Path) -> None:
        materials = {
            "001-doc.md": (
                "---\ntitle: Doc\nurl: https://m.test/1\nfinal_url: https://m.test/1?x\n"
                "source_type: social\ncontent_kind: transcript\nproviders: youtube\n"
                "topic: t\npublished: 2026-06-01\nfetched_at: 2026-07-10\n---\n\nBody.\n"
            )
        }
        project = make_project(tmp_path, materials=materials)
        report = ingest_research_project(project, tmp_path / "brain")
        text = report.source_notes[0].read_text(encoding="utf-8")
        meta = parse_note(text).meta
        assert meta["source_type"] == "social"
        assert meta["content_kind"] == "transcript"
        assert meta["published"] == "2026-06-01"
        assert meta["final_url"] == "https://m.test/1?x"


class TestBoostedIngest:
    def _boosted_project(self, tmp_path: Path) -> Path:
        parent = tmp_path / "20260708_boosted"
        parent.mkdir()
        (parent / "result.json").write_text(
            json.dumps(
                {
                    "decomposed": True,
                    "overarching_topic": "big topic",
                    "super_summary": "Cross-cutting synthesis of the subs.",
                    "subprojects": ["sub_01", "sub_02"],
                }
            ),
            encoding="utf-8",
        )
        (parent / "report.md").write_text(
            "# Super\n\n## Tensions\n\nWhere the subs disagree, at length enough "
            "to pass the stub filter.\n",
            encoding="utf-8",
        )
        for i, sub_topic in enumerate(["memory systems", "orchestration"], start=1):
            make_project(
                parent / "subprojects",
                name=f"sub_{i:02d}",
                topic=sub_topic,
                materials={
                    f"001-doc{i}.md": _material(
                        f"Doc {i}", f"https://sub.test/{i}", f"Body of sub {i}."
                    )
                },
            )
        return parent

    def test_recurses_into_subprojects(self, tmp_path: Path) -> None:
        brain = tmp_path / "brain"
        report = ingest_research_project(self._boosted_project(tmp_path), brain)
        assert report.topic == "big topic"
        assert "Cross-cutting synthesis" in report.topic_note.read_text(
            encoding="utf-8"
        )
        assert len(report.sub_reports) == 2
        assert {r.topic for r in report.sub_reports} == {
            "memory systems",
            "orchestration",
        }
        # both subs' sources landed in the brain
        sources = notes_in(brain / "notes" / "sources")
        assert len(sources) == 2

    def test_unrun_subproject_is_reported_not_fatal(self, tmp_path: Path) -> None:
        parent = self._boosted_project(tmp_path)
        unrun = parent / "subprojects" / "sub_03"
        unrun.mkdir()
        report = ingest_research_project(parent, tmp_path / "brain")
        assert len(report.sub_reports) == 2
        assert any("sub_03" in r for r in report.skip_reasons)
        # an un-run sub is not a skipped SOURCE (red-team B7)
        assert report.skipped_sources == 0

    def test_include_reports_reaches_subprojects(self, tmp_path: Path) -> None:
        parent = self._boosted_project(tmp_path)
        sub_report = (
            "# Report\n\nintro long enough to pass the stub filter easily.\n\n"
            "## Key findings\n\nMemory injection amplification is the standout "
            "risk found across sources.\n\n## Sources\n\n- x\n"
        )
        (parent / "subprojects" / "sub_01" / "report.md").write_text(
            sub_report, encoding="utf-8"
        )
        brain = tmp_path / "brain"
        report = ingest_research_project(parent, brain, include_reports=True)
        assert report.report_notes  # parent super-summary sections
        assert report.sub_reports[0].report_notes
        notes = {p.name for p in notes_in(brain / "notes" / "reports")}
        assert any("key-findings" in n for n in notes)
        assert not any("sources" in n for n in notes)  # stub section skipped
        # report chunks are searchable and cite the run (identity is
        # parent-qualified so boosted re-runs can't collide)
        hits = search(brain, "memory injection amplification")
        assert hits and hits[0].project == "20260708_boosted/sub_01"

    def test_include_reports_reingest_is_idempotent(self, tmp_path: Path) -> None:
        project = make_project(tmp_path)
        (project / "report.md").write_text(
            "## Only section\n\nA body comfortably past the forty character "
            "stub filter.\n",
            encoding="utf-8",
        )
        brain = tmp_path / "brain"
        ingest_research_project(project, brain, include_reports=True)
        ingest_research_project(project, brain, include_reports=True)
        assert len(notes_in(brain / "notes" / "reports")) == 1


class TestBoostedReingestIdentity:
    def test_two_boosted_runs_with_same_sub_names_coexist(self, tmp_path: Path) -> None:
        # researchkit names subs sub_NN_<slug> with no timestamp; two boosted
        # runs of the same topic must not prune each other (red-team B1).
        def boosted(name: str, url: str) -> Path:
            parent = tmp_path / name
            parent.mkdir()
            (parent / "result.json").write_text(
                json.dumps({"overarching_topic": "same big topic"}),
                encoding="utf-8",
            )
            make_project(
                parent / "subprojects",
                name="sub_01_memory",
                topic="memory systems",
                materials={"001-doc.md": _material("Doc", url, "Body text.")},
            )
            return parent

        brain = tmp_path / "brain"
        ingest_research_project(boosted("20260701_run", "https://a.test/1"), brain)
        second = ingest_research_project(
            boosted("20260708_run", "https://b.test/2"), brain
        )
        assert second.sub_reports[0].pruned_sources == 0
        sources = notes_in(brain / "notes" / "sources")
        assert len(sources) == 2  # run 1's source survived run 2's ingest
        # each boosted parent is a DOMAIN; its sub-projects are its topics
        assert len(notes_in(brain / "notes" / "domains")) == 2
        topics = notes_in(brain / "notes" / "topics")
        assert len(topics) == 2  # 2 distinct sub topic notes, one per run


class TestReportChunker:
    def test_duplicate_headings_get_distinct_notes(self, tmp_path: Path) -> None:
        project = make_project(tmp_path)
        (project / "report.md").write_text(
            "## Key findings\n\nFirst provider block, long enough to keep here.\n\n"
            "## Key findings\n\nSecond provider block, also long enough to keep.\n",
            encoding="utf-8",
        )
        brain = tmp_path / "brain"
        report = ingest_research_project(project, brain, include_reports=True)
        assert len(report.report_notes) == 2
        names = sorted(p.name for p in notes_in(brain / "notes" / "reports"))
        assert len(names) == 2 and any(n.endswith("-2.md") for n in names)
        bodies = [
            (brain / "notes" / "reports" / n).read_text(encoding="utf-8") for n in names
        ]
        assert any("First provider" in b for b in bodies)
        assert any("Second provider" in b for b in bodies)

    def test_headings_inside_code_fences_do_not_split(self, tmp_path: Path) -> None:
        project = make_project(tmp_path)
        (project / "report.md").write_text(
            "## Real section\n\nProse before the example, long enough to keep.\n\n"
            "```markdown\n## Fenced pseudo-heading\ncontent inside the fence\n```\n\n"
            "closing prose after the fence.\n",
            encoding="utf-8",
        )
        brain = tmp_path / "brain"
        report = ingest_research_project(project, brain, include_reports=True)
        assert len(report.report_notes) == 1
        body = report.report_notes[0].read_text(encoding="utf-8")
        assert "Fenced pseudo-heading" in body  # stayed inside the one note
        assert body.count("```") == 2  # fences balanced


class TestReportPrefixCollision:
    def test_long_parent_subprojects_keep_distinct_report_notes(
        self, tmp_path: Path
    ) -> None:
        # A long parent name truncates every "<parent>/sub_NN" slug to the
        # same 48 chars — each sub's stale-prune must NOT delete siblings.
        parent = tmp_path / ("x" * 60 + "_parent_run")
        parent.mkdir()
        (parent / "result.json").write_text(
            json.dumps({"overarching_topic": "big"}), encoding="utf-8"
        )
        for i in (1, 2):
            sub = parent / "subprojects" / f"sub_{i:02d}_thing"
            (sub / "materials").mkdir(parents=True)
            (sub / "result.json").write_text(
                json.dumps({"topic": f"t{i}", "meta_summary": "s"}), encoding="utf-8"
            )
            (sub / "report.md").write_text(
                f"## Findings {i}\n\nBody long enough to pass the stub filter.\n",
                encoding="utf-8",
            )
        brain = tmp_path / "brain"
        report = ingest_research_project(parent, brain, include_reports=True)
        written = sum(len(r.report_notes) for r in report.sub_reports)
        on_disk = len(notes_in(brain / "notes" / "reports"))
        assert written == 2
        assert on_disk == written  # nothing pruned by a sibling


class TestSkipReasons:
    def test_reasons_name_file_and_cause(self, tmp_path: Path) -> None:
        materials = {
            "001-nourl.md": "---\ntitle: No URL\n---\n\nBody without provenance.\n",
            "002-empty.md": _material("Empty", "https://e.test/x", ""),
        }
        project = make_project(tmp_path, materials=materials)
        report = ingest_research_project(project, tmp_path / "brain")
        assert "materials/001-nourl.md: no 'url' in frontmatter" in report.skip_reasons
        assert "materials/002-empty.md: empty body" in report.skip_reasons

    def test_cli_verbose_prints_reasons(
        self, tmp_path: Path, capsys: pytest.CaptureFixture[str]
    ) -> None:
        materials = {
            "001-nourl.md": "---\ntitle: No URL\n---\n\nBody.\n",
        }
        project = make_project(tmp_path, materials=materials)
        brain = str(tmp_path / "brain")
        assert main(["--brain", brain, "-v", "ingest", str(project)]) == 0
        out = capsys.readouterr().out
        assert "skipped materials/001-nourl.md: no 'url' in frontmatter" in out


class TestSearchKinds:
    def test_kind_filter(self, tmp_path: Path) -> None:
        brain = tmp_path / "brain"
        ingest_research_project(make_project(tmp_path), brain)
        assert all(
            "sources" in str(h.path) for h in search(brain, "agents", kind="source")
        )
        assert all(
            "topics" in str(h.path) for h in search(brain, "agents", kind="topic")
        )

    def test_topic_note_outranks_chatty_source(self, tmp_path: Path) -> None:
        # A long off-domain source mentioning the term more often than the
        # topic note must not win on raw term frequency.
        chatty = _material(
            "Chatty archive",
            "https://offdomain.test/x",
            "freqai " * 6 + "unrelated import pipeline text.",
        )
        project = make_project(
            tmp_path,
            topic="freqai strategies",
            summary="freqai strategy tuning findings. freqai models compared.",
            materials={"001-chatty.md": chatty},
        )
        brain = tmp_path / "brain"
        ingest_research_project(project, brain)
        hits = search(brain, "freqai")
        assert hits[0].path.parent.name == "topics"


class TestIngestNotes:
    def test_url_note_merges_with_project_sources(self, tmp_path: Path) -> None:
        from brainkit.brain import ingest_notes

        brain = tmp_path / "brain"
        ingest_research_project(make_project(tmp_path), brain)
        extra = tmp_path / "extra"
        extra.mkdir()
        # same URL as an ingested project source -> merges, no duplicate
        (extra / "again.md").write_text(
            "---\ntitle: Agents thread\nurl: https://reddit.test/r/agents\n"
            "topic: hand notes\n---\n\nMy own annotations.\n",
            encoding="utf-8",
        )
        (extra / "fresh.md").write_text(
            "---\ntitle: Wiki lesson\nurl: https://wiki.test/lesson\n---\n\n"
            "Lesson learned body.\n",
            encoding="utf-8",
        )
        report = ingest_notes(extra, brain)
        assert len(report.written) == 2 and not report.skipped
        sources = notes_in(brain / "notes" / "sources")
        assert len(sources) == 3  # 2 from project + 1 fresh; shared URL merged
        merged = next(p for p in sources if "reddit" in p.read_text(encoding="utf-8"))
        assert "hand notes" in merged.read_text(encoding="utf-8")

    def test_urlless_and_bare_files(self, tmp_path: Path) -> None:
        from brainkit.brain import ingest_notes

        brain = tmp_path / "brain"
        d = tmp_path / "d"
        d.mkdir()
        (d / "wiki.md").write_text(
            "---\ntitle: Team lesson\nproject: crypto-agents\n---\n\nLesson body.\n",
            encoding="utf-8",
        )
        (d / "bare.md").write_text("no frontmatter at all\n", encoding="utf-8")
        # frontmatter without any provenance field is also rejected (B5)
        (d / "meta-only.md").write_text(
            "---\nfoo: bar\n---\n\nBody.\n", encoding="utf-8"
        )
        report = ingest_notes(d, brain)
        assert len(report.written) == 1
        assert (brain / "notes" / "imported" / "team-lesson.md").is_file()
        reason = (
            "no provenance frontmatter (need url/project/source/derived_from/author)"
        )
        assert report.skipped == [f"bare.md: {reason}", f"meta-only.md: {reason}"]

    def test_imported_note_without_project_cites_note_path(
        self, tmp_path: Path, capsys: pytest.CaptureFixture[str]
    ) -> None:
        from brainkit.brain import ingest_notes

        brain = tmp_path / "brain"
        f = tmp_path / "titled.md"
        f.write_text(
            "---\ntitle: Odd lesson\n---\n\nAn odd searchable lessonbody.\n",
            encoding="utf-8",
        )
        ingest_notes(f, brain)
        assert main(["--brain", str(brain), "search", "lessonbody"]) == 0
        out = capsys.readouterr().out
        assert "(research run: )" not in out
        assert "(note: odd-lesson.md)" in out

    def test_missing_path_raises(self, tmp_path: Path) -> None:
        from brainkit.brain import ingest_notes

        with pytest.raises(FileNotFoundError, match="not found"):
            ingest_notes(tmp_path / "nope", tmp_path / "brain")

    def test_cli_ingest_notes(
        self, tmp_path: Path, capsys: pytest.CaptureFixture[str]
    ) -> None:
        f = tmp_path / "one.md"
        f.write_text(
            "---\ntitle: One\nurl: https://one.test/x\n---\n\nBody.\n",
            encoding="utf-8",
        )
        brain = str(tmp_path / "brain")
        assert main(["--brain", brain, "ingest-notes", str(f)]) == 0
        assert "Ingested 1 notes" in capsys.readouterr().out


class TestPathResolution:
    def test_relative_path_falls_back_to_pwd(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        # Simulate `uv run --directory`: cwd changed, $PWD still the caller's.
        caller = tmp_path / "caller"
        caller.mkdir()
        project = make_project(caller, name="research_runs")
        elsewhere = tmp_path / "toolrepo"
        elsewhere.mkdir()
        monkeypatch.chdir(elsewhere)
        monkeypatch.setenv("PWD", str(caller))
        brain = str(tmp_path / "brain")
        assert main(["--brain", brain, "ingest", "research_runs"]) == 0
        assert project.name == "research_runs"


class TestSameTopicProjects:
    def test_same_topic_different_runs_keep_separate_topic_notes(
        self, tmp_path: Path
    ) -> None:
        m1 = _material("Doc A", "https://a.test/1", "Body A.")
        m2 = _material("Doc B", "https://b.test/2", "Body B.")
        p1 = make_project(
            tmp_path, "run1", topic="same topic", materials={"001-a.md": m1}
        )
        p2 = make_project(
            tmp_path, "run2", topic="same topic", materials={"001-b.md": m2}
        )
        brain = tmp_path / "brain"
        r1 = ingest_research_project(p1, brain)
        r2 = ingest_research_project(p2, brain)
        assert r1.topic_note != r2.topic_note

        # both runs are listed as separate topics, not merged into one
        index = (brain / "index.md").read_text(encoding="utf-8")
        assert index.count("same topic") == 2
        # and each run's topic note lists only its own source
        assert "https://a.test/1" not in index  # sources are one hop down
        run1 = r1.topic_note.read_text(encoding="utf-8")
        assert "Doc A" in run1 and "Doc B" not in run1


def test_slug_collision_projects_keep_separate_topic_notes(tmp_path: Path) -> None:
    # "foo bar" and "foo-bar" slugify identically; the hash suffix must keep
    # their topic notes distinct.
    m = _material("Doc", "https://c.test/1", "Body.")
    p1 = make_project(tmp_path, "foo bar", topic="same", materials={"001-a.md": m})
    p2 = make_project(tmp_path, "foo-bar", topic="same", materials={"001-a.md": m})
    brain = tmp_path / "brain"
    r1 = ingest_research_project(p1, brain)
    r2 = ingest_research_project(p2, brain)
    assert r1.topic_note != r2.topic_note
    assert len(notes_in(brain / "notes" / "topics")) == 2


def test_prune_recomputes_topics_from_remaining_projects(tmp_path: Path) -> None:
    shared = _material("Shared", "https://s.test/doc", "Body.")
    p1 = make_project(tmp_path, "p1", topic="topic one", materials={"001-a.md": shared})
    p2 = make_project(tmp_path, "p2", topic="topic two", materials={"001-a.md": shared})
    brain = tmp_path / "brain"
    ingest_research_project(p1, brain)
    ingest_research_project(p2, brain)

    (p1 / "materials" / "001-a.md").unlink()
    ingest_research_project(p1, brain)

    source = notes_in(brain / "notes" / "sources")[0]
    text = source.read_text(encoding="utf-8")
    meta = parse_note(text).meta
    assert json.loads(meta["projects"]) == ["p2"]
    assert json.loads(meta["topics"]) == ["topic two"]  # topic one dropped


class TestOkfAndPointer:
    def test_source_notes_carry_description_and_corroboration(
        self, tmp_path: Path
    ) -> None:
        shared = _material("Shared", "https://c.test/doc", "Common body prose here.")
        p1 = make_project(tmp_path, "p1", topic="one", materials={"001-s.md": shared})
        p2 = make_project(tmp_path, "p2", topic="two", materials={"001-s.md": shared})
        brain = tmp_path / "brain"
        ingest_research_project(p1, brain)
        note = notes_in(brain / "notes" / "sources")[0].read_text()
        meta = parse_note(note).meta
        assert meta["corroboration"] == "1"
        assert meta["description"] == "Common body prose here."
        ingest_research_project(p2, brain)
        note = notes_in(brain / "notes" / "sources")[0].read_text()
        # deterministic: citing-run count
        assert parse_note(note).meta["corroboration"] == "2"

    def test_log_md_journal_is_date_grouped_newest_first(self, tmp_path: Path) -> None:
        """OKF §9: ``## YYYY-MM-DD`` headings, newest first, bold-kind entries."""
        brain = tmp_path / "brain"
        ingest_research_project(make_project(tmp_path, "r1"), brain)
        ingest_research_project(make_project(tmp_path, "r2"), brain)
        log = (brain / "log.md").read_text()
        assert log.startswith("# Brain log")
        dates = re.findall(r"^## (\d{4}-\d{2}-\d{2})$", log, re.MULTILINE)
        assert len(dates) == 1  # both runs land under today's heading
        assert log.count("* **Ingest**: ") == 2
        assert "`r1` — 2 sources" in log
        # newest first, within the day as well as across days
        assert log.index("`r2`") < log.index("`r1`")

    def test_log_md_opens_a_new_section_per_day(self, tmp_path: Path) -> None:
        brain = tmp_path / "brain"
        brain.mkdir()
        (brain / "log.md").write_text(
            "# Brain log\n\n## 2020-01-01\n\n* **Ingest**: ancient\n", encoding="utf-8"
        )
        ingest_research_project(make_project(tmp_path, "r1"), brain)
        log = (brain / "log.md").read_text()
        dates = re.findall(r"^## (\d{4}-\d{2}-\d{2})$", log, re.MULTILINE)
        assert len(dates) == 2 and dates[1] == "2020-01-01"  # today first
        assert "ancient" in log  # history is never dropped

    def test_log_md_repairs_a_missing_title(self, tmp_path: Path) -> None:
        brain = tmp_path / "brain"
        brain.mkdir()
        (brain / "log.md").write_text("garbage\n", encoding="utf-8")
        ingest_research_project(make_project(tmp_path, "r1"), brain)
        assert (brain / "log.md").read_text().startswith("# Brain log")

    def test_pointer_prints_and_writes_idempotently(
        self, tmp_path: Path, capsys: pytest.CaptureFixture[str]
    ) -> None:
        brain = tmp_path / "brain"
        assert main(["--brain", str(brain), "pointer"]) == 0
        out = capsys.readouterr().out
        assert "<!-- brainkit-pointer -->" in out
        # brain path used AS GIVEN (portable in committed files), not resolved
        assert "search" in out and str(brain) in out

        agents = tmp_path / "AGENTS.md"
        agents.write_text("# My project\n", encoding="utf-8")
        assert main(["--brain", str(brain), "pointer", "--write", str(agents)]) == 0
        assert main(["--brain", str(brain), "pointer", "--write", str(agents)]) == 0
        text = agents.read_text(encoding="utf-8")
        assert text.count("<!-- brainkit-pointer -->") == 1  # idempotent
        assert text.startswith("# My project")
        # a moved brain UPDATES the fenced block instead of skipping
        assert (
            main(["--brain", "./other-brain", "pointer", "--write", str(agents)]) == 0
        )
        text = agents.read_text(encoding="utf-8")
        assert text.count("<!-- brainkit-pointer -->") == 1
        assert "./other-brain" in text and str(brain) not in text


class TestReportBand:
    """Report chunking covers the analysis band only (backlog 0.4)."""

    def _project_with_report(self, tmp_path: Path, name: str = "r1") -> Path:
        project = make_project(tmp_path, name)
        (project / "report.md").write_text(
            "# Research Report\n\nlead-in prose that is comfortably long enough\n\n"
            "## Executive Summary\n\n" + "real synthesis. " * 10 + "\n\n"
            "## Takeaways\n\n" + "what to do about it. " * 10 + "\n\n"
            "## Provider Summaries\n\n" + "raw dump. " * 10 + "\n\n"
            "### Brave\n\n" + "more dump. " * 10 + "\n\n"
            "## Raw Provider Outputs\n\n" + "even more dump. " * 10 + "\n",
            encoding="utf-8",
        )
        return project

    def test_reports_are_ingested_by_default(self, tmp_path: Path) -> None:
        brain = tmp_path / "brain"
        report = ingest_research_project(self._project_with_report(tmp_path), brain)
        assert report.report_notes  # no --include-reports needed any more

    def test_chunking_stops_at_the_first_raw_heading(self, tmp_path: Path) -> None:
        brain = tmp_path / "brain"
        report = ingest_research_project(self._project_with_report(tmp_path), brain)
        titles = [
            parse_note(p.read_text(encoding="utf-8")).title for p in report.report_notes
        ]
        assert any("Executive Summary" in t for t in titles)
        assert any("Takeaways" in t for t in titles)
        assert any("Overview" in t for t in titles)  # pre-heading lead-in
        assert not any("Provider Summaries" in t for t in titles)
        assert not any("Raw Provider Outputs" in t for t in titles)
        # the stop is a hard cut: nothing below the boundary leaks through
        bodies = " ".join(p.read_text(encoding="utf-8") for p in report.report_notes)
        assert "raw dump" not in bodies and "more dump" not in bodies

    def test_opt_out_still_works(self, tmp_path: Path) -> None:
        brain = tmp_path / "brain"
        report = ingest_research_project(
            self._project_with_report(tmp_path), brain, include_reports=False
        )
        assert report.report_notes == []

    def test_cli_no_include_reports_flag(
        self, tmp_path: Path, capsys: pytest.CaptureFixture[str]
    ) -> None:
        brain = tmp_path / "brain"
        project = self._project_with_report(tmp_path)
        assert (
            main(
                [
                    "--brain",
                    str(brain),
                    "ingest",
                    str(project),
                    "--no-include-reports",
                ]
            )
            == 0
        )
        capsys.readouterr()
        assert not (brain / "notes" / "reports").exists()


class TestOkfFrontmatterFields:
    """tags / description / generated (backlog 0.5, 1.2)."""

    def _run(self, tmp_path: Path) -> Path:
        project = make_project(tmp_path)
        (project / "result.json").write_text(
            json.dumps(
                {
                    "topic": "ai agents",
                    "meta_summary": "Agents are eating software everywhere.",
                    "synthesized_keywords": ["agent memory", "Agent Memory", "  "],
                    "keywords": ["self-hosted brains", "agent memory"],
                }
            ),
            encoding="utf-8",
        )
        brain = tmp_path / "brain"
        ingest_research_project(project, brain)
        return brain

    def test_topic_note_carries_tags_from_keywords(self, tmp_path: Path) -> None:
        brain = self._run(tmp_path)
        note = notes_in(brain / "notes" / "topics")[0].read_text()
        # deduplicated case-insensitively, blanks dropped, order preserved
        assert json.loads(parse_note(note).meta["tags"]) == [
            "agent memory",
            "self-hosted brains",
        ]

    def test_topic_note_carries_description(self, tmp_path: Path) -> None:
        brain = self._run(tmp_path)
        meta = parse_note(notes_in(brain / "notes" / "topics")[0].read_text()).meta
        assert meta["description"] == "Agents are eating software everywhere."

    def test_generated_records_actor_and_time(self, tmp_path: Path) -> None:
        brain = self._run(tmp_path)
        for sub in ("topics", "sources"):
            note = notes_in(brain / "notes" / sub)[0].read_text()
            generated = json.loads(parse_note(note).meta["generated"])
            assert generated["by"].startswith("brainkit/")
            assert generated["at"]
            assert "ingested_at" not in parse_note(note).meta  # OKF §13.1

    def test_no_tags_key_when_the_run_has_no_keywords(self, tmp_path: Path) -> None:
        brain = tmp_path / "brain"
        ingest_research_project(make_project(tmp_path), brain)
        note = notes_in(brain / "notes" / "topics")[0].read_text()
        # absent, not empty — OKF fields are optional
        assert "tags" not in parse_note(note).meta
