"""Machines: which one writes a workspace, which mirror it, and how that changes.

One machine writes a workspace and any number mirror it. The shared profile
says who, and nothing else does (a machine's own file cannot name a writer)::

    [sync]
    writer = "studio"
    term = 3  # goes up by one every time the writer changes

**The term decides.** A machine believes the profile with the higher term, and
only that: never a clock, never a host name. When two machines both say they
write at one term, each stops writing what only the writer may (what is
captured meanwhile waits in its inbox), records the conflict, and says so on
every tick and at the start of every session, until the owner names one of
them: ``role writer --force --yes`` on that machine raises the term, and the
other follows it.

**Cards.** Every machine keeps ``state/<name>/machine.json``: its name, its
id, the role it saw itself in, the address others reach its copy at, and when
it was last here. That folder travels with every sync, so every machine holds
every card: together they are the roster. A card says where a machine is. It
is never authority about who writes.

**Changing the writer, planned.** The machine that should write runs ``role
writer``. It syncs, then asks the writer to step down (:func:`step_down`: file
what is waiting, point itself at the new writer, raise the term and name it).
The new writer's next sync brings the last copy; the profile that names it is
put in place last, so it is the writer only once it holds everything. Between
the two there is no writer for a moment, and what is captured then waits in an
inbox. The writer is asked over ``ssh``; a writer that is reached as a folder
cannot be asked from here, and the command says what to run there instead.

**Changing the writer, forced.** When the old writer cannot be asked, ``role
writer --force --yes`` raises the term here. Whatever the old writer filed and
never shared is not known here. When it comes back it finds the higher term
(:func:`settle`) and steps aside (:func:`step_aside`): it first keeps a
complete copy of what it held under ``.brainkit/replaced/`` and writes down
that it owes the new writer what only it holds; then it becomes a mirror; and
after its first pull it sends every original the new writer lacks, in the
order it saw them. It does not send what the owner has since forgotten, and it
does not carry its own later label changes over: those are named in a question
for the owner. Nothing is deleted.

**Finding the writer.** No scanning and no central service: a mirror learns of
a move from the profile of the machine it syncs with, looks the new writer up
on the roster, and follows once that machine has taken over (see
:mod:`brainkit.sync`).
"""

from __future__ import annotations

import contextlib
import dataclasses
import datetime as dt
import hashlib
import json
import os
import shlex
import shutil
import time
from collections.abc import Iterator, Mapping, Sequence
from dataclasses import dataclass
from pathlib import Path

from brainkit import bronze, jobs, parse_note, questions, sync, workspace
from brainkit.brain import (
    WriterBusyError,
    hidden,
    in_job_window,
    outside_job,
    refresh_projections,
    sensitivity_rank,
)
from brainkit.sync import Card, own_address, read_card, roster, write_card
from brainkit.workspace import (
    LOCAL_DIRNAME,
    LOCAL_FILENAME,
    PROFILE_FILENAME,
    RAW_DIRNAME,
    RULES_FILENAME,
    SESSIONS_DIRNAME,
    STATE_DIRNAME,
    Workspace,
)

__all__ = [
    "Card",
    "RoleError",
    "Takeover",
    "ago",
    "concerns",
    "describe",
    "finish_stepping_aside",
    "keep_for_recovery",
    "own_address",
    "read_card",
    "roster",
    "settle",
    "status_line",
    "step_aside",
    "step_down",
    "step_down_command",
    "take_over",
    "write_card",
]

REPLACED_DIRNAME = "replaced"
OWED_FILENAME = "owed.json"
# How often a writer looks at the roster for a later term.
LOOK_SECONDS = sync.LOOK_SECONDS
# How long stepping down waits for the scheduler's quick jobs to finish.
_FAST_WAIT_SECONDS = 30.0
_RELABELLED = "relabelled"

Run = sync.Run


class RoleError(ValueError):
    """The writer cannot change hands as asked; nothing was changed."""


def _when(text: str) -> dt.datetime | None:
    try:
        moment = dt.datetime.fromisoformat(text)
    except ValueError:
        return None
    return moment if moment.tzinfo else moment.replace(tzinfo=dt.UTC)


def ago(text: str, now: dt.datetime | None = None) -> str:
    """``text`` (an ISO time) as "12 minutes ago"; "" when it is no time."""
    moment = _when(text)
    if moment is None:
        return ""
    seconds = max(0, int(((now or dt.datetime.now(dt.UTC)) - moment).total_seconds()))
    for size, word in ((86400, "day"), (3600, "hour"), (60, "minute")):
        if seconds >= size:
            count = seconds // size
            return f"{count} {word}{'' if count == 1 else 's'} ago"
    return "just now"


