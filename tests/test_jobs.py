"""The scheduler tick: what is due, the two lanes, the state file, the timers."""

from __future__ import annotations

import fcntl
import json
import os
import plistlib
import subprocess
import sys
from collections.abc import Iterator, Sequence
from contextlib import contextmanager
from datetime import UTC, datetime, timedelta, timezone
from pathlib import Path

import pytest

from brainkit import jobs
from brainkit import workspace as wsp
from brainkit.jobs import Job, Outcome
from brainkit.workspace import ConfigError, Workspace

CET = timezone(timedelta(hours=1))
NOON = datetime(2026, 11, 30, 12, 0, tzinfo=CET)
MINUTE = timedelta(minutes=1)

# With the built-in table at noon on the writer, these are due (in this order):
# the three `every` jobs, which never ran, and doctor, whose 08:00 slot passed.
DUE_AT_NOON = ["sync", "sessions", "links", "normalize", "doctor"]
ONLY_SYNC = (
    "[jobs.sessions]\nenabled = false\n"
    "[jobs.links]\nenabled = false\n"
    "[jobs.normalize]\nenabled = false\n"
    "[jobs.doctor]\nenabled = false\n"
)


@pytest.fixture
def ws(tmp_path: Path) -> Workspace:
    return wsp.init(tmp_path / "ws")[0]


def _configure(ws: Workspace, text: str) -> Workspace:
    (ws.local / "local.toml").write_text(text, encoding="utf-8")
    return wsp.load(ws.root)


def _runners(calls: list[str], **status: str) -> dict[str, jobs.Runner]:
    """A runner per kind that notes the call and reports ``status[kind]``."""

    def make(kind: str) -> jobs.Runner:
        def runner(ws: Workspace) -> Outcome:
            calls.append(kind)
            return Outcome(kind, status.get(kind, "ok"), f"{kind} ran")

        return runner

    return {kind: make(kind) for kind in wsp.JOB_KINDS}


def _raising(error: BaseException) -> jobs.Runner:
    def runner(ws: Workspace) -> Outcome:
        raise error

    return runner


def _names(outcomes: list[Outcome]) -> list[str]:
    return [outcome.job for outcome in outcomes]


def _state(ws: Workspace) -> dict[str, dict[str, object]]:
    data = json.loads((ws.state / "jobs.json").read_text(encoding="utf-8"))
    assert isinstance(data, dict)
    return data


@contextmanager
def _held(ws: Workspace, lane: str) -> Iterator[None]:
    """Hold a lane's lock the way a tick that is still running would."""
    path = ws.local / "locks" / f"tick-{lane}.lock"
    path.parent.mkdir(parents=True, exist_ok=True)
    with open(path, "ab") as handle:
        fcntl.flock(handle, fcntl.LOCK_EX)
        yield


def _every(text: str) -> Job:
    return Job("j", "sync", wsp.duration_seconds(text), None, "all", True)


def _at(text: str) -> Job:
    return Job("j", "pull", None, wsp.clock_minutes(text), "all", True)


def _started(when: datetime, failures: int = 0) -> dict[str, object]:
    return {"last_start": when.isoformat(timespec="seconds"), "failures": failures}


# --- configuration -----------------------------------------------------------


def test_configured_reads_the_built_in_table_in_order(ws: Workspace) -> None:
    found = jobs.configured(ws)
    assert [job.name for job in found] == [
        "sync",
        "sessions",
        "links",
        "normalize",
        "pull",
        "research",
        "update",
        "refresh",
        "doctor",
    ]
    by_name = {job.name: job for job in found}
    assert by_name["sync"] == Job("sync", "sync", 300, None, "all", True)
    assert by_name["pull"] == Job("pull", "pull", None, 18 * 60, "writer", False)
    assert {job.name for job in found if job.lane == "slow"} == {
        "pull",
        "research",
        "update",
        "refresh",
    }
    assert by_name["doctor"].lane == "fast"


def test_configured_defaults_and_custom_jobs(ws: Workspace) -> None:
    ws = _configure(
        ws,
        '[jobs.fast-sync]\nrun = "sync"\nevery = "90s"\n'
        '[jobs.nightly]\nrun = "research"\nat = "3:30"\n'
        '[jobs.sessions]\nenabled = "yes"\n'
        '[jobs.teleport]\nevery = "1h"\non = "testbox"\n',
    )
    by_name = {job.name: job for job in jobs.configured(ws)}
    # `enabled` defaults to true, and `on` to where the kind belongs.
    assert by_name["fast-sync"] == Job("fast-sync", "sync", 90, None, "all", True)
    assert by_name["nightly"] == Job("nightly", "research", None, 210, "writer", True)
    # `run` defaults to the table name, whatever it is.
    assert by_name["teleport"].kind == "teleport"
    assert by_name["teleport"].on == "testbox"
    # Only a real `true` enables a job.
    assert by_name["sessions"].enabled is False
    # Custom jobs come after the built-in ones.
    assert list(by_name)[-3:] == ["fast-sync", "nightly", "teleport"]


