"""Doctor: what is wrong with this machine's setup, and what to do about it.

``brainkit doctor`` answers "why is my brain not syncing or capturing here?"
by looking: at the configuration, at which programs are on PATH, at a few
files, and (through one injectable ``run``) at what ``ssh`` and ``git`` say.

**Read-only.** A check never installs, edits, repairs or deletes anything, and
never runs a command that changes state. Each returns a :class:`Check` whose
``fix`` is a command or an instruction for a person, or their agent, to act
on; doctor does not execute it. That makes it safe to run from the scheduler
every morning, and on a machine that is only half set up.

A status is "ok"; "info" (a fact, or something this machine does not need);
"warn" (it works, but something will bite: a missing converter, or a peer that
does not answer, which is normal for a laptop); or "fail" (something this
workspace is configured to do cannot work). Only "fail" makes :func:`failed`
true.

Every check is its own small function, so a test, or a caller that wants one
answer, can call it alone; :func:`check` runs them in a fixed order. A check
that does not apply here returns nothing. A program that is not installed is
a finding, never an exception.
"""

from __future__ import annotations

import json
import os
import shlex
import shutil
import subprocess
import sys
import time
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass
from pathlib import Path

from brainkit import __version__, jobs, links, machines, subs, sync, targets
from brainkit.workspace import (
    LOCAL_DIRNAME,
    LOCAL_FILENAME,
    MACHINE_CONFIG_FILENAME,
    MACHINE_ID_FILENAME,
    PROFILE_FILENAME,
    STATE_DIRNAME,
    ConfigError,
    Workspace,
    config_dir,
    load_registry,
    machine_config,
    machine_name,
)
from brainkit.workspace import origin as workspace_origin
from brainkit.workspace import role_conflict as workspace_conflict

GIB = 1024**3
MAX_CLOCK_SKEW = 120  # seconds between this machine and the peer
MIN_CLEANUP_DAYS = 30  # Claude Code's own default for keeping transcripts
FAILING_AFTER = 3  # consecutive failures before a job is a finding
CAPTURE_COMMAND = "brainkit session capture"
PLUGIN_PREFIX = "brainkit"

_LOCAL_TOML = f"{LOCAL_DIRNAME}/{LOCAL_FILENAME}"
_SSH = ("ssh", "-o", "BatchMode=yes", "-o", "ConnectTimeout=5")
# What normalize cannot convert without each program, and what provides it.
_CONVERTERS = {
    "pdftotext": ("captured PDFs stay unconverted", "install poppler"),
    "pandoc": (
        "captured Word, PowerPoint, RTF, ODT and EPUB files stay unconverted",
        "install pandoc",
    ),
}

Run = Callable[[Sequence[str]], subprocess.CompletedProcess[str]]
Reply = subprocess.CompletedProcess[str]


def _run(argv: Sequence[str]) -> subprocess.CompletedProcess[str]:
    return subprocess.run(argv, capture_output=True, text=True, check=False)


@dataclass(frozen=True)
class Check:
    name: str
    status: str  # "ok" | "warn" | "fail" | "info"
    detail: str
    fix: str = ""  # a command or an instruction; never executed here


def _probe(run: Run, argv: Sequence[str]) -> Reply | None:
    """What a command said, or None when the program is not there to ask."""
    try:
        return run(argv)
    except OSError:
        return None


def _said(reply: Reply | None) -> str:
    """Why a probe did not succeed, in one line."""
    if reply is None:
        return "the program could not be run"
    text = (reply.stderr or reply.stdout).strip()
    return text.splitlines()[0] if text else f"exit status {reply.returncode}"


def _peer_parts(peer: str) -> tuple[str, str] | None:
    """``[user@]host:path`` -> (host, path); an absolute local path ->
    ("", path); None for what sync refuses as a peer.

    The split rsync makes: a colon before any slash names a host.
    """
    head, colon, tail = peer.partition(":")
    if colon and "/" not in head:
        path = tail.rstrip("/")
        # A leading "-" would be read as an option by ssh and rsync.
        usable = head and not head.startswith("-") and path
        return (head, path) if usable else None
    local = Path(peer).expanduser()
    return ("", str(local)) if local.is_absolute() else None