def status_line(ws: Workspace) -> str:
    """One sentence for the start of a session: what this machine is here, and
    whether that works. Read from this copy alone (no network)."""
    clash = workspace.role_conflict(ws.root)
    if clash:
        return f"This machine ({ws.machine}): {clash['text']}"
    if ws.is_writer:
        others = [card for card in roster(ws) if card.name != ws.machine]
        if not others:
            return f"This machine ({ws.machine}) writes this brain."
        names = ", ".join(
            f"{card.name} (here {ago(card.seen_at) or 'at an unknown time'})"
            for card in others
        )
        return f"This machine ({ws.machine}) writes this brain. Mirrors: {names}."
    if not ws.peer:
        return (
            f"This machine ({ws.machine}) is a mirror of {ws.writer} with no way to "
            "reach it: nothing captured here is filed. Run `brainkit doctor`."
        )
    synced = ago(str(sync.seen(ws).get("synced_at") or ""))
    return (
        f"This machine ({ws.machine}) mirrors {ws.writer}, "
        f"{'synced ' + synced if synced else 'not synced yet'}."
    )


# --- the writer steps down (planned) ---------------------------------------------


@contextlib.contextmanager
def _patient(path: Path, seconds: float) -> Iterator[bool]:
    """The scheduler's quick lane, waited for: it is held for seconds at a
    time, once a minute."""
    deadline = time.monotonic() + seconds
    while True:
        with jobs._lock(path) as free:
            if free:
                yield True
                return
        if time.monotonic() >= deadline:
            yield False
            return
        time.sleep(0.2)


def step_down(
    ws: Workspace,
    to: str,
    address: str,
    *,
    wait: float = _FAST_WAIT_SECONDS,
    run: Run = sync._run,
) -> str:
    """Hand the writer role to the machine ``to`` (reachable at ``address``).

    Runs on the writer, asked for by the machine that takes over. What is
    waiting is filed first, so the tree the new writer takes is whole. This
    machine's own file is pointed at the new writer before the shared profile
    is touched, so a step that fails leaves a writer that still writes. The
    profile, with the next term and the new name, is the last thing written:
    that line is the handover. Returns what was done, as a sentence."""
    ws = sync.fresh(ws)
    if not ws.is_writer:
        raise RoleError(
            f"this machine ({ws.machine}) does not write {ws.name}: {ws.writer} does"
        )
    workspace.check_name(to)
    if to == ws.machine:
        raise RoleError(f"{to} already writes {ws.name}")
    if read_card(ws.root / STATE_DIRNAME / to / sync.CARD_FILENAME) is None:
        raise RoleError(
            f"{to} has never synced with this copy of {ws.name}: sync it first "
            "(brainkit sync), so that it holds everything"
        )
    try:
        sync.peer_parts(address)
    except sync.SyncError as e:
        raise RoleError(str(e)) from e
    if sync.profile_at(ws, address, run) is None:
        # A writer this machine cannot reach is one it could never mirror.
        raise RoleError(
            f"cannot reach {to}'s copy at {address} from this machine: check "
            f"`ssh` to it, or set [sync] address on {to} to where its copy is"
        )
    locks = ws.local / "locks"
    with contextlib.ExitStack() as held:
        # No scheduled job may start, or still be writing, while the role moves.
        if not held.enter_context(jobs._lock(locks / "tick-slow.lock")):
            raise RoleError("a scheduled agent job is running: try again when it ends")
        if not held.enter_context(_patient(locks / "tick-fast.lock", wait)):
            raise RoleError("the scheduler is busy here: try again in a minute")
        if not held.enter_context(outside_job(ws.bundle)):
            raise RoleError(
                "an agent job is running in this workspace: try again when it ends"
            )
        if not held.enter_context(workspace.changing_role(ws, wait)):
            raise RoleError("the brain is being written here: try again in a moment")
        ws = sync.fresh(ws)
        if not workspace.writes(ws):
            clash = workspace.role_conflict(ws.root)
            raise RoleError(
                str(clash["text"]) if clash else f"{ws.writer} writes {ws.name} now"
            )
        try:
            bronze.admit(ws)
            bronze.normalize(ws)
        except WriterBusyError as e:
            raise RoleError(f"{e}; try again in a moment") from e
        term = sync.high_term(ws) + 1
        # A mark only this handover has. The new writer's profile carries it
        # once its last pull from here is in, and not before: that is how this
        # machine knows, later, that the role was taken as planned.
        nonce = os.urandom(8).hex()
        sync.repoint(ws, address)
        sync.set_handover(ws, {"to": to, "term": term, "nonce": nonce})
        sync.note_seen(ws, term=term)
        workspace.set_values(
            ws.root / PROFILE_FILENAME,
            "sync",
            {"writer": to, "term": term, "handover": nonce},
        )
        said = (
            f"{to} writes {ws.name} from now on (term {term}); this machine "
            f"({ws.machine}) mirrors it at {address}"
        )
        try:
            # What is here now IS the writer's tree: the first pull as a mirror
            # must not take all of it for this machine's own edits.
            sync.adopt_tree(ws)
            write_card(sync.fresh(ws))
        except OSError as e:
            # The handover is done; this is housekeeping, and says so.
            said += f" (its own bookkeeping is not written yet: {e})"
    return said


# --- this machine takes over ------------------------------------------------------