def test_configured_leaves_out_what_problems_rejects(ws: Workspace) -> None:
    ws = _configure(
        ws,
        '[jobs]\nbroken = "x"\n'
        '[jobs.both]\nrun = "sync"\nevery = "5m"\nat = "10:00"\n'
        '[jobs.neither]\nrun = "sync"\n'
        '[jobs.badevery]\nrun = "sync"\nevery = "soon"\n'
        '[jobs.badat]\nrun = "sync"\nat = "25:00"\n'
        # An `every` on top of a built-in `at` replaces it.
        '[jobs.doctor]\nevery = "1h"\n',
    )
    assert len(ws.problems()) == 5
    found = jobs.configured(ws)
    assert [job.name for job in found] == [
        "sync",
        "sessions",
        "links",
        "normalize",
        "pull",
        "research",
        "update",
        "refresh",
        "doctor",
    ]
    assert (found[-1].every, found[-1].at) == (3600, None)


def test_eligible_follows_on_and_enabled(ws: Workspace, tmp_path: Path) -> None:
    def job(on: str, enabled: bool = True) -> Job:
        return Job("j", "sync", 60, None, on, enabled)

    assert ws.is_writer
    assert jobs.eligible(job("all"), ws)
    assert jobs.eligible(job("writer"), ws)
    assert jobs.eligible(job("testbox"), ws)
    assert not jobs.eligible(job("otherbox"), ws)
    assert not jobs.eligible(job("all", enabled=False), ws)
    mirror, _ = wsp.init(
        tmp_path / "mirror", overrides={"sync": {"writer": "hub", "peer": "hub:b"}}
    )
    assert not mirror.is_writer
    assert jobs.eligible(job("all"), mirror)
    assert jobs.eligible(job("testbox"), mirror)
    assert not jobs.eligible(job("writer"), mirror)
    assert not jobs.eligible(job("hub"), mirror)


# --- due -----------------------------------------------------------------------


def test_due_every_waits_its_interval() -> None:
    job = _every("5m")
    assert jobs.due(job, {}, NOON)  # never started
    assert not jobs.due(job, _started(NOON), NOON)
    assert not jobs.due(job, _started(NOON), NOON + timedelta(seconds=299))
    assert jobs.due(job, _started(NOON), NOON + 5 * MINUTE)


def test_due_every_backs_off_per_consecutive_failure_up_to_16x() -> None:
    job = _every("5m")
    for failures, minutes in ((1, 10), (2, 20), (4, 80), (99, 80)):
        state = _started(NOON, failures)
        assert not jobs.due(job, state, NOON + (minutes - 1) * MINUTE)
        assert jobs.due(job, state, NOON + minutes * MINUTE)


def test_due_tolerates_a_damaged_state_entry() -> None:
    job = _every("5m")
    later = NOON + 5 * MINUTE
    assert jobs.due(job, {"last_start": "yesterday-ish"}, NOON)
    assert jobs.due(job, {"last_start": 1234}, NOON)
    for failures in ("many", True, -3, 1.5, None):
        state: dict[str, object] = {**_started(NOON), "failures": failures}
        assert jobs.due(job, state, later)  # no backoff from garbage


def test_due_ignores_a_start_recorded_in_the_future() -> None:
    # The clock was wrong once; the job must not wait until that moment comes.
    ahead = _started(NOON + timedelta(days=400))
    assert jobs.due(_every("5m"), ahead, NOON)
    assert jobs.due(_at("08:00"), ahead, NOON)
    assert not jobs.due(_at("18:00"), ahead, NOON)


def test_due_reads_naive_times_as_local_time() -> None:
    job = _every("5m")
    now = datetime(2026, 11, 30, 12, 0)  # no timezone: local time
    assert jobs.due(job, {}, now)
    assert not jobs.due(job, {"last_start": "2026-11-30T11:58:00"}, now)
    assert jobs.due(job, {"last_start": "2026-11-30T11:55:00"}, now)
    # An aware stamp and a naive `now` still compare as instants.
    recent = (now.astimezone() - MINUTE).astimezone(UTC).isoformat()
    assert not jobs.due(job, {"last_start": recent}, now)


def test_due_at_a_job_that_never_ran_waits_for_todays_slot() -> None:
    job = _at("18:00")
    day = NOON.replace(hour=0)
    assert not jobs.due(job, {}, day)
    assert not jobs.due(job, {}, day.replace(hour=17, minute=59))
    assert jobs.due(job, {}, day.replace(hour=18))
    assert jobs.due(job, {}, day.replace(hour=23, minute=59))


def test_due_at_runs_once_per_slot() -> None:
    job = _at("18:00")
    slot = NOON.replace(hour=18)
    ran = _started(slot + timedelta(seconds=20))
    assert not jobs.due(job, ran, slot + MINUTE)
    assert not jobs.due(job, ran, slot.replace(hour=23, minute=59))
    # Past midnight the latest slot is still the one it ran for.
    assert not jobs.due(job, ran, slot + timedelta(hours=7))
    assert not jobs.due(job, ran, slot + timedelta(hours=23, minutes=59))
    assert jobs.due(job, ran, slot + timedelta(days=1))


def test_due_at_catches_up_a_slot_missed_while_asleep() -> None:
    job = _at("18:00")
    yesterday = _started(NOON.replace(hour=18) - timedelta(days=1))
    assert not jobs.due(job, yesterday, NOON)  # today's slot is still ahead
    assert jobs.due(job, yesterday, NOON.replace(hour=21, minute=40))  # woke late


def test_due_at_catches_up_across_midnight() -> None:
    job = _at("23:30")
    # Ran on the 28th, slept through the slot on the 29th, woke on the 30th.
    ran = _started(datetime(2026, 11, 28, 23, 30, 5, tzinfo=CET))
    woke = datetime(2026, 11, 30, 7, 0, tzinfo=CET)
    assert jobs.due(job, ran, woke)
    caught_up = _started(woke)
    assert not jobs.due(job, caught_up, woke + MINUTE)
    assert not jobs.due(job, caught_up, woke.replace(hour=23, minute=29))
    assert jobs.due(job, caught_up, woke.replace(hour=23, minute=30))


