"""Links: context that lives elsewhere, followed by one machine, filed as records."""

from __future__ import annotations

import json
import subprocess
from collections.abc import Mapping, Sequence
from pathlib import Path

import pytest
from conftest import configure, git

from brainkit import bronze, links, targets
from brainkit import workspace as wsp
from brainkit.brain import search
from brainkit.links import LinkError
from brainkit.workspace import Workspace

TOKEN = "ghp_" + "a" * 36


def write(root: Path, relative: str, text: str = "") -> Path:
    path = root / relative
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text or f"What {relative} says about the pack contract.\n", "utf-8")
    return path


@pytest.fixture
def ws(tmp_path: Path) -> Workspace:
    return wsp.init(tmp_path / "ws", name="acme")[0]


@pytest.fixture
def project(tmp_path: Path) -> Path:
    """Another project's folder, with what a real one has lying around."""
    root = tmp_path / "proj"
    write(root, "README.md")
    write(root, "docs/guide.md")
    write(root, "docs/deep/notes.md")
    write(root, "src/app.py", "def main() -> None:\n    print('hi')\n")
    write(root, ".env", "API_KEY=1\n")
    write(root, "docs/server.pem", "-----BEGIN CERTIFICATE-----\n")
    write(root, "node_modules/dep/README.md")
    write(root, "empty.md").write_text("", "utf-8")
    (root / "logo.png").write_bytes(b"\x89PNG\r\n")
    (root / "docs" / "alias.md").symlink_to(root / "README.md")
    return root


def linked(ws: Workspace, project: Path, extra: str = "") -> Workspace:
    return configure(ws, f'[links.proj]\npath = "{project}"\n{extra}')


def slug(relative: str) -> str:
    return bronze.record_slug("proj", relative)


def visible(ws: Workspace) -> set[str]:
    return {hit.slug for hit in search(ws.bundle, "pack contract", limit=50)}


