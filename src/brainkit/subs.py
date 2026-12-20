"""Sub-brains: other workspaces a main brain also reads.

A sub-brain is an ordinary workspace. Nothing changes inside it: it keeps its
own writer, sync, drop folder, labels and forgotten list. The MAIN brain's
profile names the ones a question to it should also be put to::

    [subs.bar]  # a workspace this machine has registered
    max_sensitivity = "internal"  # optional: the most the main may read of it

Reading the main brain (``search``, ``context``, the MCP tools) then reads each
sub as well, as its own corpus and under its own rules, and every hit from a
sub names it (``brain``). Writing never crosses: to change something in a sub,
act on that workspace. One level down: a sub's own subs are not followed.

And one level up: a brain that another workspace on this machine names as its
sub-brain also reads that one (:func:`above`), so what the owner keeps for all
their projects is found from inside each of them. Nothing is configured for
it; the brain above is the one whose profile names this one.

Not inside an agent job: what a job writes is built from the one brain it
works for. ``$BRAINKIT_NO_SUBS`` turns it off too.
"""

from __future__ import annotations

import dataclasses
import os
import sys
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from pathlib import Path

from brainkit import brain, workspace
from brainkit.brain import (
    LABELS,
    Corpus,
    Coverage,
    SearchHit,
    reading_under,
)
from brainkit.workspace import ConfigError, Workspace

ABSENT = "not a workspace on this machine"


@dataclass(frozen=True)
class Sub:
    name: str
    # None when it cannot be read on this machine; ``problem`` says why.
    ws: Workspace | None
    # The most the main brain may read of it ("" for everything the reader may).
    ceiling: str = ""
    problem: str = ""

    @property
    def bundle(self) -> Path:
        assert self.ws is not None
        return self.ws.bundle


def declared(ws: Workspace) -> list[Sub]:
    """Every sub the profile names, readable here or not.

    The PROFILE, as it is now: not a machine's own layer (every machine, and
    the writer's label checks, must know the same subs), and not the snapshot
    a server loaded days ago (a sub the owner has since added, capped or taken
    out counts from the next call)."""
    try:
        table = _written(ws.root / workspace.PROFILE_FILENAME)
        # (With no subs, the registry is not this workspace's business.)
        registry = workspace.load_registry() if table else {}
    except (ConfigError, OSError):
        return []  # nothing can be said about the subs: none is read
    out: list[Sub] = []
    for name, entry in table.items():
        level = entry.get("max_sensitivity") if isinstance(entry, Mapping) else 0
        # (A cap that is there and says nothing is a mistake, not "no cap".)
        level = "" if level is None else level or 0
        root = registry.get(name)
        if not isinstance(entry, Mapping):
            # (Not read at all: a cap that cannot be seen is not "no cap".)
            out.append(Sub(name, None, problem="[subs] expects a table for it"))
        elif set(entry) - {"max_sensitivity"}:
            # (`[subs.team.api]` is a table `api` inside `team`, not a name.)
            out.append(Sub(name, None, problem="it has keys [subs] does not know"))
        elif not isinstance(level, str) or (level and level not in LABELS):
            out.append(Sub(name, None, problem="its max_sensitivity is not a level"))
        elif root is None:
            out.append(Sub(name, None, level, ABSENT))
        else:
            try:  # (a folder that cannot even be resolved is one sub's problem)
                if root.resolve() == ws.root.resolve():
                    raise ConfigError("that is this workspace itself")
                out.append(Sub(name, workspace.load(root), level))
            except (ConfigError, OSError, RuntimeError) as e:
                out.append(Sub(name, None, level, str(e)))
    return out


def enabled() -> bool:
    """Whether this process reads sub-brains at all."""
    return not (
        os.environ.get("BRAINKIT_AGENT_JOB") or os.environ.get("BRAINKIT_NO_SUBS")
    )