def test_due_at_compares_instants_across_timezones() -> None:
    job = _at("18:00")
    # 17:30 UTC is 18:30 CET: it already ran for today's slot.
    ran = {"last_start": "2026-11-30T17:30:00+00:00"}
    assert not jobs.due(job, ran, NOON.replace(hour=19))
    # 16:30 UTC is 17:30 CET: that was before the slot.
    early = {"last_start": "2026-11-30T16:30:00+00:00"}
    assert jobs.due(job, early, NOON.replace(hour=19))


def test_due_is_false_for_a_job_with_no_schedule() -> None:
    assert not jobs.due(Job("j", "sync", None, None, "all", True), {}, NOON)


# --- tick ----------------------------------------------------------------------


def test_tick_runs_what_is_due_in_configured_order(ws: Workspace) -> None:
    calls: list[str] = []
    outcomes = jobs.tick(ws, _runners(calls), now=NOON)
    assert calls == DUE_AT_NOON
    assert outcomes == [Outcome(name, "ok", f"{name} ran") for name in DUE_AT_NOON]
    # A minute later nothing is due; after five, sync and links are again.
    assert jobs.tick(ws, _runners(calls), now=NOON + MINUTE) == []
    assert _names(jobs.tick(ws, _runners(calls), now=NOON + 5 * MINUTE)) == [
        "sync",
        "links",
    ]
    assert _names(jobs.tick(ws, _runners(calls), now=NOON + 10 * MINUTE)) == [
        "sync",
        "links",
        "normalize",
    ]


def test_tick_records_every_run_in_the_state_file(
    ws: Workspace, monkeypatch: pytest.MonkeyPatch
) -> None:
    elapsed = [0.0]
    monkeypatch.setattr("brainkit.jobs.time.monotonic", lambda: elapsed[0])

    def slow_sync(ws: Workspace) -> Outcome:
        # The start is on record before the job ends (or dies).
        assert _state(ws)["sync"] == {
            "last_start": "2026-11-30T12:00:00+01:00",
            "status": "running",
        }
        elapsed[0] += 90
        return Outcome("whatever", "ok", "pulled 3 files")

    ws = _configure(ws, ONLY_SYNC)
    assert jobs.tick(ws, {"sync": slow_sync}, now=NOON) == [
        Outcome("sync", "ok", "pulled 3 files")  # named after the job
    ]
    path = ws.state / "jobs.json"
    assert _state(ws) == {
        "sync": {
            "last_start": "2026-11-30T12:00:00+01:00",
            "last_end": "2026-11-30T12:01:30+01:00",
            "last_ok": "2026-11-30T12:01:30+01:00",
            "status": "ok",
            "message": "pulled 3 files",
            "failures": 0,
        }
    }
    text = path.read_text(encoding="utf-8")
    assert text == json.dumps(_state(ws), indent=1, sort_keys=True) + "\n"
    assert [p.name for p in path.parent.iterdir()] == ["jobs.json"]  # no temp left


def test_tick_names_the_outcome_after_the_job_not_the_kind(ws: Workspace) -> None:
    ws = _configure(ws, ONLY_SYNC + '[jobs.fast-sync]\nrun = "sync"\nevery = "1m"\n')
    calls: list[str] = []
    assert _names(jobs.tick(ws, _runners(calls), now=NOON)) == ["sync", "fast-sync"]
    assert calls == ["sync", "sync"]
    assert set(_state(ws)) == {"sync", "fast-sync"}


def test_tick_runs_the_fast_lane_before_the_slow_one(ws: Workspace) -> None:
    ws = _configure(
        ws, "[jobs.pull]\nenabled = true\n[jobs.research]\nenabled = true\n"
    )
    calls: list[str] = []
    # 18:30: pull's slot has passed; research (05:00) and doctor (08:00) too.
    outcomes = jobs.tick(ws, _runners(calls), now=NOON.replace(hour=18, minute=30))
    assert calls == [
        "sync",
        "sessions",
        "links",
        "normalize",
        "doctor",
        "pull",
        "research",
    ]
    assert _names(outcomes) == calls


def test_tick_passes_over_a_busy_lane_silently(ws: Workspace) -> None:
    ws = _configure(ws, "[jobs.research]\nenabled = true\n")
    calls: list[str] = []
    with _held(ws, "slow"):  # an agent job from an earlier tick is still running
        assert _names(jobs.tick(ws, _runners(calls), now=NOON)) == DUE_AT_NOON
    assert "research" not in _state(ws)
    with _held(ws, "fast"):
        assert _names(jobs.tick(ws, _runners(calls), now=NOON + MINUTE)) == ["research"]
    with _held(ws, "fast"), _held(ws, "slow"):
        assert jobs.tick(ws, _runners(calls), now=NOON + 20 * MINUTE) == []
    # Nothing was lost: the lanes are free again and the due jobs run.
    assert _names(jobs.tick(ws, _runners(calls), now=NOON + 20 * MINUTE)) == [
        "sync",
        "sessions",
        "links",
        "normalize",
    ]


