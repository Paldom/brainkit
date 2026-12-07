"""A private brain with targets that may be public, and who commits to them."""

from __future__ import annotations

import os
import subprocess
from collections.abc import Mapping, Sequence
from pathlib import Path

import pytest
from conftest import SECRET_TALK, configure, docs_target, git
from test_refresh import idle, spawn_of

from brainkit import bronze, refresh, sync, targets
from brainkit import workspace as wsp
from brainkit.workspace import Workspace

Reply = tuple[int, str]


def gh(answer: str, code: int = 0, calls: list[list[str]] | None = None) -> sync.Run:
    """A stand-in for ``gh repo view``."""

    def run(argv: Sequence[str]) -> subprocess.CompletedProcess[str]:
        if calls is not None:
            calls.append(list(argv))
        return subprocess.CompletedProcess(list(argv), code, f"{answer}\n", "")

    return run


@pytest.fixture
def has_gh(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr("brainkit.sync.shutil.which", lambda name: f"/bin/{name}")


@pytest.fixture
def ws(tmp_path: Path) -> Workspace:
    workspace, _ = wsp.init(tmp_path / "ws", name="acme")
    for ident, text, level in (
        ("kickoff", "The ledger uses Postgres 16 with logical replication.", "client"),
        ("money", SECRET_TALK, "restricted"),
    ):
        bronze.capture(
            workspace,
            text.encode(),
            channel="meeting",
            external_id=ident,
            filename=f"{ident}.md",
            sensitivity=level,
        )
    bronze.normalize(workspace)
    return workspace


class TestWhoCanReadARemote:
    @pytest.mark.parametrize(
        ("url", "parts"),
        [
            ("git@github.com:acme/brain.git", ("github.com", "acme/brain")),
            ("https://github.com/acme/brain", ("github.com", "acme/brain")),
            ("https://user@GitHub.com/acme/brain.git", ("github.com", "acme/brain")),
            (
                "ssh://git@git.acme.example:2222/team/brain.git",
                ("git.acme.example", "team/brain"),
            ),
            ("mini:brains/acme.git", ("mini", "brains/acme")),
            ("/srv/git/brain.git", ("", "/srv/git/brain.git")),
            ("../brain.git", ("", "../brain.git")),
            ("~/git/brain.git", ("", "~/git/brain.git")),
            ("file:///srv/git/brain.git", ("", "file:///srv/git/brain.git")),
            ("brain", ("", "brain")),
        ],
    )
    def test_urls(self, url: str, parts: tuple[str, str]) -> None:
        assert sync.remote_parts(url) == parts

    def test_github_is_asked_and_a_local_path_is_private(self, has_gh: None) -> None:
        calls: list[list[str]] = []
        assert sync.visibility(
            "git@github.com:acme/brain.git", gh("PRIVATE", 0, calls)
        ) == ("private")
        assert calls == [
            [
                "gh",
                "repo",
                "view",
                "acme/brain",
                "--json",
                "visibility",
                "--jq",
                ".visibility",
            ]
        ]
        assert sync.visibility("https://github.com/acme/site", gh("PUBLIC")) == "public"
        assert (
            sync.visibility("https://github.com/acme/x", gh("INTERNAL")) == "internal"
        )
        assert sync.visibility("https://github.com/acme/x", gh("", 1)) == "unknown"
        assert sync.visibility("https://github.com/acme/x", gh("odd")) == "unknown"
        assert sync.visibility("/srv/git/brain.git", gh("PUBLIC")) == "private"
        assert (
            sync.visibility("git@gitlab.com:acme/brain.git", gh("PUBLIC")) == "unknown"
        )

        def broken(argv: Sequence[str]) -> subprocess.CompletedProcess[str]:
            raise OSError("gh went away")

        assert sync.visibility("https://github.com/acme/x", broken) == "unknown"

    def test_without_gh_github_cannot_be_asked(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        monkeypatch.setattr("brainkit.sync.shutil.which", lambda name: None)
        assert sync.visibility("https://github.com/acme/x", gh("PRIVATE")) == "unknown"


class TestTheBrainStaysPrivate:
    URL = "git@github.com:acme/brain.git"

    def test_the_default_pushes_only_where_it_is_confirmed_private(
        self, ws: Workspace, has_gh: None
    ) -> None:
        assert ws.text("git", "visibility") == "private"
        assert sync.push_refusal(ws, self.URL, gh("PRIVATE")) == ""
        assert sync.push_refusal(ws, "/srv/git/brain.git", gh("PUBLIC")) == ""
        public = sync.push_refusal(ws, self.URL, gh("PUBLIC"))
        assert public.startswith(f"{self.URL} is public, and a brain is pushed only")
        assert "is internal" in sync.push_refusal(ws, self.URL, gh("INTERNAL"))
        unknown = sync.push_refusal(ws, "git@git.acme.example:team/brain.git", gh(""))
        assert unknown.startswith("cannot confirm that git@git.acme.example")
        assert 'visibility = "unverified"' in unknown

    def test_the_owner_can_vouch_for_a_host_or_publish_a_brain(
        self, ws: Workspace, has_gh: None
    ) -> None:
        vouched = configure(ws, '[git]\nvisibility = "unverified"\n')
        assert sync.push_refusal(vouched, "mini:brains/acme.git", gh("")) == ""
        assert "is public" in sync.push_refusal(vouched, self.URL, gh("PUBLIC"))
        published = configure(ws, '[git]\nvisibility = "public"\n')
        assert sync.push_refusal(published, self.URL, gh("PUBLIC")) == ""
        assert "[git] visibility: expected one of private, unverified, public" in (
            configure(ws, '[git]\nvisibility = "secret"\n').problems()
        )

    def test_a_commit_is_kept_but_not_pushed_to_a_public_remote(
        self,
        tmp_path: Path,
        has_gh: None,
        plain_git: None,
        monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        for role in ("AUTHOR", "COMMITTER"):
            monkeypatch.setenv(f"GIT_{role}_NAME", "Test Writer")
            monkeypatch.setenv(f"GIT_{role}_EMAIL", "writer@example.invalid")
        ws, _ = wsp.init(tmp_path / "brain", overrides={"git": {"mode": "remote"}})
        git(ws.root, "init", "-q")
        git(ws.root, "remote", "add", "origin", self.URL)
        pushes: list[list[str]] = []

        def run(argv: Sequence[str]) -> subprocess.CompletedProcess[str]:
            if argv[0] == "gh":
                return subprocess.CompletedProcess(list(argv), 0, "PUBLIC\n", "")
            if "push" in argv:
                pushes.append(list(argv))
            return subprocess.run(argv, capture_output=True, text=True, check=False)

        said = sync.commit(ws, "first", run=run)
        sha = git(ws.root, "rev-parse", "--short", "HEAD")
        assert said.startswith(f"committed {sha}; push skipped: {self.URL} is public")
        assert pushes == []


class TestNestedRepositories:
    def test_a_repository_inside_the_workspace_is_never_the_brains(
        self, ws: Workspace, tmp_path: Path
    ) -> None:
        outside = tmp_path / "elsewhere"
        ws = configure(
            ws,
            '[repos.skill]\npath = "targets/skill"\n'
            f'[repos.api]\npath = "{outside}"\n'
            '[repos.whole]\npath = "."\n'
            "[repos.unmapped]\n",
        )
        assert ws.repos()["skill"] == ws.root / "targets" / "skill"
        assert ws.repos()["api"] == outside
        assert ws.place("~/x") == Path("~/x").expanduser()
        assert ws.nested() == ["targets/skill"]
        assert "/targets/skill/\n" in wsp.ignore_block("brain", ws.nested())
        assert wsp.write_ignore(ws.root, "brain", ws.nested()) is True
        assert "/targets/skill/" in (ws.root / ".gitignore").read_text("utf-8")

    def test_the_brains_git_does_not_track_a_nested_public_project(
        self, ws: Workspace, plain_git: None, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        for role in ("AUTHOR", "COMMITTER"):
            monkeypatch.setenv(f"GIT_{role}_NAME", "Test Writer")
            monkeypatch.setenv(f"GIT_{role}_EMAIL", "writer@example.invalid")
        skill = ws.root / "skill"
        git(ws.root, "init", "-q", "-b", "main", str(skill))
        (skill / "SKILL.md").write_text("# A public skill\n", "utf-8")
        ws = configure(ws, '[repos.skill]\npath = "skill"\n[git]\nmode = "local"\n')
        assert sync.commit(ws, "first") != ""
        tracked = git(ws.root, "ls-files")
        assert "skill" not in tracked and "brainkit.toml" in tracked


class TestAPublicTarget:
    def public(self, repo: Path, audience: str, extra: str = "") -> str:
        return docs_target(repo, extra).replace(
            'audience = "client"', f'audience = "{audience}"'
        )

    def test_what_the_owner_declares_wins_and_a_remote_is_asked(
        self, ws: Workspace, repo: Path, has_gh: None
    ) -> None:
        declared = configure(ws, self.public(repo, "public", 'visibility = "public"\n'))
        assert targets.exposure(targets.get(declared, "docs")) == "public"
        local = targets.get(configure(ws, docs_target(repo)), "docs")
        assert targets.exposure(local) == "private"  # its remote is a path here
        git(repo, "remote", "set-url", "origin", "git@github.com:acme/api.git")

        def run(
            argv: Sequence[str], cwd: Path, env: object
        ) -> subprocess.CompletedProcess[str]:
            if argv[0] == "gh":
                return subprocess.CompletedProcess(list(argv), 0, "PUBLIC\n", "")
            return targets._run(argv, cwd, {})

        assert targets.exposure(local, run) == "public"
        problem = targets.audience_problem(local, run)
        assert problem.startswith(
            "target 'docs' is public but its audience is 'client'"
        )
        git(repo, "remote", "remove", "origin")
        assert targets.exposure(local, run) == "unknown"
        files = targets.get(
            configure(
                ws, '[targets.post]\nkind = "a"\npath = "p.md"\naudience = "client"\n'
            ),
            "post",
        )
        assert targets.exposure(files) == "unknown"
        assert targets.audience_problem(files) == ""

    def test_the_profile_rejects_a_public_target_for_another_audience(
        self, ws: Workspace, repo: Path
    ) -> None:
        bad = configure(ws, docs_target(repo, 'visibility = "public"\n'))
        assert any(
            'a public target needs audience = "public"' in p for p in bad.problems()
        )
        odd = configure(ws, docs_target(repo, 'visibility = "secret"\n'))
        assert any(
            'visibility must be "public" or "private"' in p for p in odd.problems()
        )
        good = configure(ws, self.public(repo, "public", 'visibility = "public"\n'))
        assert good.problems() == []

    def test_no_agent_runs_for_a_public_target_written_for_someone_else(
        self, ws: Workspace, repo: Path
    ) -> None:
        ws = configure(ws, docs_target(repo, 'visibility = "public"\n'))
        ran: list[object] = []
        (job,) = refresh.update(ws, spawn=spawn_of(idle, calls=ran))  # type: ignore[arg-type]
        assert job.status == "failed" and ran == []
        assert "is public but its audience is 'client'" in job.message

    def test_a_public_target_reads_only_what_the_public_may_see(
        self, ws: Workspace, repo: Path
    ) -> None:
        ws = configure(ws, self.public(repo, "public", 'visibility = "public"\n'))
        target = targets.get(ws, "docs")
        assert targets.audience_problem(target) == ""
        # both records are client-level or above: nothing is pending for it
        assert targets.pending(ws, target).notes == []


class TestCheckingYourOwnCopy:
    def test_a_repository_is_checked_beyond_its_base_branch(
        self, ws: Workspace, repo: Path
    ) -> None:
        ws = configure(ws, docs_target(repo, 'forbid = ["Project Falcon"]\n'))
        target = targets.get(ws, "docs")
        assert targets.inspect(ws, target) == []

        # committed but not pushed, uncommitted, and not yet tracked: all count
        (repo / "docs" / "arch.md").write_text(
            "# Architecture\n\nPostgres 16.\n", "utf-8"
        )
        git(repo, "commit", "-q", "-am", "Document the database")
        assert targets.inspect(ws, target) == []
        (repo / "docs" / "arch.md").write_text(
            f"# Architecture\n\n{SECRET_TALK}\n", "utf-8"
        )
        (leak,) = targets.inspect(ws, target)
        assert "quotes notes above the 'client' audience" in leak
        git(repo, "checkout", "-q", "docs/arch.md")
        (repo / "docs" / "new.md").write_text("Plans for Project Falcon.\n", "utf-8")
        assert targets.inspect(ws, target) == [
            "the change or its summary contains the forbidden term 'Project Falcon'"
        ]
        (repo / "docs" / "new.md").unlink()
        (repo / "README.md").unlink()  # a removal adds nothing
        (repo / "docs" / "ok.md").symlink_to(repo / "docs" / "arch.md")
        assert targets.inspect(ws, target) == []

        git(
            repo,
            *("commit", "-q", "--allow-empty", "-m"),
            "Tidy\n\nCo-Authored-By: Claude <noreply@anthropic.com>",
        )
        (signed,) = targets.inspect(ws, target)
        assert signed.startswith("a commit message carries a generator's signature")

    def test_files_are_read_whole(self, ws: Workspace) -> None:
        report = (
            '[targets.report]\nkind = "report"\npath = "out"\naudience = "internal"\n'
        )
        ws = configure(
            ws,
            report
            + '[targets.post]\nkind = "a"\npath = "post.md"\naudience = "client"\n',
        )
        out = ws.root / "out"
        out.mkdir()
        (out / "status.md").write_text("Ledger: Postgres 16.\n", "utf-8")
        (out / "link.md").symlink_to(out / "status.md")
        assert targets.inspect(ws, targets.get(ws, "report")) == []
        (out / "status.md").write_text(f"{SECRET_TALK}\n", "utf-8")
        assert len(targets.inspect(ws, targets.get(ws, "report"))) == 1
        (ws.root / "post.md").write_text("ghp_" + "a" * 36 + "\n", "utf-8")
        assert targets.inspect(ws, targets.get(ws, "post")) == [
            "the change or its summary is flagged secret"
        ]


class TestTheMachinesUser:
    def test_identity_set_for_the_machine_applies_to_every_workspace(
        self, tmp_path: Path
    ) -> None:
        config = Path(os.environ["BRAINKIT_CONFIG_DIR"]) / "config.toml"
        config.write_text(
            '[identity]\nname = "Mini Bot"\nemail = "mini@acme.example"\n'
            'token_env = "MINI_TOKEN"\n',
            "utf-8",
        )
        ws, _ = wsp.init(tmp_path / "fresh")
        assert ws.text("identity", "name") == "Mini Bot"
        assert wsp.origin(ws, "identity", "name") == "machine"
        # a machine's user is a fact about the machine: it is not copied into
        # the profile that travels to other machines
        assert "Mini Bot" not in (ws.root / "brainkit.toml").read_text("utf-8")
        options, _ = targets.identity(configure(ws, '[identity]\ntoken_env = ""\n'))
        assert options == [
            "-c",
            "user.name=Mini Bot",
            "-c",
            "user.email=mini@acme.example",
        ]
        named = configure(ws, '[identity]\nname = "Project Bot"\ntoken_env = ""\n')
        assert targets.identity(named)[0][1] == "user.name=Project Bot"


@pytest.mark.parametrize(
    ("url", "host"),
    [
        ("git@host.example:/srv/git/brain.git", "host.example"),  # scp, absolute path
        ("HTTPS://GitHub.com/acme/brain.git", "github.com"),
        ("ssh://git@[2001:db8::1]:22/brain.git", "[2001:db8::1]"),
        ("weird://", "?"),  # a scheme that cannot be read is still not local
    ],
)
def test_a_remote_is_never_mistaken_for_a_path_on_this_machine(
    url: str, host: str
) -> None:
    assert sync.remote_parts(url)[0] == host
    assert sync.visibility(url, gh("PRIVATE")) != "private" or host == "github.com"


class TestCheckReadsWhatAPushPublishes:
    def target(self, ws: Workspace, repo: Path, extra: str = "") -> targets.Target:
        return targets.get(configure(ws, docs_target(repo, extra)), "docs")

    def commit(self, repo: Path, text: str, message: str = "edit") -> None:
        (repo / "docs" / "arch.md").write_text(text, "utf-8")
        git(repo, "commit", "-q", "-am", message)

    def test_text_added_and_removed_again_before_the_push_still_counts(
        self, ws: Workspace, repo: Path
    ) -> None:
        target = self.target(ws, repo)
        self.commit(repo, f"# Architecture\n\n{SECRET_TALK}\n")
        self.commit(repo, "# Architecture\n\nPostgres 16.\n", "take it out again")
        (leak,) = targets.inspect(ws, target)
        assert "quotes notes above the 'client' audience" in leak

    def test_what_is_staged_counts_even_when_the_file_was_changed_back(
        self, ws: Workspace, repo: Path
    ) -> None:
        target = self.target(ws, repo)
        (repo / "docs" / "arch.md").write_text(f"{SECRET_TALK}\n", "utf-8")
        git(repo, "add", "docs/arch.md")
        (repo / "docs" / "arch.md").write_text("# Architecture\n\nTBD.\n", "utf-8")
        assert len(targets.inspect(ws, target)) == 1

    def test_without_a_remote_everything_committed_is_read(
        self, ws: Workspace, repo: Path
    ) -> None:
        git(repo, "remote", "remove", "origin")
        target = self.target(ws, repo)
        assert targets.inspect(ws, target) == []
        self.commit(
            repo,
            f"{SECRET_TALK}\n",
            "Add\n\nCo-Authored-By: Claude <noreply@anthropic.com>",
        )
        problems = "\n".join(targets.inspect(ws, target))
        assert "a commit message carries a generator's signature" in problems
        assert "quotes notes above the 'client' audience" in problems

    def test_a_target_that_is_a_folder_of_its_repository(
        self, ws: Workspace, repo: Path
    ) -> None:
        text = docs_target(repo).replace(
            f'path = "{repo}"', f'path = "{repo / "docs"}"'
        )
        target = targets.get(configure(ws, text), "docs")
        (repo / "docs" / "arch.md").write_text(f"{SECRET_TALK}\n", "utf-8")
        assert len(targets.inspect(ws, target)) == 1

    def test_text_git_keeps_in_another_encoding_on_disk(
        self, ws: Workspace, repo: Path
    ) -> None:
        target = self.target(ws, repo)
        for encoding in ("utf-16-le", "utf-16-be"):
            (repo / "docs" / "wide.txt").write_bytes(SECRET_TALK.encode(encoding))
            assert len(targets.inspect(ws, target)) == 1, encoding
        report = '[targets.report]\nkind = "r"\npath = "out"\naudience = "internal"\n'
        files = targets.get(configure(ws, report), "report")
        (ws.root / "out").mkdir()
        (ws.root / "out" / "wide.txt").write_bytes(SECRET_TALK.encode("utf-16-le"))
        assert len(targets.inspect(ws, files)) == 1

    def test_an_image_hides_no_characters_and_text_still_cannot(
        self, ws: Workspace, repo: Path
    ) -> None:
        target = self.target(ws, repo)
        hidden = "\u202e\u200b\u200b\u200b\u200b"
        for text in (
            f"Plain.{hidden}\n".encode(),
            f"Plain.{hidden}\n".encode("utf-16-le"),
        ):
            (repo / "docs" / "note.md").write_bytes(text)
            (flagged,) = targets.inspect(ws, target)
            assert "flagged hidden-chars" in flagged
        (repo / "docs" / "note.md").unlink()
        # No text in any encoding, with the same characters spelled by its bytes.
        picture = b"GIF89a" + bytes(range(256)) * 16
        picture += hidden.encode("utf-16-le") + hidden.encode("utf-8")
        (repo / "docs" / "demo.gif").write_bytes(picture)
        assert targets.inspect(ws, target) == []  # in the working tree
        git(repo, "add", "docs/demo.gif")
        assert targets.inspect(ws, target) == []  # staged
        git(repo, "commit", "-q", "-m", "demo")
        assert targets.inspect(ws, target) == []  # committed, not pushed
        # What such a file holds besides is still read.
        (repo / "docs" / "demo.gif").write_bytes(picture + SECRET_TALK.encode())
        (leak,) = targets.inspect(ws, target)
        assert "quotes notes above the 'client' audience" in leak

    def test_each_quotation_is_named_by_file_and_by_the_copys_own_words(
        self, ws: Workspace, repo: Path
    ) -> None:
        target = self.target(ws, repo)
        assert targets.quotations(ws, target) == []
        said = SECRET_TALK.rstrip(".").lower()
        (repo / "docs" / "arch.md").write_text(f"# A\n\n{SECRET_TALK}\n", "utf-8")
        (repo / "docs" / "more.md").write_text(
            f"Before. {SECRET_TALK} After.\n\nNothing else here.\n", "utf-8"
        )
        assert targets.quotations(ws, target) == [
            f'docs/arch.md: "{said}" (1 note(s))',
            f'docs/more.md: "{said}" (1 note(s))',
        ]

    def test_what_the_owner_accepted_is_not_reported_again_and_new_text_is(
        self, ws: Workspace, repo: Path
    ) -> None:
        target = self.target(ws, repo)
        said = SECRET_TALK.rstrip(".").lower()
        (repo / "docs" / "arch.md").write_text(f"# A\n\n{SECRET_TALK}\n", "utf-8")
        assert len(targets.inspect(ws, target)) == 1
        assert targets.accept(ws, target) == [f'docs/arch.md: "{said}"']
        assert targets.state(ws, "docs")["accepted"] == [said]
        assert targets.inspect(ws, target) == []
        assert targets.quotations(ws, target) == []
        assert targets.accept(ws, target) == []  # nothing new: the record stays
        other = "The renewal is priced at forty one thousand and stays unannounced."
        bronze.capture(
            ws,
            other.encode(),
            channel="meeting",
            external_id="renewal",
            filename="n.md",
            sensitivity="restricted",
        )
        bronze.normalize(ws)
        (repo / "docs" / "arch.md").write_text(
            f"# A\n\n{SECRET_TALK}\n\n{other}\n", "utf-8"
        )
        (place,) = targets.quotations(ws, target)
        assert place.startswith('docs/arch.md: "the renewal is priced at forty one')
        assert len(targets.inspect(ws, target)) == 1

    def test_too_many_unpushed_commits_is_said_not_hidden(
        self, ws: Workspace, repo: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        target = self.target(ws, repo)
        self.commit(repo, "one\n")
        self.commit(repo, "two\n")
        monkeypatch.setattr(targets, "_MAX_INSPECTED", 1)
        (told,) = targets.inspect(ws, target)
        assert told.startswith("more than 1 commits are not on the remote yet")


class TestWhereAPushReallyGoes:
    URL = "git@github.com:acme/public-brain.git"

    def brain(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> tuple[Workspace, Path]:
        for role in ("AUTHOR", "COMMITTER"):
            monkeypatch.setenv(f"GIT_{role}_NAME", "Test Writer")
            monkeypatch.setenv(f"GIT_{role}_EMAIL", "writer@example.invalid")
        private = tmp_path / "private.git"
        git(tmp_path, "init", "-q", "--bare", str(private))
        ws, _ = wsp.init(tmp_path / "brain", overrides={"git": {"mode": "remote"}})
        git(ws.root, "init", "-q")
        git(ws.root, "remote", "add", "origin", str(private))
        return ws, private

    def run(self, pushes: list[list[str]]) -> sync.Run:
        def run(argv: Sequence[str]) -> subprocess.CompletedProcess[str]:
            if argv[0] == "gh":
                return subprocess.CompletedProcess(list(argv), 0, "PUBLIC\n", "")
            if "push" in argv:
                pushes.append(list(argv))
                return subprocess.CompletedProcess(list(argv), 0, "", "")
            return subprocess.run(argv, capture_output=True, text=True, check=False)

        return run

    @pytest.mark.parametrize("how", ["pushurl", "second-url"])
    def test_the_push_url_is_the_one_that_is_checked(
        self,
        tmp_path: Path,
        has_gh: None,
        plain_git: None,
        monkeypatch: pytest.MonkeyPatch,
        how: str,
    ) -> None:
        ws, _private = self.brain(tmp_path, monkeypatch)
        flag = ["--push"] if how == "pushurl" else ["--add"]
        git(ws.root, "remote", "set-url", *flag, "origin", self.URL)
        pushes: list[list[str]] = []
        said = sync.commit(ws, "first", run=self.run(pushes))
        assert f"push skipped: {self.URL} is public" in said and pushes == []

    def test_a_private_remote_is_pushed_to(
        self,
        tmp_path: Path,
        has_gh: None,
        plain_git: None,
        monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        ws, _private = self.brain(tmp_path, monkeypatch)
        pushes: list[list[str]] = []
        sha = sync.commit(ws, "first", run=self.run(pushes))
        assert sha == git(ws.root, "rev-parse", "--short", "HEAD") and len(pushes) == 1

    def test_a_public_target_is_seen_through_its_push_url_and_by_token(
        self, ws: Workspace, repo: Path, monkeypatch: pytest.MonkeyPatch, has_gh: None
    ) -> None:
        monkeypatch.setenv("ACME_TOKEN", "s3cret")
        git(
            repo, "remote", "set-url", "--push", "origin", "git@github.com:acme/api.git"
        )
        text = docs_target(repo) + '[identity]\ntoken_env = "ACME_TOKEN"\n'
        target = targets.get(configure(ws, text), "docs")

        def run(
            argv: Sequence[str], cwd: Path, env: Mapping[str, str]
        ) -> subprocess.CompletedProcess[str]:
            if argv[0] == "gh":  # a machine that signs in to gh by token alone
                ok = env.get("GH_TOKEN") == "s3cret"
                return subprocess.CompletedProcess(
                    list(argv), 0 if ok else 1, "PUBLIC\n" if ok else "", ""
                )
            return targets._run(argv, cwd, env)

        assert targets.exposure(target, run) == "public"
        assert "is public but its audience is 'client'" in targets.audience_problem(
            target, run
        )

    def test_a_declared_visibility_is_read_whatever_its_spelling(
        self, ws: Workspace, repo: Path
    ) -> None:
        loud = targets.get(
            configure(ws, docs_target(repo, 'visibility = " Public "\n')), "docs"
        )
        assert loud.visibility == "public" and targets.audience_problem(loud) != ""
        odd = configure(ws, docs_target(repo, 'visibility = "secret"\n'))
        assert targets.exposure(targets.get(odd, "docs")) == "private"  # asked instead


class TestRepositoriesInsideTheWorkspace:
    @pytest.fixture(autouse=True)
    def _identity(self, plain_git: None, monkeypatch: pytest.MonkeyPatch) -> None:
        for role in ("AUTHOR", "COMMITTER"):
            monkeypatch.setenv(f"GIT_{role}_NAME", "Test Writer")
            monkeypatch.setenv(f"GIT_{role}_EMAIL", "writer@example.invalid")

    def nested(self, ws: Workspace, name: str) -> Path:
        path = ws.root / name
        git(ws.root, "init", "-q", "-b", "main", str(path))
        (path / "index.md").write_text("# A public site\n", "utf-8")
        git(path, "add", "-A")
        git(path, "commit", "-q", "-m", "start")
        return path

    def test_one_that_was_never_declared_is_not_added(self, ws: Workspace) -> None:
        self.nested(ws, "site")
        ws = configure(ws, '[git]\nmode = "local"\n')
        assert sync.commit(ws, "first") != ""
        assert "site" not in git(ws.root, "ls-files")
        assert sync.commit(ws, "second") == ""  # and it does not ask again

    def test_a_tracked_folder_that_became_a_repository_is_let_go(
        self, ws: Workspace
    ) -> None:
        ws = configure(ws, '[git]\nmode = "local"\n')
        (ws.root / "site").mkdir()
        (ws.root / "site" / "index.md").write_text("draft\n", "utf-8")
        sync.commit(ws, "first")
        assert "site/index.md" in git(ws.root, "ls-files")
        git(ws.root / "site", "init", "-q")
        ws = configure(ws, '[git]\nmode = "local"\n[repos.site]\npath = "site"\n')
        sync.commit(ws, "second")
        assert "site" not in git(ws.root, "ls-files")
        assert (ws.root / "site" / "index.md").is_file()  # only untracked, not removed

    def test_a_name_with_pattern_characters_and_a_linked_checkout(
        self, ws: Workspace
    ) -> None:
        self.nested(ws, "sites/docs[v2]")
        self.nested(ws, "vendor/handbook")
        (ws.root / "vendor" / "plain").mkdir()
        ws = configure(
            ws,
            '[git]\nmode = "local"\n[repos.docs]\npath = "sites/docs[v2]"\n'
            '[links.handbook]\npath = "vendor/handbook"\n'
            '[links.plain]\npath = "vendor/plain"\n',
        )
        assert ws.nested() == ["sites/docs[v2]", "vendor/handbook"]
        sync.commit(ws, "first")
        tracked = git(ws.root, "ls-files")
        assert "sites/" not in tracked and "vendor/handbook" not in tracked
        assert r"/sites/docs\[v2\]/" in (ws.root / ".gitignore").read_text("utf-8")