def above(ws: Workspace, *, strict: bool = False) -> Sub | None:
    """The brain above ``ws``: the workspace on this machine whose profile
    names it as a sub-brain (the first by name, should several). None when
    there is none.

    What the brain above may read of this one (``max_sensitivity``) is what
    this one may read of it: one cap for the pair. A workspace whose profile
    is there and cannot be read is skipped; with ``strict`` that is a
    :class:`ConfigError` instead (a check that must not pass by not looking).
    A workspace whose folder is gone was never read here."""
    try:
        registry = workspace.load_registry()
    except (ConfigError, OSError) as e:
        if strict:
            raise ConfigError(f"cannot tell which brain is above {ws.name}: {e}") from e
        return None
    for name, root in sorted(registry.items()):
        try:
            if name == ws.name or root.resolve() == ws.root.resolve():
                continue
            profile = root / workspace.PROFILE_FILENAME
            if not profile.is_file():
                continue
            entry = _written(profile).get(ws.name)
            if entry is None:
                continue
            cap = entry.get("max_sensitivity") if isinstance(entry, Mapping) else None
            cap = cap if isinstance(cap, str) and cap in LABELS else ""
            if isinstance(entry, Mapping) and entry.get("max_sensitivity") and not cap:
                # (A cap that says nothing readable is the strictest, not none.)
                cap = LABELS[0]
            return Sub(name, workspace.load(root), cap)
        except (ConfigError, OSError, RuntimeError) as e:
            if strict:
                raise ConfigError(
                    f"cannot tell whether {name} is the brain above {ws.name}: {e}"
                ) from e
            continue  # a workspace that cannot be read is not the one above
    return None


def others(ws: Workspace) -> list[Sub]:
    """Every other brain a read of ``ws`` may reach: its sub-brains as the
    profile declares them (readable here or not), then the brain above. A
    brain that is both (two profiles that name each other) is read once, as
    the sub-brain it is declared as, under that cap."""
    found = declared(ws)
    over = above(ws)
    if over is not None and over.name in {sub.name for sub in found}:
        # (Under the stricter of the two caps the profiles put on the pair.)
        found = [
            dataclasses.replace(
                sub,
                ceiling=min(
                    (cap for cap in (sub.ceiling, over.ceiling) if cap),
                    key=brain.sensitivity_rank,
                    default="",
                ),
            )
            if sub.name == over.name
            else sub
            for sub in found
        ]
        over = None
    return [*found, *([over] if over is not None else [])]


def active(ws: Workspace | None, off: bool = False) -> list[Sub]:
    """The other brains a read of ``ws`` also reads, here and now: its
    sub-brains, then the brain above it."""
    if ws is None or off or not enabled():
        return []
    return [sub for sub in others(ws) if sub.ws is not None]


def named(ws: Workspace | None, name: str) -> Sub:
    """The sub ``name`` of ``ws`` (or the brain above it), readable here;
    :class:`ConfigError` if not."""
    found = {sub.name: sub for sub in (others(ws) if ws is not None else [])}
    if name not in found:
        known = ", ".join(found) or "none"
        raise ConfigError(
            f"{name!r} is not a sub-brain here, nor the brain above (known: {known})"
        )
    if found[name].ws is None:
        raise ConfigError(f"sub-brain {name!r}: {found[name].problem}")
    return found[name]