def test_tick_turns_a_raising_runner_into_a_failed_outcome(ws: Workspace) -> None:
    calls: list[str] = []
    runners = _runners(calls)
    runners["sync"] = _raising(RuntimeError("rsync: connection reset"))
    runners["sessions"] = _raising(KeyError())  # no text of its own
    runners["normalize"] = _raising(SystemExit(2))
    outcomes = jobs.tick(ws, runners, now=NOON)
    assert outcomes == [
        Outcome("sync", "failed", "rsync: connection reset"),
        Outcome("sessions", "failed", "KeyError"),
        Outcome("links", "ok", "links ran"),
        Outcome("normalize", "failed", "exited with status 2"),
        Outcome("doctor", "ok", "doctor ran"),  # the tick went on
    ]
    state = _state(ws)
    assert state["sync"]["status"] == "failed"
    assert state["sync"]["message"] == "rsync: connection reset"
    assert state["sync"]["failures"] == 1
    assert state["sync"]["last_ok"] == ""
    assert state["doctor"]["failures"] == 0


def test_tick_fails_a_job_with_no_runner_or_a_made_up_status(ws: Workspace) -> None:
    ws = _configure(ws, ONLY_SYNC + '[jobs.teleport]\nevery = "1h"\non = "all"\n')
    outcomes = jobs.tick(
        ws, {"sync": lambda ws: Outcome("sync", "great", "all good")}, now=NOON
    )
    assert outcomes == [
        Outcome("sync", "failed", "runner returned status 'great'"),
        Outcome("teleport", "failed", "no runner for kind teleport"),
    ]
    assert _state(ws)["teleport"]["failures"] == 1


def test_failures_back_off_an_every_job_and_success_resets(ws: Workspace) -> None:
    ws = _configure(ws, ONLY_SYNC)
    result = {"sync": "failed"}

    def sync(ws: Workspace) -> Outcome:
        return Outcome("sync", result["sync"], "")

    def ran(minutes: int) -> bool:
        outcomes = jobs.tick(ws, {"sync": sync}, now=NOON + minutes * MINUTE)
        return bool(outcomes)

    assert ran(0)
    assert _state(ws)["sync"]["failures"] == 1
    assert not ran(5)  # one failure: the interval is doubled
    assert ran(10)
    assert _state(ws)["sync"]["failures"] == 2
    assert not ran(29)  # two failures: four intervals
    result["sync"] = "ok"
    assert ran(30)
    assert _state(ws)["sync"]["failures"] == 0
    assert _state(ws)["sync"]["status"] == "ok"
    assert not ran(34)
    assert ran(35)  # back to the normal pace


def test_skipped_is_not_a_failure_and_does_not_back_off(ws: Workspace) -> None:
    ws = _configure(ws, ONLY_SYNC)
    result = {"sync": "skipped"}

    def sync(ws: Workspace) -> Outcome:
        return Outcome("sync", result["sync"], "peer unreachable")

    def tick(minutes: int) -> list[Outcome]:
        return jobs.tick(ws, {"sync": sync}, now=NOON + minutes * MINUTE)

    assert tick(0) == [Outcome("sync", "skipped", "peer unreachable")]
    entry = _state(ws)["sync"]
    assert (entry["status"], entry["failures"], entry["last_ok"]) == ("skipped", 0, "")
    assert tick(5) != []  # the normal interval, no backoff
    # A skip neither adds to earlier failures nor forgives them.
    result["sync"] = "failed"
    assert tick(10) != []
    result["sync"] = "skipped"
    assert tick(20) != []
    assert _state(ws)["sync"]["failures"] == 1
    result["sync"] = "ok"
    assert tick(30) != []
    result["sync"] = "skipped"
    assert tick(35) != []
    entry = _state(ws)["sync"]
    assert entry["failures"] == 0
    assert entry["last_ok"] == "2026-11-30T12:30:00+01:00"  # kept from the ok run


def test_tick_sets_brainkit_job_for_the_run_and_restores_it(
    ws: Workspace, monkeypatch: pytest.MonkeyPatch
) -> None:
    seen: list[str | None] = []

    def spy(ws: Workspace) -> Outcome:
        seen.append(os.environ.get("BRAINKIT_JOB"))
        return Outcome("x", "ok")

    def spy_then_raise(ws: Workspace) -> Outcome:
        seen.append(os.environ.get("BRAINKIT_JOB"))
        raise RuntimeError("boom")

    def clears_it(ws: Workspace) -> Outcome:
        del os.environ["BRAINKIT_JOB"]
        return Outcome("x", "ok")

    runners: dict[str, jobs.Runner] = {
        "sync": spy,
        "sessions": spy_then_raise,
        "normalize": spy,
        "doctor": clears_it,
    }
    monkeypatch.delenv("BRAINKIT_JOB", raising=False)
    jobs.tick(ws, runners, now=NOON)
    assert seen == ["sync", "sessions", "normalize"]
    assert "BRAINKIT_JOB" not in os.environ  # it was unset before

    monkeypatch.setenv("BRAINKIT_JOB", "outer")
    seen.clear()
    # Half an hour on: sessions failed once, so its 15 minutes were doubled.
    jobs.tick(ws, runners, now=NOON + 30 * MINUTE)
    assert seen == ["sync", "sessions", "normalize"]
    assert os.environ["BRAINKIT_JOB"] == "outer"


