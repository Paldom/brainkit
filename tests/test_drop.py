"""The drop folder: a file put in <workspace>/drop/ becomes a record."""

from __future__ import annotations

import os
import time
from pathlib import Path

import pytest
from test_brain import make_project

from brainkit import bronze, curate, drop, privacy, questions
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

    def test_only_a_private_folder_labels_and_the_owner_overrides_it(
        self, tmp_path: Path
    ) -> None:
        made, _ = wsp.init(tmp_path / "plain", name="plain")  # public by default
        drop.ensure(made)
        ws = wsp.load(made.root)
        path = put(ws, "press.md")
        put(ws, "private/deal.md")
        put(ws, "notes/private/x.md")  # only a TOP-level folder is a label
        put(ws, "public/y.md")  # ... and only a private one: this is judged
        drop.scan(ws, now=LATER)
        labels = {i.latest.external_id: i.latest.sensitivity for i in bronze.items(ws)}
        assert labels == {
            "testbox/press.md": "public",
            "testbox/private/deal.md": "private",
            "testbox/notes/private/x.md": "public",
            "testbox/public/y.md": "public",
        }
        # The owner makes it private; a later edit of the file keeps that.
        slug = bronze.record_slug("drop", "testbox/press.md")
        bronze.normalize(ws)
        curate.label(ws, slug, "private")
        path.write_text("Press note, second draft.\n", "utf-8")
        assert drop.scan(ws, now=LATER).captured == ["press.md"]
        (item,) = [i for i in bronze.items(ws) if "press" in i.latest.external_id]
        assert item.latest.sensitivity == "private" and len(item.revisions) == 3

    def test_a_public_file_edited_to_say_something_private_is_judged_again(
        self, tmp_path: Path
    ) -> None:
        made, _ = wsp.init(tmp_path / "plain", name="plain")
        drop.ensure(made)
        with (made.root / "brainkit.toml").open("a", encoding="utf-8") as handle:
            handle.write('\n[privacy]\nterms = ["Project Heron"]\n')
        ws = wsp.load(made.root)
        path = put(ws, "notes.md", "Nothing special here.\n")
        memo = put(ws, "memo.md", "An ordinary memo.\n")
        drop.scan(ws, now=LATER)
        assert {i.latest.sensitivity for i in bronze.items(ws)} == {"public"}
        path.write_text("Project Heron slips to June.\n", "utf-8")
        memo.write_text("STRICTLY CONFIDENTIAL. The margin is 41%.\n", "utf-8")
        drop.scan(ws, now=LATER)
        labels = {i.latest.external_id: i.latest.sensitivity for i in bronze.items(ws)}
        assert labels == {"testbox/notes.md": "private", "testbox/memo.md": "private"}
        (asked,) = questions.waiting(ws)  # (the guess is asked about; the term is not)
        assert asked.subject == bronze.record_slug("drop", "testbox/memo.md")
        # The owner says the memo is public after all; the same file stays so.
        bronze.normalize(ws)
        curate.label(ws, asked.subject, "public")
        (ws.local / "drop.json").unlink()  # (a machine that forgot what it took)
        drop.scan(ws, now=LATER)
        labels = {i.latest.external_id: i.latest.sensitivity for i in bronze.items(ws)}
        assert labels["testbox/memo.md"] == "public"

    def test_a_machine_that_has_not_heard_cannot_undo_the_owners_label(
        self, ws: Workspace, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        (ws.local / "local.toml").unlink()  # (a brain that is public by default)
        monkeypatch.setenv("BRAINKIT_MACHINE", "laptop")
        laptop = wsp.load(ws.root)
        path = put(laptop, "plan.md")
        drop.scan(laptop, now=LATER)
        monkeypatch.setenv("BRAINKIT_MACHINE", "testbox")
        writer = wsp.load(ws.root)
        bronze.admit(writer)
        bronze.normalize(writer)
        slug = bronze.record_slug("drop", "laptop/plan.md")
        curate.label(writer, slug, "restricted")
        # The laptop edits the file before it has synced: its copy still says public.
        monkeypatch.setenv("BRAINKIT_MACHINE", "laptop")
        monkeypatch.setattr(
            drop, "decide", lambda *_a, **_k: privacy.Decision("public")
        )
        path.write_text("The plan, second draft.\n", "utf-8")
        assert drop.scan(wsp.load(ws.root), now=LATER).captured == ["plan.md"]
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
        # A brain that keeps nothing private as a whole takes the run as it is:
        # public, like everything else nobody said otherwise about.
        (ws.local / "local.toml").unlink()
        report = drop.scan(wsp.load(ws.root), now=LATER)
        assert report.packs == [f"{pack.name}/"] and not report.skipped
        (hit, *_) = search(ws.bundle, "agents runtime safety")
        assert not privacy.is_private(hit.sensitivity)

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


class TestWatch:
    """A folder elsewhere on the machine, watched like the drop folder."""

    @pytest.fixture
    def plain(self, tmp_path: Path) -> Workspace:
        workspace, _ = wsp.init(tmp_path / "plain", name="acme")
        return wsp.load(workspace.root)

    def cli(
        self, capsys: pytest.CaptureFixture[str], ws: Workspace, *argv: str
    ) -> tuple[int, str, str]:
        code = main(["--workspace", str(ws.root), *argv])
        out = capsys.readouterr()
        return code, out.out, out.err

    def test_a_new_folder_is_private_until_the_owner_has_said(
        self, plain: Workspace, tmp_path: Path, capsys: pytest.CaptureFixture[str]
    ) -> None:
        drive = tmp_path / "My Drive" / "Acme"
        (drive / "notes").mkdir(parents=True)
        (drive / "notes" / "kickoff.md").write_text("Frankfurt is the region.\n")
        (drive / ".hidden.md").write_text("not taken\n")
        (drive / "id_rsa").write_text("not taken either\n")
        code, out, _ = self.cli(capsys, plain, "watch", "add", str(drive))
        assert code == 0 and "watching " in out and "as 'acme'" in out
        # One question, once, with what is in force meanwhile.
        assert "ask: Is everything from the watched folder 'acme'" in out
        assert "until answered: private, with no use note" in out
        ws = wsp.load(plain.root)
        (asked,) = questions.waiting(ws)
        assert asked.kind == "source" and asked.subject == "acme"
        (seen,) = drop.scan_watched(ws, now=LATER)
        assert seen[1].captured == ["notes/kickoff.md"]
        (item,) = bronze.items(ws)
        assert (item.channel, item.latest.external_id) == ("acme", "notes/kickoff.md")
        assert privacy.is_private(item.latest.sensitivity)
        assert item.latest.scope_reason == bronze.WATCHED
        assert len(questions.waiting(ws)) == 1  # (asked once)
        assert not drop.scan_watched(ws, now=LATER)[0][1].changed
        # The answer is the source's from then on; what came before keeps its label.
        code, out, _ = self.cli(capsys, ws, "answer", asked.id, "public")
        assert code == 0 and not questions.waiting(ws)
        ws = wsp.load(plain.root)
        (drive / "plan.md").write_text("We ship SSO in May.\n")
        drop.scan_watched(ws, now=LATER)
        labels = {i.latest.external_id: i.latest.sensitivity for i in bronze.items(ws)}
        assert labels["plan.md"] == "public"
        assert privacy.is_private(labels["notes/kickoff.md"])
        # ... and a file in a public folder is still judged by what it says.
        (drive / "memo.md").write_text("Strictly confidential. Margin is 41%.\n")
        drop.scan_watched(ws, now=LATER)
        (about,) = questions.waiting(ws)
        assert about.kind == "privacy" and "in the watched folder acme" in about.text

    def test_a_use_note_holds_for_everything_from_it(
        self, plain: Workspace, tmp_path: Path, capsys: pytest.CaptureFixture[str]
    ) -> None:
        drive = tmp_path / "client"
        drive.mkdir()
        (drive / "a.md").write_text("The renewal is in May.\n")
        note = "decisions and dates; no names, no quotes"
        argv = ("watch", "add", str(drive), "--name", "client-x", "--use", note)
        code, out, _ = self.cli(capsys, plain, *argv)
        assert code == 0 and f"private (use: {note})" in out and "ask:" not in out
        ws = wsp.load(plain.root)
        assert not questions.waiting(ws)
        code, out, _ = self.cli(capsys, ws, "watch", "scan")
        assert "client-x: 0 captured, 1 still arriving" in out  # (just written)
        drop.scan_watched(ws, now=LATER)
        (item,) = bronze.items(ws)
        assert (item.latest.sensitivity, item.latest.use) == ("private", note)
        code, out, _ = self.cli(capsys, ws, "watch")
        assert "client-x" in out and "private" in out and f"use: {note}" in out
        # Said otherwise later: from now on.
        code, out, _ = self.cli(capsys, ws, "watch", "set", "client-x", "public")
        assert code == 0 and "is public from now on" in out
        ws = wsp.load(plain.root)
        (source,) = drop.watched(ws)
        assert privacy.source_rule(source.rule) == ("public", "")

    def test_what_cannot_be_watched(
        self, plain: Workspace, tmp_path: Path, capsys: pytest.CaptureFixture[str]
    ) -> None:
        code, _, err = self.cli(capsys, plain, "watch", "add", str(tmp_path / "gone"))
        assert code == 1 and "is not a folder" in err
        drive = tmp_path / "docs"
        drive.mkdir()
        assert self.cli(capsys, plain, "watch", "add", str(drive))[0] == 0
        code, _, err = self.cli(capsys, plain, "watch", "add", str(drive))
        assert code == 1 and "already there" in err
        argv = ("watch", "add", str(drive), "--name", "x", "--private", "--public")
        assert self.cli(capsys, plain, *argv)[0] == 2
        again = ("watch", "set", "docs", "public", "--use", "anything")
        code, _, err = self.cli(capsys, plain, *again)
        assert code == 2 and "--use is for a private folder" in err
        code, _, err = self.cli(capsys, plain, "watch", "set", "nope")
        assert code == 1 and "no watched folder named 'nope'" in err
        # A folder that is away (a drive that is offline) is said, not fatal.
        drive.rmdir()
        ws = wsp.load(plain.root)
        ((_, report),) = drop.scan_watched(ws, now=LATER)
        assert "not a folder on this machine" in report.skipped[0]
        code, out, _ = self.cli(capsys, wsp.load(plain.root), "watch", "scan", "docs")
        assert code == 0 and "docs: 0 captured, 1 left out" in out
        # A table that cannot be right is a problem the profile check names.
        local = plain.local / "local.toml"
        local.write_text('[watch.drop]\npath = 3\nprivacy = "secret"\nuse = 1\n')
        bad = wsp.load(plain.root).problems()
        assert len([p for p in bad if p.startswith("[watch.drop]")]) == 4

    def test_none_is_watched(
        self, plain: Workspace, capsys: pytest.CaptureFixture[str]
    ) -> None:
        assert "No folder is watched" in self.cli(capsys, plain, "watch")[1]
        assert "no folder is watched" in self.cli(capsys, plain, "watch", "scan")[1]
        assert drop.scan_watched(plain) == []
