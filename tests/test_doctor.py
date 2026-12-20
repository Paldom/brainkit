"""Doctor: every check's ok, warn and fail, with temp dirs and a fake ``run``."""

from __future__ import annotations

import json
import shutil
import subprocess
import sys
import time
from collections.abc import Mapping, Sequence
from pathlib import Path

import pytest

from brainkit import __version__, doctor, jobs
from brainkit import workspace as wsp
from brainkit.doctor import Check
from brainkit.workspace import Workspace

SSH = ["ssh", "-o", "BatchMode=yes", "-o", "ConnectTimeout=5"]
REMOTE = {"sync": {"writer": "hub", "peer": "me@hub:brains/ws"}}


@pytest.fixture(autouse=True)
def _no_real_claude(monkeypatch: pytest.MonkeyPatch) -> None:
    """Claude Code's settings come from ``home`` (a temp dir), never from here."""
    monkeypatch.delenv("CLAUDE_CONFIG_DIR", raising=False)


@pytest.fixture
def ws(tmp_path: Path) -> Workspace:
    return wsp.init(tmp_path / "ws")[0]


@pytest.fixture
def mirror(tmp_path: Path) -> Workspace:
    return wsp.init(tmp_path / "mirror", overrides=REMOTE)[0]


@pytest.fixture
def tools(monkeypatch: pytest.MonkeyPatch) -> set[str]:
    """The programs on PATH; a test removes names to make them missing."""
    present = {"rsync", "ssh", "git", "claude", "pdftotext", "pandoc"}
    monkeypatch.setattr(
        "brainkit.doctor.shutil.which",
        lambda name: f"/usr/bin/{name}" if name in present else None,
    )
    return present


def _configure(ws: Workspace, text: str) -> Workspace:
    (ws.local / "local.toml").write_text(text, encoding="utf-8")
    return wsp.load(ws.root)


def _replies(
    table: Mapping[str, tuple[int, str, str]], calls: list[list[str]] | None = None
) -> doctor.Run:
    """A fake ``run``. The first key found in the command line decides the
    (exit status, stdout, stderr); any other command succeeds silently."""

    def run(argv: Sequence[str]) -> subprocess.CompletedProcess[str]:
        if calls is not None:
            calls.append(list(argv))
        for key, (code, out, err) in table.items():
            if key in " ".join(argv):
                return subprocess.CompletedProcess(argv, code, out, err)
        return subprocess.CompletedProcess(argv, 0, "", "")

    return run


def _absent(argv: Sequence[str]) -> subprocess.CompletedProcess[str]:
    raise FileNotFoundError(2, "No such file or directory", argv[0])


def _no_run(argv: Sequence[str]) -> subprocess.CompletedProcess[str]:
    raise AssertionError(f"nothing may be run here: {argv}")


def _statuses(checks: Sequence[Check]) -> list[str]:
    return [item.status for item in checks]


# --- the machine ---------------------------------------------------------------


def test_python_must_be_3_11() -> None:
    assert doctor.check_python().status == "ok"
    assert doctor.check_python((3, 12, 1)) == Check("python", "ok", "3.12.1")
    old = doctor.check_python((3, 10, 14))
    assert (old.status, old.detail) == ("fail", "3.10.14: brainkit needs 3.11 or newer")


def test_brainkit_reports_its_version() -> None:
    assert doctor.check_brainkit() == Check("brainkit", "info", __version__)