def test_writer_jobs_do_not_run_on_a_mirror(tmp_path: Path) -> None:
    mirror, _ = wsp.init(
        tmp_path / "mirror",
        overrides={"sync": {"writer": "hub", "peer": "hub:brains/mirror"}},
    )
    mirror = _configure(
        mirror,
        "[jobs.research]\nenabled = true\n"
        '[jobs.mine]\nrun = "sync"\nevery = "1m"\non = "testbox"\n'
        '[jobs.theirs]\nrun = "sync"\nevery = "1m"\non = "hub"\n',
    )
    calls: list[str] = []
    outcomes = jobs.tick(mirror, _runners(calls), now=NOON)
    assert _names(outcomes) == ["sync", "sessions", "links", "doctor", "mine"]
    assert "normalize" not in calls and "research" not in calls


def test_a_disabled_job_does_not_run(ws: Workspace) -> None:
    calls: list[str] = []
    late = NOON.replace(hour=23, minute=30)  # every slot of the day has passed
    assert _names(jobs.tick(ws, _runners(calls), now=late)) == DUE_AT_NOON
    ws = _configure(
        ws, "[jobs.sync]\nenabled = false\n[jobs.research]\nenabled = true\n"
    )
    outcomes = jobs.tick(ws, _runners(calls), now=late + 20 * MINUTE)
    assert _names(outcomes) == ["sessions", "links", "normalize", "research"]


def test_jobs_of_a_retired_kind_never_run(ws: Workspace) -> None:
    # What a profile written by an older brainkit may still say.
    ws = _configure(
        ws,
        "[jobs.compile]\nenabled = true\n"
        '[jobs.dream]\nenabled = true\nat = "02:00"\n'
        '[jobs.nightly]\nrun = "dream"\nevery = "1h"\n',
    )
    assert ws.problems() == []
    retired = {"compile", "dream", "nightly"}
    assert not retired & {job.name for job in jobs.configured(ws)}
    assert not retired & {str(row["name"]) for row in jobs.status(ws)}
    calls: list[str] = []
    late = NOON.replace(hour=23, minute=30)  # every slot of the day has passed
    assert not jobs.pending(ws, "slow", now=late)  # no agent lane is started
    assert _names(jobs.tick(ws, _runners(calls), now=late)) == DUE_AT_NOON
    for name in sorted(retired):
        with pytest.raises(ConfigError, match="removed in this version"):
            jobs.run_one(ws, name, _runners(calls))
    assert calls == DUE_AT_NOON


def test_tick_defaults_to_the_local_time(ws: Workspace) -> None:
    ws = _configure(ws, ONLY_SYNC)
    before = datetime.now().astimezone().replace(microsecond=0)
    assert _names(jobs.tick(ws, _runners([]))) == ["sync"]
    started = datetime.fromisoformat(str(_state(ws)["sync"]["last_start"]))
    assert started.utcoffset() is not None
    assert before <= started <= datetime.now().astimezone()
    assert jobs.tick(ws, _runners([])) == []


def test_state_survives_damage_and_another_lanes_writes(ws: Workspace) -> None:
    ws = _configure(ws, ONLY_SYNC)
    path = ws.state / "jobs.json"
    path.parent.mkdir(parents=True)
    for damaged in ("not json", "[1, 2]", "\xff\xfe"):
        path.write_text(damaged, encoding="latin-1")
        assert jobs.read_state(ws) == {}
    path.write_text('{"sync": "x", "pull": {"failures": 2}}', encoding="utf-8")
    assert jobs.read_state(ws) == {"pull": {"failures": 2}}

    def sync(ws: Workspace) -> Outcome:
        # The other lane's process finishes a job while this one runs.
        state = jobs.read_state(ws)
        state["pull"] = {"failures": 3}
        path.write_text(json.dumps(state), encoding="utf-8")
        return Outcome("sync", "ok", "x" * 2000)

    outcomes = jobs.tick(ws, {"sync": sync}, now=NOON)
    assert outcomes == [Outcome("sync", "ok", "x" * 2000)]
    state = _state(ws)
    assert state["pull"] == {"failures": 3}
    assert state["sync"]["message"] == "x" * 500  # the state file stays small


# --- run_one and status --------------------------------------------------------


def test_run_one_ignores_the_schedule_and_enabled(ws: Workspace) -> None:
    calls: list[str] = []
    jobs.tick(ws, _runners(calls), now=NOON)
    calls.clear()
    assert jobs.run_one(ws, "sync", _runners(calls)) == Outcome(
        "sync", "ok", "sync ran"
    )
    # Disabled, and hours before its slot: asked for by name, it runs.
    assert jobs.run_one(ws, "pull", _runners(calls)).status == "ok"
    assert calls == ["sync", "pull"]
    assert _state(ws)["pull"]["status"] == "ok"
    with pytest.raises(ConfigError, match=r"unknown job 'nope'.*sync, sessions"):
        jobs.run_one(ws, "nope", _runners(calls))


def test_run_one_reports_no_jobs_at_all(ws: Workspace) -> None:
    ws = wsp.Workspace(root=ws.root, config={}, machine="testbox")
    with pytest.raises(ConfigError, match="configured: none"):
        jobs.run_one(ws, "sync", {})


def test_run_one_skips_when_the_lane_is_busy(ws: Workspace) -> None:
    calls: list[str] = []
    with _held(ws, "slow"):
        outcome = jobs.run_one(ws, "pull", _runners(calls))
        assert jobs.run_one(ws, "sync", _runners(calls)).status == "ok"  # other lane
    assert outcome == Outcome(
        "pull", "skipped", "the slow lane is busy: another job is still running"
    )
    assert calls == ["sync"]
    assert "pull" not in _state(ws)


