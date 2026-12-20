"""Jobs: the scheduler tick that runs a workspace's recurring work.

brainkit has no daemon. One OS timer (a launchd agent, a systemd user timer or
a crontab line; :func:`install` sets it up) runs ``brainkit jobs tick --all``
every minute, and :func:`tick` decides what is due from the ``[jobs.*]`` tables
of the profile:

    [jobs.sync]     every = "5m"    on = "all"       # fast lane
    [jobs.pull]     at = "18:00"    on = "writer"    # slow lane: an agent

**One tick.** Every job hangs off the same entry point, so there is one timer
to install, and it is identical on every machine. What runs where and when is
policy: it lives in the profile and travels with the workspace.

**Two lanes.** An agent job (pull, update) can run for an hour; sync
and session capture must not queue behind it. A lane is a lock, not a thread:
a tick takes ``.brainkit/locks/tick-<lane>.lock`` without waiting, runs that
lane's due jobs one after another and lets go. A tick that finds a lane taken
passes over it silently (an earlier tick's job is still running there).

launchd and systemd do not start a timer's job while its last run is still
alive, so one process serving both lanes would hold up the fast lane for as
long as an agent runs. The scheduler's tick therefore serves the fast lane
itself and, when something in the slow lane is due (:func:`pending`), the CLI
starts a second, detached ``jobs tick --lane slow`` process and returns. The
units :func:`install` writes let that process outlive the tick that started
it (``AbandonProcessGroup`` / ``KillMode=process``).

**Skipped is not failed.** A job that could not do its work for a reason that
is nobody's fault (the peer is offline, there is nothing new to pull)
reports "skipped". Only "failed" counts: each consecutive failure doubles an
``every`` job's interval, up to 16 times, and ``brainkit doctor`` complains
about a job that keeps failing. A laptop that is merely offline keeps its
normal pace and comes back quiet.

Nothing a job does stops the tick: a runner that raises becomes a "failed"
outcome and the next job runs. What happened is kept per job in
``state/<machine>/jobs.json``.
"""

from __future__ import annotations

import contextlib
import json
import os
import plistlib
import shlex
import shutil
import subprocess
import sys
import time
from collections.abc import Callable, Iterator, Mapping, Sequence
from contextlib import contextmanager
from dataclasses import dataclass, replace
from datetime import datetime, timedelta
from pathlib import Path

from brainkit.workspace import (
    PROFILE_FILENAME,
    RETIRED_JOB_KINDS,
    ConfigError,
    Workspace,
    clock_minutes,
    duration_seconds,
    load,
    read_toml,
    role_conflict,
)

STATE_FILENAME = "jobs.json"
# Agent jobs: slow, so they get a lane of their own.
SLOW_KINDS = frozenset({"pull", "research", "update", "refresh"})
LANES = ("fast", "slow")
STATUSES = ("ok", "failed", "skipped")
SYSTEMS = ("launchd", "systemd", "cron")
# Set while a job runs, so what it starts can tell (session capture skips it).
JOB_ENV = "BRAINKIT_JOB"
LABEL = "io.github.paldom.brainkit"
UNIT = "brainkit-tick"
TICK_ARGS = ("jobs", "tick", "--all")

# Kinds that belong on every machine; the rest write what the writer owns, so
# a job of theirs that names no machine stays on the writer.
_ANYWHERE = frozenset({"sync", "sessions", "doctor"})
_MAX_DOUBLINGS = 4  # backoff stops at 2 ** 4 = 16 intervals
_MESSAGE_LIMIT = 500  # the state file is synced; a traceback does not belong in it
_UNITS = (("d", 86400), ("h", 3600), ("m", 60), ("s", 1))

Run = Callable[[Sequence[str]], subprocess.CompletedProcess[str]]


def _run(argv: Sequence[str]) -> subprocess.CompletedProcess[str]:
    return subprocess.run(argv, capture_output=True, text=True, check=False)


@dataclass(frozen=True)
class Job:
    """One ``[jobs.<name>]`` table. Exactly one of ``every`` and ``at`` is set."""

    name: str
    kind: str
    every: int | None  # seconds between starts
    at: int | None  # minutes after local midnight
    on: str  # "all", "writer" or a machine name
    enabled: bool

    @property
    def lane(self) -> str:
        return "slow" if self.kind in SLOW_KINDS else "fast"


@dataclass(frozen=True)
class Outcome:
    job: str
    status: str  # one of STATUSES
    message: str = ""


Runner = Callable[[Workspace], Outcome]