def check_python(version: tuple[int, ...] = sys.version_info[:3]) -> Check:
    text = ".".join(str(part) for part in version)
    if version >= (3, 11):
        return Check("python", "ok", text)
    return Check(
        "python", "fail", f"{text}: brainkit needs 3.11 or newer", "install Python 3.11"
    )


def check_brainkit() -> Check:
    return Check("brainkit", "info", __version__)


def check_machine() -> Check:
    path = config_dir() / MACHINE_CONFIG_FILENAME
    try:
        config = machine_config()
    except ConfigError as e:
        return Check("machine", "fail", str(e), f"correct or remove {path}")
    detail = f"{machine_name(config)} (configuration in {path.parent})"
    table = config.get("machine")
    named = isinstance(table, Mapping) and bool(table.get("name"))
    if os.environ.get("BRAINKIT_MACHINE") or named:
        return Check("machine", "ok", detail)
    return Check(
        "machine",
        "warn",
        f"{detail}: named after the hostname, which can change or repeat",
        f"set [machine] name in {path}",
    )


def check_workspace(ws: Workspace | None) -> list[Check]:
    if ws is None:
        # (Which ones this machine knows: what a repository can be linked to.)
        known = [
            Check("workspace", "info", f"known here: {name} at {root}")
            for name, root in sorted(load_registry().items())
            if (root / PROFILE_FILENAME).is_file()
        ]
        return [
            Check("workspace", "info", "no workspace here (run `brainkit setup`)"),
            *known,
        ]
    fix = f"edit {ws.root / PROFILE_FILENAME} or {_LOCAL_TOML}"
    problems = [Check("workspace", "fail", text, fix) for text in ws.problems()]
    return [Check("workspace", "info" if problems else "ok", str(ws.root)), *problems]


def _named() -> bool:
    """Whether this machine's name is pinned, not taken from its host name."""
    try:
        table = machine_config().get("machine")
    except ConfigError:
        return False
    pinned = isinstance(table, Mapping) and bool(table.get("name"))
    return pinned or bool(os.environ.get("BRAINKIT_MACHINE"))


def _own_id() -> str:
    """This machine's id, when it has one (looked at, never made: doctor
    writes nothing)."""
    try:
        return (config_dir() / MACHINE_ID_FILENAME).read_text(encoding="utf-8").strip()
    except OSError:
        return ""


def check_role(ws: Workspace) -> Check:
    term = f", term {ws.term}" if ws.term else ""
    if ws.is_writer:
        return Check("role", "ok", f"writer{term}")
    if ws.peer:
        return Check("role", "ok", f"mirror of {ws.writer}{term}")
    # The writer's state folder is on every mirror too: it arrives with each
    # pull. Here it did not come that way (this copy never pulled anything),
    # and no card says it is another machine's.
    card = machines.read_card(ws.root / STATE_DIRNAME / ws.writer / sync.CARD_FILENAME)
    here = (
        (ws.root / STATE_DIRNAME / ws.writer).is_dir()
        and not sync._manifest_path(ws).is_file()
        and (card is None or card.id == _own_id())
    )
    if here and not _named() and card is None:
        # Nothing proves whose state that is (the writer kept no card): say
        # both things it can be, and what to do in each case.
        path = config_dir() / MACHINE_CONFIG_FILENAME
        return Check(
            "role",
            "fail",
            f"mirror of {ws.writer}, with no peer to sync with. This machine "
            f"({ws.machine}) is named after its host name, which changes: if it "
            f"IS {ws.writer}, its name moved",
            f'if this machine is {ws.writer}: [machine] name = "{ws.writer}" in '
            f'{path}; if it is another machine: set [sync] peer = "host:path" in '
            f"{_LOCAL_TOML}",
        )
    if here and not _named():
        # The writer's own card carries this machine's id: it IS the writer,
        # under a name that changed.
        path = config_dir() / MACHINE_CONFIG_FILENAME
        return Check(
            "role",
            "fail",
            f"mirror of {ws.writer}, with no peer to sync with; but "
            f"{ws.writer}'s own state is on this disk, and this machine "
            f"({ws.machine}) is named after its host name, which changes: it "
            f"probably is {ws.writer}",
            f'pin the name: [machine] name = "{ws.writer}" in {path}',
        )
    return Check(
        "role",
        "fail",
        f"mirror of {ws.writer}, with no peer to sync with",
        f'set [sync] peer = "host:path" in {_LOCAL_TOML}',
    )