def test_run_one_stays_off_a_machine_the_job_is_not_for(tmp_path: Path) -> None:
    mirror, _ = wsp.init(
        tmp_path / "mirror", overrides={"sync": {"writer": "hub", "peer": "hub:b"}}
    )
    mirror = _configure(
        mirror, '[jobs.theirs]\nrun = "sync"\nevery = "1m"\non = "nas"\n'
    )
    calls: list[str] = []
    assert jobs.run_one(mirror, "normalize", _runners(calls)) == Outcome(
        "normalize", "skipped", "runs on the writer (hub); this is testbox"
    )
    assert jobs.run_one(mirror, "theirs", _runners(calls)) == Outcome(
        "theirs", "skipped", "runs on nas; this is testbox"
    )
    assert calls == []
    assert not (mirror.state / "jobs.json").exists()


def test_status_lists_every_job_with_its_last_run(ws: Workspace) -> None:
    ws = _configure(
        ws,
        '[jobs.a]\nrun = "sync"\nevery = "90s"\n'
        '[jobs.b]\nrun = "sync"\nevery = "2h"\n'
        '[jobs.c]\nrun = "sync"\nevery = "1d"\non = "nas"\n',
    )
    runners = _runners([])
    runners["sync"] = _raising(RuntimeError("no route to host"))
    jobs.tick(ws, runners, now=NOON)
    rows = {str(row["name"]): row for row in jobs.status(ws)}
    assert list(rows) == [job.name for job in jobs.configured(ws)]
    assert rows["sync"] == {
        "name": "sync",
        "kind": "sync",
        "lane": "fast",
        "schedule": "every 5m",
        "on": "all",
        "enabled": True,
        "eligible": True,
        "status": "failed",
        "last_start": "2026-11-30T12:00:00+01:00",
        "last_ok": "",
        "failures": 1,
        "message": "no route to host",
    }
    assert rows["doctor"]["last_ok"] == "2026-11-30T12:00:00+01:00"
    assert rows["research"] == {
        "name": "research",
        "kind": "research",
        "lane": "slow",
        "schedule": "at 05:00",
        "on": "writer",
        "enabled": False,
        "eligible": False,
        "status": "",
        "last_start": "",
        "last_ok": "",
        "failures": 0,
        "message": "",
    }
    schedules = {name: row["schedule"] for name, row in rows.items()}
    assert schedules["pull"] == "at 18:00"
    assert (schedules["a"], schedules["b"], schedules["c"]) == (
        "every 90s",
        "every 2h",
        "every 1d",
    )
    assert rows["c"]["enabled"] is True and rows["c"]["eligible"] is False


# --- install and uninstall -----------------------------------------------------


def _fake_run(calls: list[list[str]], fail: str = "") -> jobs.Run:
    """Records every command; one containing the word ``fail`` exits 5."""

    def run(argv: Sequence[str]) -> subprocess.CompletedProcess[str]:
        calls.append(list(argv))
        if fail and fail in argv:
            error = "Bootstrap failed: 5: Input/output error\nTry again.\n"
            return subprocess.CompletedProcess(argv, 5, "", error)
        return subprocess.CompletedProcess(argv, 0, "", "")

    return run


def _no_run(argv: Sequence[str]) -> subprocess.CompletedProcess[str]:
    raise AssertionError(f"nothing may be run here: {argv}")


def _files(root: Path) -> list[str]:
    return sorted(str(p.relative_to(root)) for p in root.rglob("*") if p.is_file())


@pytest.fixture
def search_path(monkeypatch: pytest.MonkeyPatch) -> str:
    path = "/opt/homebrew/bin:/usr/bin:/bin"
    monkeypatch.setenv("PATH", path)
    return path


def test_install_launchd_writes_the_agent_and_loads_it(
    tmp_path: Path, search_path: str
) -> None:
    calls: list[list[str]] = []
    lines = jobs.install(
        executable="/opt/bin/brainkit",
        system="launchd",
        home=tmp_path,
        run=_fake_run(calls),
    )
    plist = tmp_path / "Library" / "LaunchAgents" / "io.github.paldom.brainkit.plist"
    log = tmp_path / "Library" / "Logs" / "brainkit" / "tick.log"
    assert jobs.plist_path(tmp_path) == plist
    assert plistlib.loads(plist.read_bytes()) == {
        "Label": "io.github.paldom.brainkit",
        "ProgramArguments": ["/opt/bin/brainkit", "jobs", "tick", "--all"],
        "StartInterval": 60,
        "RunAtLoad": True,
        "ProcessType": "Background",
        "AbandonProcessGroup": True,
        "EnvironmentVariables": {"PATH": search_path},
        "StandardOutPath": str(log),
        "StandardErrorPath": str(log),
    }
    assert log.parent.is_dir()
    domain = f"gui/{os.getuid()}"
    assert calls == [
        ["launchctl", "bootout", f"{domain}/io.github.paldom.brainkit"],
        ["launchctl", "bootstrap", domain, str(plist)],
    ]
    assert lines == [
        f"wrote {plist}",
        f"ran `launchctl bootstrap {domain} {plist}`",
        f"the tick logs to {log}",
    ]
    assert _files(tmp_path) == ["Library/LaunchAgents/io.github.paldom.brainkit.plist"]


