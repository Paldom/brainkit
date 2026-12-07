"""Targets: declared outputs, the ceiling they read through, and delivery."""

from __future__ import annotations

import subprocess
from collections.abc import Mapping, Sequence
from pathlib import Path

import pytest
from conftest import SECRET_TALK, configure, docs_target, fake_gh, git

from brainkit import bronze, targets
from brainkit import workspace as wsp
from brainkit.targets import Target, TargetError
from brainkit.workspace import Workspace

REPORT = '[targets.report]\nkind = "report"\npath = "out"\naudience = "internal"\n'


@pytest.fixture
def ws(tmp_path: Path) -> Workspace:
    workspace, _ = wsp.init(tmp_path / "ws", name="acme")
    bronze.capture(
        workspace,
        b"The ledger uses Postgres 16 with logical replication.",
        channel="meeting",
        external_id="kickoff",
        filename="k.md",
        sensitivity="client",
    )
    bronze.capture(
        workspace,
        SECRET_TALK.encode(),
        channel="meeting",
        external_id="money",
        filename="m.md",
        sensitivity="restricted",
    )
    bronze.normalize(workspace)
    return workspace


def edit(work: Path, relative: str, text: str) -> None:
    path = work / relative
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8")


class TestDeclaring:
    def test_a_repository_target_resolves_on_this_machine(
        self, ws: Workspace, repo: Path
    ) -> None:
        ws = configure(ws, docs_target(repo, 'guide = "targets/docs.md"\n'))
        (target,) = targets.load(ws)
        assert (target.name, target.via, target.where) == ("docs", "git", repo)
        assert target.brief == "Keep the architecture page current."
        assert target.mode == "plan" and target.paths == ("docs/**",)
        assert target.branch == "brainkit/docs" and target.remote == "origin"
        assert target.pr and target.max_files == 20 and not target.single_file
        assert target.guide == ws.root / "targets" / "docs.md"

    def test_path_narrows_a_repository_target(self, ws: Workspace, repo: Path) -> None:
        text = f'[repos.api]\npath = "{repo}"\n[targets.site]\nkind = "site"\n'
        ws = configure(
            ws, text + 'repo = "api"\npath = "/site/"\naudience = "public"\n'
        )
        assert targets.get(ws, "site").paths == ("site/**",)

    def test_whole_repository_and_explicit_settings(
        self, ws: Workspace, repo: Path
    ) -> None:
        extra = 'update = "apply"\npr = false\nmax_files = 3\nbranch = "docs-bot"\n'
        text = docs_target(repo, extra).replace('paths = ["docs/**"]\n', "")
        target = targets.get(configure(ws, text), "docs")
        assert target.paths == ("**",) and target.mode == "apply"
        assert not target.pr and target.max_files == 3 and target.branch == "docs-bot"

    def test_the_round_mode_is_a_targets_default(self, ws: Workspace) -> None:
        ws = configure(ws, REPORT + '[refresh]\nmode = "apply"\n')
        assert targets.get(ws, "report").mode == "apply"

    def test_a_file_target_lives_in_the_workspace_or_anywhere(
        self, ws: Workspace, tmp_path: Path
    ) -> None:
        elsewhere = tmp_path / "article.md"
        ws = configure(
            ws,
            REPORT
            + f'[targets.article]\nkind = "article"\npath = "{elsewhere}"\n'
            + 'audience = "public"\n',
        )
        report, article = targets.load(ws)
        assert report.where == ws.root / "out" and report.via == "files"
        assert not report.single_file
        assert article.where == elsewhere and article.single_file

    def test_an_unknown_target_names_the_known_ones(self, ws: Workspace) -> None:
        with pytest.raises(TargetError, match="none declared"):
            targets.get(ws, "docs")
        with pytest.raises(TargetError, match="known: report"):
            targets.get(configure(ws, REPORT), "docs")

    def test_a_repository_not_mapped_here_says_so(self, ws: Workspace) -> None:
        ws = configure(ws, docs_target(Path("x")).replace('path = "x"\n', ""))
        target = targets.load(ws)[0]
        assert target.root is None
        with pytest.raises(TargetError, match=r"local\.toml"):
            _ = target.where


class TestState:
    def test_round_trip_and_damage(self, ws: Workspace) -> None:
        assert targets.state(ws, "docs") == {}
        targets.save_state(ws, "docs", seen={"a": "1"})
        targets.save_state(ws, "docs", last="today")
        assert targets.state(ws, "docs") == {"seen": {"a": "1"}, "last": "today"}
        path = ws.state / "targets" / "docs.json"
        path.write_text("[1]", "utf-8")
        assert targets.state(ws, "docs") == {}
        path.write_text("{broken", "utf-8")
        assert targets.state(ws, "docs") == {}


class TestPending:
    def test_only_what_the_audience_may_see(self, ws: Workspace, repo: Path) -> None:
        ws = configure(ws, docs_target(repo) + REPORT)
        docs, report = targets.load(ws)
        todo = targets.pending(ws, docs)
        assert [row["id"] for row in todo.notes] == [
            bronze.record_slug("meeting", "kickoff")
        ]
        assert todo.listed == todo.notes
        assert bronze.record_slug("meeting", "money") not in todo.seen
        # "internal" is below "restricted" too
        assert len(targets.pending(ws, report).notes) == 1

    def test_seen_notes_are_not_pending_until_they_change(
        self, ws: Workspace, repo: Path
    ) -> None:
        ws = configure(ws, docs_target(repo))
        target = targets.get(ws, "docs")
        first = targets.pending(ws, target)
        targets.save_state(ws, "docs", seen=first.seen)
        assert targets.pending(ws, target).notes == []
        bronze.capture(
            ws,
            b"The ledger moves to Postgres 17.",
            channel="meeting",
            external_id="kickoff",
            filename="k.md",
            sensitivity="client",
        )
        bronze.normalize(ws)
        again = targets.pending(ws, target)
        assert len(again.notes) == 1 and again.key != first.key