def check_roster(ws: Workspace) -> list[Check]:
    """Who else has a copy, and what the copies disagree about."""
    cards = machines.roster(ws)
    checks: list[Check] = []
    clash = workspace_conflict(ws.root)
    if clash:
        checks.append(
            Check(
                "machines",
                "fail",
                str(clash["text"]),
                "on the machine that should write: brainkit role writer --force --yes",
            )
        )
    mine = [card for card in cards if card.name == ws.machine]
    twins = [
        card.name
        for card in cards
        if mine and card.name != ws.machine and card.id and card.id == mine[0].id
    ]
    if twins:
        checks.append(
            Check(
                "machines",
                "warn",
                f"this machine has also been here as {', '.join(twins)} (its "
                "name changed): job history under the other name is not used",
                f"keep one name: [machine] name in "
                f"{config_dir() / MACHINE_CONFIG_FILENAME}",
            )
        )
    others = [card for card in cards if card.name != ws.machine]
    if others:
        listed = ", ".join(
            f"{card.name} ({'writer' if card.name == ws.writer else 'mirror'}, "
            f"here {machines.ago(card.seen_at) or 'at an unknown time'})"
            for card in others
        )
        checks.append(Check("machines", "info", listed))
    return checks


def _program(name: str, needed: str) -> Check:
    """A program on PATH. ``needed`` says why this workspace requires it;
    when empty the program is optional here and the result is only a fact."""
    found = shutil.which(name)
    if not needed:
        return Check(name, "info", f"{found or 'not installed'} (not needed here)")
    if found:
        return Check(name, "ok", found)
    return Check(name, "fail", f"not on PATH, and {needed}", f"install {name}")


def check_programs(ws: Workspace) -> list[Check]:
    host = (_peer_parts(ws.peer) or ("", ""))[0]
    git = ws.text("git", "mode") != "off"
    return [
        _program("rsync", "[sync] peer is set" if ws.peer else ""),
        _program("ssh", "the sync peer is another host" if host else ""),
        _program("git", '[git] mode is not "off"' if git else ""),
    ]


def _peer_version(ws: Workspace, host: str, run: Run) -> Check:
    try:
        command = shlex.split(ws.text("sync", "remote_command")) or ["brainkit"]
    except ValueError as e:
        return Check("peer", "fail", f"[sync] remote_command: {e}")
    name = shlex.join(command)
    reply = _probe(run, [*_SSH, host, shlex.join([*command, "--version"])])
    if reply is not None and reply.returncode == 127:
        return Check(
            "peer",
            "fail",
            f"`{name}` is not installed on {host}",
            f"install brainkit on {host}, or set [sync] remote_command",
        )
    if reply is None or reply.returncode != 0:
        return Check("peer", "warn", f"`{name} --version` on {host}: {_said(reply)}")
    if __version__ in reply.stdout.split():
        return Check("peer", "ok", f"{host} runs brainkit {__version__} too")
    return Check(
        "peer",
        "warn",
        f"{host} runs {reply.stdout.strip() or 'an unknown version'}; "
        f"this machine runs {__version__}",
        "upgrade brainkit so both machines run the same version",
    )