def add(ws: Workspace, name: str, max_sensitivity: str = "") -> bool:
    """Name the workspace ``name`` as a sub of ``ws``, in its profile. False
    when it already is one. The profile is the writer's to change."""
    workspace.check_name(name)
    may_add(ws)
    root = workspace.load_registry().get(name)
    if root is None:
        raise ConfigError(f"{name!r} is not a workspace on this machine")
    if root.resolve() == ws.root.resolve():
        raise ConfigError("a brain cannot be its own sub-brain")
    if ws.name in _written(root / workspace.PROFILE_FILENAME):
        raise ConfigError(
            f"{name} already has {ws.name} as a sub-brain: one level only"
        )
    profile = ws.root / workspace.PROFILE_FILENAME
    if name in _written(profile):
        if max_sensitivity:
            # brainkit never rewrites a profile a person may have edited.
            raise ConfigError(
                f"{name} is already a sub-brain: to change what may be read of "
                f'it, edit max_sensitivity under [subs."{name}"] in {profile}'
            )
        return False
    from brainkit import onboard

    lines = [f'max_sensitivity = "{max_sensitivity}"'] if max_sensitivity else []
    # (The profile is the writer's, also a moment from now: the role is held
    # while it is written.)
    with workspace.writing(ws) as writer:
        if not writer:
            raise ConfigError(
                f"the profile of {ws.name} cannot be written from this machine "
                "right now (another machine writes it, or the role is changing "
                "hands)"
            )
        # (Quoted: a name may hold a dot, which TOML would read as a nested
        # table.)
        return onboard.append_table(profile, f'subs."{name}"', lines)


def _written(profile: Path) -> Mapping[str, object]:
    """The ``[subs]`` table of a profile FILE: the one place a brain's subs
    are declared, whatever a machine's own layer says."""
    table = workspace.read_toml(profile).get("subs")
    return table if isinstance(table, Mapping) else {}


def has_any(ws: Workspace) -> bool:
    """Whether the profile of ``ws`` names sub-brains (readable or not). A
    profile that cannot be read counts as naming some: the checks that ask
    this must not be switched off by it."""
    try:
        return bool(_written(ws.root / workspace.PROFILE_FILENAME))
    except (ConfigError, OSError):
        return True


def reads_others(ws: Workspace) -> bool:
    """Whether an agent working with ``ws`` also reads another brain: one below
    it, or the one above. What it may have read there, this brain cannot vouch
    for."""
    return has_any(ws) or above(ws) is not None


def may_add(ws: Workspace) -> None:
    """:class:`ConfigError` unless this machine may name a sub-brain of ``ws``:
    the profile is the writer's to change."""
    if not ws.is_writer:
        raise ConfigError(
            f"the profile of {ws.name} is written on {ws.writer}; run this there "
            "(mirrors get it with the next sync)"
        )


def merge(
    main: Sequence[SearchHit],
    rest: Sequence[tuple[str, Sequence[SearchHit]]],
    limit: int,
) -> list[SearchHit]:
    """One ranked list out of the main brain's hits and each sub's.

    By RANK: a score is BM25 against one brain's own word statistics, so
    scores of different brains do not compare. The main brain gets two places
    for each place a sub gets; a brain with nothing to say takes none (search
    already abstains per brain).
    """
    # ponytail: fixed 2:1 interleave; rank by a cross-brain score if it ever
    # measurably buries the right note.
    keyed: list[tuple[int, float, int, SearchHit]] = [
        (brain.hit_tier(hit), rank / 2, 0, hit)
        for rank, hit in enumerate(main, start=1)
    ]
    for order, (name, hits) in enumerate(rest, start=1):
        keyed += [
            (
                brain.hit_tier(hit),
                float(rank),
                order,
                dataclasses.replace(hit, brain=name),
            )
            for rank, hit in enumerate(hits, start=1)
        ]
    # (What the owner declared, in whichever brain, before the rest.)
    keyed.sort(key=lambda item: item[:3])
    return [hit for _tier, _rank, _order, hit in keyed[:limit]]


def _skipped(sub: Sub, error: Exception) -> None:
    print(f"brainkit: sub-brain {sub.name} was not read: {error}", file=sys.stderr)