def test_machine_warns_when_the_name_is_only_the_hostname(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    config = wsp.config_dir() / "config.toml"
    named = doctor.check_machine()
    assert named.status == "ok"
    assert named.detail == f"testbox (configuration in {config.parent})"

    monkeypatch.delenv("BRAINKIT_MACHINE")
    monkeypatch.setattr("brainkit.workspace.socket.gethostname", lambda: "MacBook.lan")
    guessed = doctor.check_machine()
    assert guessed.status == "warn"
    assert guessed.detail.startswith("macbook (")
    assert guessed.fix == f"set [machine] name in {config}"

    config.write_text('[machine]\nname = "Mini"\n', encoding="utf-8")
    assert doctor.check_machine().status == "ok"
    assert doctor.check_machine().detail.startswith("mini (")
    config.write_text('machine = "mini"\n', encoding="utf-8")  # not a table
    assert doctor.check_machine().status == "warn"

    config.write_text("[machine\n", encoding="utf-8")
    broken = doctor.check_machine()
    assert broken.status == "fail"
    assert "not valid TOML" in broken.detail
    assert broken.fix == f"correct or remove {config}"


def test_workspace_lists_every_configuration_problem(ws: Workspace) -> None:
    # Outside any workspace it names the ones this machine knows.
    assert doctor.check_workspace(None) == [
        Check("workspace", "info", "no workspace here (run `brainkit setup`)"),
        Check("workspace", "info", f"known here: {ws.name} at {ws.root}"),
    ]
    assert doctor.check_workspace(ws) == [Check("workspace", "ok", str(ws.root))]
    ws = _configure(ws, '[git]\nmode = "push"\nauto_commit = "always"\n')
    root, *problems = doctor.check_workspace(ws)
    assert root == Check("workspace", "info", str(ws.root))
    assert _statuses(problems) == ["fail", "fail"]
    assert problems[0].detail.startswith("[git] mode = 'push'")
    assert problems[1].detail.startswith("[git] auto_commit")
    assert "brainkit.toml" in problems[0].fix


def test_role_fails_a_mirror_with_no_peer(ws: Workspace, mirror: Workspace) -> None:
    assert doctor.check_role(ws) == Check("role", "ok", "writer")
    assert doctor.check_role(mirror) == Check("role", "ok", "mirror of hub")
    lonely = _configure(mirror, '[sync]\npeer = ""\n')
    check = doctor.check_role(lonely)
    assert (check.status, check.detail) == (
        "fail",
        "mirror of hub, with no peer to sync with",
    )
    assert "[sync] peer" in check.fix


# --- programs ------------------------------------------------------------------


def test_programs_are_only_facts_when_nothing_needs_them(
    ws: Workspace, tools: set[str]
) -> None:
    tools.discard("rsync")
    assert doctor.check_programs(ws) == [
        Check("rsync", "info", "not installed (not needed here)"),
        Check("ssh", "info", "/usr/bin/ssh (not needed here)"),
        Check("git", "info", "/usr/bin/git (not needed here)"),
    ]


def test_programs_a_configured_workspace_needs_must_be_there(
    mirror: Workspace, tools: set[str]
) -> None:
    mirror = _configure(mirror, '[git]\nmode = "local"\n')
    assert doctor.check_programs(mirror) == [
        Check("rsync", "ok", "/usr/bin/rsync"),
        Check("ssh", "ok", "/usr/bin/ssh"),
        Check("git", "ok", "/usr/bin/git"),
    ]
    tools.clear()
    assert doctor.check_programs(mirror) == [
        Check("rsync", "fail", "not on PATH, and [sync] peer is set", "install rsync"),
        Check(
            "ssh",
            "fail",
            "not on PATH, and the sync peer is another host",
            "install ssh",
        ),
        Check("git", "fail", 'not on PATH, and [git] mode is not "off"', "install git"),
    ]


def test_ssh_is_not_needed_for_a_peer_on_this_machine(
    mirror: Workspace, tools: set[str], tmp_path: Path
) -> None:
    tools.clear()
    local = _configure(mirror, f'[sync]\npeer = "{tmp_path}/hub:copy"\n')
    assert _statuses(doctor.check_programs(local)) == ["fail", "info", "info"]


# --- the peer ------------------------------------------------------------------


def test_peer_is_not_checked_when_there_is_none(ws: Workspace) -> None:
    assert doctor.check_peer(ws, _no_run, deep=True) == []


def test_peer_on_this_machine_is_a_directory(mirror: Workspace, tmp_path: Path) -> None:
    here = _configure(mirror, f'[sync]\npeer = "{tmp_path}"\n')
    assert doctor.check_peer(here, _no_run, deep=True) == [
        Check("peer", "ok", f"{tmp_path} is there")
    ]
    gone = _configure(mirror, f'[sync]\npeer = "{tmp_path}/unplugged"\n')
    assert doctor.check_peer(gone, _no_run) == [
        Check("peer", "warn", f"{tmp_path}/unplugged is not a directory (not mounted?)")
    ]


def test_peer_that_answers_is_ok(mirror: Workspace) -> None:
    calls: list[list[str]] = []
    assert doctor.check_peer(mirror, _replies({}, calls)) == [
        Check("peer", "ok", "me@hub answers")
    ]
    assert calls == [[*SSH, "me@hub", "true"]]


def test_peer_that_does_not_answer_is_a_warning(mirror: Workspace) -> None:
    timeout = "ssh: connect to host hub port 22: Operation timed out\nmore\n"
    offline = _replies({"true": (255, "", timeout)})
    assert doctor.check_peer(mirror, offline, deep=True) == [
        Check(
            "peer",
            "warn",
            "me@hub is unreachable: "
            "ssh: connect to host hub port 22: Operation timed out",
        )
    ]
    quiet = doctor.check_peer(mirror, _replies({"true": (1, "", "")}))
    assert quiet == [Check("peer", "warn", "me@hub is unreachable: exit status 1")]
    no_ssh = doctor.check_peer(mirror, _absent)
    assert no_ssh == [
        Check("peer", "warn", "me@hub is unreachable: the program could not be run")
    ]


def test_peer_that_sync_would_refuse_is_never_passed_to_ssh(
    mirror: Workspace, tools: set[str]
) -> None:
    for bad in ("-oProxyCommand=touch pwned:x", ":brains/ws", "hub:", "brains/ws"):
        hostile = _configure(mirror, f'[sync]\npeer = "{bad}"\n')
        (check,) = doctor.check_peer(hostile, _no_run, deep=True)
        assert check.status == "fail"
        assert check.detail == (
            f"[sync] peer = {bad!r}: expected [user@]host:path or an absolute path"
        )
        assert doctor.check_programs(hostile)[1].status == "info"  # ssh: unknown


def test_deep_compares_the_peers_version(mirror: Workspace) -> None:
    def version(reply: tuple[int, str, str], ws: Workspace = mirror) -> Check:
        return doctor.check_peer(ws, _replies({"--version": reply}), deep=True)[1]

    same = version((0, f"brainkit {__version__}\n", ""))
    assert same == Check("peer", "ok", f"me@hub runs brainkit {__version__} too")
    other = version((0, "brainkit 0.0.1\n", ""))
    assert other.status == "warn"
    assert other.detail == (
        f"me@hub runs brainkit 0.0.1; this machine runs {__version__}"
    )
    assert version((0, "", "")).detail.startswith("me@hub runs an unknown version")
    absent = version((127, "", "zsh:1: command not found: brainkit\n"))
    assert absent.status == "fail"
    assert absent.detail == "`brainkit` is not installed on me@hub"
    broken = version((1, "", "Traceback (most recent call last):\n"))
    assert broken.status == "warn"
    assert broken.detail == (
        "`brainkit --version` on me@hub: Traceback (most recent call last):"
    )
    unbalanced = _configure(mirror, '[sync]\nremote_command = "brainkit \'oops"\n')
    bad = version((0, "", ""), unbalanced)
    assert bad.status == "fail"
    assert bad.detail.startswith("[sync] remote_command:")


def test_deep_asks_the_configured_remote_command(mirror: Workspace) -> None:
    custom = _configure(mirror, '[sync]\nremote_command = "uvx --from x brainkit"\n')
    calls: list[list[str]] = []
    now = str(int(time.time()))
    run = _replies({"--version": (0, __version__, ""), "date": (0, now, "")}, calls)
    assert _statuses(doctor.check_peer(custom, run, deep=True)) == ["ok", "ok", "ok"]
    assert calls == [
        [*SSH, "me@hub", "true"],
        [*SSH, "me@hub", "uvx --from x brainkit --version"],
        [*SSH, "me@hub", "date +%s"],
    ]


def test_deep_compares_the_clocks(mirror: Workspace) -> None:
    def clock(stdout: str, code: int = 0) -> Check:
        run = _replies({"date": (code, stdout, "")})
        return doctor.check_peer(mirror, run, deep=True)[2]

    now = int(time.time())
    assert clock(f"{now + 60}\n") == Check(
        "peer", "ok", "the clocks agree (within 120 s)"
    )
    ahead = clock(f"{now + 600}\n")
    assert ahead.status == "warn"
    assert "s ahead of this machine's" in ahead.detail
    behind = clock(f"{now - 600}\n")
    assert behind.status == "warn"
    assert "s behind this machine's" in behind.detail
    assert clock("Mon Nov 30 12:00:00 CET 2026\n").detail == (
        "could not read the clock on me@hub"
    )
    assert clock("", code=1).status == "warn"


def test_deep_survives_ssh_vanishing_between_probes(mirror: Workspace) -> None:
    def flaky(argv: Sequence[str]) -> subprocess.CompletedProcess[str]:
        if argv[-1] == "true":
            return subprocess.CompletedProcess(argv, 0, "", "")
        raise OSError("ssh went away")

    checks = doctor.check_peer(mirror, flaky, deep=True)
    assert _statuses(checks) == ["ok", "warn", "warn"]
    assert checks[1].detail.endswith("the program could not be run")


# --- git -----------------------------------------------------------------------


def _git(ws: Workspace, **replies: tuple[int, str, str]) -> doctor.Run:
    """git that says the workspace is its own repository unless told otherwise."""
    table = {"show-toplevel": (0, f"{ws.root}\n", ""), **replies}
    return _replies({key.replace("_", "-"): reply for key, reply in table.items()})


def test_git_policy_is_not_checked_when_git_is_off(ws: Workspace) -> None:
    assert doctor.check_git_policy(ws, _no_run) == []


def test_git_policy_wants_the_workspace_to_be_its_own_repository(
    ws: Workspace, tmp_path: Path
) -> None:
    ws = _configure(ws, '[git]\nmode = "local"\n')
    calls: list[list[str]] = []
    own = _replies({"show-toplevel": (0, f"{ws.root}\n", "")}, calls)
    assert doctor.check_git_policy(ws, own) == [
        Check("git-policy", "ok", "the workspace is its own repository")
    ]
    assert calls == [["git", "-C", str(ws.root), "rev-parse", "--show-toplevel"]]

    none = _git(ws, show_toplevel=(128, "", "fatal: not a git repository\n"))
    assert doctor.check_git_policy(ws, none) == [
        Check("git-policy", "info", "no repository yet; a commit makes one")
    ]
    (inside,) = doctor.check_git_policy(
        ws, _git(ws, show_toplevel=(0, f"{tmp_path}\n", ""))
    )
    assert inside.status == "warn"
    assert inside.detail == (
        f"the workspace is inside another repository ({tmp_path}); "
        'commit there yourself or set [git] mode = "off"'
    )
    assert doctor.check_git_policy(ws, _absent) == [
        Check("git-policy", "warn", "git could not be run")
    ]


def test_git_policy_remote_must_exist_and_match_the_profile(ws: Workspace) -> None:
    ws = _configure(ws, '[git]\nmode = "remote"\nremote = "backup"\n')
    there = _git(ws, remote=(0, "origin\nbackup\n", ""))
    assert doctor.check_git_policy(ws, there)[1] == Check(
        "git-policy", "ok", "remote 'backup' exists"
    )
    missing = doctor.check_git_policy(ws, _git(ws, remote=(0, "origin\n", "")))[1]
    assert missing.status == "fail"
    assert missing.detail == "remote 'backup' does not exist (brainkit never adds one)"
    assert missing.fix == f"git -C {ws.root} remote add backup <url>"

    url = "git@example.com:me/brain.git"
    ws = _configure(ws, f'[git]\nmode = "remote"\nurl = "{url}"\n')
    same = _git(ws, get_url=(0, f"{url}\n", ""), remote=(0, "origin\n", ""))
    assert doctor.check_git_policy(ws, same) == [
        Check("git-policy", "ok", "the workspace is its own repository"),
        Check("git-policy", "ok", f"remote 'origin' is {url}"),
    ]
    moved = _git(
        ws, get_url=(0, "git@evil.example:x.git\n", ""), remote=(0, "origin", "")
    )
    differs = doctor.check_git_policy(ws, moved)[1]
    assert differs.status == "fail"
    assert differs.detail == (
        f"remote 'origin' is git@evil.example:x.git, but the profile says {url}"
    )
    assert "remote set-url origin" in differs.fix


def test_git_policy_remote_without_a_repository_or_without_git(ws: Workspace) -> None:
    ws = _configure(ws, '[git]\nmode = "remote"\nurl = "u"\n')
    bare = _git(ws, show_toplevel=(128, "", "fatal"), remote=(128, "", "fatal"))
    assert _statuses(doctor.check_git_policy(ws, bare)) == ["info", "fail"]

    def half(argv: Sequence[str]) -> subprocess.CompletedProcess[str]:
        if "get-url" in argv:
            raise OSError("git went away")
        out = f"{ws.root}\n" if "rev-parse" in argv else "origin\n"
        return subprocess.CompletedProcess(argv, 0, out, "")

    unreadable = doctor.check_git_policy(ws, half)[1]
    assert unreadable.status == "fail"
    assert unreadable.detail.startswith("remote 'origin' is unreadable")

    def no_remote(argv: Sequence[str]) -> subprocess.CompletedProcess[str]:
        if "remote" in argv:
            raise OSError("git went away")
        return subprocess.CompletedProcess(argv, 0, f"{ws.root}\n", "")

    assert _statuses(doctor.check_git_policy(ws, no_remote)) == ["ok", "fail"]


# --- agent, converters, Claude Code ----------------------------------------------


def test_agent_is_checked_only_when_an_agent_job_runs_here(
    ws: Workspace, mirror: Workspace, tools: set[str]
) -> None:
    tools.discard("claude")
    assert doctor.check_agent(ws) == []  # agent jobs are off by default
    enabled = "[jobs.research]\nenabled = true\n[jobs.pull]\nenabled = true\n"
    assert doctor.check_agent(_configure(mirror, enabled)) == []  # writer-only jobs
    ws = _configure(ws, enabled)
    (missing,) = doctor.check_agent(ws)
    assert missing.status == "fail"
    assert missing.detail == "claude is not on PATH; pull, research cannot run"
    tools.add("claude")
    assert doctor.check_agent(ws) == [
        Check("agent", "ok", "/usr/bin/claude (runs pull, research)")
    ]
    ws = _configure(ws, enabled + "[agent]\ncommand = []\n")
    (empty,) = doctor.check_agent(ws)
    assert empty.status == "fail"
    assert empty.detail.startswith("the agent command is not on PATH")


def test_converters_warn_when_missing(tools: set[str]) -> None:
    assert doctor.check_converters() == [
        Check("converters", "ok", "/usr/bin/pdftotext"),
        Check("converters", "ok", "/usr/bin/pandoc"),
    ]
    tools.discard("pdftotext")
    tools.discard("pandoc")
    pdf, office = doctor.check_converters()
    assert (pdf.status, pdf.fix) == ("warn", "install poppler")
    assert pdf.detail == "pdftotext is not installed: captured PDFs stay unconverted"
    assert (office.status, office.fix) == ("warn", "install pandoc")
    assert "Word" in office.detail


def _settings(home: Path, content: object) -> Path:
    path = home / ".claude" / "settings.json"
    path.parent.mkdir(parents=True, exist_ok=True)
    text = content if isinstance(content, str) else json.dumps(content)
    path.write_text(text, encoding="utf-8")
    return path


HOOKS = {
    "SessionEnd": [
        {"hooks": [{"type": "command", "command": "brainkit session capture"}]}
    ]
}


def test_claude_code_without_readable_settings_is_only_a_fact(
    ws: Workspace, tmp_path: Path
) -> None:
    path = tmp_path / ".claude" / "settings.json"
    expected = [Check("claude-code", "info", f"no readable settings at {path}")]
    assert doctor.check_claude_code(ws, tmp_path) == expected
    for unreadable in ("{not json", "[1, 2]", '"text"'):
        _settings(tmp_path, unreadable)
        assert doctor.check_claude_code(ws, tmp_path) == expected


def test_claude_code_capture_needs_a_hook_or_the_plugin(
    ws: Workspace, tmp_path: Path
) -> None:
    path = _settings(tmp_path, {"hooks": HOOKS})
    wired = [Check("claude-code", "ok", f"session capture is set up in {path}")]
    assert doctor.check_claude_code(ws, tmp_path) == wired
    _settings(tmp_path, {"enabledPlugins": {"brainkit@paldom": True}})
    assert doctor.check_claude_code(ws, tmp_path) == wired

    for unwired in (
        {},
        {"hooks": {"Stop": [{"hooks": [{"type": "command", "command": "say hi"}]}]}},
        {"enabledPlugins": {"brainkit@paldom": False, "other@x": True}},
        {"enabledPlugins": ["brainkit"]},
    ):
        _settings(tmp_path, unwired)
        (check,) = doctor.check_claude_code(ws, tmp_path)
        assert check.status == "warn"
        assert check.detail.startswith("[sessions] capture is on, but")
        assert check.fix == (
            "install the brainkit plugin or run `brainkit session hooks`"
        )

    off = _configure(ws, "[sessions]\ncapture = false\n")
    assert doctor.check_claude_code(off, tmp_path) == [
        Check("claude-code", "info", "[sessions] capture is off")
    ]


def test_claude_code_warns_when_transcripts_are_deleted_early(
    ws: Workspace, tmp_path: Path
) -> None:
    path = _settings(tmp_path, {"cleanupPeriodDays": 7, "hooks": HOOKS})
    early, capture = doctor.check_claude_code(ws, tmp_path)
    assert early.status == "warn"
    assert early.detail == "cleanupPeriodDays = 7: transcripts are deleted that soon"
    assert early.fix == f"set cleanupPeriodDays to 30 or more in {path}"
    assert capture.status == "ok"
    for fine in (30, 365, True, "7"):
        _settings(tmp_path, {"cleanupPeriodDays": fine, "hooks": HOOKS})
        assert _statuses(doctor.check_claude_code(ws, tmp_path)) == ["ok"]


def test_claude_code_follows_claude_config_dir(
    ws: Workspace, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    elsewhere = tmp_path / "elsewhere"
    elsewhere.mkdir()
    (elsewhere / "settings.json").write_text(
        json.dumps({"hooks": HOOKS}), encoding="utf-8"
    )
    monkeypatch.setenv("CLAUDE_CONFIG_DIR", str(elsewhere))
    assert _statuses(doctor.check_claude_code(ws, tmp_path / "home")) == ["ok"]


# --- repos, scheduler, jobs, disk, attention -------------------------------------


def test_repos_must_exist_where_they_are_mapped(ws: Workspace, tmp_path: Path) -> None:
    assert doctor.check_repos(ws) == []
    api = tmp_path / "api"
    api.mkdir()
    ws = _configure(
        ws,
        f'[repos.api]\npath = "{api}"\n'
        f'[repos.web]\npath = "{tmp_path}/web"\n'
        '[repos.docs]\nurl = "git@example.com:docs.git"\n',
    )
    here, gone, unmapped = doctor.check_repos(ws)
    assert here == Check("repos", "ok", f"api: {api}")
    assert (gone.status, gone.detail) == ("warn", f"web: {tmp_path}/web does not exist")
    assert (unmapped.status, unmapped.detail) == ("info", "docs: not mapped here")
    assert "[repos.docs] path" in unmapped.fix


def test_scheduler_warns_when_the_timer_is_not_installed(
    ws: Workspace, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(jobs, "default_system", lambda: "launchd")
    plist = jobs.plist_path(tmp_path)
    missing = doctor.check_scheduler(ws, tmp_path)
    assert (missing.status, missing.fix) == ("warn", "brainkit jobs install")
    assert missing.detail == f"launchd: {plist} is missing, so no job runs on its own"
    jobs.install(system="launchd", home=tmp_path, load=False)
    assert doctor.check_scheduler(ws, tmp_path) == Check(
        "scheduler", "ok", f"launchd: {plist}"
    )

    monkeypatch.setattr(jobs, "default_system", lambda: "systemd")
    assert doctor.check_scheduler(ws, tmp_path).status == "warn"
    jobs.install(system="systemd", home=tmp_path, load=False)
    timer = jobs.unit_paths(tmp_path)[1]
    assert doctor.check_scheduler(ws, tmp_path) == Check(
        "scheduler", "ok", f"systemd: {timer}"
    )

    monkeypatch.setattr(jobs, "default_system", lambda: "cron")
    cron = doctor.check_scheduler(ws, tmp_path)
    assert (cron.status, cron.fix) == ("info", "brainkit jobs install")
    assert "crontab -l" in cron.detail


def test_scheduler_is_not_missed_when_no_job_is_enabled(
    ws: Workspace, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(jobs, "default_system", lambda: "launchd")
    off = "".join(
        f"[jobs.{name}]\nenabled = false\n"
        for name in ("sync", "sessions", "links", "normalize", "doctor")
    )
    assert doctor.check_scheduler(_configure(ws, off), tmp_path) == Check(
        "scheduler", "info", "not installed; no job is enabled here"
    )


def _job_state(ws: Workspace, **entries: dict[str, object]) -> None:
    ws.state.mkdir(parents=True, exist_ok=True)
    path = ws.state / jobs.STATE_FILENAME
    path.write_text(json.dumps(entries), encoding="utf-8")


def test_jobs_fail_after_three_failures_in_a_row(ws: Workspace) -> None:
    quiet = [Check("jobs", "ok", "no job keeps failing")]
    assert doctor.check_jobs(ws) == quiet  # nothing has run yet
    _job_state(
        ws,
        sync={"failures": 2, "message": "rsync: connection reset"},
        normalize={"failures": 0, "status": "ok"},
    )
    assert doctor.check_jobs(ws) == quiet
    _job_state(
        ws,
        sync={"failures": 3, "message": "rsync: connection reset"},
        sessions={"failures": 7, "message": "disk full"},
        pull={"failures": 9, "message": "disabled, so not a finding"},
        doctor={"failures": 9, "message": "jobs: sync failed 3 times in a row"},
        removed={"failures": 9, "message": "no longer configured"},
    )
    assert doctor.check_jobs(ws) == [
        Check(
            "jobs",
            "fail",
            "sync failed 3 times in a row: rsync: connection reset",
            "brainkit jobs run sync",
        ),
        Check(
            "jobs",
            "fail",
            "sessions failed 7 times in a row: disk full",
            "brainkit jobs run sessions",
        ),
    ]


def test_disk_warns_below_one_gib(
    ws: Workspace, monkeypatch: pytest.MonkeyPatch
) -> None:
    assert doctor.check_disk(ws).status in ("ok", "warn")  # the real disk
    usage = type(shutil.disk_usage(ws.root))

    def free(amount: int) -> Check:
        monkeypatch.setattr(
            "brainkit.doctor.shutil.disk_usage",
            lambda path: usage(100 * doctor.GIB, 0, amount),
        )
        return doctor.check_disk(ws)

    assert free(5 * doctor.GIB) == Check("disk", "ok", f"5.0 GiB free at {ws.root}")
    low = free(doctor.GIB // 2)
    assert (low.status, low.detail) == ("warn", f"0.5 GiB free at {ws.root}")


def test_attention_names_what_was_set_aside(ws: Workspace) -> None:
    nothing = [Check("attention", "ok", "nothing is waiting for you")]
    assert doctor.check_attention(ws) == nothing
    quarantine, conflicts = ws.state / "quarantine", ws.local / "conflicts"
    quarantine.mkdir(parents=True)
    conflicts.mkdir(parents=True)
    assert doctor.check_attention(ws) == nothing  # empty directories
    (quarantine / "2026-11-30-a.pdf").write_text("x", encoding="utf-8")
    (first,) = doctor.check_attention(ws)
    assert first.status == "warn"
    assert first.detail == f"{quarantine} holds captures that could not be admitted"
    (conflicts / "2026-11-30T12-00-00").mkdir()
    second = doctor.check_attention(ws)[1]
    assert second.detail == f"{conflicts} holds local edits that sync set aside"


# --- check ---------------------------------------------------------------------


def test_check_stops_after_the_machine_when_there_is_no_workspace() -> None:
    checks = doctor.check(None, run=_no_run)
    assert [item.name for item in checks] == [
        "python",
        "brainkit",
        "machine",
        "workspace",
    ]
    assert checks[-1].status == "info"
    assert not doctor.failed(checks)


def test_check_runs_everything_in_order(
    ws: Workspace, tools: set[str], tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(jobs, "default_system", lambda: "launchd")
    home = tmp_path / "home"
    _settings(home, {"hooks": HOOKS})
    jobs.install(system="launchd", home=home, load=False)
    checks = doctor.check(ws, run=_no_run, home=home)
    assert [item.name for item in checks] == [
        "python",
        "brainkit",
        "machine",
        "workspace",
        "role",
        "rsync",
        "ssh",
        "git",
        "research",
        "converters",
        "converters",
        "claude-code",
        "scheduler",
        "jobs",
        "disk",
        "attention",
    ]
    # (The disk is the real one, and may be nearly full.)
    assert {item.status for item in checks if item.name != "disk"} <= {"ok", "info"}
    assert not doctor.failed(checks)


def test_check_includes_the_conditional_checks(
    mirror: Workspace, tools: set[str], tmp_path: Path
) -> None:
    api = tmp_path / "api"
    api.mkdir()
    mirror = _configure(
        mirror,
        '[git]\nmode = "remote"\n'
        '[jobs.nightly]\nrun = "research"\nat = "03:00"\non = "testbox"\n'
        f'[repos.api]\npath = "{api}"\n',
    )
    now = str(int(time.time()))
    run = _replies(
        {
            "show-toplevel": (0, f"{mirror.root}\n", ""),
            "remote": (0, "origin\n", ""),
            "--version": (0, f"brainkit {__version__}\n", ""),
            "date": (0, now, ""),
        }
    )
    names = [
        item.name for item in doctor.check(mirror, run=run, deep=True, home=tmp_path)
    ]
    assert names.count("peer") == 3
    assert names.count("git-policy") == 2
    assert names.index("git") < names.index("peer") < names.index("git-policy")
    assert names.index("git-policy") < names.index("agent") < names.index("converters")
    assert names.index("claude-code") < names.index("repos") < names.index("scheduler")
    shallow = doctor.check(mirror, run=run, home=tmp_path)
    assert [item.name for item in shallow].count("peer") == 1


def test_check_never_raises_when_every_program_is_missing(
    mirror: Workspace, tools: set[str], tmp_path: Path
) -> None:
    tools.clear()
    mirror = _configure(
        mirror, '[git]\nmode = "remote"\n[jobs.research]\nenabled = true\non = "all"\n'
    )
    checks = doctor.check(mirror, run=_absent, deep=True, home=tmp_path)
    failing = {item.name for item in checks if item.status == "fail"}
    assert failing == {"rsync", "ssh", "git", "agent"}
    assert doctor.failed(checks)
    by_name = {item.name: item for item in checks}
    assert by_name["peer"].status == "warn"
    assert by_name["git-policy"].status == "warn"


def test_check_defaults_to_the_users_home(
    ws: Workspace, tools: set[str], tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("HOME", str(tmp_path))
    path = _settings(tmp_path, {"hooks": HOOKS})
    checks = doctor.check(ws, run=_no_run)
    assert Check("claude-code", "ok", f"session capture is set up in {path}") in checks


def test_the_default_run_captures_text() -> None:
    done = doctor._run([sys.executable, "-c", "print('ok')"])
    assert (done.returncode, done.stdout) == (0, "ok\n")


def test_targets_are_checked_for_what_an_update_needs(
    ws: Workspace, tmp_path: Path, tools: set[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    assert doctor.check_targets(ws) == []
    checkout = tmp_path / "api"
    (checkout / ".git").mkdir(parents=True)
    plain = tmp_path / "plain"
    plain.mkdir()
    ws = _configure(
        ws,
        f'[repos.api]\npath = "{checkout}"\n[repos.plain]\npath = "{plain}"\n'
        "[repos.elsewhere]\n"
        '[targets.docs]\nkind = "docs"\nrepo = "api"\naudience = "client"\n'
        '[targets.site]\nkind = "site"\nrepo = "plain"\naudience = "public"\n'
        "pr = false\n"
        '[targets.wiki]\nkind = "wiki"\nrepo = "elsewhere"\naudience = "public"\n'
        '[targets.post]\nkind = "article"\npath = "post.md"\naudience = "public"\n'
        '[identity]\ntoken_env = "ACME_TOKEN"\n'
        '[research]\ntopics = ["a topic"]\n',
    )
    monkeypatch.delenv("ACME_TOKEN", raising=False)
    found = {item.name: item for item in doctor.check_targets(ws)}
    assert found["target:docs"] == Check("target:docs", "ok", "docs for client, plan")
    assert found["target:site"].status == "fail"
    assert found["target:site"].detail == f"{plain} is not a Git checkout"
    assert found["target:wiki"].status == "fail"
    assert (
        "[repos.elsewhere] has no path on this machine" in found["target:wiki"].detail
    )
    assert found["target:post"].status == "ok"
    assert found["gh"].status == "fail" and "opens pull requests" in found["gh"].detail
    assert found["identity"].status == "fail"
    assert "$ACME_TOKEN, which is not set" in found["identity"].detail
    assert found["researchkit"].status == "fail"

    tools.update({"gh", "researchkit"})
    monkeypatch.setenv("ACME_TOKEN", "x")
    monkeypatch.setenv("BRAINKIT_MACHINE", "laptop")
    again = {item.name: item for item in doctor.check_targets(wsp.load(ws.root))}
    assert again["target:wiki"].status == "info"  # a mirror need not map it
    assert again["gh"].status == "ok" and again["researchkit"].status == "ok"
    assert "identity" not in again
    assert [c.name for c in doctor.check(ws)].count("target:docs") == 1


def test_who_target_updates_are_committed_as(
    ws: Workspace, tools: set[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    target = '[targets.post]\nkind = "article"\npath = "post.md"\naudience = "public"\n'
    with_git = _replies(
        {
            "user.name": (0, "Dana Owner\n", ""),
            "user.email": (0, "dana@x.example\n", ""),
        }
    )
    found = {c.name: c for c in doctor.check_targets(_configure(ws, target), with_git)}
    assert found["committer"] == Check(
        "committer", "ok", "Dana Owner <dana@x.example> (from Git on this machine)"
    )
    no_git = _replies({"config": (1, "", "")})
    missing = {c.name: c for c in doctor.check_targets(_configure(ws, target), no_git)}
    assert missing["committer"].status == "fail"
    assert "git config --global user.name" in missing["committer"].fix

    machine = wsp.config_dir() / "config.toml"
    machine.write_text(
        '[identity]\nname = "Mini Bot"\nemail = "mini@acme.example"\n', "utf-8"
    )
    named = {c.name: c for c in doctor.check_targets(_configure(ws, target), no_git)}
    assert named["committer"].detail == "Mini Bot <mini@acme.example> (from machine)"
    half = _configure(ws, target + '[identity]\nemail = ""\n')
    mixed = {c.name: c for c in doctor.check_targets(half, with_git)}
    assert mixed["committer"].detail == "Mini Bot <dana@x.example> (from machine)"
    assert "committer" not in {c.name for c in doctor.check_targets(_configure(ws, ""))}


def test_links_are_checked_where_they_are_followed(
    ws: Workspace, tmp_path: Path, tools: set[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    here = tmp_path / "proj"
    here.mkdir()
    ws = _configure(
        ws,
        f'[links.here]\npath = "{here}"\n'
        f'[links.gone]\npath = "{tmp_path / "gone"}"\n'
        "[links.unmapped]\n"
        '[links.remote]\nurl = "git@github.com:acme/up.git"\n'
        '[links.theirs]\npath = "/x"\non = "laptop"\n',
    )
    found = {c.name: c for c in doctor.check_links(ws)}
    assert found["link:here"] == Check("link:here", "ok", str(here))
    assert found["link:gone"].status == "fail"
    assert "is not on this machine" in found["link:gone"].detail
    assert found["link:unmapped"].detail == "its folder is not on this machine"
    assert found["link:remote"] == Check(
        "link:remote", "ok", "git@github.com:acme/up.git"
    )
    assert found["link:theirs"] == Check("link:theirs", "info", "followed on laptop")
    tools.discard("git")
    assert {c.name: c for c in doctor.check_links(ws)}["link:remote"].status == "fail"
    assert [c.name for c in doctor.check(ws)].count("link:here") == 1


def test_the_brains_remote_is_asked_whether_it_is_private(
    ws: Workspace, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr("brainkit.sync.shutil.which", lambda name: f"/bin/{name}")
    ws = _configure(ws, '[git]\nmode = "remote"\n')
    url = "git@github.com:acme/brain.git"

    def remote(visibility: str) -> doctor.Run:
        return _replies(
            {
                "show-toplevel": (0, f"{ws.root}\n", ""),
                "get-url": (0, f"{url}\n", ""),
                "gh": (0, f"{visibility}\n", ""),
                "remote": (0, "origin\n", ""),
            }
        )

    quick = doctor.check_git_policy(ws, remote("PUBLIC"))
    assert "git-private" not in {c.name for c in quick}  # asked only with --deep
    private = doctor.check_git_policy(ws, remote("PRIVATE"), deep=True)[-1]
    assert private == Check("git-private", "ok", f"{url}: private (pushes are allowed)")
    public = doctor.check_git_policy(ws, remote("PUBLIC"), deep=True)[-1]
    assert public.status == "fail" and f"{url} is public" in public.detail
