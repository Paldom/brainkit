"""Bronze capture, the inbox, and the deterministic normalize step."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import pytest
from test_brain import make_project

from brainkit import bronze, parse_note
from brainkit import workspace as wsp
from brainkit.brain import (
    NotWriterError,
    _writer_lock,
    build_index,
    context,
    ingest_notes,
    ingest_research_project,
    lint,
    search,
)
from brainkit.bronze import CaptureError
from brainkit.cli import main
from brainkit.workspace import Workspace


@pytest.fixture
def ws(tmp_path: Path) -> Workspace:
    workspace, _ = wsp.init(tmp_path / "ws", name="acme")
    return workspace


def _as(monkeypatch: pytest.MonkeyPatch, ws: Workspace, machine: str) -> Workspace:
    """The same workspace as seen from ``machine``."""
    monkeypatch.setenv("BRAINKIT_MACHINE", machine)
    return wsp.load(ws.root)


@pytest.fixture
def mirror(ws: Workspace, monkeypatch: pytest.MonkeyPatch) -> Workspace:
    """The workspace as a machine that is NOT its writer sees it."""
    return _as(monkeypatch, ws, "laptop")


def _capture(ws: Workspace, text: str = "We chose Postgres.", **over: Any) -> bool:
    fields: dict[str, Any] = {
        "channel": "meeting",
        "external_id": "2026-11-04-kickoff",
        "filename": "kickoff.md",
        "title": "Kickoff call",
    }
    fields.update(over)
    _, created = bronze.capture(ws, text.encode(), **fields)
    return created


class TestCapture:
    def test_writer_stores_payload_and_envelope_read_only(self, ws: Workspace) -> None:
        envelope, created = bronze.capture(
            ws,
            b"We chose Postgres.",
            channel="meeting",
            external_id="2026-11-04 Kickoff",
            filename="Kickoff Notes.MD",
            occurred="2026-11-04",
            participants=["Anna", "", "Bela"],
            sensitivity="client",
        )
        assert created
        directory = ws.raw / "meeting" / bronze.item_key("2026-11-04 Kickoff")
        payload = directory / envelope.filename
        assert payload.read_bytes() == b"We chose Postgres."
        assert payload.suffix == ".md"
        assert payload.stat().st_mode & 0o222 == 0
        meta = json.loads(
            (directory / f"{envelope.sha256[:12]}.meta.json").read_text("utf-8")
        )
        assert meta["schema"] == bronze.ENVELOPE_SCHEMA
        assert meta["captured_by"] == "testbox"
        assert meta["participants"] == ["Anna", "Bela"]
        assert meta["title"] == "Kickoff Notes"
        assert meta["sensitivity"] == "client"

    def test_same_bytes_are_a_noop_and_new_bytes_a_revision(
        self, ws: Workspace
    ) -> None:
        assert _capture(ws)
        assert not _capture(ws)
        assert _capture(ws, "We chose MySQL after all.")
        (item,) = bronze.items(ws)
        assert len(item.revisions) == 2
        assert item.channel == "meeting"
        assert len(list(item.directory.glob("*.md"))) == 2

    def test_a_json_payload_does_not_collide_with_its_envelope(
        self, ws: Workspace
    ) -> None:
        _capture(ws, '{"a": 1}', filename="export.json", channel="slack")
        (item,) = bronze.items(ws)
        assert item.payload.read_text("utf-8") == '{"a": 1}'
        assert item.payload.name.endswith(".json")
        assert not item.payload.name.endswith(".meta.json")

    def test_odd_extensions_are_dropped_and_ids_get_a_safe_key(
        self, ws: Workspace
    ) -> None:
        envelope, _ = bronze.capture(
            ws, b"x", channel="file", external_id="///", filename="a.b c!!"
        )
        assert envelope.filename == envelope.sha256[:12]
        assert envelope.title == "a"
        assert bronze.item_key("///") == bronze.item_key("///")
        assert "/" not in bronze.item_key("a/b/../c")

    @pytest.mark.parametrize(
        ("over", "message"),
        [
            ({"channel": "Bad Channel"}, "bad channel"),
            ({"channel": "research"}, "bad channel"),
            ({"external_id": "  "}, "needs an external_id"),
            ({"sensitivity": "secret"}, "bad sensitivity"),
        ],
    )
    def test_refusals(self, ws: Workspace, over: dict[str, Any], message: str) -> None:
        with pytest.raises(CaptureError, match=message):
            _capture(ws, **over)
        assert bronze.items(ws) == []

    def test_empty_payload_is_refused(self, ws: Workspace) -> None:
        with pytest.raises(CaptureError, match="empty payload"):
            _capture(ws, "")

    def test_items_ignores_damage(self, ws: Workspace) -> None:
        assert bronze.items(_ghost(ws)) == []
        _capture(ws)
        (item,) = bronze.items(ws)
        (item.directory / "junk.meta.json").write_text("{not json", "utf-8")
        (item.directory / "other.meta.json").write_text('{"schema": "x"}', "utf-8")
        orphan = bronze.Envelope(
            channel="meeting",
            external_id="x",
            sha256="0" * 64,
            filename="missing.md",
            size=1,
            captured_at="2026-01-01T00:00:00+00:00",
            captured_by="t",
        )
        (item.directory / "000000000000.meta.json").write_text(
            json.dumps(orphan.to_json()), "utf-8"
        )
        (ws.raw / "Not A Channel").mkdir()
        (ws.raw / "research" / "run").mkdir(parents=True)
        (ws.raw / "meeting" / "empty-dir").mkdir()
        (ws.raw / "stray.txt").write_text("x", "utf-8")
        assert [i.key for i in bronze.items(ws)] == [item.key]

    def test_latest_is_the_most_recently_seen_revision(self, ws: Workspace) -> None:
        _capture(ws, "old")
        _capture(ws, "new")
        (item,) = bronze.items(ws)
        older, newer = sorted(item.directory.glob("*.meta.json"))
        # Whichever file sorts first, the later observation must win.
        for path, stamp in ((older, "2026-01-01"), (newer, "2026-01-02")):
            data = json.loads(path.read_text("utf-8"))
            data["captured_at"] = f"{stamp}T00:00:00+00:00"
            path.chmod(0o644)
            path.write_text(json.dumps(data), "utf-8")
        (item,) = bronze.items(ws)
        assert item.latest.captured_at.startswith("2026-01-02")


def _ghost(ws: Workspace) -> Workspace:
    """A workspace whose raw/ does not exist."""
    return Workspace(ws.root / "nowhere", ws.config, ws.machine)


class TestInbox:
    def test_a_mirror_publishes_a_batch_and_the_writer_admits_it(
        self, ws: Workspace, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        laptop = _as(monkeypatch, ws, "laptop")
        assert not laptop.is_writer
        assert _capture(laptop, occurred="2026-11-04")
        assert not _capture(laptop)  # already queued
        assert bronze.items(laptop) == []  # nothing in raw/ yet
        (batch,) = list(laptop.inbox.iterdir())
        assert batch.name.startswith("cap-")
        manifest = json.loads((batch / "batch.json").read_text("utf-8"))
        assert manifest["machine"] == "laptop"
        assert sorted(manifest["files"]) == ["payload.md", "payload.md.envelope.json"]

        writer = _as(monkeypatch, ws, "testbox")
        report = bronze.admit(writer)
        assert report.admitted == [f"laptop/{batch.name}"]
        assert [e.captured_by for e in report.captured] == ["laptop"]
        assert not batch.exists()
        (item,) = bronze.items(writer)
        assert item.latest.occurred == "2026-11-04"
        assert item.latest.filename.endswith(".md")
        receipts = json.loads(
            (writer.state / "receipts" / "laptop.json").read_text("utf-8")
        )
        assert receipts == [batch.name]
        assert bronze.admit(writer).admitted == []

    def test_a_batch_in_transit_waits(
        self, ws: Workspace, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        laptop = _as(monkeypatch, ws, "laptop")
        _capture(laptop)
        (batch,) = list(laptop.inbox.iterdir())
        payload = batch / "payload.md"
        original = payload.read_bytes()
        writer = _as(monkeypatch, ws, "testbox")

        payload.write_bytes(original[:5])  # half transferred
        assert bronze.admit(writer).waiting == [f"laptop/{batch.name}"]
        payload.write_bytes(b"X" * len(original))  # right size, wrong bytes
        assert bronze.admit(writer).waiting == [f"laptop/{batch.name}"]
        payload.unlink()  # not arrived yet
        assert bronze.admit(writer).waiting == [f"laptop/{batch.name}"]
        payload.write_bytes(original)
        manifest = batch / "batch.json"
        good = manifest.read_text("utf-8")
        for broken in (
            "{nope",
            '{"schema": "other"}',
            '{"schema": "brainkit.batch/1"}',
        ):
            manifest.write_text(broken, "utf-8")
            assert bronze.admit(writer).waiting == [f"laptop/{batch.name}"]
        data = json.loads(good)
        data["files"]["payload.md"] = "not a pair"
        manifest.write_text(json.dumps(data), "utf-8")
        assert bronze.admit(writer).waiting == [f"laptop/{batch.name}"]
        manifest.write_text(good, "utf-8")
        assert bronze.admit(writer).admitted == [f"laptop/{batch.name}"]

    def test_a_batch_pushed_again_is_admitted_again_harmlessly(
        self, ws: Workspace, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
    ) -> None:
        laptop = _as(monkeypatch, ws, "laptop")
        _capture(laptop)
        (batch,) = list(laptop.inbox.iterdir())
        kept = tmp_path / "kept"
        kept.mkdir()
        (kept / batch.name).mkdir()
        for path in batch.iterdir():
            (kept / batch.name / path.name).write_bytes(path.read_bytes())
        writer = _as(monkeypatch, ws, "testbox")
        assert len(bronze.admit(writer).captured) == 1
        # The mirror had not seen the receipt yet and pushed the batch again.
        (kept / batch.name).rename(batch)
        again = bronze.admit(writer)
        assert again.admitted == [] and again.captured == []
        assert not batch.exists()  # dropped: its name is its content
        receipts = json.loads(
            (writer.state / "receipts" / "laptop.json").read_text("utf-8")
        )
        assert receipts == [batch.name]
        assert len(bronze.items(writer)) == 1

    def test_a_payload_left_without_its_envelope_is_completed(
        self, ws: Workspace
    ) -> None:
        _capture(ws)
        (item,) = bronze.items(ws)
        (meta,) = list(item.directory.glob("*.meta.json"))
        meta.unlink()  # a crash between the two writes
        assert bronze.items(ws) == []
        assert _capture(ws)
        assert len(bronze.items(ws)) == 1

    def test_admit_skips_what_is_not_a_batch(
        self, ws: Workspace, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        assert bronze.admit(ws).admitted == []  # no inbox at all
        inbox = ws.root / "inbox" / "laptop"
        (inbox / ".cap-x.tmp-1").mkdir(parents=True)
        (inbox / "notes-abc").mkdir()
        (inbox / "loose-file.txt").write_text("x", "utf-8")
        (ws.root / "inbox" / "not-a-dir").write_text("x", "utf-8")
        (ws.state / "receipts").mkdir(parents=True)
        (ws.state / "receipts" / "laptop.json").write_text("{not a list}", "utf-8")
        report = bronze.admit(ws)
        assert report.admitted == [] and report.waiting == []
        assert (inbox / "notes-abc").is_dir()  # a forwarded note in flight
        import os
        import time

        old = time.time() - 2 * 24 * 3600
        os.utime(inbox / "notes-abc", (old, old))
        bronze.admit(ws)
        assert not (inbox / "notes-abc").exists()  # abandoned a day ago

    def test_forced_fields_win_and_bad_payloads_are_quarantined(
        self, ws: Workspace, tmp_path: Path
    ) -> None:
        job = tmp_path / "job"
        job.mkdir()
        (job / "thread.json").write_text('[{"user": "a", "text": "hi"}]', "utf-8")
        (job / "thread.json.envelope.json").write_text(
            json.dumps(
                {
                    "channel": "agent-chose-this",
                    "external_id": "C1/1700000000.0001",
                    "sensitivity": "public",
                    "captured_by": "somewhere",
                    "captured_at": "2026-11-01T10:00:00+00:00",
                }
            ),
            "utf-8",
        )
        (job / "no-sidecar.txt").write_text("orphan", "utf-8")
        (job / "bad.txt").write_text("x", "utf-8")
        (job / "bad.txt.envelope.json").write_text("[1, 2]", "utf-8")
        (job / "noid.txt").write_text("x", "utf-8")
        (job / "noid.txt.envelope.json").write_text('{"channel": "x"}', "utf-8")
        (job / ".hidden").write_text("x", "utf-8")
        report = bronze.capture_batch(
            ws, job, forced={"channel": "slack", "sensitivity": "restricted"}
        )
        (envelope,) = report.captured
        assert envelope.channel == "slack"
        assert envelope.sensitivity == "restricted"
        assert envelope.captured_by == "somewhere"
        assert envelope.captured_at == "2026-11-01T10:00:00+00:00"
        assert len(report.quarantined) == 3
        quarantine = ws.state / "quarantine"
        names = sorted(p.name for p in quarantine.iterdir())
        assert any(n.endswith("no-sidecar.txt.reason.txt") for n in names)
        assert any(n.endswith("bad.txt.envelope.json") for n in names)
        same = {"channel": "slack", "sensitivity": "restricted"}
        assert bronze.capture_batch(ws, job, forced=same).unchanged == 1
        # Seen again under a weaker label, the item keeps the one it has: only
        # the owner's own relabel makes it less private.
        weaker = bronze.capture_batch(
            ws, job, forced={"channel": "slack", "sensitivity": "client"}
        )
        assert (weaker.captured, weaker.unchanged) == ([], 1)
        (item,) = bronze.items(ws)
        assert item.latest.sensitivity == "restricted" and len(item.revisions) == 1

    def test_seen_again_under_a_stricter_label_the_item_is_relabelled(
        self, ws: Workspace
    ) -> None:
        def seen(level: str, **more: Any) -> tuple[str, bool]:
            envelope, created = bronze.capture(
                ws,
                b"The same bytes.",
                channel="slack",
                external_id="C1/17.0001",
                filename="t.md",
                sensitivity=level,
                **more,
            )
            return envelope.sensitivity, created

        assert seen("client") == ("client", True)
        assert seen("restricted") == ("restricted", True)  # news: it went up
        assert seen("public") == ("restricted", False)  # not news: it stays
        # The owner's relabel is the one thing that brings it down.
        assert seen("public", relabel=True) == ("public", True)
        (item,) = bronze.items(ws)
        assert [e.sensitivity for e in item.revisions] == [
            "client",
            "restricted",
            "public",
        ]

    def test_publish_batch_is_idempotent_and_carries_forced_fields(
        self, mirror: Workspace, tmp_path: Path
    ) -> None:
        job = tmp_path / "job"
        (job / "sub").mkdir(parents=True)
        (job / "a.txt").write_text("a", "utf-8")
        (job / "sub" / "b.txt").write_text("b", "utf-8")
        (mirror.inbox / ".pull-1.tmp-old").mkdir(parents=True)  # a crashed attempt
        first = bronze.publish_batch(mirror, job, "pull-1", forced={"channel": "drive"})
        manifest = json.loads((first / "batch.json").read_text("utf-8"))
        assert manifest["forced"] == {"channel": "drive"}
        assert sorted(manifest["files"]) == ["a.txt", "sub/b.txt"]
        (job / "a.txt").write_text("changed", "utf-8")
        assert bronze.publish_batch(mirror, job, "pull-1") == first
        assert (first / "a.txt").read_text("utf-8") == "a"

    def test_writer_only_operations_refuse_on_a_mirror(
        self, mirror: Workspace, tmp_path: Path
    ) -> None:
        for call in (
            lambda: bronze.admit(mirror),
            lambda: bronze.capture_batch(mirror, tmp_path),
            lambda: bronze.normalize(mirror),
            lambda: bronze.tombstone(mirror, "meeting", "x", "deleted"),
            lambda: bronze.untombstone(mirror, "meeting", "x"),
            lambda: bronze.store_pack(mirror, tmp_path),
        ):
            with pytest.raises(CaptureError, match=r"runs on the writer \(testbox\)"):
                call()


class TestNormalize:
    def test_a_capture_becomes_a_record_note(self, ws: Workspace) -> None:
        _capture(
            ws,
            "# Kickoff\n\nWe chose Postgres for the ledger.",
            occurred="2026-11-04",
            link="https://meet.test/x",
            participants=["Anna"],
            revision="r7",
        )
        report = bronze.normalize(ws)
        slug = bronze.record_slug("meeting", "2026-11-04-kickoff")
        assert report.written == [slug]
        assert report.changed
        note_path = ws.bundle / "notes" / "records" / f"{slug}.md"
        note = parse_note(note_path.read_text("utf-8"))
        assert note.meta["type"] == "record"
        assert note.meta["source"] == "meeting:2026-11-04-kickoff"
        assert note.meta["external_id"] == "2026-11-04-kickoff"
        assert note.meta["occurred"] == "2026-11-04"
        assert note.meta["revision"] == "r7"
        assert note.meta["link"] == "https://meet.test/x"
        assert note.meta["sensitivity"] == "internal"
        assert (
            note.meta["origin"]
            == f"records:meeting/{bronze.item_key('2026-11-04-kickoff')}.md"
        )
        assert (ws.root / note.meta["raw"]).is_file()
        assert "We chose Postgres" in note.body
        assert "`notes/records/` — 1 notes" in (ws.bundle / "index.md").read_text()
        assert not (ws.bundle / "notes" / "records" / "index.md").exists()

        again = bronze.normalize(ws)
        assert again.written == [] and again.unchanged == 1 and not again.changed

    def test_a_new_revision_replaces_the_body_even_when_much_shorter(
        self, ws: Workspace
    ) -> None:
        _capture(ws, "long text " * 200)
        bronze.normalize(ws)
        _capture(ws, "Correction: we chose MySQL.")
        report = bronze.normalize(ws)
        assert report.refused == []
        slug = bronze.record_slug("meeting", "2026-11-04-kickoff")
        note = parse_note(
            (ws.bundle / "notes" / "records" / f"{slug}.md").read_text("utf-8")
        )
        assert note.body.strip() == "Correction: we chose MySQL."
        assert note.meta["revisions"] == "2"

    def test_records_are_searchable_evidence_not_unsourced_notes(
        self, ws: Workspace
    ) -> None:
        _capture(ws, "We chose Postgres for the ledger service.")
        bronze.normalize(ws)
        (hit,) = search(ws.bundle, "postgres ledger")
        assert hit.kind == "record"
        assert "unsourced" not in hit.labels and "derived" not in hit.labels
        assert search(ws.bundle, "postgres", kind="record")
        assert not search(ws.bundle, "postgres", kind="source")
        _hits, coverage = context(ws.bundle, "postgres ledger")
        signals = coverage.signals()
        assert "1 hit(s) are captured project records" in signals
        assert "only evidence matched; no synthesis covers this" in signals
        assert not any("research run" in line for line in signals)
        assert [f for f in lint(ws.bundle) if f.severity == "error"] == []

    def test_cli_cites_a_record_by_its_identity(
        self, ws: Workspace, capsys: pytest.CaptureFixture[str]
    ) -> None:
        _capture(ws, "We chose Postgres for the ledger service.")
        bronze.normalize(ws)
        assert (
            main(["--brain", str(ws.bundle), "search", "postgres", "--kind", "record"])
            == 0
        )
        assert "(record: meeting:2026-11-04-kickoff)" in capsys.readouterr().out

    def test_a_page_derived_from_two_records_is_grounded(
        self, ws: Workspace, tmp_path: Path
    ) -> None:
        _capture(ws, "The ledger uses Postgres 16.")
        _capture(
            ws,
            "Postgres 16 was approved by security.",
            external_id="2026-11-05-review",
        )
        bronze.normalize(ws)
        first = bronze.record_slug("meeting", "2026-11-04-kickoff")
        second = bronze.record_slug("meeting", "2026-11-05-review")
        page = tmp_path / "gold" / "ledger-database.md"
        page.parent.mkdir()
        page.write_text(
            "---\n"
            'title: "Ledger database"\n'
            'type: "subject"\n'
            f'derived_from: ["{first}", "{second}"]\n'
            "---\n\nThe ledger runs on Postgres 16, approved by security.\n",
            "utf-8",
        )
        assert ingest_notes(page, ws.bundle, namespace="gold").written
        codes = {f.check for f in lint(ws.bundle)}
        assert "ungrounded-chain" not in codes
        assert "thin-derivation" not in codes
        assert "dangling-derivation" not in codes

    def test_tombstone_hides_a_record_and_untombstone_brings_it_back(
        self, ws: Workspace
    ) -> None:
        _capture(ws, "We chose Postgres.")
        bronze.normalize(ws)
        with pytest.raises(CaptureError, match="was never captured"):
            bronze.tombstone(ws, "meeting", "unknown", "deleted")
        assert bronze.tombstone(ws, "meeting", "2026-11-04-kickoff", "deleted")
        assert not bronze.tombstone(ws, "meeting", "2026-11-04-kickoff", "again")
        assert bronze.normalize(ws).written
        assert search(ws.bundle, "postgres") == []
        (hit,) = search(ws.bundle, "postgres", include_drafts=True)
        assert "tombstoned" in hit.labels
        assert bronze.normalize(ws).unchanged == 1
        assert bronze.untombstone(ws, "meeting", "2026-11-04-kickoff")
        assert not bronze.untombstone(ws, "meeting", "2026-11-04-kickoff")
        bronze.normalize(ws)
        assert search(ws.bundle, "postgres")

    def test_what_cannot_be_converted_stays_pending(
        self, ws: Workspace, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        monkeypatch.setattr("brainkit.bronze.shutil.which", lambda name: None)
        _capture(ws, "%PDF-1.7", filename="deck.pdf", external_id="deck")
        _capture(ws, "PK", filename="notes.docx", external_id="notes")
        _capture(ws, "\x00\x01", filename="blob.bin", external_id="blob")
        _capture(ws, "   \n", filename="blank.txt", external_id="blank")
        (ws.raw / "meeting" / "garbage").mkdir()
        (ws.raw / "meeting" / "garbage" / "tombstone.json").write_text("[]", "utf-8")
        report = bronze.normalize(ws)
        assert report.written == []
        pending = "\n".join(report.pending)
        assert "meeting:deck: needs pdftotext" in pending
        assert "meeting:notes: needs pandoc" in pending
        assert "meeting:blob: no converter for .bin" in pending
        assert "meeting:blank: no text could be extracted" in pending

    def test_a_failing_converter_is_reported_not_raised(
        self, ws: Workspace, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        def boom(path: Path) -> str:
            raise CaptureError("pdftotext failed: boom")

        monkeypatch.setattr("brainkit.bronze.shutil.which", lambda name: "/bin/x")
        monkeypatch.setattr(bronze, "_external", lambda command, *trailer: boom)
        _capture(ws, "%PDF-1.7", filename="deck.pdf", external_id="deck")
        assert bronze.normalize(ws).pending == ["meeting:deck: pdftotext failed: boom"]


class TestConverters:
    def test_external_runs_a_real_command(self, tmp_path: Path) -> None:
        path = tmp_path / "in.txt"
        path.write_text("hello\n", "utf-8")
        assert bronze._external(["cat"])(path) == "hello"
        with pytest.raises(CaptureError, match="false failed"):
            bronze._external(["false"])(path)

    def test_converter_selection(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        monkeypatch.setattr("brainkit.bronze.shutil.which", lambda name: f"/bin/{name}")
        for name in (
            "a.pdf",
            "a.docx",
            "a.md",
            "a",
            "a.vtt",
            "a.html",
            "a.eml",
            "a.json",
        ):
            convert, why = bronze.converter_for(tmp_path / name)
            assert convert is not None and why == ""
        plain = tmp_path / "a.txt"
        plain.write_bytes(b"caf\xc3\xa9\r\nline\n\xff")
        convert, _ = bronze.converter_for(plain)
        assert convert is not None
        assert convert(plain) == "café\nline\n�"

    def test_vtt_becomes_speaker_turns_in_timed_sections(self, tmp_path: Path) -> None:
        path = tmp_path / "call.vtt"
        path.write_text(
            "WEBVTT\n\n"
            "1\n00:00:01.000 --> 00:00:04.000\n<v Anna>We need <b>SSO</b>.\n\n"
            "2\n00:00:05.000 --> 00:00:08.000\n<v Anna>By January.\n\n"
            "3\n00:00:09.000 --> 00:00:12.000\n<v Bela>Agreed.\n\n"
            "NOTE a comment block\n\n"
            "4\n00:06:00.000 --> 00:06:05.000\nBela: Next topic.\n\n"
            "5\n01:02:03.000 --> 01:02:05.000\nunattributed line\n\n"
            "6\n01:02:06.000 --> 01:02:08.000\n<v Bela>\n",
            "utf-8",
        )
        convert, _ = bronze.converter_for(path)
        assert convert is not None
        assert convert(path) == (
            "## [00:00]\n\n"
            "**Anna:** We need SSO. By January.\n"
            "**Bela:** Agreed.\n\n"
            "## [00:05]\n\n"
            "**Bela:** Next topic.\n\n"
            "## [01:00]\n\n"
            "unattributed line"
        )

    def test_srt_uses_comma_timestamps(self, tmp_path: Path) -> None:
        path = tmp_path / "call.srt"
        path.write_text(
            "1\n00:00:01,000 --> 00:00:02,000\nhello\n\n"
            "2\n00:00:03,000 --> 00:00:04,000\nworld\n",
            "utf-8",
        )
        convert, _ = bronze.converter_for(path)
        assert convert is not None
        assert convert(path) == "## [00:00]\n\nhello world"

    def test_html_keeps_text_and_drops_scripts(self, tmp_path: Path) -> None:
        path = tmp_path / "page.html"
        path.write_text(
            "<html><head><title>t</title><style>p{}</style></head><body>"
            "<h1>Title</h1><p>First   para &amp; more.</p><script>evil()</script>"
            "<ul><li>one</li><li>two</li></ul></script></body></html>",
            "utf-8",
        )
        convert, _ = bronze.converter_for(path)
        assert convert is not None
        assert convert(path) == "Title\n\nFirst para & more.\n\none\n\ntwo"

    def test_eml_plain_and_html_bodies(self, tmp_path: Path) -> None:
        plain = tmp_path / "a.eml"
        plain.write_bytes(
            b"From: anna@acme.test\r\nTo: us@hifly.test\r\nSubject: SSO\r\n"
            b"Date: Wed, 04 Nov 2026 10:00:00 +0000\r\n"
            b"Content-Type: text/plain; charset=utf-8\r\n\r\nWe need SSO by January.\r\n"
        )
        convert, _ = bronze.converter_for(plain)
        assert convert is not None
        text = convert(plain)
        assert "- **From:** anna@acme.test" in text
        assert "- **Subject:** SSO" in text
        assert text.endswith("We need SSO by January.")
        rich = tmp_path / "b.eml"
        rich.write_bytes(
            b"From: a@b.test\r\nContent-Type: text/html; charset=utf-8\r\n\r\n"
            b"<p>Hello <b>there</b></p>"
        )
        assert convert(rich).endswith("Hello there")
        empty = tmp_path / "c.eml"
        empty.write_bytes(
            b"From: a@b.test\r\nContent-Type: multipart/mixed; boundary=x\r\n\r\n"
            b"--x\r\nContent-Type: application/octet-stream\r\n\r\nAAAA\r\n--x--\r\n"
        )
        assert convert(empty) == "- **From:** a@b.test"

    def test_json_chat_exports_become_turns(self, tmp_path: Path) -> None:
        path = tmp_path / "x.json"
        convert, _ = bronze.converter_for(path)
        assert convert is not None
        path.write_text(
            json.dumps(
                {
                    "messages": [
                        {"user_name": "anna", "ts": "1700000000.1", "text": " hi "},
                        {"text": "anonymous"},
                    ]
                }
            ),
            "utf-8",
        )
        assert convert(path) == "**anna** (1700000000.1): hi\n\n**unknown**: anonymous"
        path.write_text('{"a": [1, 2]}', "utf-8")
        assert convert(path).startswith("```json\n{")
        path.write_text("[]", "utf-8")
        assert convert(path) == "```json\n[]\n```"
        path.write_text("not json at all", "utf-8")
        assert convert(path) == "not json at all"


class TestPacks:
    def test_the_writer_stores_and_ingests_a_pack_once(
        self, ws: Workspace, tmp_path: Path
    ) -> None:
        pack = make_project(tmp_path)
        (pack / "brain" / "notes").mkdir(parents=True)
        (pack / "repos").mkdir()
        target, ingested = bronze.submit_pack(ws, pack)
        assert ingested
        assert target == ws.raw / "research" / pack.name
        assert (target / "result.json").is_file()
        assert not (target / "brain").exists() and not (target / "repos").exists()
        assert search(ws.bundle, "agents runtime safety")
        report = bronze.normalize(ws)
        assert report.packs == [] and report.pending == []
        assert bronze.submit_pack(ws, pack) == (target, True)

    def test_not_a_pack(self, ws: Workspace, tmp_path: Path) -> None:
        with pytest.raises(CaptureError, match="is not a research pack"):
            bronze.submit_pack(ws, tmp_path)

    def test_a_mirror_queues_a_pack_and_the_writer_ingests_it(
        self, ws: Workspace, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        pack = make_project(tmp_path)
        laptop = _as(monkeypatch, ws, "laptop")
        queued, ingested = bronze.submit_pack(laptop, pack)
        assert not ingested
        # (Named by its content too: another run called the same is another batch.)
        assert queued.parent == laptop.inbox
        assert queued.name.startswith(f"pack-{pack.name}-")
        assert bronze.submit_pack(laptop, pack) == (queued, False)

        writer = _as(monkeypatch, ws, "testbox")
        assert bronze.admit(writer).packs == [pack.name]
        stored = writer.raw / "research" / pack.name
        assert (stored / "materials").is_dir()
        assert not (stored / "batch.json").exists()
        assert bronze.normalize(writer).packs == [pack.name]
        assert search(writer.bundle, "agents runtime safety")
        assert bronze.normalize(writer).packs == []

    def test_ingest_on_a_mirror_is_queued_for_every_caller(
        self, ws: Workspace, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        pack = make_project(tmp_path)
        laptop = _as(monkeypatch, ws, "laptop")
        report = ingest_research_project(pack, laptop.bundle)
        assert report.queued
        assert report.topic == "ai agents"
        assert report.source_notes == []
        assert report.topic_note.parent == laptop.inbox
        assert report.topic_note.name.startswith(f"pack-{pack.name}-")
        assert not (laptop.bundle / "notes" / "topics").exists()

    def test_ingest_on_the_writer_keeps_the_pack_as_bronze(
        self, ws: Workspace, tmp_path: Path
    ) -> None:
        pack = make_project(tmp_path)
        report = ingest_research_project(pack, ws.bundle)
        assert not report.queued and report.source_notes
        assert (ws.raw / "research" / pack.name / "result.json").is_file()
        assert bronze.normalize(ws).packs == []  # already in the bundle

    def test_copy_packs_can_be_turned_off(self, ws: Workspace, tmp_path: Path) -> None:
        (ws.local / "local.toml").write_text(
            "[research]\ncopy_packs = false\n", "utf-8"
        )
        ingest_research_project(make_project(tmp_path), ws.bundle)
        assert not (ws.raw / "research").exists()

    def test_a_damaged_pack_stays_pending(self, ws: Workspace) -> None:
        broken = ws.raw / "research" / "20260101_broken"
        broken.mkdir(parents=True)
        (broken / "result.json").write_text("{not json", "utf-8")
        (ws.local / "packs.json").write_text("[]", "utf-8")  # unreadable state
        report = bronze.normalize(ws)
        assert report.packs == []
        assert report.pending and report.pending[0].startswith(
            "research:20260101_broken"
        )


class TestWriterEnforcement:
    def test_a_mirror_cannot_write_the_bundle_through_the_library(
        self, mirror: Workspace, tmp_path: Path
    ) -> None:
        note = tmp_path / "n.md"
        note.write_text('---\ntitle: "N"\nauthor: "me"\n---\n\nBody.\n', "utf-8")
        with pytest.raises(NotWriterError, match="is a mirror"):
            ingest_notes(note, mirror.bundle)
        with pytest.raises(NotWriterError):
            build_index(mirror.bundle)
        with _writer_lock(mirror.bundle, local_only=True):
            pass  # machine-local projections may still be rebuilt

    def test_a_bare_bundle_is_unaffected(self, tmp_path: Path) -> None:
        note = tmp_path / "n.md"
        note.write_text('---\ntitle: "N"\nauthor: "me"\n---\n\nBody.\n', "utf-8")
        assert ingest_notes(note, tmp_path / "brain").written


def test_a_record_without_an_identity_is_not_admitted(tmp_path: Path) -> None:
    note = tmp_path / "r.md"
    note.write_text(
        '---\ntitle: "R"\ntype: "record"\nsource: "slack:x"\n---\n\nBody.\n', "utf-8"
    )
    # (Only the filing of an original writes a record: `owner_fields`.)
    report = ingest_notes(note, tmp_path / "brain", owner_fields=True)
    assert report.written == []
    assert "a record needs `source` and `external_id`" in report.skipped[0]
    plain = ingest_notes(note, tmp_path / "brain")
    assert plain.written == [] and "not imported" in plain.skipped[0]