def _job(name: str, entry: object) -> Job | None:
    if not isinstance(entry, Mapping):
        return None
    every, at = entry.get("every"), entry.get("at")
    if (every is None) == (at is None):
        return None
    try:
        seconds = None if every is None else duration_seconds(str(every))
        minutes = None if at is None else clock_minutes(str(at))
    except ConfigError:
        return None
    kind = str(entry.get("run", name))
    if kind in RETIRED_JOB_KINDS:
        return None  # an older profile's job: this version has no such work
    return Job(
        name=name,
        kind=kind,
        every=seconds,
        at=minutes,
        on=str(entry.get("on") or ("all" if kind in _ANYWHERE else "writer")),
        enabled=entry.get("enabled", True) is True,
    )


def configured(ws: Workspace) -> list[Job]:
    """The jobs the configuration defines, in the order it lists them.

    An entry ``ws.problems()`` rejects (no schedule, two schedules, a bad
    interval) is left out, not raised: the profile is synced, and a typo in it
    must not stop the sync that would deliver the correction. So is a job of
    a kind this version no longer has (compile, dream).
    """
    jobs = (_job(name, entry) for name, entry in ws.table("jobs").items())
    return [job for job in jobs if job is not None]


def _here(job: Job, ws: Workspace) -> bool:
    return job.on in ("all", ws.machine) or (job.on == "writer" and ws.is_writer)


def eligible(job: Job, ws: Workspace) -> bool:
    """Whether the tick may run ``job`` on this machine."""
    return job.enabled and _here(job, ws)


def _aware(moment: datetime) -> datetime:
    """A naive datetime is local time."""
    return moment.astimezone() if moment.tzinfo is None else moment


def _when(value: object) -> datetime | None:
    try:
        return _aware(datetime.fromisoformat(value)) if isinstance(value, str) else None
    except ValueError:
        return None


def _count(value: object) -> int:
    if isinstance(value, bool) or not isinstance(value, int):
        return 0
    return max(value, 0)