@dataclass
class Takeover:
    """What ``role writer`` did, or what it needs to hear first."""

    done: bool
    lines: list[str]
    # Questions for the owner; with any, nothing was changed.
    ask: list[str]


def concerns(ws: Workspace) -> list[str]:
    """What the new writer may be missing for the jobs the writer runs: said
    before a handover, so the owner can decide. A sign-in is the agent's own
    business and cannot be checked from here, so each is a question."""
    found: list[str] = []
    wanted = {
        job.kind for job in jobs.configured(ws) if job.enabled and job.on == "writer"
    }
    agent = ws.strings("agent", "command")
    if wanted & jobs.SLOW_KINDS and (not agent or shutil.which(agent[0]) is None):
        found.append(
            f"the agent CLI ({agent[0] if agent else 'not set'}) is not installed "
            "here, and the writer's agent jobs need it"
        )
    pulls = "pull" in wanted or (
        "refresh" in wanted and "pull" in ws.strings("refresh", "steps")
    )
    if pulls and ws.table("sources"):
        names = ", ".join(ws.table("sources"))
        found.append(
            f"the sources {names} are read through the agent's connectors, which "
            "must be signed in on this machine"
        )
    for name, entry in {**ws.table("links"), **ws.table("watch")}.items():
        path = entry.get("path") if isinstance(entry, Mapping) else None
        if isinstance(path, str) and path and not ws.place(path).is_dir():
            found.append(f"the watched folder {name} ({path}) is not on this machine")
        repo = entry.get("repo") if isinstance(entry, Mapping) else None
        if isinstance(repo, str) and repo and repo not in ws.repos():
            found.append(
                f"the linked repository {repo} ({name}) has no folder on this machine"
            )
    if ws.text("git", "mode") != "off" and not (ws.root / ".git").exists():
        found.append(
            "this copy has no Git history of the brain (clone the brain's "
            "repository here first, or commits start a new history)"
        )
    return found


def step_down_command(to: str, address: str) -> str:
    """What to run on the writer when this machine cannot ask it itself."""
    return shlex.join(
        ["brainkit", "role", "step-down", "--to", to, "--address", address]
    )


def take_over(
    ws: Workspace,
    *,
    force: bool = False,
    yes: bool = False,
    run: Run = sync._run,
) -> Takeover:
    """Make this machine the writer of ``ws``.

    Planned (the default): the writer is asked to step down, and nothing is
    lost. ``force``: the writer cannot be asked, or two machines claim the
    role; the term is raised here, after the owner said yes."""
    ws = sync.fresh(ws)
    if force:
        return _force(ws, yes)
    if ws.is_writer:
        return Takeover(True, [f"{ws.machine} already writes {ws.name}"], [])
    old = ws.writer
    if not ws.peer:
        raise RoleError(
            f"this machine has no way to reach {old}: set [sync] peer in "
            f"{LOCAL_DIRNAME}/{LOCAL_FILENAME}, or take over without it "
            "(role writer --force)"
        )
    first = sync.sync(ws, run=run)
    if first.skipped:
        raise RoleError(
            f"could not sync with {old} first ({first.skipped}). If it is gone "
            "for good: brainkit role writer --force"
        )
    ws = sync.fresh(ws)
    if ws.is_writer:  # (that sync found this machine named already)
        return Takeover(
            True, [f"{ws.machine} writes {ws.name} now", *_start_writing(ws)], []
        )
    # Asked now, of the jobs as the writer has them today.
    worries = concerns(ws)
    if worries and not yes:
        return Takeover(False, [], [f"{line}. Go on?" for line in worries])
    host, _path = sync.peer_parts(ws.peer)
    command = ["role", "step-down", "--to", ws.machine, "--address", own_address(ws)]
    if not host:
        # A folder cannot be asked anything, and acting as the machine whose
        # folder it is would be taking its word for who it is.
        raise RoleError(
            f"{ws.writer} is reached as a folder here ({ws.peer}), so it cannot "
            f"be asked from this machine. On {ws.writer}, run:\n  "
            f"{step_down_command(ws.machine, own_address(ws))}\n"
            "then here: brainkit sync"
        )
    code, output = sync.on_writer(ws, command, run=run, refresh=False)
    if code != 0:
        raise RoleError(
            f"{ws.writer} did not step down: {output.strip() or 'no reason given'}"
        )
    try:
        last = sync.sync(ws, run=run)
        problem = last.skipped
    except sync.SyncError as e:
        problem = str(e)
    after = sync.fresh(ws)
    if problem or not after.is_writer:
        raise RoleError(
            f"{old} stepped down, and this machine does not have the last copy "
            f"yet ({problem or 'the profile still names ' + after.writer}). Run "
            "`brainkit sync` here until it does: it is the writer from then on"
        )
    return Takeover(
        True,
        [output.strip(), f"{ws.machine} writes {ws.name} now", *_start_writing(after)],
        [],
    )