def _peer_clock(host: str, run: Run) -> Check:
    reply = _probe(run, [*_SSH, host, "date +%s"])
    try:
        ahead = int(reply.stdout.strip()) - time.time() if reply is not None else None
    except ValueError:
        ahead = None
    if ahead is None:
        return Check("peer", "warn", f"could not read the clock on {host}")
    if abs(ahead) <= MAX_CLOCK_SKEW:
        return Check("peer", "ok", f"the clocks agree (within {MAX_CLOCK_SKEW} s)")
    return Check(
        "peer",
        "warn",
        f"the clock on {host} is {abs(ahead):.0f} s "
        f"{'ahead of' if ahead > 0 else 'behind'} this machine's",
        "turn on network time on both machines",
    )


def check_peer(ws: Workspace, run: Run = _run, *, deep: bool = False) -> list[Check]:
    """Whether the sync peer answers. An unreachable peer is a warning, not a
    failure: machines go offline. ``deep`` also compares version and clock."""
    if not ws.peer:
        return []
    parts = _peer_parts(ws.peer)
    if parts is None:
        detail = f"[sync] peer = {ws.peer!r}: expected [user@]host:path"
        fix = f'set [sync] peer = "host:path" in {_LOCAL_TOML}'
        return [Check("peer", "fail", f"{detail} or an absolute path", fix)]
    host, path = parts
    if not host:
        if Path(path).is_dir():
            return [Check("peer", "ok", f"{path} is there")]
        return [Check("peer", "warn", f"{path} is not a directory (not mounted?)")]
    reply = _probe(run, [*_SSH, host, "true"])
    if reply is None or reply.returncode != 0:
        return [Check("peer", "warn", f"{host} is unreachable: {_said(reply)}")]
    checks = [Check("peer", "ok", f"{host} answers")]
    if deep:
        checks += [_peer_version(ws, host, run), _peer_clock(host, run)]
    return checks


def _git_remote(ws: Workspace, git: list[str], run: Run) -> Check:
    name, url = ws.text("git", "remote"), ws.text("git", "url")
    listed = _probe(run, [*git, "remote"])
    if listed is None or name not in listed.stdout.split():
        return Check(
            "git-policy",
            "fail",
            f"remote {name!r} does not exist (brainkit never adds one)",
            f"git -C {ws.root} remote add {name} <url>",
        )
    if not url:
        return Check("git-policy", "ok", f"remote {name!r} exists")
    reply = _probe(run, [*git, "remote", "get-url", name])
    actual = reply.stdout.strip() if reply is not None else ""
    if actual == url:
        return Check("git-policy", "ok", f"remote {name!r} is {url}")
    return Check(
        "git-policy",
        "fail",
        f"remote {name!r} is {actual or 'unreadable'}, but the profile says {url}",
        f"git -C {ws.root} remote set-url {name} {url} (or correct [git] url)",
    )


def check_git_policy(
    ws: Workspace, run: Run = _run, *, deep: bool = False
) -> list[Check]:
    """Whether a commit job could do what ``[git]`` asks of it."""
    mode = ws.text("git", "mode")
    if mode == "off":
        return []
    git = ["git", "-C", str(ws.root)]
    top = _probe(run, [*git, "rev-parse", "--show-toplevel"])
    if top is None:
        return [Check("git-policy", "warn", "git could not be run")]
    if top.returncode != 0:
        checks = [Check("git-policy", "info", "no repository yet; a commit makes one")]
    elif Path(top.stdout.strip()).resolve() == ws.root:
        checks = [Check("git-policy", "ok", "the workspace is its own repository")]
    else:
        detail = (
            f"the workspace is inside another repository ({top.stdout.strip()}); "
            'commit there yourself or set [git] mode = "off"'
        )
        return [Check("git-policy", "warn", detail)]
    if mode == "remote":
        checks.append(_git_remote(ws, git, run))
        if deep and checks[-1].status == "ok":
            checks.append(_git_private(ws, git, run))
    return checks


