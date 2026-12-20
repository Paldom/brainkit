import os
import subprocess
from collections.abc import Iterator, Mapping, Sequence
from pathlib import Path

import pytest
from hypothesis import settings

from brainkit import targets
from brainkit import workspace as wsp
from brainkit.brain import set_read_ceiling
from brainkit.workspace import Workspace

# Run from a Git hook (pre-push), the tests inherit GIT_DIR, GIT_INDEX_FILE and
# the like, which point every `git` a test starts at the repository being
# pushed instead of the one the test made. Nothing here may touch that one.
for _name in [n for n in os.environ if n.startswith("GIT_")]:
    if _name not in ("GIT_ASKPASS", "GIT_EDITOR", "GIT_TERMINAL_PROMPT"):
        del os.environ[_name]

settings.register_profile("ci", max_examples=1000)
settings.register_profile("dev", max_examples=25)


def notes_in(directory: Path) -> list[Path]:
    """Concept documents in a level directory.

    ``index.md``/``log.md`` are OKF §3.1 reserved filenames — every level
    carries its own generated index — so a bare ``glob("*.md")`` would count
    the map as one of the territories.
    """
    return sorted(
        p for p in directory.glob("*.md") if p.name not in ("index.md", "log.md")
    )


@pytest.fixture(autouse=True)
def _isolated_machine(
    tmp_path_factory: pytest.TempPathFactory, monkeypatch: pytest.MonkeyPatch
) -> Iterator[None]:
    """No test may read or write the developer's own brainkit configuration."""
    monkeypatch.setenv(
        "BRAINKIT_CONFIG_DIR", str(tmp_path_factory.mktemp("brainkit-config"))
    )
    monkeypatch.setenv("BRAINKIT_MACHINE", "testbox")
    # (Nor the developer's own Codex sessions.)
    monkeypatch.setenv("CODEX_HOME", str(tmp_path_factory.mktemp("codex-home")))
    monkeypatch.delenv("BRAINKIT_WORKSPACE", raising=False)
    # (An agent harness running the tests names its own project here.)
    monkeypatch.delenv("CLAUDE_PROJECT_DIR", raising=False)
    monkeypatch.delenv("BRAINKIT_MAX_SENSITIVITY", raising=False)
    yield
    set_read_ceiling("")  # a ceiling is process-wide: never leak one into the next test


# --- targets: a real repository with a real remote -----------------------------

SECRET_TALK = (
    "Margin on the ledger contract is twenty two percent and must never be "
    "shared with the client team."
)


def git(cwd: Path, *args: str) -> str:
    done = subprocess.run(
        ["git", *args], cwd=cwd, capture_output=True, text=True, check=False
    )
    assert done.returncode == 0, done.stderr
    return done.stdout.strip()


@pytest.fixture
def plain_git(monkeypatch: pytest.MonkeyPatch) -> None:
    """No global Git configuration: hooks, signing and templates of the
    machine running the tests must not decide their outcome."""
    monkeypatch.setenv("GIT_CONFIG_GLOBAL", os.devnull)
    monkeypatch.setenv("GIT_CONFIG_NOSYSTEM", "1")


@pytest.fixture
def remote(tmp_path: Path, plain_git: None) -> Path:
    path = tmp_path / "remote.git"
    git(tmp_path, "init", "-q", "--bare", "-b", "main", str(path))
    return path


@pytest.fixture
def repo(tmp_path: Path, remote: Path) -> Path:
    path = tmp_path / "api"
    git(tmp_path, "clone", "-q", str(remote), str(path))
    git(path, "config", "user.name", "Owner Person")
    git(path, "config", "user.email", "owner@example.com")
    (path / "docs").mkdir()
    (path / "docs" / "arch.md").write_text("# Architecture\n\nTBD.\n", "utf-8")
    (path / "README.md").write_text("# api\n", "utf-8")
    git(path, "add", "-A")
    git(path, "commit", "-q", "-m", "init")
    git(path, "push", "-q", "origin", "main")
    git(path, "remote", "set-head", "origin", "main")
    return path


def configure(ws: Workspace, text: str) -> Workspace:
    (ws.local / "local.toml").write_text(text, encoding="utf-8")
    return wsp.load(ws.root)


def docs_target(repo: Path, extra: str = "") -> str:
    return (
        f'[repos.api]\npath = "{repo}"\n'
        '[targets.docs]\nkind = "repo docs"\nrepo = "api"\npaths = ["docs/**"]\n'
        f'audience = "client"\nbrief = "Keep  the\\narchitecture page current."\n{extra}'
    )


def fake_gh(
    replies: Mapping[str, tuple[int, str, str]],
    seen: list[tuple[list[str], dict[str, str]]],
) -> targets.Run:
    """Real git, canned ``gh``; records every call with its extra environment."""

    def run(
        argv: Sequence[str], cwd: Path, env: Mapping[str, str]
    ) -> subprocess.CompletedProcess[str]:
        seen.append((list(argv), dict(env)))
        if argv[0] == "gh":
            code, out, err = replies[argv[2]]
            return subprocess.CompletedProcess(list(argv), code, out, err)
        return targets._run(argv, cwd, env)

    return run