def _force(ws: Workspace, yes: bool) -> Takeover:
    clash = workspace.role_conflict(ws.root)
    if ws.is_writer and not clash:
        question = (
            f"{ws.machine} already writes {ws.name}. Raise the term, so that "
            "every other copy follows this one? (For when another machine "
            "claims the role too.)"
        )
        worries: list[str] = []
    elif ws.is_writer:
        question = (
            f"{clash['text']} Make this machine ({ws.machine}) the one that "
            "writes? Every other copy then follows it, and a machine that wrote "
            "meanwhile sends what only it holds."
        )
        worries = []
    else:
        old = ws.writer
        card = read_card(ws.root / STATE_DIRNAME / old / sync.CARD_FILENAME)
        seen = ago(card.seen_at) if card is not None else ""
        synced = ago(str(sync.seen(ws).get("synced_at") or ""))
        question = (
            f"{old} was last seen {seen or 'at an unknown time'}"
            + (f", and this machine last synced with it {synced}" if synced else "")
            + f". Anything {old} filed since then is not here, and is filed again "
            "when it is back. Take over?"
        )
        worries = concerns(ws)
    if not yes:
        return Takeover(False, [], [question, *(f"{line}." for line in worries)])
    was_writer = ws.is_writer
    with contextlib.ExitStack() as held:
        if not held.enter_context(sync._exclusive(ws)):
            raise RoleError("a sync of this workspace is running: try again")
        if not held.enter_context(outside_job(ws.bundle)):
            # The job's guard would put the profile back as it was.
            raise RoleError("an agent job is running here: try again when it ends")
        if not held.enter_context(workspace.changing_role(ws)):
            raise RoleError("the brain is being written here: try again in a moment")
        term = sync.high_term(sync.fresh(ws)) + 1
        workspace.set_values(
            ws.root / PROFILE_FILENAME,
            "sync",
            {"writer": ws.machine, "term": term, "handover": ""},
        )
        workspace.set_role_conflict(ws.root, None)
        sync.set_handover(ws, None)
    after = sync.fresh(ws)
    sync.note_seen(after, term=term)
    if was_writer:
        said = (
            f"{ws.machine} writes {ws.name} at term {term}: every other copy "
            "follows it when it next looks."
        )
    else:
        said = (
            f"{ws.machine} writes {ws.name} from now on (term {term}). "
            f"{ws.writer} becomes a mirror when it next sees this, and sends "
            "what only it holds."
        )
    return Takeover(True, [said, *_start_writing(after)], [])


def _start_writing(ws: Workspace) -> list[str]:
    """File what this machine queued while it was a mirror, and say so."""
    write_card(ws)
    if in_job_window(ws.bundle):
        return ["what is waiting here is filed when the running job ends"]
    try:
        admitted = bronze.admit(ws)
        report = bronze.normalize(ws)
    except (WriterBusyError, ValueError) as e:  # (a CaptureError is a ValueError)
        return [f"what is waiting here is filed on the next round ({e})"]
    # (Also when nothing was filed: what this machine saved beside the notes,
    # the top of the map and the gold in it, is of the notes it had before.)
    with contextlib.suppress(OSError, ValueError):
        refresh_projections(ws.bundle)
    return [
        f"filed what was waiting here: {len(admitted.admitted)} batch(es), "
        f"{len(report.written)} note(s)"
    ]


# --- a writer that was replaced ---------------------------------------------------


_SAY_WHICH = "On the machine that should write, run: brainkit role writer --force --yes"


def _hold(
    ws: Workspace, kind: str, text: str, term: int, writers: Sequence[str] = ()
) -> sync.SyncError:
    """Write down why this machine may not write what only the writer may,
    and return the error that says so. It stays written, and is said again on
    every look, until what it describes is over."""
    others = [name for name in writers if name != ws.machine]
    workspace.set_role_conflict(
        ws.root,
        {
            "kind": kind,
            "text": text,
            "rival": others[0] if others else "",
            "writers": list(writers),
            "term": term,
        },
    )
    return sync.SyncError(text)