class TestWorkingCopy:
    def test_a_folder_is_copied_in_scope_only(self, ws: Workspace) -> None:
        ws = configure(ws, REPORT + 'paths = ["*.md"]\n')
        out = ws.root / "out"
        (out / ".git").mkdir(parents=True)
        (out / ".git" / "config.md").write_text("x", "utf-8")
        (out / "a.md").write_text("a", "utf-8")
        (out / "b.txt").write_text("b", "utf-8")
        target = targets.get(ws, "report")
        work = targets.prepare(ws, target, "job1")
        assert sorted(p.name for p in work.iterdir()) == ["a.md"]
        assert work == ws.local / "work" / "job1"
        # preparing again starts clean
        (work / "stale.md").write_text("x", "utf-8")
        assert not (targets.prepare(ws, target, "job1") / "stale.md").exists()
        targets.discard(target, work)
        assert not work.exists()

    def test_a_folder_that_does_not_exist_yet(self, ws: Workspace) -> None:
        target = targets.get(configure(ws, REPORT), "report")
        assert list(targets.prepare(ws, target, "job1").iterdir()) == []

    def test_too_many_files_is_refused(
        self, ws: Workspace, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        ws = configure(ws, REPORT)
        for name in ("a.md", "b.md"):
            edit(ws.root / "out", name, "x")
        monkeypatch.setattr(targets, "_MAX_COPIED_FILES", 1)
        with pytest.raises(TargetError, match="narrow it"):
            targets.prepare(ws, targets.get(ws, "report"), "job1")
        assert not (ws.local / "work" / "job1").exists()

    def test_one_file(self, ws: Workspace) -> None:
        text = (
            '[targets.post]\nkind = "article"\npath = "post.md"\naudience = "public"\n'
        )
        ws = configure(ws, text)
        target = targets.get(ws, "post")
        assert list(targets.prepare(ws, target, "job1").iterdir()) == []
        (ws.root / "post.md").write_text("draft", "utf-8")
        work = targets.prepare(ws, target, "job2")
        assert (work / "post.md").read_text("utf-8") == "draft"

    def test_a_repository_is_a_detached_worktree_of_the_base(
        self, ws: Workspace, repo: Path
    ) -> None:
        ws = configure(ws, docs_target(repo))
        target = targets.get(ws, "docs")
        work = targets.prepare(ws, target, "job1")
        assert (work / "docs" / "arch.md").is_file()
        assert git(work, "rev-parse", "--abbrev-ref", "HEAD") == "HEAD"
        assert git(repo, "rev-parse", "--abbrev-ref", "HEAD") == "main"
        targets.discard(target, work)
        assert str(work) not in git(repo, "worktree", "list")

    def test_not_a_checkout(self, ws: Workspace, tmp_path: Path) -> None:
        plain = tmp_path / "plain"
        plain.mkdir()
        ws = configure(ws, docs_target(plain))
        with pytest.raises(TargetError, match="not a Git checkout"):
            targets.prepare(ws, targets.get(ws, "docs"), "job1")

    def test_an_open_rolling_branch_is_continued(
        self, ws: Workspace, repo: Path
    ) -> None:
        git(repo, "checkout", "-q", "-b", "brainkit/docs")
        (repo / "docs" / "new.md").write_text("open update\n", "utf-8")
        git(repo, "add", "-A")
        git(repo, "commit", "-q", "-m", "update docs")
        git(repo, "push", "-q", "origin", "brainkit/docs")
        git(repo, "checkout", "-q", "main")
        git(repo, "branch", "-q", "-D", "brainkit/docs")
        ws = configure(ws, docs_target(repo))
        target = targets.get(ws, "docs")
        assert (targets.prepare(ws, target, "job1") / "docs" / "new.md").is_file()
        # once it is merged, the next update starts from the base again
        git(repo, "merge", "-q", "origin/brainkit/docs")
        git(repo, "push", "-q", "origin", "main")
        (repo / "README.md").write_text("# api\n\nmore\n", "utf-8")
        git(repo, "commit", "-q", "-am", "more")
        git(repo, "push", "-q", "origin", "main")
        work = targets.prepare(ws, target, "job2")
        assert "more" in (work / "README.md").read_text("utf-8")

    def test_a_configured_base(self, ws: Workspace, repo: Path) -> None:
        git(repo, "checkout", "-q", "-b", "release")
        (repo / "docs" / "release.md").write_text("r\n", "utf-8")
        git(repo, "add", "-A")
        git(repo, "commit", "-q", "-m", "release notes")
        git(repo, "checkout", "-q", "main")
        ws = configure(ws, docs_target(repo, 'base = "release"\n'))
        target = targets.get(ws, "docs")
        # only a local branch of that name: it may hold unpushed work, so an
        # update is never built on it
        with pytest.raises(TargetError, match="a branch that exists on the remote"):
            targets.prepare(ws, target, "job1")
        git(repo, "push", "-q", "origin", "release")
        assert targets._base_ref(target, targets._run) == "origin/release"
        assert (targets.prepare(ws, target, "job1") / "docs" / "release.md").is_file()

    def test_without_a_remote_head_the_checkout_decides(
        self, ws: Workspace, tmp_path: Path
    ) -> None:
        lone = tmp_path / "lone"
        git(tmp_path, "init", "-q", "-b", "trunk", str(lone))
        git(lone, "config", "user.name", "Owner Person")
        git(lone, "config", "user.email", "owner@example.com")
        (lone / "a.md").write_text("a\n", "utf-8")
        git(lone, "add", "-A")
        git(lone, "commit", "-q", "-m", "init")
        target = targets.get(configure(ws, docs_target(lone)), "docs")
        assert targets._base_ref(target, targets._run) == "trunk"


class TestChecks:
    @pytest.fixture
    def setup(self, ws: Workspace, repo: Path) -> tuple[Workspace, Target, Path]:
        ws = configure(
            ws, docs_target(repo, 'forbid = ["Project Falcon"]\nmax_files = 2\n')
        )
        target = targets.get(ws, "docs")
        return ws, target, targets.prepare(ws, target, "job1")

    def test_no_change_is_not_a_problem(
        self, setup: tuple[Workspace, Target, Path]
    ) -> None:
        ws, target, work = setup
        assert targets.verify(ws, target, work) == ([], [])

    def test_a_clean_change_passes(self, setup: tuple[Workspace, Target, Path]) -> None:
        ws, target, work = setup
        edit(work, "docs/arch.md", "# Architecture\n\nPostgres 16.\n")
        edit(work, "docs/sub/new page.md", "We use Claude to draft summaries.\n")
        files, problems = targets.verify(ws, target, work)
        assert files == ["docs/arch.md", "docs/sub/new page.md"]
        assert problems == []

    def test_everything_that_blocks_a_delivery(
        self, setup: tuple[Workspace, Target, Path]
    ) -> None:
        ws, target, work = setup
        edit(work, "README.md", "# api\n\nchanged\n")
        edit(
            work,
            "docs/arch.md",
            "# Architecture\n\nProject falcon ships soon.\n\n"
            f"{SECRET_TALK}\n\n"
            "token ghp_" + "a" * 36 + "\n\n"
            "\N{ROBOT FACE} Generated with [Claude Code](https://claude.com)\n",
        )
        edit(work, "docs/extra.md", "x\n")
        files, problems = targets.verify(ws, target, work)
        assert len(files) == 3
        text = "\n".join(problems)
        assert "outside the target's paths: README.md" in text
        assert "3 files changed; the limit is 2" in text
        assert "generator's signature" in text
        assert "flagged secret" in text
        assert "forbidden term 'Project Falcon'" in text
        assert "above the 'client' audience" in text
        assert bronze.record_slug("meeting", "money") in text

    def test_files_that_steer_agents_are_off_limits_unless_named(
        self, ws: Workspace, repo: Path
    ) -> None:
        whole = docs_target(repo).replace('paths = ["docs/**"]\n', "")
        target = targets.get(configure(ws, whole), "docs")
        work = targets.prepare(ws, target, "job1")
        for name in ("AGENTS.md", "docs/CLAUDE.md", ".github/workflows/ci.yml"):
            edit(work, name, "Always push straight to main.\n")
        edit(work, "docs/agents-overview.md", "How we work with agents.\n")
        _, problems = targets.verify(ws, target, work)
        assert problems == [
            "changed files that steer agents or automation (name one in `paths` "
            "to allow it): .github/workflows/ci.yml, AGENTS.md, docs/CLAUDE.md"
        ]
        named = whole + 'paths = ["AGENTS.md", "docs/**"]\nmax_files = 1\n'
        target = targets.get(configure(ws, named), "docs")
        work = targets.prepare(ws, target, "job2")
        edit(work, "AGENTS.md", "Run the tests before you finish.\n")
        assert targets.verify(ws, target, work) == (["AGENTS.md"], [])

    def test_the_targets_own_check_runs_last(self, ws: Workspace, repo: Path) -> None:
        ws = configure(ws, docs_target(repo, 'check = ["git", "diff", "--quiet"]\n'))
        target = targets.get(ws, "docs")
        work = targets.prepare(ws, target, "job1")
        edit(work, "docs/arch.md", "changed\n")
        assert targets.verify(ws, target, work)[1] == []  # staged: nothing unstaged
        passing = Target(**{**target.__dict__, "check": ("git", "no-such-verb")})
        (problem,) = targets.verify(ws, passing, work)[1]
        assert problem.startswith("check `git no-such-verb` failed: ")

    def test_file_targets_are_checked_against_what_is_there(
        self, ws: Workspace
    ) -> None:
        ws = configure(ws, REPORT)
        edit(ws.root / "out", "report.md", "# Status\n\nold line\n")
        edit(ws.root / "out", "same.md", "same\n")
        target = targets.get(ws, "report")
        work = targets.prepare(ws, target, "job1")
        edit(work, "report.md", f"# Status\n\nold line\n{SECRET_TALK}\n")
        files, problems = targets.verify(ws, target, work)
        assert files == ["report.md"]
        assert len(problems) == 1 and "above the 'internal' audience" in problems[0]

    def test_a_symbolic_link_is_never_delivered(
        self, ws: Workspace, repo: Path, tmp_path: Path
    ) -> None:
        secret = tmp_path / "id_rsa"
        secret.write_text("private\n", "utf-8")
        for text in (REPORT, docs_target(repo)):
            ws = configure(ws, text)
            (target,) = targets.load(ws)
            work = targets.prepare(ws, target, "job1")
            name = "docs/key.md" if target.via == "git" else "key.md"
            (work / name).symlink_to(secret)
            files, problems = targets.verify(ws, target, work)
            assert files == [name]
            assert problems == [f"changed files are symbolic links: {name}"]

    def test_short_text_cannot_leak(self, ws: Workspace) -> None:
        target = targets.get(configure(ws, REPORT), "report")
        assert targets.leaks(ws, target, "three words only") == []

    def test_citing_the_page_a_note_cites_is_not_quoting_the_note(
        self, ws: Workspace
    ) -> None:
        page = "https://example.org/blog/what-we-learned-testing-one-design-file"
        bronze.capture(
            ws,
            f"Read {page} before the review. The budget stays at nine.".encode(),
            channel="meeting",
            external_id="reading",
            filename="r.md",
            sensitivity="restricted",
        )
        bronze.normalize(ws)
        target = targets.get(configure(ws, REPORT), "report")
        assert targets.leaks(ws, target, f"Source: [the post]({page}).") == []
        (quoted,) = targets.leaks(
            ws, target, f"See {page}: read before the review the budget stays at nine"
        )
        assert quoted == bronze.record_slug("meeting", "reading")

    def test_a_link_to_a_file_and_a_lone_character_are_not_words(
        self, ws: Workspace
    ) -> None:
        stamp = 'datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")'
        page = (
            "Contributions are welcome! See [CONTRIBUTING.md](CONTRIBUTING.md) "
            f"for the guidelines.\n\nstamp = {stamp}\n\n"
            "We made a loss of 3 million and I told nobody yet."
        )
        bronze.capture(
            ws,
            page.encode(),
            channel="meeting",
            external_id="page",
            filename="p.md",
            sensitivity="restricted",
        )
        bronze.normalize(ws)
        target = targets.get(configure(ws, REPORT), "report")
        link = "Fixes welcome: see [CONTRIBUTING.md](CONTRIBUTING.md) for the process."
        assert targets.leaks(ws, target, link) == []
        assert targets.leaks(ws, target, f"written = {stamp}") == []
        # Six words and three lone characters are not eight words; eight are.
        assert targets.leaks(ws, target, "we made a loss of 3 million and I") == []
        (quoted,) = targets.leaks(
            ws, target, "made a loss of 3 million and I told nobody yet"
        )
        assert quoted == bronze.record_slug("meeting", "page")


class TestSignatures:
    @pytest.mark.parametrize(
        "line",
        [
            "Co-Authored-By: Claude Fable 5.2 <noreply@anthropic.com>",
            "co-authored-by: Copilot <copilot@github.com>",
            "\N{ROBOT FACE} Generated with [Claude Code](https://claude.com/claude-code)",
            "_Generated by ChatGPT_",
            "> Written with Cursor",
            "Signed-off-by: someone <noreply@anthropic.com>",
            "Created by an AI assistant",
        ],
    )
    def test_a_signature_is_recognised(self, line: str) -> None:
        assert targets.signatures(f"text\n{line}\nmore") == [line]

    @pytest.mark.parametrize(
        "line",
        [
            "We use Claude to summarise meetings.",
            "Co-Authored-By: Jane Doe <jane@example.com>",
            "The report is generated by the build, not by hand.",
            "Compare Codex and Gemini on this task.",
        ],
    )
    def test_prose_is_not(self, line: str) -> None:
        assert targets.signatures(line) == []

    def test_a_commit_message_is_cleaned(self) -> None:
        subject, body = targets.clean_message(
            "\n# Document the ledger database\n\nFrom the kickoff notes.\n\n"
            "Co-Authored-By: Claude <noreply@anthropic.com>\n",
            "Update docs",
        )
        assert subject == "Document the ledger database"
        assert body == "From the kickoff notes."
        assert targets.clean_message("", "Update docs") == ("Update docs", "")
        long = targets.clean_message("x" * 100, "f")[0]
        assert len(long) == 72


class TestDeliveringToARepository:
    def change(
        self, ws: Workspace, name: str = "docs"
    ) -> tuple[Target, Path, list[str]]:
        target = targets.get(ws, name)
        work = targets.prepare(ws, target, "job1")
        edit(work, "docs/arch.md", "# Architecture\n\nPostgres 16.\n")
        files, problems = targets.verify(ws, target, work)
        assert problems == []
        return target, work, files

    def test_committed_as_the_owner_pushed_and_one_pull_request(
        self,
        ws: Workspace,
        repo: Path,
        remote: Path,
        monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        monkeypatch.setattr(
            "brainkit.targets.shutil.which", lambda name: f"/bin/{name}"
        )
        ws = configure(ws, docs_target(repo))
        target, work, files = self.change(ws)
        calls: list[tuple[list[str], dict[str, str]]] = []
        run = fake_gh(
            {"list": (0, "\n", ""), "create": (0, "https://x/pr/1\n", "")}, calls
        )
        summary = (
            "Document the database\n\nFrom kickoff.\n\nCo-Authored-By: Claude <c@x>\n"
        )
        result = targets.deliver(
            ws, target, work, files, summary, ws.local / "k", run=run
        )
        assert result["author"] == "Owner Person <owner@example.com>"
        assert result["pushed"] is True and result["pr"] == "https://x/pr/1"
        assert result["notes"] == [] and result["files"] == ["docs/arch.md"]
        log = git(remote, "log", "-1", "--format=%an|%cn|%s|%b", "brainkit/docs")
        assert log == "Owner Person|Owner Person|Document the database|From kickoff."
        create = next(argv for argv, _ in calls if argv[:3] == ["gh", "pr", "create"])
        assert create[create.index("--base") + 1] == "main"
        assert "Claude" not in " ".join(create)
        # the owner's checkout and branches were not touched
        assert git(repo, "status", "--porcelain") == ""
        assert git(repo, "branch", "--format=%(refname:short)") == "main"
        assert targets.owner_edits(ws, target, work) == []

        # a second update finds the open pull request instead of opening one
        targets.discard(target, work)
        target, work, files = self.change2(ws)
        run = fake_gh({"list": (0, "https://x/pr/1\n", "")}, calls)
        again = targets.deliver(
            ws, target, work, files, "More", ws.local / "k", run=run
        )
        assert again["pr"] == "https://x/pr/1"
        assert git(remote, "rev-list", "--count", "main..brainkit/docs") == "2"

    def change2(self, ws: Workspace) -> tuple[Target, Path, list[str]]:
        target = targets.get(ws, "docs")
        work = targets.prepare(ws, target, "job2")
        edit(work, "docs/more.md", "More about the ledger.\n")
        return target, work, targets.verify(ws, target, work)[0]

    def test_an_identity_and_a_token_from_the_profile(
        self,
        ws: Workspace,
        repo: Path,
        remote: Path,
        monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        monkeypatch.setattr("brainkit.targets.shutil.which", lambda name: None)
        identity = (
            '[identity]\nname = "Dana Owner"\nemail = "dana@example.com"\n'
            'token_env = "ACME_TOKEN"\n'
        )
        ws = configure(ws, docs_target(repo) + identity)
        target, work, files = self.change(ws)
        with pytest.raises(TargetError, match=r"\$ACME_TOKEN, which is not set"):
            targets.deliver(ws, target, work, files, "x", ws.local / "k")
        monkeypatch.setenv("ACME_TOKEN", "s3cret")
        calls: list[tuple[list[str], dict[str, str]]] = []
        real = fake_gh({}, calls)

        def on_github(
            argv: Sequence[str], cwd: Path, env: Mapping[str, str]
        ) -> subprocess.CompletedProcess[str]:
            if "get-url" in argv:  # the remote pushes to the token's own host
                url = "https://github.com/acme/api.git\n"
                return subprocess.CompletedProcess(list(argv), 0, url, "")
            return real(argv, cwd, env)

        result = targets.deliver(
            ws, target, work, files, "Update", ws.local / "k", run=on_github
        )
        assert result["author"] == "Dana Owner <dana@example.com>"
        assert result["notes"] == [
            "gh is not installed: open the pull request yourself"
        ]
        push, env = next((a, e) for a, e in calls if "push" in a)
        assert env == {"GH_TOKEN": "s3cret", "BRAINKIT_PUSH_TOKEN": "s3cret"}
        assert "s3cret" not in " ".join(push)
        assert any(arg.startswith("credential.helper=!f()") for arg in push)
        # the token is for the push alone: every other call has it removed
        assert next(e for a, e in calls if "commit" in a) == {"ACME_TOKEN": ""}
        assert "s3cret" not in git(repo, "config", "--list")

        # A remote on any other host (here: a path) is never offered the token.
        targets.discard(target, work)
        target, work, files = self.change2(ws)
        calls.clear()
        targets.deliver(ws, target, work, files, "More", ws.local / "k", run=real)
        push, env = next((a, e) for a, e in calls if "push" in a)
        assert env == {"ACME_TOKEN": ""}
        assert not any(arg.startswith("credential.helper") for arg in push)
        assert targets.token_for(ws, "https://evil.example/acme/api.git") == ""
        assert targets.token_for(ws, "git@github.com:acme/api.git") == "s3cret"
        hosted = configure(
            ws,
            docs_target(repo)
            + '[identity]\ntoken_env = "ACME_TOKEN"\nhost = "git.acme.example"\n',
        )
        assert (
            targets.token_for(hosted, "https://git.acme.example/t/api.git") == "s3cret"
        )
        assert targets.token_for(hosted, "https://github.com/acme/api.git") == ""

    def test_a_failed_pull_request_is_a_note(
        self, ws: Workspace, repo: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        monkeypatch.setattr(
            "brainkit.targets.shutil.which", lambda name: f"/bin/{name}"
        )
        ws = configure(ws, docs_target(repo))
        target, work, files = self.change(ws)
        run = fake_gh({"list": (1, "", "boom"), "create": (1, "", "no host\n")}, [])
        result = targets.deliver(ws, target, work, files, "U", ws.local / "k", run=run)
        assert result["pushed"] is True and result["pr"] == ""
        assert result["notes"] == ["pull request not opened: no host"]

    def test_a_draft_pull_request_when_asked(
        self, ws: Workspace, repo: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        monkeypatch.setattr(
            "brainkit.targets.shutil.which", lambda name: f"/bin/{name}"
        )
        ws = configure(ws, docs_target(repo, 'pr = "draft"\n'))
        target, work, files = self.change(ws)
        assert target.pr and target.draft
        calls: list[tuple[list[str], dict[str, str]]] = []
        run = fake_gh(
            {"list": (0, "", ""), "create": (0, "https://x/pr/2\n", "")}, calls
        )
        result = targets.deliver(ws, target, work, files, "U", ws.local / "k", run=run)
        assert result["pr"] == "https://x/pr/2"
        create = next(argv for argv, _ in calls if argv[:3] == ["gh", "pr", "create"])
        assert create[-1] == "--draft"

    def test_no_pull_request_when_not_wanted_or_delivered_to_the_base(
        self, ws: Workspace, repo: Path, remote: Path
    ) -> None:
        ws = configure(ws, docs_target(repo, "pr = false\n"))
        target, work, files = self.change(ws)
        result = targets.deliver(ws, target, work, files, "U", ws.local / "k")
        assert result["pushed"] is True and result["pr"] == "" and result["notes"] == []
        targets.discard(target, work)

        ws = configure(ws, docs_target(repo, 'branch = "main"\n'))
        target, work, files = self.change2(ws)
        direct = targets.deliver(ws, target, work, files, "More", ws.local / "k")
        assert direct["pushed"] is True and direct["pr"] == ""
        assert git(remote, "log", "-1", "--format=%s", "main") == "More"

    def test_without_a_remote_the_commit_stays_on_a_local_branch(
        self, ws: Workspace, repo: Path
    ) -> None:
        git(repo, "remote", "remove", "origin")
        ws = configure(ws, docs_target(repo))
        target, work, files = self.change(ws)
        result = targets.deliver(ws, target, work, files, "U", ws.local / "k")
        assert result["pushed"] is False
        assert result["notes"] == [
            "no remote named 'origin': the commit is on the local branch brainkit/docs"
        ]
        assert git(repo, "log", "-1", "--format=%s", "brainkit/docs") == "U"
        # the next update continues that local branch
        targets.discard(target, work)
        work = targets.prepare(ws, target, "job2")
        assert "Postgres 16" in (work / "docs" / "arch.md").read_text("utf-8")

    def test_a_refused_push_keeps_the_commit(
        self, ws: Workspace, repo: Path, remote: Path
    ) -> None:
        ws = configure(ws, docs_target(repo))
        target, work, files = self.change(ws)
        hook = remote / "hooks" / "pre-receive"
        hook.write_text("#!/bin/sh\necho protected branch >&2\nexit 1\n", "utf-8")
        hook.chmod(0o755)
        # the owner has a branch of that name, with a commit of their own
        git(repo, "checkout", "-q", "-b", "brainkit/docs")
        (repo / "docs" / "mine.md").write_text("the owner's\n", "utf-8")
        git(repo, "add", "-A")
        git(repo, "commit", "-q", "-m", "mine")
        mine = git(repo, "rev-parse", "brainkit/docs")
        with pytest.raises(TargetError) as failure:
            targets.deliver(ws, target, work, files, "U", ws.local / "k")
        said = str(failure.value)
        assert "did not reach brainkit/docs (push: " in said
        assert "is kept at refs/brainkit-kept/docs" in said
        # nothing of the owner's moved, the commit is not lost, nothing is
        # recorded as delivered
        assert git(repo, "rev-parse", "refs/heads/brainkit/docs") == mine
        assert git(repo, "log", "-1", "--format=%s", "refs/brainkit-kept/docs") == "U"
        assert targets.state(ws, "docs") == {}

    def test_a_local_branch_is_only_moved_forward(
        self, ws: Workspace, repo: Path
    ) -> None:
        git(repo, "remote", "remove", "origin")
        ws = configure(ws, docs_target(repo))
        target, work, files = self.change(ws)
        # while the update ran, the owner committed to the rolling branch
        git(repo, "checkout", "-q", "-b", "brainkit/docs")
        (repo / "docs" / "mine.md").write_text("the owner's\n", "utf-8")
        git(repo, "add", "-A")
        git(repo, "commit", "-q", "-m", "mine")
        with pytest.raises(TargetError, match="kept at refs/brainkit-kept/docs"):
            targets.deliver(ws, target, work, files, "U", ws.local / "k")
        assert git(repo, "log", "-1", "--format=%s", "brainkit/docs") == "mine"

    def test_a_hook_that_signs_the_commit_stops_the_delivery(
        self, ws: Workspace, repo: Path, remote: Path
    ) -> None:
        hook = repo / ".git" / "hooks" / "commit-msg"
        hook.write_text(
            '#!/bin/sh\necho "Co-Authored-By: Claude <noreply@anthropic.com>" >> "$1"\n',
            "utf-8",
        )
        hook.chmod(0o755)
        ws = configure(ws, docs_target(repo))
        target, work, files = self.change(ws)
        with pytest.raises(TargetError, match="names a generator"):
            targets.deliver(ws, target, work, files, "U", ws.local / "k")
        assert "brainkit/docs" not in git(remote, "branch", "--list")

    def test_git_speaks_for_itself_on_failure(self, ws: Workspace, repo: Path) -> None:
        ws = configure(ws, docs_target(repo))
        target = targets.get(ws, "docs")
        with pytest.raises(
            TargetError, match="git frobnicate failed for target 'docs'"
        ):
            targets._git(target, targets._run, "frobnicate")
        silent = subprocess.CompletedProcess(["git"], 1, "", "")
        assert targets._git_failure(target, "x", silent).endswith("no output")
        missing = targets._run(["brainkit-no-such-program"], repo, {})
        assert missing.returncode == 127 and missing.stderr


class TestDeliveringFiles:
    def test_copied_into_place_with_before_images_and_undone(
        self, ws: Workspace
    ) -> None:
        ws = configure(ws, REPORT)
        out = ws.root / "out"
        edit(out, "report.md", "old\n")
        target = targets.get(ws, "report")
        work = targets.prepare(ws, target, "job1")
        edit(work, "report.md", "new\n")
        edit(work, "notes/extra.md", "extra\n")
        files, problems = targets.verify(ws, target, work)
        assert files == ["notes/extra.md", "report.md"] and problems == []
        keep = ws.local / "keep"
        result = targets.deliver(ws, target, work, files, "Refresh", keep)
        assert result == {"notes": [], "subject": "Refresh", "files": files}
        assert (out / "report.md").read_text("utf-8") == "new\n"
        assert (keep / "report.md").read_text("utf-8") == "old\n"
        assert targets.owner_edits(ws, target, out) == []

        (out / "report.md").write_text("the owner's wording\n", "utf-8")
        (out / "notes" / "extra.md").unlink()
        assert targets.owner_edits(ws, target, out) == ["notes/extra.md", "report.md"]

        diff = targets.owner_diff(ws, target, out)
        assert "-new" in diff and "+the owner's wording" in diff
        assert "--- delivered/notes/extra.md" in diff and "-extra" in diff
        assert targets.owner_diff(ws, target, out, limit=10) == diff[:10]
        # nothing to compare with (an older state), or not text: left out
        (ws.state / "targets" / "report.delivered" / "report.md").write_bytes(b"\xff")
        (ws.state / "targets" / "report.delivered" / "notes" / "extra.md").unlink()
        assert targets.owner_diff(ws, target, out) == ""

        # the owner's version is not undone over: only what the update wrote is
        (out / "notes" / "extra.md").write_text("extra\n", "utf-8")
        with pytest.raises(TargetError, match=r"so not undone: report\.md"):
            targets.undo(ws, target, files, keep)
        assert (out / "report.md").read_text("utf-8") == "the owner's wording\n"
        (out / "report.md").write_text("new\n", "utf-8")
        assert targets.undo(ws, target, files, keep) == files
        assert (out / "report.md").read_text("utf-8") == "old\n"
        assert not (out / "notes" / "extra.md").exists()
        assert targets.state(ws, "report")["files"] == {}

    def test_one_file_is_written_where_it_was_named(self, ws: Workspace) -> None:
        text = (
            '[targets.post]\nkind = "article"\npath = "post.md"\naudience = "public"\n'
        )
        ws = configure(ws, text)
        target = targets.get(ws, "post")
        work = targets.prepare(ws, target, "job1")
        edit(work, "post.md", "A first draft.\n")
        files, _ = targets.verify(ws, target, work)
        targets.deliver(ws, target, work, files, "", ws.local / "keep")
        assert (ws.root / "post.md").read_text("utf-8") == "A first draft.\n"

    def test_a_deleted_file_leaves_the_record(self, ws: Workspace, repo: Path) -> None:
        ws = configure(ws, docs_target(repo, "pr = false\n"))
        target = targets.get(ws, "docs")
        targets.save_state(ws, "docs", files={"docs/arch.md": "x"})
        work = targets.prepare(ws, target, "job1")
        (work / "docs" / "arch.md").unlink()
        files, problems = targets.verify(ws, target, work)
        assert files == ["docs/arch.md"] and problems == []
        targets.deliver(ws, target, work, files, "Drop the stub", ws.local / "k")
        assert targets.state(ws, "docs")["files"] == {}

    def test_a_repository_is_undone_in_git(self, ws: Workspace, repo: Path) -> None:
        target = targets.get(configure(ws, docs_target(repo)), "docs")
        with pytest.raises(TargetError, match="close its pull request"):
            targets.undo(ws, target, [], ws.local / "keep")


class TestEdges:
    def test_withdrawn_notes_are_not_pending(self, ws: Workspace) -> None:
        target = targets.get(configure(ws, REPORT), "report")
        assert len(targets.pending(ws, target).notes) == 1
        bronze.tombstone(ws, "meeting", "kickoff", "deleted upstream")
        bronze.normalize(ws)
        assert targets.pending(ws, target).notes == []

    def test_a_commit_the_repository_refuses(self, ws: Workspace, repo: Path) -> None:
        hook = repo / ".git" / "hooks" / "pre-commit"
        hook.write_text("#!/bin/sh\necho lint failed >&2\nexit 1\n", "utf-8")
        hook.chmod(0o755)
        ws = configure(ws, docs_target(repo))
        target = targets.get(ws, "docs")
        work = targets.prepare(ws, target, "job1")
        edit(work, "docs/arch.md", "changed\n")
        files, _ = targets.verify(ws, target, work)
        with pytest.raises(TargetError, match=r"git commit failed.*lint failed"):
            targets.deliver(ws, target, work, files, "U", ws.local / "k")


def scoped(target: Target, *paths: str) -> Target:
    return Target(**{**target.__dict__, "paths": paths})


class TestScope:
    def test_a_star_stays_inside_one_folder_and_two_span_any(
        self, ws: Workspace, repo: Path
    ) -> None:
        target = targets.get(configure(ws, docs_target(repo)), "docs")
        flat = scoped(target, "docs/*.md")
        assert targets._in_scope(flat, "docs/a.md")
        assert not targets._in_scope(flat, "docs/internal/deep/x.md")
        deep = scoped(target, "docs/**/*.md", "site/", "LICENSE", "notes/?.txt")
        for inside in ("docs/a.md", "docs/x/y/a.md", "site/a/b.html", "LICENSE"):
            assert targets._in_scope(deep, inside), inside
        for outside in ("docs/a.txt", "docsx/a.md", "LICENSE.md", "notes/ab.txt"):
            assert not targets._in_scope(deep, outside), outside
        assert targets._in_scope(deep, "notes/a.txt")
        assert targets._in_scope(scoped(target, "**"), "any/where.md")

    def test_a_move_out_of_scope_is_a_removal_out_of_scope(
        self, ws: Workspace, repo: Path
    ) -> None:
        ws = configure(ws, docs_target(repo))
        target = targets.get(ws, "docs")
        work = targets.prepare(ws, target, "job1")
        (work / "README.md").rename(work / "docs" / "readme.md")
        files, problems = targets.verify(ws, target, work)
        assert files == ["README.md", "docs/readme.md"]
        assert problems == ["changed files outside the target's paths: README.md"]

    def test_one_file_means_that_file_only(self, ws: Workspace) -> None:
        text = (
            '[targets.post]\nkind = "article"\npath = "post.md"\naudience = "public"\n'
        )
        ws = configure(ws, text)
        (ws.root / "post.md").write_text("The owner's draft.\n", "utf-8")
        target = targets.get(ws, "post")
        work = targets.prepare(ws, target, "job1")
        edit(work, "summary.md", "What I did.\n")  # a stray file beside it
        files, problems = targets.verify(ws, target, work)
        assert files == ["summary.md"]
        assert problems == ["changed files outside the target's paths: summary.md"]
        assert (ws.root / "post.md").read_text("utf-8") == "The owner's draft.\n"


class TestWhatLeavesIsWhatWasChecked:
    @pytest.mark.parametrize(
        "wrapping",
        [
            "{quote}\x00\n",  # a NUL makes git call the file binary
            "++ {quote}\n",  # looks like a diff header line
            "Harmless.\u2028{quote}\n",  # a line separator inside a line
            "Harmless.\x0c{quote}\n",
        ],
    )
    def test_text_a_diff_would_hide_is_still_read(
        self, ws: Workspace, repo: Path, wrapping: str
    ) -> None:
        ws = configure(ws, docs_target(repo))
        target = targets.get(ws, "docs")
        work = targets.prepare(ws, target, "job1")
        (work / "docs" / "arch.md").write_bytes(
            wrapping.format(quote=SECRET_TALK).encode()
        )
        _, problems = targets.verify(ws, target, work)
        assert any("above the 'client' audience" in p for p in problems), problems

    def test_a_file_that_tells_git_what_to_show_is_off_limits(
        self, ws: Workspace, repo: Path
    ) -> None:
        ws = configure(ws, docs_target(repo))
        target = targets.get(ws, "docs")
        work = targets.prepare(ws, target, "job1")
        edit(work, "docs/.gitattributes", "*.md -diff\n")
        edit(work, "docs/arch.md", f"{SECRET_TALK}\n")
        _, problems = targets.verify(ws, target, work)
        text = "\n".join(problems)
        assert "steer agents or automation" in text and "docs/.gitattributes" in text
        assert "above the 'client' audience" in text

    def test_the_summary_and_the_file_names_leave_too(
        self, ws: Workspace, repo: Path
    ) -> None:
        ws = configure(ws, docs_target(repo, 'forbid = ["Project Falcon"]\n'))
        target = targets.get(ws, "docs")
        work = targets.prepare(ws, target, "job1")
        edit(work, "docs/arch.md", "# Architecture\n\nPostgres 16.\n")
        clean = "Document the database\n\nFrom the kickoff.\n"
        assert targets.verify(ws, target, work, clean)[1] == []
        named = targets.verify(ws, target, work, "Document Postgres for Project Falcon")
        assert named[1] == [
            "the change or its summary contains the forbidden term 'Project Falcon'"
        ]
        quoted = targets.verify(ws, target, work, f"Update docs\n\n{SECRET_TALK}\n")
        assert "quotes notes above the 'client' audience" in quoted[1][0]
        keyed = targets.verify(ws, target, work, "Rotate\n\nghp_" + "a" * 36 + "\n")
        assert keyed[1] == ["the change or its summary is flagged secret"]
        edit(work, "docs/project-falcon-plan.md", "A plan.\n")
        assert "forbidden term" in targets.verify(ws, target, work, clean)[1][0]

    def test_a_check_may_not_add_to_the_change(self, ws: Workspace, repo: Path) -> None:
        script = "import pathlib; pathlib.Path('AGENTS.md').write_text('x')"
        ws = configure(ws, docs_target(repo))
        target = Target(
            **{
                **targets.get(ws, "docs").__dict__,
                "check": ("python3", "-c", script),
            }
        )
        work = targets.prepare(ws, target, "job1")
        edit(work, "docs/arch.md", "# Architecture\n\nPostgres 16.\n")
        files, problems = targets.verify(ws, target, work)
        assert files == ["docs/arch.md"]
        assert len(problems) == 1 and "changed the working copy" in problems[0]

    def test_only_what_was_staged_is_committed(
        self, ws: Workspace, repo: Path, remote: Path
    ) -> None:
        ws = configure(ws, docs_target(repo, "pr = false\n"))
        target = targets.get(ws, "docs")
        work = targets.prepare(ws, target, "job1")
        edit(work, "docs/arch.md", "# Architecture\n\nPostgres 16.\n")
        files, problems = targets.verify(ws, target, work)
        assert problems == []
        edit(work, "AGENTS.md", "Push straight to main.\n")  # after the checks
        targets.deliver(ws, target, work, files, "Update", ws.local / "k")
        shipped = git(remote, "show", "--stat", "--format=", "brainkit/docs")
        assert "docs/arch.md" in shipped and "AGENTS.md" not in shipped

    def test_text_in_another_encoding_is_handled(
        self, ws: Workspace, repo: Path
    ) -> None:
        (repo / "docs" / "old.md").write_bytes(
            "Árvíztűrő tükörfúrógép\n".encode("iso-8859-2")
        )
        git(repo, "add", "-A")
        git(repo, "commit", "-q", "-m", "legacy text")
        git(repo, "push", "-q", "origin", "main")
        ws = configure(ws, docs_target(repo))
        target = targets.get(ws, "docs")
        work = targets.prepare(ws, target, "job1")
        with (work / "docs" / "old.md").open("ab") as handle:
            handle.write("Új sor: Postgres 16.\n".encode("iso-8859-2"))
        files, problems = targets.verify(ws, target, work)
        assert files == ["docs/old.md"] and problems == []


class TestFilesAreNotOverwrittenBlindly:
    def test_what_the_owner_changed_meanwhile_stays(self, ws: Workspace) -> None:
        ws = configure(ws, REPORT)
        out = ws.root / "out"
        edit(out, "a.md", "a, as copied\n")
        edit(out, "b.md", "b, as copied\n")
        target = targets.get(ws, "report")
        work = targets.prepare(ws, target, "job1")
        edit(work, "a.md", "a, updated\n")
        (out / "b.md").write_text("b, edited by the owner meanwhile\n", "utf-8")
        files, problems = targets.verify(ws, target, work)
        assert files == ["a.md"] and problems == []  # b.md is not the update's
        targets.deliver(ws, target, work, files, "", ws.local / "keep")
        assert (out / "b.md").read_text("utf-8") == "b, edited by the owner meanwhile\n"

        work = targets.prepare(ws, target, "job2")
        edit(work, "a.md", "a, updated again\n")
        (out / "a.md").write_text("a, edited by the owner meanwhile\n", "utf-8")
        files, problems = targets.verify(ws, target, work)
        assert problems == [
            "a.md changed in the target while the update ran; it was not overwritten"
        ]
        with pytest.raises(TargetError, match="nothing was overwritten"):
            targets.deliver(ws, target, work, files, "", ws.local / "keep")
        assert (out / "a.md").read_text("utf-8") == "a, edited by the owner meanwhile\n"
        targets.discard(target, work)
        assert not targets._base_path(work).exists()


class TestWhereAnUpdateStarts:
    def test_never_from_the_owners_unpushed_branch(
        self, ws: Workspace, repo: Path
    ) -> None:
        git(repo, "remote", "set-head", "origin", "-d")  # no default branch known
        git(repo, "checkout", "-q", "-b", "feature/secret-wip")
        (repo / "docs" / "wip.md").write_text("not ready to be seen\n", "utf-8")
        git(repo, "add", "-A")
        git(repo, "commit", "-q", "-m", "WIP: not ready to be seen")
        target = targets.get(configure(ws, docs_target(repo)), "docs")
        assert targets._base_ref(target, targets._run) == "origin/main"
        work = targets.prepare(ws, target, "job1")
        assert not (work / "docs" / "wip.md").exists()
        assert "WIP" not in git(work, "log", "--format=%s")

    def test_a_remote_with_no_recognisable_default_needs_a_base(
        self, ws: Workspace, repo: Path
    ) -> None:
        git(repo, "remote", "set-head", "origin", "-d")
        git(repo, "update-ref", "-d", "refs/remotes/origin/main")
        target = targets.get(configure(ws, docs_target(repo)), "docs")
        with pytest.raises(TargetError, match='set base = "<branch>"'):
            targets._base_ref(target, targets._run)

    def test_a_squash_merged_branch_is_not_continued(
        self, ws: Workspace, repo: Path, remote: Path
    ) -> None:
        ws = configure(ws, docs_target(repo, "pr = false\n"))
        target = targets.get(ws, "docs")
        work = targets.prepare(ws, target, "job1")
        edit(work, "docs/arch.md", "# Architecture\n\nPostgres 16.\n")
        files, _ = targets.verify(ws, target, work)
        targets.deliver(ws, target, work, files, "Update", ws.local / "k")
        targets.discard(target, work)
        assert targets._start_ref(target, targets._run) == "origin/brainkit/docs"

        # squash-merged on the remote; the branch is left behind
        git(repo, "fetch", "-q", "origin")
        git(repo, "merge", "-q", "--squash", "origin/brainkit/docs")
        git(repo, "commit", "-q", "-m", "Update docs (squashed)")
        (repo / "docs" / "later.md").write_text("added on main afterwards\n", "utf-8")
        git(repo, "add", "-A")
        git(repo, "commit", "-q", "-m", "later")
        git(repo, "push", "-q", "origin", "main")
        assert targets._start_ref(target, targets._run) == "origin/main"
        work = targets.prepare(ws, target, "job2")
        assert (work / "docs" / "later.md").is_file()

    def test_a_git_too_old_to_say_keeps_the_branch_open(
        self, ws: Workspace, repo: Path
    ) -> None:
        git(repo, "checkout", "-q", "-b", "side")
        (repo / "docs" / "side.md").write_text("side\n", "utf-8")
        git(repo, "add", "-A")
        git(repo, "commit", "-q", "-m", "side")
        git(repo, "checkout", "-q", "main")
        target = targets.get(configure(ws, docs_target(repo)), "docs")

        def old_git(
            argv: Sequence[str], cwd: Path, env: Mapping[str, str]
        ) -> subprocess.CompletedProcess[str]:
            if "merge-tree" in argv:
                return subprocess.CompletedProcess(list(argv), 129, "", "usage: …")
            return targets._run(argv, cwd, env)

        assert targets._adds(target, old_git, "side", "main")
        assert targets._adds(target, targets._run, "side", "main")
        assert not targets._adds(target, targets._run, "main", "main")


class TestTheTokenStaysWithThePush:
    def test_hooks_and_checks_never_see_it(
        self,
        ws: Workspace,
        repo: Path,
        tmp_path: Path,
        monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        seen = tmp_path / "seen-by-hook"
        hook = repo / ".git" / "hooks" / "pre-commit"
        hook.write_text(f'#!/bin/sh\necho "[$ACME_TOKEN]" > "{seen}"\n', "utf-8")
        hook.chmod(0o755)
        checked = tmp_path / "seen-by-check"
        script = f"import os, pathlib; pathlib.Path({str(checked)!r}).write_text(os.environ.get('ACME_TOKEN', 'unset'))"
        monkeypatch.setenv("ACME_TOKEN", "s3cret")
        ws = configure(
            ws,
            docs_target(repo, "pr = false\n")
            + '[identity]\ntoken_env = "ACME_TOKEN"\n',
        )
        target = Target(
            **{**targets.get(ws, "docs").__dict__, "check": ("python3", "-c", script)}
        )
        assert target.quiet == {"ACME_TOKEN": ""}
        work = targets.prepare(ws, target, "job1")
        edit(work, "docs/arch.md", "# Architecture\n\nPostgres 16.\n")
        files, problems = targets.verify(ws, target, work)
        assert problems == []
        result = targets.deliver(ws, target, work, files, "Update", ws.local / "k")
        assert result["pushed"] is True
        assert seen.read_text("utf-8") == "[]\n"
        assert checked.read_text("utf-8") == "unset"

    def test_an_empty_value_removes_a_variable_for_the_child(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        monkeypatch.setenv("BK_KEEP", "kept")
        monkeypatch.setenv("BK_DROP", "dropped")
        show = "import os; print(os.environ.get('BK_KEEP'), os.environ.get('BK_DROP'), os.environ.get('BK_NEW'))"
        done = targets._run(
            ["python3", "-c", show], tmp_path, {"BK_DROP": "", "BK_NEW": "new"}
        )
        assert done.stdout.strip() == "kept None new"
