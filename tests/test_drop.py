"""The drop folder: a file put in <workspace>/drop/ becomes a private record."""

from __future__ import annotations

import os
import time
from pathlib import Path

import pytest
from test_brain import make_project

from brainkit import bronze, curate, drop
from brainkit import workspace as wsp
from brainkit.brain import search
from brainkit.cli import main
from brainkit.workspace import Workspace

LATER = time.time() + 3600


@pytest.fixture
def ws(tmp_path: Path) -> Workspace:
    workspace, _ = wsp.init(tmp_path / "ws", name="acme")
    drop.ensure(workspace)
    # As `brainkit setup` leaves it: new material is private.
    (workspace.local / "local.toml").write_text(
        '[intake]\nsensitivity = "restricted"\n'
    )
    return wsp.load(workspace.root)


def put(ws: Workspace, relative: str, data: str | bytes = "") -> Path:
    path = drop.folder(ws) / relative
    path.parent.mkdir(parents=True, exist_ok=True)
    text = data or f"The kickoff chose Frankfurt for {relative}.\n"
    path.write_bytes(text if isinstance(text, bytes) else text.encode())
    return path


class TestScan:
    def test_a_dropped_file_becomes_a_restricted_record_and_stays(
        self, ws: Workspace
    ) -> None:
        path = put(ws, "notes/kickoff.md")
        report = drop.scan(ws, now=LATER)
        assert report.captured == ["notes/kickoff.md"] and report.changed
        bronze.normalize(ws)
        (hit,) = search(ws.bundle, "Frankfurt kickoff")
        assert hit.slug == bronze.record_slug("drop", "testbox/notes/kickoff.md")
        (item,) = bronze.items(ws)
        assert item.latest.sensitivity == "restricted"
        assert path.is_file()
        assert drop.scan(ws, now=LATER).message == "0 captured"

    def test_a_deleted_file_is_still_known_and_an_edit_is_a_revision(
        self, ws: Workspace
    ) -> None:
        path = put(ws, "a.md")
        drop.scan(ws, now=LATER)
        path.write_text("The kickoff moved to Dublin.\n", "utf-8")
        assert drop.scan(ws, now=LATER).captured == ["a.md"]
        path.unlink()
        assert not drop.scan(ws, now=LATER).changed
        (item,) = bronze.items(ws)
        assert len(item.revisions) == 2 and item.tombstone is None

    def test_an_older_workspace_starts_ignoring_the_folder(self, ws: Workspace) -> None:
        ignore = ws.root / ".gitignore"
        ignore.write_text(ignore.read_text("utf-8").replace("/drop/\n", ""), "utf-8")
        put(ws, "a.md")
        drop.scan(ws)
        assert "/drop/\n" in ignore.read_text("utf-8")

    def test_a_folder_named_after_a_label_sets_it_and_the_owner_overrides_it(
        self, ws: Workspace
    ) -> None:
        path = put(ws, "public/press.md")
        put(ws, "notes/public/x.md")  # only a TOP-level folder is a label
        drop.scan(ws, now=LATER)
        labels = {i.latest.external_id: i.latest.sensitivity for i in bronze.items(ws)}
        assert labels == {
            "testbox/public/press.md": "public",
            "testbox/notes/public/x.md": "restricted",
        }
        # The owner makes it private; a later edit of the file keeps that.
        slug = bronze.record_slug("drop", "testbox/public/press.md")
        bronze.normalize(ws)
        curate.label(ws, slug, "restricted")
        path.write_text("Press note, second draft.\n", "utf-8")
        assert drop.scan(ws, now=LATER).captured == ["public/press.md"]
        (item,) = [i for i in bronze.items(ws) if "press" in i.latest.external_id]
        assert item.latest.sensitivity == "restricted" and len(item.revisions) == 3

    def test_a_machine_that_has_not_heard_cannot_undo_the_owners_label(
        self, ws: Workspace, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        monkeypatch.setenv("BRAINKIT_MACHINE", "laptop")
        laptop = wsp.load(ws.root)
        path = put(laptop, "public/plan.md")
        drop.scan(laptop, now=LATER)
        monkeypatch.setenv("BRAINKIT_MACHINE", "testbox")
        writer = wsp.load(ws.root)
        bronze.admit(writer)
        bronze.normalize(writer)
        slug = bronze.record_slug("drop", "laptop/public/plan.md")
        curate.label(writer, slug, "restricted")
        # The laptop edits the file before it has synced: its copy still says public.
        monkeypatch.setenv("BRAINKIT_MACHINE", "laptop")
        monkeypatch.setattr(drop, "sensitivity", lambda _ws, _rel="": "public")
        path.write_text("The plan, second draft.\n", "utf-8")
        assert drop.scan(wsp.load(ws.root), now=LATER).captured == ["public/plan.md"]
        monkeypatch.setenv("BRAINKIT_MACHINE", "testbox")
        bronze.admit(writer)
        (item,) = bronze.items(writer)
        assert item.latest.sensitivity == "restricted" and len(item.revisions) == 3

    def test_a_file_still_being_written_waits(self, ws: Workspace) -> None:
        path = put(ws, "a.md")
        report = drop.scan(ws)
        assert report.waiting == ["a.md"] and not report.changed
        assert "1 still arriving" in report.message
        # A copy that keeps the original's old timestamp is still arriving.
        old = time.time() - 86400
        os.utime(path, (old, old))
        assert drop.scan(ws).waiting == ["a.md"]

    def test_what_is_never_taken(self, ws: Workspace, tmp_path: Path) -> None:
        put(ws, ".env", "KEY=1\n")
        put(ws, "keys/id_rsa", "x\n")
        put(ws, "token.md", "the token is ghp_" + "a" * 36 + "\n")
        put(ws, "empty.md").write_bytes(b"")
        put(ws, ".DS_Store", "x")
        put(ws, "node_modules/dep/readme.md")
        outside = tmp_path / "outside.md"
        outside.write_text("elsewhere\n", "utf-8")
        (drop.folder(ws) / "alias.md").symlink_to(outside)
        wsp_local = ws.local / "local.toml"
        wsp_local.write_text("[drop]\nmax_mb = 1\n", "utf-8")
        ws = wsp.load(ws.root)
        put(ws, "big.txt", b"x" * (1024 * 1024 + 1))
        report = drop.scan(ws, now=LATER)
        assert report.captured == []
        assert sorted(line.split(":")[0] for line in report.skipped) == [
            "big.txt",
            "keys/id_rsa",
            "token.md",
        ]
        assert bronze.items(ws) == []

    def test_a_mirror_queues_what_it_takes(
        self, ws: Workspace, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        put(ws, "a.md")
        monkeypatch.setenv("BRAINKIT_MACHINE", "laptop")
        laptop = wsp.load(ws.root)
        assert drop.scan(laptop, now=LATER).captured == ["a.md"]
        assert [p.name[:4] for p in laptop.inbox.iterdir()] == ["cap-"]
        assert not drop.scan(laptop, now=LATER).changed

    def test_no_folder_and_a_damaged_state_file(self, ws: Workspace) -> None:
        put(ws, "a.md")
        (ws.local / "drop.json").write_text("[1]", "utf-8")
        assert drop.scan(ws, now=LATER).captured == ["a.md"]
        (ws.local / "drop.json").write_text("{nope", "utf-8")
        assert not drop.scan(ws, now=LATER).changed  # the same bytes: a no-op
        os.rename(drop.folder(ws), ws.root / "gone")
        assert drop.scan(ws).message == "0 captured"
        assert drop.ensure(ws) and not drop.ensure(ws)

    def test_a_dropped_run_folder_is_ingested_as_research(
        self, ws: Workspace, tmp_path: Path
    ) -> None:
        pack = make_project(drop.folder(ws))
        assert drop.scan(ws).waiting == [f"{pack.name}/"]
        report = drop.scan(ws, now=LATER)
        assert report.packs == [f"{pack.name}/"] and report.captured == []
        assert "1 research run(s)" in report.message
        assert search(ws.bundle, "agents runtime safety")
        assert not drop.scan(ws, now=LATER).changed

    def test_a_run_is_checked_like_any_other_drop(self, ws: Workspace) -> None:
        labelled = make_project(drop.folder(ws) / "public")
        (skipped,) = drop.scan(ws, now=LATER).skipped
        assert skipped.startswith(
            f"public/{labelled.name}/: put a research run directly"
        )
        os.rename(labelled, drop.folder(ws) / labelled.name)
        pack = drop.folder(ws) / labelled.name
        (pack / "materials" / ".env").write_text("KEY=1\n", "utf-8")
        (skipped,) = drop.scan(ws, now=LATER).skipped
        assert skipped == f"{pack.name}/: holds a credential file (materials/.env)"
        (pack / "materials" / ".env").unlink()
        (pack / "materials" / "keys.md").write_text("token ghp_" + "a" * 36 + "\n")
        (skipped,) = drop.scan(ws, now=LATER).skipped
        assert "materials/keys.md holds what looks like a credential" in skipped
        (pack / "materials" / "keys.md").unlink()
        (pack / "alias").symlink_to(ws.root)
        (skipped,) = drop.scan(ws, now=LATER).skipped
        assert skipped == f"{pack.name}/: holds a symbolic link"
        (pack / "alias").unlink()
        # With no label for new material a run's notes would be public.
        (ws.local / "local.toml").unlink()
        (skipped,) = drop.scan(wsp.load(ws.root), now=LATER).skipped
        assert "no label for new material" in skipped
        assert not (ws.raw / "research").exists()

    def test_another_run_under_a_name_the_brain_holds_is_not_counted_as_taken(
        self, ws: Workspace
    ) -> None:
        pack = make_project(drop.folder(ws))
        assert drop.scan(ws, now=LATER).packs == [f"{pack.name}/"]
        text = (pack / "result.json").read_text("utf-8")
        (pack / "result.json").write_text(text.replace("ai agents", "ai agents again"))
        (skipped,) = drop.scan(ws, now=LATER).skipped
        assert "already holds another run named" in skipped
        assert drop.scan(ws, now=LATER).skipped  # and it keeps saying so

    def test_a_run_that_cannot_be_taken_is_reported(
        self, ws: Workspace, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        pack = make_project(drop.folder(ws))

        def refuse(_ws: Workspace, _pack: Path) -> tuple[Path, bool]:
            raise bronze.CaptureError("the disk is full")

        monkeypatch.setattr(bronze, "submit_pack", refuse)
        assert drop.scan(ws, now=LATER).skipped == [f"{pack.name}/: the disk is full"]


class TestUndescribed:
    def test_a_picture_waits_for_a_description(self, ws: Workspace) -> None:
        put(ws, "board.png", b"\x89PNG\r\n\x1a\n")
        put(ws, "a.md")
        drop.scan(ws, now=LATER)
        assert drop.undescribed(ws) == ["drop:testbox/board.png"]
        bronze.capture(
            ws,
            b"A whiteboard: Frankfurt first, Dublin second.",
            channel="drop",
            external_id="testbox/board.png.description.md",
            filename="board.png.description.md",
        )
        assert drop.undescribed(ws) == []


class TestCommandAndJob:
    def test_the_command_takes_and_files(
        self,
        ws: Workspace,
        monkeypatch: pytest.MonkeyPatch,
        capsys: pytest.CaptureFixture[str],
    ) -> None:
        # (Setting a file's time is itself a change: judge by that time alone.)
        monkeypatch.setattr(drop, "_touched", lambda stat: stat.st_mtime)
        path = put(ws, "a.md")
        old = time.time() - 3600
        os.utime(path, (old, old))
        put(ws, "new.md")
        put(ws, ".env.md", "x")
        put(ws, "keys/id_rsa", "x")
        monkeypatch.chdir(ws.root)
        assert main(["drop"]) == 0
        out = capsys.readouterr()
        assert "1 captured" in out.out and "still arriving: new.md" in out.out
        assert "left out: keys/id_rsa" in out.err
        assert search(ws.bundle, "Frankfurt kickoff")

    def test_the_job_reports_and_a_mirror_says_queued(
        self,
        ws: Workspace,
        monkeypatch: pytest.MonkeyPatch,
        capsys: pytest.CaptureFixture[str],
    ) -> None:
        from brainkit import wscli

        monkeypatch.setattr(drop, "_touched", lambda stat: stat.st_mtime)
        assert wscli._job_links(ws).status == "skipped"
        path = put(ws, "a.md")
        old = time.time() - 3600
        os.utime(path, (old, old))
        done = wscli._job_links(ws)
        assert (done.status, done.message) == ("ok", "drop: 1 captured")
        assert search(ws.bundle, "Frankfurt kickoff")
        other = put(ws, "b.md")
        os.utime(other, (old, old))
        monkeypatch.setenv("BRAINKIT_MACHINE", "laptop")
        monkeypatch.chdir(ws.root)
        assert main(["drop"]) == 0
        assert "queued for testbox" in capsys.readouterr().out

    def test_no_link_or_source_may_take_the_folders_channel(
        self, ws: Workspace
    ) -> None:
        (ws.local / "local.toml").write_text(
            '[links.drop]\npath = "/x"\n[sources.sessions]\nkind = "slack"\n'
        )
        problems = "\n".join(wsp.load(ws.root).problems())
        assert "[links.drop]: name it" in problems
        assert "[sources.sessions]: brainkit files its own records" in problems

    def test_a_bad_label_is_a_profile_problem(self, ws: Workspace) -> None:
        (ws.local / "local.toml").write_text('[intake]\nsensitivity = "secret"\n')
        assert any("[intake] sensitivity" in p for p in wsp.load(ws.root).problems())