def settle(
    ws: Workspace,
    *,
    run: Run = sync._run,
    now: float | None = None,
    force: bool = False,
) -> str:
    """For a writer, before it writes: is it still the one?

    Asks every other copy it knows of (the roster, and its own ``[sync] peer``
    when one is set) who writes, not more than every :data:`LOOK_SECONDS`
    unless ``force``, or something is on record that is not over. All the
    answers are heard before any is acted on, and whatever is found is
    written down first: from that moment this machine files nothing, however
    the rest goes, until it is settled.

    * a later term naming one other machine: this one was replaced. It steps
      aside (:func:`step_aside`), and the sentence returned says so;
    * the same term naming another machine, two machines at a later term, a
      later term this machine has heard of and nobody answers for, or a later
      term of its own (this copy is older than what it last wrote): it stops,
      and :class:`brainkit.sync.SyncError` says what the owner must decide;
    * otherwise ``""``: go on.
    """
    ws = sync.fresh(ws)
    if not ws.is_writer:
        return ""
    hold = workspace.role_conflict(ws.root)
    behind = sync.high_term(ws) > ws.term
    moment = time.time() if now is None else now
    last = sync.seen(ws).get("looked_at")
    recent = isinstance(last, int | float) and moment - float(last) < LOOK_SECONDS
    if recent and not hold and not behind and not force:
        return ""
    found = sync.claims(ws, run, also=[ws.peer])
    heard = max((term for term, _name, _where, _whose in found), default=0)
    sync.note_seen(ws, looked_at=moment, term=heard)
    known = sync.high_term(ws)
    if known > ws.term:
        at_top = [(name, w, whose) for term, name, w, whose in found if term == known]
        writers = sorted({name for name, _w, _whose in at_top})
        if not at_top and hold.get("kind") == "conflict" and hold.get("term") == known:
            # Two machines claimed this term, and neither answers now: it is
            # still a tie. Nothing here replaces what was written down about
            # it, so that the first of them to come back is not simply taken
            # for the writer.
            raise sync.SyncError(
                str(hold.get("text") or "two machines claim the writer role")
            )
        if not at_top:
            raise _hold(
                ws,
                "replaced",
                f"Another machine has taken over {ws.name} (term {known}; this "
                f"machine, {ws.machine}, is at {ws.term}), and none that answers "
                "says which. Until one does, this machine files nothing (what is "
                "captured here waits). If this machine is to write after all: "
                "brainkit role writer --force --yes",
                known,
            )
        tied = hold.get("kind") == "conflict" and hold.get("term") == known
        if len(writers) > 1 or tied:
            # (A tie seen at this term stays one, also while one of the two
            # does not answer: only a later term settles it.)
            before = hold.get("writers") if tied else None
            names = sorted(
                {*writers, *map(str, before if isinstance(before, list) else [])}
            )
            raise _hold(
                ws,
                "conflict",
                f"{' and '.join(names)} both say they write {ws.name} at term "
                f"{known}. Until you say which, this machine ({ws.machine}) files "
                f"nothing (what is captured here waits). {_SAY_WHICH}",
                known,
                names,
            )
        if writers[0] == ws.machine:
            raise _hold(
                ws,
                "restored",
                f"Another copy says this machine ({ws.machine}) writes {ws.name} "
                f"at term {known}, and this copy is at term {ws.term}: it is "
                "older than what this machine last wrote (put back from a "
                "backup?). Until you decide, it files nothing. If this copy is "
                "the one to go on with: brainkit role writer --force --yes (the "
                "others then take it over as it is)",
                known,
                [ws.machine],
            )
        to = writers[0]
        # Where it is: its own copy when that answered, else its card, else
        # the address the owner gave this machine as its peer, when the copy
        # there names it.
        where = (
            next((w for name, w, whose in at_top if whose == name), "")
            or sync.known_address(ws, to)
            or next((w for _name, w, _whose in at_top if w == ws.peer), "")
        )
        text = (
            f"{to} writes {ws.name} now (term {known}); this machine "
            f"({ws.machine}) files nothing until it has become its mirror"
        )
        if not where:
            raise _hold(
                ws,
                "replaced",
                f"{text}, and nothing here says where {to} is: set [sync] peer "
                f"in {LOCAL_DIRNAME}/{LOCAL_FILENAME} to its address (host:path), "
                "then run `brainkit sync`",
                known,
                [to],
            )
        workspace.set_role_conflict(
            ws.root, {"kind": "replaced", "text": text, "rival": to, "term": known}
        )
        return step_aside(ws, to, known, where, run=run)
    rivals = sorted(
        {name for term, name, _w, _c in found if term == ws.term} - {ws.machine}
    )
    if rivals:
        raise _hold(
            ws,
            "conflict",
            f"{ws.machine} and {' and '.join(rivals)} both say they write "
            f"{ws.name} at term {ws.term}. Until you say which, this machine "
            f"({ws.machine}) files nothing (what is captured here waits). "
            f"{_SAY_WHICH}",
            ws.term,
            [ws.machine, *rivals],
        )
    if hold:
        heard_from = {whose for _term, _name, _where, whose in found}
        settled = hold.get("kind") != "conflict" or hold.get("rival") in heard_from
        if not settled:
            # The other one did not answer: nothing says it has given way.
            raise sync.SyncError(str(hold["text"]))
        workspace.set_role_conflict(ws.root, None)
    return ""


def _copy_tree(
    source: Path, target: Path, *, link: bool, skip: Sequence[Path] = ()
) -> None:
    """Everything under ``source``, under ``target``. With ``link``, a second
    name for each file where the disk allows it (for files nothing ever edits
    in place: an original is write-once, and a pull replaces a file, it does
    not write into it); else a copy. Symbolic links are not kept: nothing a
    link points at is the brain's. A folder that cannot be read stops it."""

    def stop(error: OSError) -> None:
        raise error

    for folder, dirs, names in os.walk(source, onerror=stop):
        here = Path(folder)
        dirs[:] = sorted(name for name in dirs if here / name not in skip)
        there = target / here.relative_to(source)
        there.mkdir(parents=True, exist_ok=True)
        for name in names:
            path = here / name
            if path.is_symlink():
                continue
            if link:
                try:
                    os.link(path, there / name)
                    continue
                except OSError:
                    pass
            shutil.copy2(path, there / name)