class TestDeclaring:
    def test_defaults_and_where_a_link_can_point(
        self, ws: Workspace, project: Path
    ) -> None:
        ws = configure(
            ws,
            f'[repos.api]\npath = "{project}"\n'
            f'[links.proj]\npath = "{project}"\n'
            '[links.inside]\npath = "vendor/notes"\n'
            '[links.code]\nrepo = "api"\ninclude = ["src/**"]\nexclude = ["*.lock"]\n'
            'sensitivity = "client"\non = "laptop"\nhistory = 20\n'
            '[links.upstream]\nurl = "git@github.com:acme/up.git"\nbranch = "main"\n'
            "[links.unmapped]\n",
        )
        proj, inside, code, upstream, unmapped = links.load(ws)
        assert (proj.folder, proj.origin) == (project, str(project))
        assert proj.include == ("*.md", "docs/**") and proj.exclude == ()
        assert (proj.sensitivity, proj.on, proj.history) == ("internal", "writer", 0)
        assert inside.folder == ws.root / "vendor" / "notes"
        assert code.folder == project and code.include == ("src/**",)
        assert (code.sensitivity, code.on, code.history) == ("client", "laptop", 20)
        assert code.exclude == ("*.lock",)
        assert upstream.origin == "git@github.com:acme/up.git"
        assert upstream.folder is None and upstream.branch == "main"
        assert unmapped.origin == "an unmapped folder"
        assert ws.problems() == []

    def test_one_machine_follows_a_link(
        self, ws: Workspace, project: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        ws = linked(ws, project)
        (link,) = links.load(ws)
        assert links.follower(ws, link) == "testbox" and links.follows(ws, link)
        elsewhere = linked(ws, project, 'on = "laptop"\n')
        (link,) = links.load(elsewhere)
        assert links.follower(elsewhere, link) == "laptop"
        assert not links.follows(elsewhere, link)
        assert links.scan(elsewhere) == []  # nothing here to follow
        (told,) = links.scan(elsewhere, "proj")
        assert told == links.Scan("proj", True, "followed on laptop, not here")
        with pytest.raises(LinkError, match=r"no link named 'nope' \(known: proj\)"):
            links.scan(elsewhere, "nope")


class TestFollowingAFolder:
    def test_what_is_taken_changed_removed_and_back(
        self, ws: Workspace, project: Path
    ) -> None:
        ws = linked(ws, project)
        (first,) = links.scan(ws)
        assert first == links.Scan("proj", True, "3 captured, 0 removed", 3, 0)
        bronze.normalize(ws)
        taken = {slug("README.md"), slug("docs/guide.md"), slug("docs/deep/notes.md")}
        assert visible(ws) == taken
        (item,) = [i for i in bronze.items(ws) if i.latest.external_id == "README.md"]
        assert item.latest.channel == "proj" and item.latest.sensitivity == "internal"
        assert item.latest.title == "proj: README.md"
        assert item.latest.link == f"{project}#README.md"
        assert item.latest.scope_reason == f"linked from {project}"
        assert item.latest.revision == item.latest.occurred  # no commit: its time

        assert links.scan(ws)[0].message == "0 captured, 0 removed"

        write(project, "docs/guide.md", "The pack contract moved to version 3.\n")
        (project / "docs" / "deep" / "notes.md").unlink()
        (second,) = links.scan(ws)
        assert (second.captured, second.removed) == (1, 1)
        bronze.normalize(ws)
        assert visible(ws) == {slug("README.md"), slug("docs/guide.md")}
        guide = next((ws.bundle / "notes").rglob(f"{slug('docs/guide.md')}.md"))
        assert "version 3" in guide.read_text("utf-8")

        # a file that comes back is shown again
        write(project, "docs/deep/notes.md", "Notes on the pack contract, again.\n")
        assert links.scan(ws)[0].message == "1 captured, 0 removed"
        bronze.normalize(ws)
        assert visible(ws) == taken
        assert links.scan(ws)[0].message == "0 captured, 0 removed"

    def test_code_is_taken_when_asked_for(self, ws: Workspace, project: Path) -> None:
        ws = linked(ws, project, 'include = ["src/**/*.py", "src/*.py"]\n')
        assert links.scan(ws)[0].message == "1 captured, 0 removed"
        bronze.normalize(ws)
        record = next((ws.bundle / "notes").rglob(f"{slug('src/app.py')}.md"))
        assert "```py\ndef main() -> None:" in record.read_text("utf-8")

    def test_credentials_are_never_taken(self, ws: Workspace, project: Path) -> None:
        write(project, "docs/setup.md", f"Export the token {TOKEN} first.\n")
        ws = linked(ws, project, 'include = ["**"]\nexclude = ["node_modules/**"]\n')
        (done,) = links.scan(ws)
        assert done.ok and "1 left out (they look like credentials)" in done.message
        names = {item.latest.external_id for item in bronze.items(ws)}
        assert "docs/setup.md" not in names and ".env" not in names
        assert "docs/server.pem" not in names and "logo.png" not in names
        assert "docs/alias.md" not in names and "empty.md" not in names
        assert {"README.md", "src/app.py"} <= names

    def test_limits_and_missing_folders(
        self,
        ws: Workspace,
        project: Path,
        tmp_path: Path,
        monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        ws = linked(ws, project)
        monkeypatch.setattr(links, "_MAX_BYTES", 10)
        assert links.scan(ws)[0].message == "0 captured, 0 removed"  # all too big
        monkeypatch.setattr(links, "_MAX_BYTES", 512 * 1024)
        monkeypatch.setattr(links, "_MAX_FILES", 1)
        (many,) = links.scan(ws)
        assert not many.ok and "narrow [links.proj] include" in many.message

        gone = configure(ws, f'[links.proj]\npath = "{tmp_path / "nowhere"}"\n')
        assert "is not a folder on this machine" in links.scan(gone)[0].message
        unmapped = configure(ws, "[links.proj]\n")
        (told,) = links.scan(unmapped)
        assert not told.ok and "set [links.proj] path in" in told.message


class TestFollowingGit:
    @pytest.fixture
    def checkout(self, project: Path, plain_git: None) -> Path:
        git(project.parent, "init", "-q", "-b", "main", str(project))
        git(project, "config", "user.name", "Dev")
        git(project, "config", "user.email", "dev@example.com")
        (project / "docs" / "alias.md").unlink()
        git(project, "add", "README.md", "docs")
        git(project, "commit", "-q", "-m", "Start the pack contract docs")
        return project

    def test_a_checkout_is_cited_at_its_commit_with_its_history(
        self, ws: Workspace, checkout: Path
    ) -> None:
        ws = linked(ws, checkout, "history = 5\n")
        head = git(checkout, "rev-parse", "HEAD")
        (done,) = links.scan(ws)
        assert done.message == f"4 captured, 0 removed, at {head[:7]}"
        by_id = {item.latest.external_id: item.latest for item in bronze.items(ws)}
        assert by_id["README.md"].revision == head  # the full id, to cite by
        log = next(i for i in bronze.items(ws) if i.latest.external_id == "(history)")
        page = (log.directory / log.latest.filename).read_text("utf-8")
        assert page.startswith("# proj: recent commits\n\n- ")
        assert "Start the pack contract docs (Dev)" in page

        assert links.scan(ws)[0].captured == 0
        write(checkout, "README.md", "The pack contract is frozen.\n")
        git(checkout, "commit", "-q", "-am", "Freeze the contract")
        assert links.scan(ws)[0].captured == 2  # the file, and the history page

    def test_a_remote_is_followed_through_this_machines_own_clone(
        self, ws: Workspace, checkout: Path, tmp_path: Path
    ) -> None:
        remote = tmp_path / "up.git"
        git(tmp_path, "clone", "-q", "--bare", str(checkout), str(remote))
        ws = configure(ws, f'[links.proj]\nurl = "{remote}"\nbranch = "main"\n')
        (first,) = links.scan(ws)
        assert first.ok and first.captured == 3
        clone = ws.local / "links" / "proj"
        assert (clone / "README.md").is_file()
        # nothing in the workspace points at the project
        assert not any(p.is_symlink() for p in ws.root.rglob("*"))

        # dated by its commit, not by when the clone was made
        (taken,) = [i for i in bronze.items(ws) if i.latest.external_id == "README.md"]
        assert taken.latest.occurred == git(checkout, "log", "-1", "--format=%cI")
        # the same commit again: nothing is read, only the time of the look kept
        assert links.scan(ws)[0].message.startswith("0 captured, 0 removed, at ")
        # unless what the link asks for changed
        wider = configure(
            ws,
            f'[links.proj]\nurl = "{remote}"\ninclude = ["*.md", "docs/**", "src/**"]\n',
        )
        assert links.scan(wider)[0].ok
        assert links.scan(ws)[0].captured == 0

        git(checkout, "remote", "add", "up", str(remote))
        write(checkout, "docs/guide.md", "The pack contract gained a manifest.\n")
        git(checkout, "commit", "-q", "-am", "Add the manifest")
        git(checkout, "push", "-q", "up", "main")
        (second,) = links.scan(ws)
        assert (second.ok, second.captured) == (True, 1)
        assert "manifest" in (clone / "docs" / "guide.md").read_text("utf-8")

        # the link now names another remote: the old clone is not reused
        other = tmp_path / "other.git"
        git(tmp_path, "clone", "-q", "--bare", str(checkout), str(other))
        moved = configure(ws, f'[links.proj]\nurl = "{other}"\n')
        assert links.scan(moved)[0].ok
        assert git(clone, "remote", "get-url", "origin") == str(other)

        (other / "HEAD").unlink()  # the remote is broken, or the network is down
        (failed,) = links.scan(moved)
        assert not failed.ok and failed.message.startswith(f"could not fetch {other}")
        nowhere = configure(ws, f'[links.proj]\nurl = "{tmp_path / "missing.git"}"\n')
        assert links.scan(nowhere)[0].message.startswith("could not clone ")

    def test_the_machine_users_token_reads_a_private_remote(
        self, ws: Workspace, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        monkeypatch.setenv("ACME_TOKEN", "s3cret")
        ws = configure(
            ws,
            '[identity]\ntoken_env = "ACME_TOKEN"\n'
            '[links.proj]\nurl = "https://github.com/acme/up.git"\n',
        )
        calls: list[tuple[list[str], dict[str, str]]] = []

        def run(
            argv: Sequence[str], cwd: Path, env: Mapping[str, str]
        ) -> subprocess.CompletedProcess[str]:
            calls.append((list(argv), dict(env)))
            if "clone" in argv:
                write(Path(argv[-1]), "README.md")
                (Path(argv[-1]) / ".git").mkdir()
            ok = "clone" in argv or "fetch" in argv or "get-url" in argv
            out = "https://github.com/acme/up.git\n" if "get-url" in argv else ""
            return subprocess.CompletedProcess(list(argv), 0 if ok else 1, out, "")

        assert links.scan(ws, run=run)[0].captured == 1
        clone, env = calls[0]
        assert env == {"BRAINKIT_PUSH_TOKEN": "s3cret"} and "s3cret" not in " ".join(
            clone
        )
        assert any(arg.startswith("credential.helper=!f()") for arg in clone)
        assert clone[-6:-2] == ["--depth", "1", "--no-tags", "--"]
        (failed,) = links.scan(ws, run=run)  # fetched, but the checkout is refused
        assert failed.message.startswith("could not update the clone of ")
        assert any("fetch" in argv and e for argv, e in calls)


class TestFromAMirror:
    def test_what_a_mirror_follows_reaches_the_writer_through_its_inbox(
        self, ws: Workspace, project: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        linked(ws, project, 'on = "laptop"\n')
        monkeypatch.setenv("BRAINKIT_MACHINE", "laptop")
        laptop = wsp.load(ws.root)
        assert not laptop.is_writer
        assert links.scan(laptop)[0].message == "3 captured, 0 removed"
        assert len(list(laptop.inbox.glob("cap-*"))) == 3
        assert not laptop.raw.exists() or not any(laptop.raw.rglob("*.meta.json"))

        monkeypatch.setenv("BRAINKIT_MACHINE", "testbox")
        writer = wsp.load(ws.root)
        assert links.scan(writer) == []  # the writer does not follow this one
        assert len(bronze.admit(writer).captured) == 3
        bronze.normalize(writer)
        assert len(visible(writer)) == 3

        # a file removed on the laptop is hidden on the writer
        monkeypatch.setenv("BRAINKIT_MACHINE", "laptop")
        (project / "docs" / "guide.md").unlink()
        assert links.scan(laptop)[0].removed == 1
        (request,) = list(laptop.inbox.glob("tomb-*"))
        asked = json.loads((request / "tombstones.json").read_text("utf-8"))
        assert asked[0]["external_id"] == "docs/guide.md" and asked[0]["undo"] is False
        monkeypatch.setenv("BRAINKIT_MACHINE", "testbox")
        assert bronze.admit(writer).quarantined == []
        bronze.normalize(writer)
        assert slug("docs/guide.md") not in visible(writer)

        # and one that comes back is shown again
        monkeypatch.setenv("BRAINKIT_MACHINE", "laptop")
        write(project, "docs/guide.md", "The pack contract, restored.\n")
        assert links.scan(laptop)[0].captured == 1
        monkeypatch.setenv("BRAINKIT_MACHINE", "testbox")
        bronze.admit(writer)
        bronze.normalize(writer)
        assert slug("docs/guide.md") in visible(writer)


class TestTombstoneRequests:
    def test_the_writer_acts_at_once(self, ws: Workspace) -> None:
        bronze.capture(ws, b"x", channel="chat", external_id="t1")
        assert bronze.request_tombstone(ws, "chat", "t1", "gone") is True
        assert bronze.request_tombstone(ws, "chat", "t1", "gone") is False
        assert bronze.request_tombstone(ws, "chat", "t1", "", undo=True) is True
        assert bronze.request_tombstone(ws, "chat", "t1", "", undo=True) is False

    def test_a_request_the_writer_cannot_carry_out_is_reported(
        self, ws: Workspace
    ) -> None:
        batch = ws.root / "inbox" / "laptop" / "tomb-1"
        batch.mkdir(parents=True)
        (batch / "tombstones.json").write_text(
            json.dumps([{"channel": "chat", "external_id": "never"}, "junk"]), "utf-8"
        )
        problems, early = bronze._apply_tombstones(ws, batch)
        assert problems == ["tomb-1: chat:never was never captured"] and early
        (batch / "tombstones.json").write_text("{broken", "utf-8")
        broken, early = bronze._apply_tombstones(ws, batch)
        assert "unreadable tombstone request" in broken[0] and not early
        (batch / "tombstones.json").write_text('{"not": "a list"}', "utf-8")
        assert bronze._apply_tombstones(ws, batch) == ([], False)

    def test_code_is_fenced_so_nothing_in_it_can_close_the_fence(
        self, tmp_path: Path
    ) -> None:
        source = tmp_path / "tool.sh"
        source.write_text("echo '```'\necho done\n", "utf-8")
        convert, why = bronze.converter_for(source)
        assert convert is not None and why == ""
        assert convert(source) == "````sh\necho '```'\necho done\n````"


class TestStatus:
    def test_every_machine_sees_how_much_of_a_link_is_in_the_brain(
        self, ws: Workspace, project: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        ws = linked(ws, project)
        assert links.status(ws)[0]["records"] == 0
        links.scan(ws)
        bronze.normalize(ws)
        (row,) = links.status(ws)
        assert row["name"] == "proj" and row["from"] == str(project)
        assert (row["on"], row["here"], row["records"]) == ("testbox", True, 3)
        assert str(row["scanned_at"]).startswith("20") and row["commit"] == ""
        monkeypatch.setenv("BRAINKIT_MACHINE", "laptop")
        (seen,) = links.status(wsp.load(ws.root))
        assert (seen["here"], seen["records"], seen["scanned_at"]) == (False, 3, "")
        # damaged state reads as nothing taken yet
        monkeypatch.setenv("BRAINKIT_MACHINE", "testbox")
        (ws.state / "links" / "proj.json").write_text("[1]", "utf-8")
        assert links.status(ws)[0]["scanned_at"] == ""
        (ws.state / "links" / "proj.json").write_text("{broken", "utf-8")
        assert links.scan(ws)[0].captured == 0  # same bytes: nothing is taken twice


def test_the_runner_is_bounded(tmp_path: Path) -> None:
    done = links._run(["git", "--version"], tmp_path, {})
    assert done.returncode == 0 and targets._TIMEOUT > links._TIMEOUT


class TestEdges:
    def test_one_link_by_name_and_a_malformed_entry(
        self, ws: Workspace, project: Path, tmp_path: Path
    ) -> None:
        other = tmp_path / "other"
        write(other, "README.md")
        ws = configure(
            ws,
            f'[links]\nflat = "x"\n[links.proj]\npath = "{project}"\n'
            f'[links.other]\npath = "{other}"\n',
        )
        assert [link.name for link in links.load(ws)] == ["proj", "other"]
        assert "[links.flat]: expected a table" in ws.problems()
        (only,) = links.scan(ws, "other")
        assert (only.name, only.captured) == ("other", 1)
        assert [item.latest.channel for item in bronze.items(ws)] == ["other"]

    def test_a_checkout_whose_history_cannot_be_read(
        self, ws: Workspace, project: Path
    ) -> None:
        ws = linked(ws, project, "history = 5\n")

        def run(
            argv: Sequence[str], cwd: Path, env: Mapping[str, str]
        ) -> subprocess.CompletedProcess[str]:
            head = "rev-parse" in argv
            return subprocess.CompletedProcess(
                list(argv), 0 if head else 1, "0123456789abcdef\n" if head else "", ""
            )

        (done,) = links.scan(ws, run=run)
        assert done.message == "3 captured, 0 removed, at 0123456"
        assert "(history)" not in {i.latest.external_id for i in bronze.items(ws)}

    def test_only_records_count_as_a_links_files(
        self, ws: Workspace, project: Path, tmp_path: Path
    ) -> None:
        from brainkit.brain import ingest_notes

        page = tmp_path / "page.md"
        page.write_text(
            '---\ntitle: "Page"\nauthor: "owner"\n---\n\nA note.\n', "utf-8"
        )
        ingest_notes(page, ws.bundle, namespace="gold")
        assert links.status(linked(ws, project))[0]["records"] == 0


def test_folders_that_cannot_match_are_never_walked(
    ws: Workspace, project: Path
) -> None:
    def enters(include: Sequence[str], folder: str) -> bool:
        text = ", ".join(f'"{pattern}"' for pattern in include)
        (link,) = links.load(linked(ws, project, f"include = [{text}]\n"))
        return links._worth_entering(link, folder)

    assert enters(["*.md", "docs/**"], "docs") and enters(
        ["*.md", "docs/**"], "docs/deep"
    )
    assert not enters(["*.md", "docs/**"], "projects")
    assert not enters(["README.md"], "docs")
    assert enters(["src/**/*.py"], "src") and enters(["src/**/*.py"], "src/a/b")
    assert not enters(["src/**/*.py"], "lib")
    assert enters(["**/*.md"], "any/where")
    assert enters(["docs/*/x.md"], "docs") and enters(["docs/*/x.md"], "docs/a")
    assert not enters(["docs/*/x.md"], "docs/a/b")
    assert enters(["site/"], "site") and enters(["site/"], "site/a/b")
    # and the walk agrees: a deep tree outside the patterns costs nothing
    write(project, "data/2026/11/huge.md")
    write(project, "docs/deep/er/still.md")
    (link,) = links.load(linked(ws, project))
    assert sorted(links._files(link, project)) == [
        "README.md",
        "docs/deep/er/still.md",
        "docs/deep/notes.md",
        "docs/guide.md",
    ]


def test_a_links_name_url_and_branch_are_only_ever_that(
    ws: Workspace, tmp_path: Path
) -> None:
    outside = tmp_path / "precious"
    outside.mkdir()
    ws = configure(
        ws,
        f'[links."../../../{outside.name}"]\nurl = "{tmp_path / "x.git"}"\n'
        '[links.dashed]\nurl = "--upload-pack=touch /tmp/x"\n'
        f'[links.branchy]\nurl = "{tmp_path / "x.git"}"\nbranch = "--force"\n'
        f'[links.creds]\npath = "{tmp_path / "vault"}"\ninclude = ["**"]\n',
    )
    calls: list[list[str]] = []

    def run(
        argv: Sequence[str], cwd: Path, env: Mapping[str, str]
    ) -> subprocess.CompletedProcess[str]:
        calls.append(list(argv))
        return subprocess.CompletedProcess(list(argv), 1, "", "")

    for name in (
        ".netrc",
        "credentials.json",
        "secrets.yaml",
        "deploy.pfx",
        "id_ecdsa",
    ):
        write(tmp_path / "vault", name, "x=1\n")
    named, dashed, branchy, creds = links.scan(ws, run=run)
    assert not named.ok and "its name must be lowercase" in named.message
    assert not dashed.ok and "may not start with '-'" in dashed.message
    assert not branchy.ok and "may not start with '-'" in branchy.message
    assert outside.is_dir() and not any("clone" in argv for argv in calls)
    assert creds.ok and bronze.items(ws) == []


def test_an_empty_folder_is_absent_not_removed(ws: Workspace, project: Path) -> None:
    ws = linked(ws, project)
    links.scan(ws)
    bronze.normalize(ws)
    parked = project.with_name("parked")
    project.rename(parked)  # the share was unmounted; an empty mount point is left
    project.mkdir()
    (gone,) = links.scan(ws)
    assert not gone.ok and "taken as absent, not as removed" in gone.message
    bronze.normalize(ws)
    assert len(visible(ws)) == 3  # nothing was hidden
    project.rmdir()
    parked.rename(project)
    assert links.scan(ws)[0].message == "0 captured, 0 removed"


def body_of(ws: Workspace, relative: str) -> str:
    return next((ws.bundle / "notes").rglob(f"{slug(relative)}.md")).read_text("utf-8")


class TestWhatReviewFound:
    def test_a_file_put_back_as_it_was_is_shown_as_it_is(
        self, ws: Workspace, project: Path
    ) -> None:
        ws = linked(ws, project)
        first = (project / "README.md").read_text("utf-8")
        links.scan(ws)
        write(project, "README.md", "The pack contract, second wording.\n")
        links.scan(ws)
        bronze.normalize(ws)
        assert "second wording" in body_of(ws, "README.md")
        write(project, "README.md", first)
        assert links.scan(ws)[0].captured == 1
        bronze.normalize(ws)
        assert "second wording" not in body_of(ws, "README.md")
        assert links.scan(ws)[0].captured == 0

    def test_a_changed_sensitivity_relabels_what_is_already_there(
        self, ws: Workspace, project: Path
    ) -> None:
        ws = linked(ws, project, 'sensitivity = "public"\n')
        links.scan(ws)
        bronze.normalize(ws)
        assert 'sensitivity: "public"' in body_of(ws, "README.md")
        ws = linked(ws, project, 'sensitivity = "restricted"\n')
        assert links.scan(ws)[0].captured == 3
        bronze.normalize(ws)
        assert 'sensitivity: "restricted"' in body_of(ws, "README.md")
        # A source that is later called LESS private does not take what is
        # already held along: seeing a file again never lowers its label (that
        # is the owner's to say, note by note, with `brainkit label`).
        (ws.state / "links" / "proj.json").unlink()
        ws = linked(ws, project, 'sensitivity = "client"\n')
        assert links.scan(ws)[0].captured == 0
        assert {i.latest.sensitivity for i in bronze.items(ws)} == {"restricted"}
        # A file that is new under the new setting gets it.
        write(project, "docs/new.md")
        assert links.scan(ws)[0].captured == 1
        assert sorted(i.latest.sensitivity for i in bronze.items(ws)) == [
            "client",
            "restricted",
            "restricted",
            "restricted",
        ]

    def test_raw_is_the_memory_when_the_followers_state_is_lost(
        self, ws: Workspace, project: Path
    ) -> None:
        ws = linked(ws, project)
        links.scan(ws)
        (project / "docs" / "guide.md").unlink()
        links.scan(ws)  # tombstoned
        (ws.state / "links" / "proj.json").unlink()
        write(project, "docs/guide.md")  # back, exactly as it was
        (project / "docs" / "deep" / "notes.md").unlink()  # and another one went
        (done,) = links.scan(ws)
        assert (done.captured, done.removed) == (1, 1)
        bronze.normalize(ws)
        assert visible(ws) == {slug("README.md"), slug("docs/guide.md")}

    def test_the_last_file_can_be_removed_and_a_credential_does_not_strand_one(
        self, ws: Workspace, project: Path
    ) -> None:
        ws = linked(ws, project, 'include = ["README.md", "/docs/guide.md"]\n')
        assert links.scan(ws)[0].captured == 2  # a leading slash is the same pattern
        write(project, "docs/guide.md", f"Use the token {TOKEN} here.\n")
        assert "1 left out" in links.scan(ws)[0].message
        (project / "docs" / "guide.md").unlink()
        (project / "README.md").unlink()
        (done,) = links.scan(ws)  # the folder is not empty: these are removals
        assert done.ok and done.removed == 2
        bronze.normalize(ws)
        assert visible(ws) == set()

    def test_credential_files_are_refused_by_name_whatever_the_case(
        self, ws: Workspace, project: Path
    ) -> None:
        names = (".envrc", ".env-production", ".git-credentials", ".htpasswd", "id_dsa")
        for name in (*names, "ID_RSA", "Secrets.yaml", "prod.KEY"):
            write(project, f"docs/{name}", "DB_PASSWORD=hunter2\n")
        ws = linked(ws, project, 'include = ["**"]\nexclude = ["node_modules/**"]\n')
        links.scan(ws)
        taken = {item.latest.external_id for item in bronze.items(ws)}
        assert not any(name.startswith("docs/") and "." in name[5:6] for name in taken)
        assert not taken & {
            "docs/id_dsa",
            "docs/ID_RSA",
            "docs/Secrets.yaml",
            "docs/prod.KEY",
        }

    def test_the_token_is_not_offered_to_another_host(
        self, ws: Workspace, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        monkeypatch.setenv("ACME_TOKEN", "s3cret")
        ws = configure(
            ws,
            '[identity]\ntoken_env = "ACME_TOKEN"\n'
            '[links.other]\nurl = "https://git.elsewhere.example/someone/other.git"\n',
        )
        calls: list[tuple[list[str], dict[str, str]]] = []

        def run(
            argv: Sequence[str], cwd: Path, env: Mapping[str, str]
        ) -> subprocess.CompletedProcess[str]:
            calls.append((list(argv), dict(env)))
            return subprocess.CompletedProcess(list(argv), 1, "", "denied")

        assert not links.scan(ws, run=run)[0].ok
        clone, env = calls[0]
        assert env == {} and not any("credential.helper" in arg for arg in clone)


class TestTombstonesAcrossMachines:
    def laptop(self, ws: Workspace, monkeypatch: pytest.MonkeyPatch) -> Workspace:
        monkeypatch.setenv("BRAINKIT_MACHINE", "laptop")
        return wsp.load(ws.root)

    def writer(self, ws: Workspace, monkeypatch: pytest.MonkeyPatch) -> Workspace:
        monkeypatch.setenv("BRAINKIT_MACHINE", "testbox")
        return wsp.load(ws.root)

    def test_gone_and_back_before_the_writer_looks_ends_as_back(
        self, ws: Workspace, project: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        linked(ws, project, 'on = "laptop"\n')
        laptop = self.laptop(ws, monkeypatch)
        links.scan(laptop)
        bronze.admit(self.writer(ws, monkeypatch))
        laptop = self.laptop(ws, monkeypatch)
        kept = (project / "docs" / "guide.md").read_text("utf-8")
        for _ in range(3):  # gone, back, gone, back, … all before one admit
            (project / "docs" / "guide.md").unlink()
            links.scan(laptop)
            write(project, "docs/guide.md", kept)
            links.scan(laptop)
        names = sorted(p.name for p in laptop.inbox.glob("tomb-*"))
        asked = [
            json.loads((laptop.inbox / n / "tombstones.json").read_text("utf-8"))[0]
            for n in names
        ]
        assert [a["undo"] for a in asked] == [False, True] * 3  # in the order made
        assert [a["at"] for a in asked] == sorted(a["at"] for a in asked)
        writer = self.writer(ws, monkeypatch)
        bronze.admit(writer)
        bronze.normalize(writer)
        assert slug("docs/guide.md") in visible(writer)

    def test_a_request_that_arrives_before_its_capture_waits_for_it(
        self, ws: Workspace, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        laptop = self.laptop(ws, monkeypatch)
        bronze.capture(laptop, b"x", channel="chat", external_id="Meeting  notes.md")
        (capture,) = list(laptop.inbox.glob("cap-*"))
        parked = laptop.local / "in-transit"
        capture.rename(parked)  # sync has not delivered it yet
        bronze.request_tombstone(laptop, "chat", "Meeting  notes.md", "gone")
        writer = self.writer(ws, monkeypatch)
        report = bronze.admit(writer)
        assert report.quarantined == [] and len(report.waiting) == 1
        parked.rename(capture)
        report = bronze.admit(writer)
        assert report.quarantined == [] and len(report.admitted) == 2
        (item,) = bronze.items(writer)
        assert item.tombstone is not None  # two spaces in the name and all

    def test_a_payload_called_tombstones_json_is_only_a_payload(
        self, ws: Workspace, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        bronze.capture(ws, b"x", channel="meeting", external_id="kickoff")
        laptop = self.laptop(ws, monkeypatch)
        job = laptop.local / "job"
        job.mkdir(parents=True)
        (job / "tombstones.json").write_text(
            '[{"channel": "meeting", "external_id": "kickoff"}]', "utf-8"
        )
        bronze.publish_batch(laptop, job, "pull-1-chat")
        writer = self.writer(ws, monkeypatch)
        report = bronze.admit(writer)
        assert len(report.quarantined) == 1  # a payload without an envelope
        (item,) = bronze.items(writer)
        assert item.tombstone is None