def search(
    main: Sequence[SearchHit],
    others: Sequence[Sub],
    query: str,
    *,
    limit: int = 5,
    kind: str | None = None,
    also: Sequence[str] = (),
    as_of: str | None = None,
    include_drafts: bool = False,
) -> list[SearchHit]:
    """``main`` (the asked brain's hits for ``query``) with each sub's merged in."""
    rest: list[tuple[str, Sequence[SearchHit]]] = []
    for sub in others:
        try:
            with reading_under(sub.ceiling):
                corpus = Corpus(sub.bundle)
                if also:
                    found = brain.search_fused(
                        sub.bundle,
                        query,
                        also,
                        limit=limit,
                        kind=kind,
                        corpus=corpus,
                        as_of=as_of,
                        include_drafts=include_drafts,
                    )
                else:
                    found = brain.search(
                        sub.bundle,
                        query,
                        limit=limit,
                        kind=kind,
                        corpus=corpus,
                        as_of=as_of,
                        include_drafts=include_drafts,
                    )
                rest.append((sub.name, brain.with_breadcrumbs(found, corpus)))
        except (
            OSError,
            ValueError,
            RuntimeError,
        ) as e:  # (an unreadable note is a ValueError)
            _skipped(sub, e)
    return merge(main, rest, limit)


def context(
    brain_dir: Path,
    others: Sequence[Sub],
    query: str,
    *,
    limit: int = 5,
    kind: str | None = None,
    as_of: str | None = None,
    include_drafts: bool = False,
    exclude: Sequence[str] = (),
    include_superseded: bool = False,
    also: Sequence[str] = (),
) -> tuple[list[SearchHit], Coverage, dict[str, Corpus]]:
    """:func:`brainkit.brain.context` over the brain and its subs: the merged
    hits, coverage signals about THAT result, and each brain's snapshot."""
    corpora = {"": Corpus(brain_dir)}
    hits, coverage = brain.context(
        brain_dir,
        query,
        limit=limit,
        kind=kind,
        corpus=corpora[""],
        as_of=as_of,
        include_drafts=include_drafts,
        exclude=exclude,
        include_superseded=include_superseded,
        also=also,
    )
    rest: list[tuple[str, Sequence[SearchHit]]] = []
    seen = [coverage]
    found = dict(coverage.found)
    for sub in others:
        try:
            with reading_under(sub.ceiling):
                corpora[sub.name] = Corpus(sub.bundle)
                hits_there, its = brain.context(
                    sub.bundle,
                    query,
                    limit=limit,
                    kind=kind,
                    corpus=corpora[sub.name],
                    as_of=as_of,
                    include_drafts=include_drafts,
                    # ponytail: a note excluded by id is excluded in every brain.
                    exclude=exclude,
                    include_superseded=include_superseded,
                    also=also,
                )
        except (OSError, ValueError, RuntimeError) as e:
            _skipped(sub, e)
            continue
        rest.append((sub.name, hits_there))
        seen.append(its)
        found[sub.name] = its.found.get("", {})
    merged = merge(hits, rest, limit)
    return (
        merged,
        brain.coverage_of(
            merged,
            query,
            # A word is unmatched when NO brain that was read has it.
            [
                term
                for term in coverage.unmatched_terms
                if all(term in one.unmatched_terms for one in seen)
            ],
            any(one.project for one in seen),
            found=found,
        ),
        corpora,
    )


def context_pack(
    brain_dir: Path,
    others: Sequence[Sub],
    query: str,
    budget: int,
    *,
    limit: int = 10,
    kind: str | None = None,
    exclude: Sequence[str] = (),
    as_of: str | None = None,
    include_drafts: bool = False,
    also: Sequence[str] = (),
) -> dict[str, object]:
    """:func:`brainkit.brain.context_pack` over the brain and its subs."""
    skip = set(exclude)
    hits, coverage, corpora = context(
        brain_dir,
        others,
        query,
        limit=limit,
        kind=kind,
        as_of=as_of,
        include_drafts=include_drafts,
        exclude=sorted(skip),
        also=also,
    )
    return brain.pack_hits(
        hits,
        coverage,
        lambda hit: corpora[hit.brain].by_slug[hit.slug][1],
        query,
        budget,
        skip,
    )