def _keep(ws: Workspace, kept: Path) -> None:
    """A complete copy, under ``kept``, of everything here that a pull from
    another writer may replace or delete. (Not this machine's own sessions and
    state: no pull touches those, and it goes on writing them.)"""
    mine = [ws.root / name / ws.machine for name in (SESSIONS_DIRNAME, STATE_DIRNAME)]
    for name in (RAW_DIRNAME, SESSIONS_DIRNAME):
        if (ws.root / name).is_dir():
            _copy_tree(ws.root / name, kept / name, link=True, skip=mine)
    for name in (ws.bundle.name, workspace.DREAMS_DIRNAME, workspace.EVAL_DIRNAME):
        if (ws.root / name).is_dir():
            _copy_tree(
                ws.root / name,
                kept / name,
                link=False,
                skip=[ws.bundle / LOCAL_DIRNAME],
            )
    if (ws.root / STATE_DIRNAME).is_dir():
        _copy_tree(ws.root / STATE_DIRNAME, kept / STATE_DIRNAME, link=False, skip=mine)
    for name in (PROFILE_FILENAME, RULES_FILENAME):
        if (ws.root / name).is_file():
            kept.mkdir(parents=True, exist_ok=True)
            shutil.copy2(ws.root / name, kept / name)


def _owed_path(ws: Workspace) -> Path:
    return ws.local.joinpath(*sync.OWED)