def test_install_launchd_reports_a_failed_load_instead_of_raising(
    tmp_path: Path, search_path: str
) -> None:
    calls: list[list[str]] = []
    lines = jobs.install(
        system="launchd", home=tmp_path, run=_fake_run(calls, "bootout")
    )
    assert len(calls) == 2  # a failed bootout (nothing was loaded) is not news
    assert not any("failed" in line for line in lines)

    lines = jobs.install(
        system="launchd", home=tmp_path, run=_fake_run(calls, "bootstrap")
    )
    assert any(
        line.startswith("`launchctl bootstrap")
        and line.endswith("failed: Bootstrap failed: 5: Input/output error")
        for line in lines
    )

    def silent(argv: Sequence[str]) -> subprocess.CompletedProcess[str]:
        return subprocess.CompletedProcess(argv, 3, "", "")

    lines = jobs.install(system="launchd", home=tmp_path, run=silent)
    assert any(line.endswith("failed: exit status 3") for line in lines)

    def missing(argv: Sequence[str]) -> subprocess.CompletedProcess[str]:
        raise FileNotFoundError(2, "No such file or directory", argv[0])

    lines = jobs.install(system="launchd", home=tmp_path, run=missing)
    assert any(line.startswith("could not run `launchctl bootstrap") for line in lines)
    assert jobs.plist_path(tmp_path).is_file()


def test_install_without_load_runs_nothing(tmp_path: Path, search_path: str) -> None:
    lines = jobs.install(system="launchd", home=tmp_path, load=False, run=_no_run)
    plist = jobs.plist_path(tmp_path)
    assert lines == [
        f"wrote {plist}",
        f"not loaded; to load: launchctl bootstrap gui/{os.getuid()} {plist}",
    ]
    lines = jobs.install(system="systemd", home=tmp_path, load=False, run=_no_run)
    assert (
        "not enabled; to enable: systemctl --user enable --now brainkit-tick.timer"
        in (lines)
    )
    assert all(path.is_file() for path in jobs.unit_paths(tmp_path))


def test_install_systemd_writes_the_service_and_timer(
    tmp_path: Path, search_path: str
) -> None:
    calls: list[list[str]] = []
    lines = jobs.install(
        executable="/opt/bin/brainkit",
        system="systemd",
        home=tmp_path,
        run=_fake_run(calls),
    )
    units = tmp_path / ".config" / "systemd" / "user"
    service, timer = units / "brainkit-tick.service", units / "brainkit-tick.timer"
    assert jobs.unit_paths(tmp_path) == (service, timer)
    assert service.read_text(encoding="utf-8").splitlines() == [
        "[Unit]",
        "Description=brainkit scheduler tick",
        "",
        "[Service]",
        "Type=oneshot",
        "KillMode=process",
        'ExecStart="/opt/bin/brainkit" jobs tick --all',
        f'Environment="PATH={search_path}"',
    ]
    assert timer.read_text(encoding="utf-8").splitlines() == [
        "[Unit]",
        "Description=Run the brainkit scheduler tick every minute",
        "",
        "[Timer]",
        "OnCalendar=minutely",
        "Persistent=true",
        "",
        "[Install]",
        "WantedBy=timers.target",
    ]
    assert calls == [
        ["systemctl", "--user", "daemon-reload"],
        ["systemctl", "--user", "enable", "--now", "brainkit-tick.timer"],
    ]
    assert lines == [
        f"wrote {service}",
        f"wrote {timer}",
        "ran `systemctl --user daemon-reload`",
        "ran `systemctl --user enable --now brainkit-tick.timer`",
        "jobs must survive logout: run `loginctl enable-linger $USER` once",
    ]