def due(job: Job, state: Mapping[str, object], now: datetime) -> bool:
    """Whether ``job`` should start at ``now``.

    ``state`` is the job's own entry in the state file (empty when it never
    ran) and ``now`` is local time. An ``every`` job waits its interval, times
    the backoff. An ``at`` job is due once per daily slot: when the latest slot
    at or before ``now`` (yesterday's, early in the day) is later than its last
    start. That runs a slot missed while the machine slept, once, on waking.
    A job that never ran has missed nothing: it waits for today's slot.
    """
    now = _aware(now)
    last = _when(state.get("last_start"))
    if last is not None and last > now:
        last = None  # a clock that was wrong once must not park the job
    if job.every is not None:
        wait = job.every * 2 ** min(_count(state.get("failures")), _MAX_DOUBLINGS)
        return last is None or (now - last).total_seconds() >= wait
    if job.at is None:
        return False
    slot = now.replace(hour=job.at // 60, minute=job.at % 60, second=0, microsecond=0)
    if last is None:
        return now >= slot
    if now < slot:
        slot -= timedelta(days=1)
    return last < slot


def read_state(ws: Workspace) -> dict[str, dict[str, object]]:
    """The state file by job name; a missing or damaged file is an empty one."""
    try:
        data = json.loads((ws.state / STATE_FILENAME).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    if not isinstance(data, dict):
        return {}
    return {str(k): dict(v) for k, v in data.items() if isinstance(v, dict)}


def _write(path: Path, text: str) -> None:
    """Replace ``path`` in one step, so a reader never sees half a file."""
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(f".{path.name}.tmp-{os.getpid()}")
    tmp.write_text(text, encoding="utf-8")
    os.replace(tmp, path)


@contextmanager
def _lock(path: Path, *, wait: bool = False) -> Iterator[bool]:
    """Hold an exclusive lock on ``path``. Without ``wait``, yields False
    straight away when another process has it. Closing the file releases it,
    also when this process dies."""
    # Imported here so the package still imports where fcntl does not exist.
    import fcntl

    path.parent.mkdir(parents=True, exist_ok=True)
    with open(path, "ab") as handle:
        try:
            fcntl.flock(handle, fcntl.LOCK_EX | (0 if wait else fcntl.LOCK_NB))
        except BlockingIOError:
            yield False
            return
        yield True


def _lane_lock(ws: Workspace, lane: str) -> Path:
    return ws.local / "locks" / f"tick-{lane}.lock"


@contextmanager
def _entry(ws: Workspace, name: str) -> Iterator[dict[str, object]]:
    """Job ``name``'s state, to change; written back on exit.

    The two lanes run in different processes and share the file, so every
    change re-reads it under a lock: a slow job that ends after an hour must
    not write back the fast lane's entries as they were when it began.
    """
    with _lock(ws.local / "locks" / "jobs-state.lock", wait=True):
        state = read_state(ws)
        yield state.setdefault(name, {})
        text = json.dumps(state, indent=1, sort_keys=True) + "\n"
        _write(ws.state / STATE_FILENAME, text)


def _clock(now: datetime | None) -> Callable[[], datetime]:
    """Local time from ``now`` on: a test pins the start, and a real run
    still stamps every job with its own times."""
    start = datetime.now().astimezone() if now is None else _aware(now)
    began = time.monotonic()
    return lambda: start + timedelta(seconds=time.monotonic() - began)


def _stamp(moment: datetime) -> str:
    return moment.isoformat(timespec="seconds")


def _call(ws: Workspace, job: Job, runners: Mapping[str, Runner]) -> Outcome:
    """Run ``job``'s runner. Whatever it does comes back as an outcome."""
    runner = runners.get(job.kind)
    if runner is None:
        return Outcome(job.name, "failed", f"no runner for kind {job.kind}")
    previous = os.environ.get(JOB_ENV)
    os.environ[JOB_ENV] = job.kind
    try:
        result = runner(ws)
        status, message = result.status, result.message
    except SystemExit as e:  # a runner built on a CLI command may exit
        status, message = "failed", f"exited with status {e.code}"
    except Exception as e:
        status, message = "failed", str(e) or type(e).__name__
    finally:
        if previous is None:
            os.environ.pop(JOB_ENV, None)
        else:
            os.environ[JOB_ENV] = previous
    if status not in STATUSES:
        status, message = "failed", f"runner returned status {status!r}"
    return Outcome(job.name, status, message)


def _run_job(
    ws: Workspace,
    job: Job,
    runners: Mapping[str, Runner],
    clock: Callable[[], datetime],
) -> Outcome:
    with _entry(ws, job.name) as entry:
        # Recorded before the run: a tick that dies mid-job must not start
        # the same slot again a minute later.
        entry.update(last_start=_stamp(clock()), status="running")
    outcome = _call(ws, job, runners)
    with _entry(ws, job.name) as entry:
        ended = _stamp(clock())
        failures = _count(entry.get("failures"))
        entry.update(
            last_end=ended,
            status=outcome.status,
            message=outcome.message[:_MESSAGE_LIMIT],
            # "skipped" leaves the count alone: it neither failed nor recovered.
            failures={"ok": 0, "failed": failures + 1}.get(outcome.status, failures),
            last_ok=ended if outcome.status == "ok" else entry.get("last_ok", ""),
        )
    return outcome


def pending(ws: Workspace, lane: str, *, now: datetime | None = None) -> bool:
    """Is anything in ``lane`` due on this machine right now?"""
    fired = _clock(now)()
    state = read_state(ws)
    return any(
        job.lane == lane
        and eligible(job, ws)
        and due(job, state.get(job.name, {}), fired)
        for job in configured(ws)
    )


def tick(
    ws: Workspace,
    runners: Mapping[str, Runner],
    *,
    now: datetime | None = None,
    lanes: Sequence[str] = LANES,
) -> list[Outcome]:
    """Run what is due on this machine in ``lanes``; one outcome per job run."""
    clock = _clock(now)
    fired = clock()
    outcomes: list[Outcome] = []
    for lane in lanes:
        with _lock(_lane_lock(ws, lane)) as free:
            if not free:
                continue
            # Asked under the lock, of the profile as it is now: whoever held
            # the lane may just have handed the writer role to another machine
            # (a handover holds both lanes), and a job that runs "on the
            # writer" must not start on what is a mirror by now.
            state = read_state(ws)
            for job in configured(ws):
                if job.lane != lane or not due(job, state.get(job.name, {}), fired):
                    continue
                here = _current(ws)  # (again for each: the one before may run long)
                if eligible(job, here):
                    outcomes.append(_run_job(here, job, runners, clock))
    return outcomes


def _current(ws: Workspace) -> Workspace:
    """``ws`` with who writes it read again from its profile (everything else
    as the caller loaded it)."""
    profile = ws.root / PROFILE_FILENAME
    if not profile.is_file():
        return ws  # (a workspace built in memory: nothing on file to ask)
    # (All of it, when it can be read: a sync just before may have brought
    # the owner's newer rules, a private term among them.)
    with contextlib.suppress(ConfigError):
        ws = load(ws.root)
    try:
        table = read_toml(profile).get("sync")
        readable = True
    except ConfigError:
        table, readable = None, False
    lead: dict[str, object] = {
        "writer": table.get("writer", "") if isinstance(table, Mapping) else "",
        "term": table.get("term", 0) if isinstance(table, Mapping) else 0,
    }
    if not readable or role_conflict(ws.root):
        # A profile that cannot be read, or a role this machine may not use
        # for now: nothing that is the writer's runs here.
        lead["writer"] = "(nobody)"
    return replace(ws, config={**ws.config, "sync": {**ws.table("sync"), **lead}})


def run_one(ws: Workspace, name: str, runners: Mapping[str, Runner]) -> Outcome:
    """Run job ``name`` now, whatever its schedule says and even when it is
    disabled: asking by name is the owner's decision. It still runs only on a
    machine its ``on`` names, and only when its lane is free."""
    jobs = {job.name: job for job in configured(ws)}
    if name not in jobs:
        kind = ws.table("jobs", name).get("run", name)
        if kind in RETIRED_JOB_KINDS:
            raise ConfigError(
                f"job {name!r}: {kind} jobs were removed in this version of "
                "brainkit; nothing was run"
            )
        known = ", ".join(jobs) or "none"
        raise ConfigError(f"unknown job {name!r} (configured: {known})")
    job = jobs[name]
    ws = _current(ws)
    if not _here(job, ws):
        where = f"the writer ({ws.writer})" if job.on == "writer" else job.on
        return Outcome(name, "skipped", f"runs on {where}; this is {ws.machine}")
    with _lock(_lane_lock(ws, job.lane)) as free:
        if not free:
            reason = f"the {job.lane} lane is busy: another job is still running"
            return Outcome(name, "skipped", reason)
        return _run_job(ws, job, runners, _clock(None))


def _schedule(job: Job) -> str:
    if job.every is None:
        at = job.at or 0
        return f"at {at // 60:02d}:{at % 60:02d}"
    unit, size = next(pair for pair in _UNITS if job.every % pair[1] == 0)
    return f"every {job.every // size}{unit}"


def status(ws: Workspace) -> list[dict[str, object]]:
    """Every configured job with its schedule and how its last run went."""
    state = read_state(ws)
    rows: list[dict[str, object]] = []
    for job in configured(ws):
        entry = state.get(job.name, {})
        rows.append(
            {
                "name": job.name,
                "kind": job.kind,
                "lane": job.lane,
                "schedule": _schedule(job),
                "on": job.on,
                "enabled": job.enabled,
                "eligible": eligible(job, ws),
                "status": str(entry.get("status") or ""),
                "last_start": str(entry.get("last_start") or ""),
                "last_ok": str(entry.get("last_ok") or ""),
                "failures": _count(entry.get("failures")),
                "message": str(entry.get("message") or ""),
            }
        )
    return rows


def default_system() -> str:
    """The scheduler this platform offers."""
    if sys.platform == "darwin":
        return "launchd"
    return "systemd" if shutil.which("systemctl") else "cron"


def plist_path(home: Path) -> Path:
    return home / "Library" / "LaunchAgents" / f"{LABEL}.plist"


def unit_paths(home: Path) -> tuple[Path, Path]:
    """The systemd user service and the timer that starts it."""
    units = home / ".config" / "systemd" / "user"
    return units / f"{UNIT}.service", units / f"{UNIT}.timer"


def _system(system: str) -> str:
    system = system or default_system()
    if system not in SYSTEMS:
        raise ConfigError(
            f"unknown scheduler {system!r}: expected one of {', '.join(SYSTEMS)}"
        )
    return system


def _search_path() -> str:
    # The timer's own PATH lacks ~/.local/bin and Homebrew, where brainkit and
    # the agent CLI usually live; it gets the one `install` was run with.
    return os.environ.get("PATH") or os.defpath


def _attempt(run: Run, argv: Sequence[str]) -> str:
    """Run one scheduler command and say how it went; nothing is raised."""
    command = shlex.join(argv)
    try:
        done = run(argv)
    except OSError as e:
        return f"could not run `{command}`: {e}"
    if done.returncode == 0:
        return f"ran `{command}`"
    reason = (done.stderr or done.stdout).strip() or f"exit status {done.returncode}"
    return f"`{command}` failed: {reason.splitlines()[0]}"


def _install_launchd(command: list[str], home: Path, load: bool, run: Run) -> list[str]:
    plist = plist_path(home)
    log = home / "Library" / "Logs" / "brainkit" / "tick.log"
    log.parent.mkdir(parents=True, exist_ok=True)  # launchd creates only the file
    agent = {
        "Label": LABEL,
        "ProgramArguments": command,
        "StartInterval": 60,
        "RunAtLoad": True,
        "ProcessType": "Background",
        # The slow lane is a child that must outlive the tick that starts it.
        "AbandonProcessGroup": True,
        "EnvironmentVariables": {"PATH": _search_path()},
        "StandardOutPath": str(log),
        "StandardErrorPath": str(log),
    }
    _write(plist, plistlib.dumps(agent).decode("utf-8"))
    domain = f"gui/{os.getuid()}"
    bootstrap = ["launchctl", "bootstrap", domain, str(plist)]
    if not load:
        return [f"wrote {plist}", f"not loaded; to load: {shlex.join(bootstrap)}"]
    _attempt(run, ["launchctl", "bootout", f"{domain}/{LABEL}"])  # not loaded: fine
    return [f"wrote {plist}", _attempt(run, bootstrap), f"the tick logs to {log}"]


def _unit_word(text: str) -> str:
    """One word of a unit file line, quoted, with ``%`` kept literal."""
    escaped = text.replace("\\", "\\\\").replace('"', '\\"').replace("%", "%%")
    return f'"{escaped}"'


_SERVICE = """\
[Unit]
Description=brainkit scheduler tick

[Service]
Type=oneshot
KillMode=process
ExecStart={command}
Environment={path}
"""

_TIMER = """\
[Unit]
Description=Run the brainkit scheduler tick every minute

[Timer]
OnCalendar=minutely
Persistent=true

[Install]
WantedBy=timers.target
"""


def _install_systemd(command: list[str], home: Path, load: bool, run: Run) -> list[str]:
    service, timer = unit_paths(home)
    # systemd expands $ in ExecStart; a path holding one must stay as it is.
    start = " ".join([_unit_word(command[0]).replace("$", "$$"), *command[1:]])
    path = _unit_word(f"PATH={_search_path()}")
    _write(service, _SERVICE.format(command=start, path=path))
    _write(timer, _TIMER)
    lines = [f"wrote {service}", f"wrote {timer}"]
    enable = ["systemctl", "--user", "enable", "--now", timer.name]
    if load:
        lines.append(_attempt(run, ["systemctl", "--user", "daemon-reload"]))
        lines.append(_attempt(run, enable))
    else:
        lines.append(f"not enabled; to enable: {shlex.join(enable)}")
    lines.append("jobs must survive logout: run `loginctl enable-linger $USER` once")
    return lines


def install(
    *,
    executable: str = "",
    system: str = "",
    home: Path | None = None,
    load: bool = True,
    run: Run = _run,
) -> list[str]:
    """Set up the OS timer that runs the tick every minute.

    Returns what was written and run, as sentences. A load command that fails
    is one of those sentences, not an exception. For cron nothing is written:
    the crontab is the user's file, so the line to add is returned instead.
    """
    system = _system(system)
    home = home or Path.home()
    found = shutil.which(executable or "brainkit") or executable or sys.argv[0]
    command = [os.path.abspath(found), *TICK_ARGS]
    if system == "launchd":
        return _install_launchd(command, home, load, run)
    if system == "systemd":
        return _install_systemd(command, home, load, run)
    line = f"PATH={shlex.quote(_search_path())} {shlex.join(command)} >/dev/null 2>&1"
    return [
        "cron: nothing written; add this line with `crontab -e`:",
        f"* * * * * {line}",
    ]


def _remove(*paths: Path) -> list[str]:
    lines: list[str] = []
    for path in paths:
        try:
            path.unlink()
        except FileNotFoundError:
            lines.append(f"{path} was not there")
        else:
            lines.append(f"removed {path}")
    return lines


def uninstall(
    *, system: str = "", home: Path | None = None, run: Run = _run
) -> list[str]:
    """Stop the timer and remove what :func:`install` wrote; returns what was
    done, as sentences. Nothing installed is not an error."""
    system = _system(system)
    home = home or Path.home()
    if system == "launchd":
        bootout = ["launchctl", "bootout", f"gui/{os.getuid()}/{LABEL}"]
        return [_attempt(run, bootout), *_remove(plist_path(home))]
    if system == "systemd":
        service, timer = unit_paths(home)
        disable = ["systemctl", "--user", "disable", "--now", timer.name]
        return [
            _attempt(run, disable),
            *_remove(service, timer),
            _attempt(run, ["systemctl", "--user", "daemon-reload"]),
        ]
    return [
        "cron: nothing to remove; delete the `jobs tick --all` line with `crontab -e`"
    ]