def _owed(ws: Workspace) -> list[dict[str, str]]:
    try:
        rows = json.loads(_owed_path(ws).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return []
    return [
        {str(k): str(v) for k, v in row.items()}
        for row in (rows if isinstance(rows, list) else [])
        if isinstance(row, dict) and row.get("stamp")
    ]


def _save_owed(ws: Workspace, rows: Sequence[Mapping[str, str]]) -> None:
    path = _owed_path(ws)
    if not rows:
        path.unlink(missing_ok=True)
        return
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(f".{path.name}.tmp-{os.getpid()}")
    tmp.write_text(json.dumps(list(rows), indent=1) + "\n", encoding="utf-8")
    os.replace(tmp, path)


def keep_for_recovery(ws: Workspace, to: str) -> Path:
    """Keep a complete copy of what this machine holds, and write down that
    the writer ``to`` is owed whatever only this machine has. Returns where
    the copy is. Whoever calls it holds the locks that keep the tree still."""
    moment = dt.datetime.now(dt.UTC).strftime("%Y%m%dT%H%M%SZ")
    folder = ws.local / REPLACED_DIRNAME
    taken = {path.name for path in folder.glob(f"{moment}*")}
    stamp = next(
        name
        for name in (moment, *(f"{moment}-{n}" for n in range(2, 1000)))
        if name not in taken
    )
    _keep(ws, folder / stamp)
    _save_owed(ws, [*_owed(ws), {"stamp": stamp, "to": to}])
    return folder / stamp


def step_aside(
    ws: Workspace, to: str, term: int, address: str, *, run: Run = sync._run
) -> str:
    """This machine wrote ``ws`` and finds that ``to`` writes it now (at
    ``term``): become a mirror of ``to`` without losing anything.

    In this order, so that stopping at any point loses nothing: keep a
    complete copy of what is here; write down that the new writer is owed what
    only this machine holds; point this machine's own file at the new writer;
    and last, name it in the profile. The first pull comes after that, and
    what is owed is sent after a pull has succeeded
    (:func:`finish_stepping_aside`), however many tries that takes."""
    if not address:
        raise sync.SyncError(
            f"{to} writes {ws.name} now (term {term}), and nothing here says "
            f"where it is: set [sync] peer in {LOCAL_DIRNAME}/{LOCAL_FILENAME} "
            "to its address, then run `brainkit sync`"
        )
    later = f"{to} writes {ws.name} now; this machine follows when "
    with contextlib.ExitStack() as held:
        if not held.enter_context(outside_job(ws.bundle)):
            return later + "its agent job ends"
        if not held.enter_context(workspace.changing_role(ws)):
            return later + "what is being written here is done"
        # Asked again with the locks in hand: the owner may have decided
        # otherwise a moment ago.
        now = sync.fresh(ws)
        if not now.is_writer or now.term >= term:
            return (
                f"{ws.name} changed hands on this machine a moment ago (it is at "
                f"term {now.term}): nothing was done; the next look starts over"
            )
        kept = keep_for_recovery(ws, to)
        sync.repoint(ws, address)
        sync.note_seen(ws, term=term)
        workspace.set_values(
            ws.root / PROFILE_FILENAME,
            "sync",
            {"writer": to, "term": term, "handover": ""},
        )
        workspace.set_role_conflict(ws.root, None)
        sync.set_handover(ws, None)
        with contextlib.suppress(OSError):
            sync.adopt_tree(ws)  # all of it is kept already: nothing to set aside
    said = (
        f"{to} writes {ws.name} now (term {term}); this machine ({ws.machine}) "
        f"mirrors it. What it held is kept in {kept}"
    )
    try:
        report = sync.sync(sync.fresh(ws), run=run)
        problem = report.skipped
    except (sync.SyncError, OSError) as e:
        problem = str(e)
    if problem:
        return (
            f"{said}. Not synced with {to} yet ({problem}); what only this "
            "machine holds is sent after the first sync that works"
        )
    # (What this machine saved beside the notes, the top of the map and the
    # gold in it, is of the notes it had as the writer.)
    with contextlib.suppress(OSError, ValueError):
        refresh_projections(ws.bundle)
    return f"{said}. {finish_stepping_aside(sync.fresh(ws))}"


def finish_stepping_aside(ws: Workspace) -> str:
    """After a sync that pulled: queue for the writer what a kept copy still
    owes it, and ask the owner about the rest. ``""`` when nothing is owed.
    What is owed stays written down until it has been queued. (Also when this
    machine is the writer again by then: what it queues, it files itself.)"""
    if not _owed(ws):
        return ""
    with sync._exclusive(ws) as mine:
        if not mine:
            return ""  # a sync is running: after the next one
        said: list[str] = []
        for row in _owed(ws):
            kept = ws.local / REPLACED_DIRNAME / row["stamp"]
            sent, labels, forgotten = _send_again(ws, kept)
            differ = _differing_notes(ws, kept)
            to = row.get("to") or ws.writer
            questions.add(
                ws,
                kind="replaced",
                subject=row["stamp"],
                text=(
                    f"This machine ({ws.machine}) wrote this brain until {to} took "
                    f"over. {sent} original(s) only it held are on their way to "
                    "the writer to be filed again."
                    + (
                        f" {forgotten} more were not sent: you have since asked "
                        "to forget the notes they belong to."
                        if forgotten
                        else ""
                    )
                    + (
                        f" {len(labels)} label change(s) made here afterwards "
                        f"were not carried over: {'; '.join(labels[:10])}."
                        if labels
                        else ""
                    )
                    + (
                        f" {len(differ)} note(s) here differed from {to}'s: "
                        f"{', '.join(differ[:10])}."
                        if differ
                        else ""
                    )
                    + f" The copy from before is in {kept}: carry over what you "
                    "want from it, then delete it."
                ),
                default="the copy is kept",
            )
            said.append(
                f"{sent} original(s) only this machine held are queued for "
                f"{'itself' if ws.is_writer else to}"
                + (
                    f"; {len(labels)} label change(s) not carried over"
                    if labels
                    else ""
                )
                + (f"; {len(differ)} note(s) differed" if differ else "")
            )
            _save_owed(ws, [other for other in _owed(ws) if other != row])
    return "; ".join(said)


def _forgotten_runs(ws: Workspace, kept: Path) -> set[str]:
    """Research runs whose note the owner has asked to forget."""
    gone = hidden(ws.bundle)
    runs: set[str] = set()
    for level in ("topics", "domains"):
        folder = kept / ws.bundle.name / "notes" / level
        for path in sorted(folder.glob("*.md")) if folder.is_dir() else ():
            meta = parse_note(path.read_text(encoding="utf-8")).meta
            if (meta.get("slug") or path.stem) in gone and meta.get("project"):
                runs.add(meta["project"].split("/", 1)[0])
    return runs


def _observations(directory: Path) -> list[bronze.Envelope]:
    """Every observation of one item on file in ``directory``, in the order
    they were made."""
    found: list[tuple[str, str, bronze.Envelope]] = []
    for meta in sorted(directory.glob(f"*{bronze.META_SUFFIX}")):
        try:
            envelope = bronze._read_envelope(meta)
        except ValueError:  # (a CaptureError is a ValueError)
            continue
        if (directory / envelope.filename).is_file():
            found.append((envelope.captured_at, meta.name, envelope))
    return [envelope for _at, _name, envelope in sorted(found, key=lambda r: r[:2])]


def _send_again(ws: Workspace, kept: Path) -> tuple[int, list[str], int]:
    """Publish to this machine's inbox every original the kept copy has and
    the tree pulled from the new writer has not.

    One batch for each item, its observations in the order they were made, so
    the writer ends with the latest as its latest. An observation is the bytes
    AND the moment: the same bytes seen again later are sent too. Each goes
    with the strictest label the item had here, so a note made more private
    on this machine arrives so. Returns how many observations were queued,
    the label changes that were NOT carried over (relabels that made an item
    less private after the other machine took over: a question, not a fact),
    and how many were left out because the owner has since asked to forget
    the note."""
    sent, forgotten = 0, 0
    labels: list[str] = []
    old_raw = kept / RAW_DIRNAME
    if not old_raw.is_dir():
        return 0, [], 0
    gone = hidden(ws.bundle)
    for channel in sorted(p for p in old_raw.iterdir() if p.is_dir()):
        if channel.name == bronze.RESEARCH_CHANNEL:
            lost_runs = _forgotten_runs(ws, kept)
            for pack in sorted(p for p in channel.iterdir() if p.is_dir()):
                if not (pack / "result.json").is_file():
                    continue
                digest = bronze._pack_digest(pack)
                held = ws.raw / channel.name / pack.name / "result.json"
                if held.is_file() and bronze._file_digest(held) == digest:
                    continue
                if pack.name in lost_runs:
                    forgotten += 1
                    continue
                # (Named by its content: a run of the same name and other
                # content is another run, and is kept beside it.)
                name = f"{bronze.PACK_PREFIX}{pack.name}-{digest[:8]}"
                bronze.publish_batch(ws, pack, name, ignore=bronze._PACK_SKIP)
                sent += 1
            continue
        for item in sorted(p for p in channel.iterdir() if p.is_dir()):
            was = _observations(item)
            have = {
                (e.sha256, e.captured_at)
                for e in _observations(ws.raw / channel.name / item.name)
            }
            missing = [e for e in was if (e.sha256, e.captured_at) not in have]
            gone_there = item / bronze.TOMBSTONE_FILENAME
            live = ws.raw / channel.name / item.name
            if (
                was
                and gone_there.is_file()
                and live.is_dir()
                and not (live / bronze.TOMBSTONE_FILENAME).is_file()
                and bronze.record_slug(was[0].channel, was[0].external_id) not in gone
            ):
                # It saw the item go at its source, and the pull took that
                # mark away: said again, or the record would be back.
                with contextlib.suppress(OSError, ValueError):
                    reason = str(
                        json.loads(gone_there.read_text("utf-8")).get("reason")
                    )
                    bronze.request_tombstone(
                        ws, was[0].channel, was[0].external_id, reason or "gone"
                    )
            if not missing:
                continue
            if bronze.record_slug(was[0].channel, was[0].external_id) in gone:
                forgotten += len(missing)
                continue
            # The strictest label among what the writer has not seen goes with
            # what is sent; a relabel that made it LESS private is the owner's
            # to repeat.
            strict = max(
                missing, key=lambda e: sensitivity_rank(e.sensitivity)
            ).sensitivity
            facts = []
            for envelope in missing:
                relabel = envelope.scope_reason.startswith(_RELABELLED)
                if relabel and envelope.sensitivity != strict:
                    labels.append(
                        f"{envelope.channel}:{envelope.external_id} to "
                        f"{envelope.sensitivity}"
                    )
                else:
                    # (Also the owner's own relabel that made it more private,
                    # when that is all the writer has not seen: else the note
                    # would stay as public there as it was.)
                    facts.append(dataclasses.replace(envelope, sensitivity=strict))
            if not facts:
                continue
            identity = hashlib.sha1(
                "\0".join(f"{e.sha256}:{e.captured_at}" for e in facts).encode()
            ).hexdigest()[:8]
            name = f"again-{item.name[:40]}-{identity}"
            if not (ws.inbox / name).is_dir():
                staging = bronze._scratch(ws.local / "staging", name)
                for number, envelope in enumerate(facts, start=1):
                    ext = Path(envelope.filename).suffix
                    payload = staging / f"{number:04d}{ext}"
                    shutil.copyfile(item / envelope.filename, payload)
                    payload.with_name(
                        payload.name + bronze.ENVELOPE_SUFFIX
                    ).write_bytes(bronze._json_bytes(envelope.to_json()))
                bronze.publish_batch(ws, staging, name)
                shutil.rmtree(staging)
            sent += len(facts)
    return sent, labels, forgotten


def _differing_notes(ws: Workspace, kept: Path) -> list[str]:
    """Ids of the notes the kept copy has that the pulled tree lacks or has
    with other text (records aside: they are rebuilt from the originals)."""
    old = kept / ws.bundle.name / "notes"
    out: list[str] = []
    for path in sorted(old.rglob("*.md")) if old.is_dir() else ():
        relative = path.relative_to(old)
        if relative.parts[0] == "records" or path.name in ("index.md", "log.md"):
            continue
        now = ws.bundle / "notes" / relative
        try:
            same = now.is_file() and now.read_bytes() == path.read_bytes()
        except OSError:
            same = False
        if not same:
            out.append(path.stem)
    return out


def describe(ws: Workspace, *, run: Run | None = None) -> list[dict[str, object]]:
    """The roster as rows for ``brainkit machines``. With ``run``, whether this
    machine can reach the writer is asked too (one quick probe)."""
    rows: list[dict[str, object]] = []
    cards = {card.name: card for card in roster(ws)}
    for name in dict.fromkeys([ws.writer, ws.machine, *cards]):
        card = cards.get(name) or Card(name=name)
        rows.append(
            {
                "name": name,
                "role": "writer" if name == ws.writer else "mirror",
                "here": name == ws.machine,
                "term": card.term if card.seen_at else None,
                "seen_at": card.seen_at,
                "synced_at": card.synced_at,
                "address": card.address,
                "version": card.version,
            }
        )
    if run is not None and not ws.is_writer:
        problem = sync.reachable(ws, run=run)
        for row in rows:
            if row["here"]:
                row["reaches_writer"] = not problem
                row["problem"] = problem
    return rows