def _git_private(ws: Workspace, git: list[str], run: Run) -> Check:
    """Whether the brain's remote is as private as ``[git] visibility`` asks."""
    asked = [*git, "remote", "get-url", "--push", "--all", ws.text("git", "remote")]
    reply = _probe(run, asked)
    urls = reply.stdout.split() if reply is not None else []
    refused = next(filter(None, (sync.push_refusal(ws, u, run) for u in urls)), "")
    url = urls[0] if urls else ""
    if refused or not urls:
        refused = refused or "cannot tell where it pushes"
        return Check(
            "git-private",
            "fail",
            f"the brain is not pushed: {refused}",
            "make the repository private, or change [git] visibility",
        )
    return Check(
        "git-private", "ok", f"{url}: {sync.visibility(url, run)} (pushes are allowed)"
    )


def check_agent(ws: Workspace) -> list[Check]:
    """The agent CLI, when an agent job is switched on for this machine."""
    wanted = [
        job.name
        for job in jobs.configured(ws)
        if job.kind in jobs.SLOW_KINDS and jobs.eligible(job, ws)
    ]
    if not wanted:
        return []
    program = (ws.strings("agent", "command") or [""])[0]
    found = shutil.which(program) if program else None
    if found:
        return [Check("agent", "ok", f"{found} (runs {', '.join(wanted)})")]
    detail = f"{program or 'the agent command'} is not on PATH; "
    detail += f"{', '.join(wanted)} cannot run"
    return [Check("agent", "fail", detail, "install it, or set [agent] command")]


def check_research(ws: Workspace) -> Check:
    """The research tool is optional: without it an agent researches itself."""
    command = ws.strings("research", "command")
    found = shutil.which(command[0]) if command else None
    if found:
        return Check("research", "ok", found)
    return Check(
        "research",
        "info",
        f"{' '.join(command) or 'researchkit'} is not installed: brainkit works "
        "without it (an agent researches and files what it read)",
    )


def check_converters() -> list[Check]:
    checks: list[Check] = []
    for name, (without, fix) in _CONVERTERS.items():
        found = shutil.which(name)
        if found:
            checks.append(Check("converters", "ok", found))
        else:
            detail = f"{name} is not installed: {without}"
            checks.append(Check("converters", "warn", detail, fix))
    return checks


def check_claude_code(ws: Workspace, home: Path) -> list[Check]:
    """Claude Code's user settings: are transcripts kept long enough, and is
    session capture wired in?"""
    base = os.environ.get("CLAUDE_CONFIG_DIR")
    path = (Path(base).expanduser() if base else home / ".claude") / "settings.json"
    try:
        settings = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        settings = None
    if not isinstance(settings, dict):
        return [Check("claude-code", "info", f"no readable settings at {path}")]
    checks: list[Check] = []
    days = settings.get("cleanupPeriodDays")
    if isinstance(days, int) and not isinstance(days, bool) and days < MIN_CLEANUP_DAYS:
        detail = f"cleanupPeriodDays = {days}: transcripts are deleted that soon"
        fix = f"set cleanupPeriodDays to {MIN_CLEANUP_DAYS} or more in {path}"
        checks.append(Check("claude-code", "warn", detail, fix))
    plugins = settings.get("enabledPlugins")
    wired = CAPTURE_COMMAND in json.dumps(settings.get("hooks")) or any(
        str(name).startswith(PLUGIN_PREFIX) and enabled is not False
        for name, enabled in (plugins.items() if isinstance(plugins, dict) else ())
    )
    if not ws.flag("sessions", "capture"):
        checks.append(Check("claude-code", "info", "[sessions] capture is off"))
    elif wired:
        checks.append(
            Check("claude-code", "ok", f"session capture is set up in {path}")
        )
    else:
        detail = f"[sessions] capture is on, but {path} has no hook or plugin for it"
        fix = "install the brainkit plugin or run `brainkit session hooks`"
        checks.append(Check("claude-code", "warn", detail, fix))
    return checks