def test_install_systemd_keeps_odd_paths_literal(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("PATH", '/mnt/c/Program Files/x:/odd%d/"q"')
    jobs.install(
        executable="/home/me/my tools/brain$kit",
        system="systemd",
        home=tmp_path,
        load=False,
    )
    service = jobs.unit_paths(tmp_path)[0].read_text(encoding="utf-8")
    assert 'ExecStart="/home/me/my tools/brain$$kit" jobs tick --all\n' in service
    assert 'Environment="PATH=/mnt/c/Program Files/x:/odd%%d/\\"q\\""\n' in service


def test_install_cron_writes_nothing_and_returns_the_line(
    tmp_path: Path, search_path: str
) -> None:
    lines = jobs.install(
        executable="/opt/my tools/brainkit", system="cron", home=tmp_path, run=_no_run
    )
    assert lines == [
        "cron: nothing written; add this line with `crontab -e`:",
        f"* * * * * PATH={search_path} '/opt/my tools/brainkit' jobs tick --all"
        " >/dev/null 2>&1",
    ]
    assert _files(tmp_path) == []


def test_install_picks_the_platforms_scheduler(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    tools: dict[str, str] = {}
    monkeypatch.setattr("brainkit.jobs.shutil.which", lambda name: tools.get(name))
    monkeypatch.setattr("brainkit.jobs.sys.platform", "darwin")
    assert jobs.default_system() == "launchd"
    monkeypatch.setattr("brainkit.jobs.sys.platform", "linux")
    assert jobs.default_system() == "cron"
    assert jobs.install(home=tmp_path, run=_no_run)[0].startswith("cron:")
    tools["systemctl"] = "/usr/bin/systemctl"
    assert jobs.default_system() == "systemd"
    jobs.install(home=tmp_path, load=False, run=_no_run)
    assert jobs.unit_paths(tmp_path)[1].is_file()
    for call in (jobs.install, jobs.uninstall):
        with pytest.raises(ConfigError, match="unknown scheduler 'windows'"):
            call(system="windows", home=tmp_path, run=_no_run)


def test_install_finds_the_executable(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, search_path: str
) -> None:
    tools = {"brainkit": "/usr/local/bin/brainkit", "bk": "/opt/bin/bk"}
    monkeypatch.setattr("brainkit.jobs.shutil.which", lambda name: tools.get(name))
    monkeypatch.setattr(
        "brainkit.jobs.sys.argv", ["bin/brainkit-dev", "jobs", "install"]
    )
    monkeypatch.chdir(tmp_path)

    def command(executable: str = "") -> str:
        line = jobs.install(executable=executable, system="cron")[1]
        return line.split()[6]

    assert command() == "/usr/local/bin/brainkit"  # from PATH
    assert command("bk") == "/opt/bin/bk"  # a name is looked up
    assert command("/elsewhere/brainkit") == "/elsewhere/brainkit"
    del tools["brainkit"]
    assert command() == str(Path.cwd() / "bin" / "brainkit-dev")  # argv[0], absolute


def test_install_and_uninstall_default_to_the_users_home(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("HOME", str(tmp_path))
    jobs.install(system="launchd", load=False)
    assert jobs.plist_path(tmp_path).is_file()
    calls: list[list[str]] = []
    jobs.uninstall(system="launchd", run=_fake_run(calls))
    assert not jobs.plist_path(tmp_path).exists()


def test_uninstall_launchd_boots_out_and_removes_the_plist(tmp_path: Path) -> None:
    jobs.install(system="launchd", home=tmp_path, load=False)
    plist = jobs.plist_path(tmp_path)
    calls: list[list[str]] = []
    bootout = f"launchctl bootout gui/{os.getuid()}/io.github.paldom.brainkit"
    lines = jobs.uninstall(system="launchd", home=tmp_path, run=_fake_run(calls))
    assert calls == [bootout.split()]
    assert lines == [f"ran `{bootout}`", f"removed {plist}"]
    # Again, with nothing installed: not an error.
    lines = jobs.uninstall(
        system="launchd", home=tmp_path, run=_fake_run(calls, "bootout")
    )
    assert lines == [
        f"`{bootout}` failed: Bootstrap failed: 5: Input/output error",
        f"{plist} was not there",
    ]


def test_uninstall_systemd_disables_the_timer_and_removes_the_units(
    tmp_path: Path,
) -> None:
    jobs.install(system="systemd", home=tmp_path, load=False)
    service, timer = jobs.unit_paths(tmp_path)
    calls: list[list[str]] = []
    lines = jobs.uninstall(system="systemd", home=tmp_path, run=_fake_run(calls))
    assert calls == [
        ["systemctl", "--user", "disable", "--now", "brainkit-tick.timer"],
        ["systemctl", "--user", "daemon-reload"],
    ]
    assert lines == [
        "ran `systemctl --user disable --now brainkit-tick.timer`",
        f"removed {service}",
        f"removed {timer}",
        "ran `systemctl --user daemon-reload`",
    ]
    assert not service.exists() and not timer.exists()
    lines = jobs.uninstall(system="systemd", home=tmp_path, run=_fake_run(calls))
    assert f"{timer} was not there" in lines


def test_uninstall_cron_only_says_what_to_delete(tmp_path: Path) -> None:
    lines = jobs.uninstall(system="cron", home=tmp_path, run=_no_run)
    assert lines == [
        "cron: nothing to remove; delete the `jobs tick --all` line with `crontab -e`"
    ]


def test_the_default_run_captures_text() -> None:
    done = jobs._run([sys.executable, "-c", "print('tick')"])
    assert (done.returncode, done.stdout) == (0, "tick\n")


# --- review additions --------------------------------------------------------


def test_a_tick_can_serve_one_lane_and_pending_says_what_waits(
    tmp_path: Path,
) -> None:
    ws, _ = wsp.init(tmp_path / "ws")
    (ws.local / "local.toml").write_text(
        '[jobs.pull]\nenabled = true\nevery = "1h"\n', encoding="utf-8"
    )
    ws = wsp.load(ws.root)
    ran: list[str] = []

    def runner(kind: str) -> jobs.Runner:
        def run(ws: Workspace) -> jobs.Outcome:
            ran.append(kind)
            return jobs.Outcome(kind, "ok")

        return run

    table = {kind: runner(kind) for kind in wsp.JOB_KINDS}
    assert jobs.pending(ws, "slow") and jobs.pending(ws, "fast")
    fast = jobs.tick(ws, table, lanes=("fast",))
    assert "pull" not in ran and {o.job for o in fast} >= {"sync", "sessions"}
    assert jobs.pending(ws, "slow") and not jobs.pending(ws, "fast")
    slow = jobs.tick(ws, table, lanes=("slow",))
    assert [o.job for o in slow] == ["pull"]
    assert not jobs.pending(ws, "slow")


def test_the_units_let_the_slow_lane_outlive_its_tick(tmp_path: Path) -> None:
    import plistlib

    calls: list[list[str]] = []

    def run(argv: Sequence[str]) -> subprocess.CompletedProcess[str]:
        calls.append(list(argv))
        return subprocess.CompletedProcess(list(argv), 0, "", "")

    jobs.install(
        executable="/bin/echo", system="launchd", home=tmp_path, load=False, run=run
    )
    plist = plistlib.loads(jobs.plist_path(tmp_path).read_bytes())
    assert plist["AbandonProcessGroup"] is True
    jobs.install(
        executable="/bin/echo", system="systemd", home=tmp_path, load=False, run=run
    )
    service, _ = jobs.unit_paths(tmp_path)
    assert "KillMode=process" in service.read_text(encoding="utf-8")