def check_repos(ws: Workspace) -> list[Check]:
    mapped = ws.repos()
    checks: list[Check] = []
    for name in ws.table("repos"):
        path = mapped.get(name)
        if path is None:
            fix = f'add [repos.{name}] path = "..." to {_LOCAL_TOML}'
            checks.append(Check("repos", "info", f"{name}: not mapped here", fix))
        elif path.is_dir():
            checks.append(Check("repos", "ok", f"{name}: {path}"))
        else:
            fix = f"clone it there, or correct [repos.{name}] path in {_LOCAL_TOML}"
            checks.append(Check("repos", "warn", f"{name}: {path} does not exist", fix))
    return checks


def _committer(ws: Workspace, run: Run) -> Check:
    """Who brainkit commits a target update as on this machine: the machine's
    user. That is ``[identity]`` when one is set (normally in the machine's own
    configuration), else what Git is configured with here."""
    name, email = ws.text("identity", "name"), ws.text("identity", "email")
    source = workspace_origin(ws, "identity", "name" if name else "email")
    if not (name and email):
        said = [
            _probe(run, ["git", "-C", str(ws.root), "config", "--get", f"user.{key}"])
            for key in ("name", "email")
        ]
        found = [reply.stdout.strip() if reply is not None else "" for reply in said]
        name, email = name or found[0], email or found[1]
        source = (
            source if source not in ("built-in", "unset") else "Git on this machine"
        )
    if name and email:
        return Check("committer", "ok", f"{name} <{email}> (from {source})")
    return Check(
        "committer",
        "fail",
        "no name and email to commit target updates as",
        f"set [identity] name and email in {config_dir() / MACHINE_CONFIG_FILENAME}, "
        "or git config --global user.name / user.email",
    )


def check_links(ws: Workspace) -> list[Check]:
    """Whether the links this machine follows can be followed from here."""
    checks: list[Check] = []
    for link in links.load(ws):
        name = f"link:{link.name}"
        if not links.follows(ws, link):
            checks.append(
                Check(name, "info", f"followed on {links.follower(ws, link)}")
            )
        elif link.url:
            checks.append(
                Check(name, "ok", link.url)
                if shutil.which("git")
                else Check(name, "fail", "git is not on PATH", "install git")
            )
        elif link.folder is not None and link.folder.is_dir():
            checks.append(Check(name, "ok", str(link.folder)))
        else:
            checks.append(
                Check(
                    name,
                    "fail",
                    f"{link.folder or 'its folder'} is not on this machine",
                    f'set [links.{link.name}] path = "…" in {_LOCAL_TOML}, give it a '
                    "url, or name the machine that has it in `on`",
                )
            )
    return checks


def check_subs(ws: Workspace) -> list[Check]:
    """Whether each sub-brain the profile names can be read on this machine."""
    return [
        Check(f"sub:{sub.name}", "ok", str(sub.ws.root))
        if sub.ws is not None
        else Check(
            f"sub:{sub.name}",
            "info",
            f"not read here: {sub.problem}",
            f"join it on this machine (`brainkit setup {sub.name} --join …`) or "
            "take it out of [subs] in the profile",
        )
        for sub in subs.declared(ws)
    ]


def check_targets(ws: Workspace, run: Run = _run) -> list[Check]:
    """What updating the declared targets, and researching for them, needs."""
    found = targets.load(ws)
    checks: list[Check] = []
    for target in found:
        name = f"target:{target.name}"
        if target.root is None:
            checks.append(
                Check(
                    name,
                    "fail" if ws.is_writer else "info",
                    f"[repos.{target.repo}] has no path on this machine",
                    f'set [repos.{target.repo}] path = "…" in {_LOCAL_TOML}',
                )
            )
        elif target.via == "git" and not (target.root / ".git").exists():
            checks.append(
                Check(name, "fail", f"{target.root} is not a Git checkout", "clone it")
            )
        else:
            checks.append(
                Check(name, "ok", f"{target.kind} for {target.audience}, {target.mode}")
            )
    if any(t.via == "git" and t.pr for t in found):
        checks.append(_program("gh", "a repository target opens pull requests"))
    if found:
        checks.append(_committer(ws, run))
    variable = ws.text("identity", "token_env")
    if variable and not os.environ.get(variable):
        checks.append(
            Check(
                "identity",
                "fail",
                f"[identity] token_env names ${variable}, which is not set",
                f"export {variable} where the jobs run",
            )
        )
    command = ws.strings("research", "command")
    if ws.strings("research", "topics") and command:
        checks.append(_program(command[0], "[research] topics are set"))
    return checks


def check_scheduler(ws: Workspace, home: Path) -> Check:
    """Whether the timer ``brainkit jobs install`` sets up is in place."""
    system = jobs.default_system()
    fix = "brainkit jobs install"
    if system == "cron":
        # The crontab is not ours to read; say what should be in it.
        detail = "cron: `crontab -l` should list a `jobs tick --all` line"
        return Check("scheduler", "info", detail, fix)
    path = jobs.plist_path(home) if system == "launchd" else jobs.unit_paths(home)[1]
    if path.is_file():
        return Check("scheduler", "ok", f"{system}: {path}")
    if not any(jobs.eligible(job, ws) for job in jobs.configured(ws)):
        return Check("scheduler", "info", "not installed; no job is enabled here")
    detail = f"{system}: {path} is missing, so no job runs on its own"
    return Check("scheduler", "warn", detail, fix)


def check_jobs(ws: Workspace) -> list[Check]:
    """Jobs that keep failing here (from ``state/<machine>/jobs.json``).

    A doctor job is left out: it fails when a check does, so counting its own
    failures here would keep it failing after the cause was fixed.
    """
    failing: list[Check] = []
    for row in jobs.status(ws):
        name, count = row["name"], row["failures"]
        watched = row["eligible"] and row["kind"] != "doctor"
        if watched and isinstance(count, int) and count >= FAILING_AFTER:
            detail = f"{name} failed {count} times in a row: {row['message']}"
            failing.append(Check("jobs", "fail", detail, f"brainkit jobs run {name}"))
    return failing or [Check("jobs", "ok", "no job keeps failing")]


def check_disk(ws: Workspace) -> Check:
    free = shutil.disk_usage(ws.root).free
    detail = f"{free / GIB:.1f} GiB free at {ws.root}"
    if free < GIB:
        return Check("disk", "warn", detail, "free some space: sync needs room")
    return Check("disk", "ok", detail)


def check_attention(ws: Workspace) -> list[Check]:
    """Things set aside for the owner to look at."""
    waiting = {
        ws.state / "quarantine": "captures that could not be admitted",
        ws.local / "conflicts": "local edits that sync set aside",
    }
    checks = [
        Check("attention", "warn", f"{path} holds {what}", "review, then delete them")
        for path, what in waiting.items()
        if path.is_dir() and any(path.iterdir())
    ]
    return checks or [Check("attention", "ok", "nothing is waiting for you")]


def check(
    ws: Workspace | None,
    *,
    run: Run = _run,
    deep: bool = False,
    home: Path | None = None,
) -> list[Check]:
    """Every check, in order. With no workspace, only the machine's own.

    ``deep`` also asks a remote peer for its brainkit version and clock.
    ``home`` is where Claude Code's settings and the scheduler's files are
    looked for (the user's home by default).
    """
    checks = [check_python(), check_brainkit(), check_machine(), *check_workspace(ws)]
    if ws is None:
        return checks
    home = home or Path.home()
    return [
        *checks,
        check_role(ws),
        *check_roster(ws),
        *check_programs(ws),
        *check_peer(ws, run, deep=deep),
        *check_git_policy(ws, run, deep=deep),
        *check_agent(ws),
        check_research(ws),
        *check_converters(),
        *check_claude_code(ws, home),
        *check_repos(ws),
        *check_targets(ws, run),
        *check_links(ws),
        *check_subs(ws),
        check_scheduler(ws, home),
        *check_jobs(ws),
        check_disk(ws),
        *check_attention(ws),
    ]


def failed(checks: Sequence[Check]) -> bool:
    """Whether anything is a "fail" (the exit status of ``brainkit doctor``)."""
    return any(item.status == "fail" for item in checks)
