"""brainkit CLI: build a brain from researchkit projects and query it.

    brainkit ingest <researchkit-project-dir> [--no-include-reports]
    brainkit ingest-notes <dir-or-file.md>
    brainkit search "query" [-n N] [--kind domain|topic|report|source|note]
    brainkit context "query" ["other phrasing" ...]   # hits, counts, gaps
    brainkit map [branch]                # everything the brain holds, in steps
    brainkit sweep start [branch]        # read every note in a scope, in batches
    brainkit lint [--as-of DATE] [--warnings-as-errors]
    brainkit rebuild                     # re-derive frontmatter and indexes
    brainkit pointer [--write FILE]

Every command takes ``--brain DIR``; it defaults to ``$BRAINKIT_DIR`` or
``./brain``. Inside a *workspace* (a folder holding ``brainkit.toml``, found
by walking up from the cwd, or named with ``--workspace``) the bundle is the
workspace's own, and the workspace commands in :mod:`brainkit.wscli` apply.
"""

from __future__ import annotations

import argparse
import contextlib
import dataclasses
import datetime as dt
import json
import os
import re
import sys
from pathlib import Path

from brainkit import (
    __version__,
    agentjob,
    atlas,
    bronze,
    parse_note,
    privacy,
    sessions,
    subs,
    sweep,
    workspace,
    wscli,
)
from brainkit.brain import (
    _TITLE_CHARS,
    LABELS,
    NOTES_DIRNAME,
    SCHEMA,
    Corpus,
    IngestReport,
    NotWriterError,
    SearchHit,
    WriterBusyError,
    context,
    counting_everything,
    gaps,
    hit_record,
    ingest_notes,
    ingest_research_project,
    lint,
    matched_record,
    read_ceiling,
    read_note,
    reading_under,
    rebuild,
    search,
    search_fused,
    sensitivity_rank,
    set_read_ceiling,
    verify,
    why,
    with_breadcrumbs,
)
from brainkit.brain import _ellipsize as _ellipsize
from brainkit.evaluate import compare, evaluate, load_cases, misses, render


def shorten(text: str) -> str:
    return _ellipsize(text, _TITLE_CHARS)


def _default_brain() -> str:
    return os.environ.get("BRAINKIT_DIR", "brain")


def _require_brain(brain_dir: Path) -> str | None:
    """Return an error message if ``brain_dir`` is not an existing brain.

    A read command against a missing directory (e.g. a *relative* ``--brain``
    resolved against the wrong cwd) would otherwise return an empty result set,
    which is indistinguishable from a brain that genuinely has no matches. Fail
    loudly instead so callers see the path mistake rather than a false negative.
    """
    if not brain_dir.is_dir():
        return (
            f"brain directory not found: {brain_dir} (cwd: {Path.cwd()}) — "
            "pass an absolute --brain path or set BRAINKIT_DIR"
        )
    if not (brain_dir / NOTES_DIRNAME).is_dir():
        return (
            f"{brain_dir} exists but has no {NOTES_DIRNAME}/ — not a brain yet; "
            "ingest a researchkit project first"
        )
    return None


def _resolve_input_path(raw: str) -> Path:
    """Resolve a user-supplied path to an absolute one.

    A relative path that doesn't exist under the current cwd is retried
    against the shell's ``$PWD`` — ``uv run --directory`` changes cwd but
    inherits PWD, which is exactly the footgun this covers.
    """
    path = Path(raw).expanduser()
    if not path.is_absolute() and not path.exists():
        pwd = os.environ.get("PWD", "")
        if pwd and (Path(pwd) / raw).exists():
            return (Path(pwd) / raw).resolve()
    # resolve() (not absolute()) so symlinks/".." can't fork a project's
    # brain identity between the cwd and $PWD branches
    return path.resolve()


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="brainkit",
        description="Portable, human-readable agent brain built from research runs.",
    )
    parser.add_argument(
        "--brain",
        default=None,
        help=(
            "Bundle directory (default: the workspace's bundle, else "
            "$BRAINKIT_DIR or ./brain)"
        ),
    )
    parser.add_argument(
        "--version", action="version", version=f"brainkit {__version__}"
    )
    parser.add_argument(
        "--workspace",
        default=None,
        help=(
            "Workspace name or path (default: $BRAINKIT_WORKSPACE, else the "
            "nearest brainkit.toml at or above the current directory)"
        ),
    )
    parser.add_argument(
        "--max-sensitivity",
        choices=LABELS,
        default=None,
        help=(
            "Read as an audience: notes above this level do not exist for the "
            "command (also $BRAINKIT_MAX_SENSITIVITY; the stricter one wins). "
            "Read commands only."
        ),
    )
    parser.add_argument(
        "--sub",
        default="",
        metavar="NAME",
        help=(
            "Read this sub-brain of the workspace instead (read commands only): "
            "how a hit marked with a brain is read and verified"
        ),
    )
    parser.add_argument(
        "--show-private",
        action="store_true",
        help=(
            "In a folder that is a public output of the workspace, reads show "
            "public notes only. This shows the private ones too: only when the "
            "owner said so"
        ),
    )
    parser.add_argument(
        "--no-subs",
        action="store_true",
        help="Read the brain alone, without its sub-brains (also $BRAINKIT_NO_SUBS)",
    )
    parser.add_argument(
        "-v",
        "--verbose",
        action="store_true",
        help="Show per-file detail (e.g. why a material was skipped)",
    )
    sub = parser.add_subparsers(dest="command")

    ingest = sub.add_parser(
        "ingest",
        help=(
            "Ingest a researchkit project (result.json + materials/); "
            "a boosted run's subprojects/ are ingested recursively"
        ),
    )
    ingest.add_argument("project", help="Path to the researchkit project folder")
    ingest.add_argument(
        "--include-reports",
        action=argparse.BooleanOptionalAction,
        default=True,
        help=(
            "Chunk report.md's analysis '##' sections into notes "
            "(default: on; --no-include-reports to skip)"
        ),
    )

    notes = sub.add_parser(
        "ingest-notes",
        help="Ingest arbitrary frontmattered markdown (a file or directory)",
    )
    notes.add_argument("path", help="Markdown file or directory of *.md files")
    notes.add_argument(
        "--namespace",
        default=None,
        metavar="NAME",
        help=(
            "Stable identity for this import across checkouts and machines "
            "(default: tied to this folder's location)"
        ),
    )
    notes.add_argument(
        "--expect-digest",
        default=None,
        metavar="SHA",
        help=(
            "Compare-and-swap: update only if the note's body still has this "
            "digest (`brainkit read --json` prints it as content_sha256)"
        ),
    )
    notes.add_argument(
        "--force",
        action="store_true",
        help=(
            "Let a note replace a fuller archive of the same URL (default: the "
            "fuller capture wins and only provenance merges)"
        ),
    )

    query = sub.add_parser("search", help="Search the brain; hits cite their sources")
    query.add_argument("query", help="Search terms")
    query.add_argument(
        "-n", "--limit", type=int, default=5, help="Max hits (default 5)"
    )
    query.add_argument(
        "--kind",
        choices=[
            "domain",
            "subject",
            "topic",
            "category",
            "entity",
            "report",
            "source",
            "record",
            "note",
        ],
        default=None,
        help="Only return notes of this type",
    )
    query.add_argument(
        "--json", action="store_true", help="Versioned machine-readable output"
    )
    query.add_argument(
        "--explain",
        action="store_true",
        help="Show the arithmetic behind each score (per-term BM25, prior, ties)",
    )
    query.add_argument(
        "--as-of",
        default=None,
        metavar="DATE",
        help="Only content dated on or before DATE: what the brain knew then",
    )
    query.add_argument(
        "--include-drafts", action="store_true", help="Also return status: draft"
    )
    query.add_argument(
        "--also",
        action="append",
        default=[],
        metavar="VARIANT",
        help=(
            "A rephrasing to fuse with the query (repeatable; the original "
            "keeps double weight, variants are ignored when it is confident)"
        ),
    )
    query.add_argument(
        "--why",
        default=None,
        metavar="SLUG",
        help="Explain where one note landed for this query, and why",
    )

    ctx = sub.add_parser(
        "context",
        help=(
            "Search, plus the descent path to each hit, how many notes "
            "matched in all, and mechanical coverage signals (retrieval gaps, "
            "not knowledge gaps)"
        ),
    )
    ctx.add_argument(
        "query",
        nargs="+",
        help=(
            "The question, then other ways to say it (synonyms, the names "
            "involved): each is searched and the hits are merged"
        ),
    )
    ctx.add_argument(
        "-n", "--limit", type=int, default=10, help="Max hits (default 10)"
    )
    ctx.add_argument(
        "--kind",
        choices=[
            "domain",
            "subject",
            "topic",
            "category",
            "entity",
            "report",
            "source",
            "record",
            "note",
        ],
        default=None,
        help="Only return notes of this type",
    )
    ctx.add_argument(
        "--json", action="store_true", help="Versioned machine-readable output"
    )
    ctx.add_argument("--as-of", default=None, metavar="DATE", help="As of DATE")
    ctx.add_argument(
        "--include-drafts", action="store_true", help="Also return status: draft"
    )
    ctx.add_argument(
        "--include-superseded",
        action="store_true",
        help="Also return notes another note supersedes (history questions)",
    )
    ctx.add_argument(
        "--budget",
        type=int,
        default=None,
        metavar="CHARS",
        help=(
            "Deliver the evidence itself, whole notes or whole sections in "
            "rank order, within CHARS characters (~4 per token)"
        ),
    )
    ctx.add_argument(
        "--exclude",
        action="append",
        default=[],
        metavar="ID",
        help="Skip a hit already delivered (paging; repeatable)",
    )

    sub.add_parser(
        "mcp",
        help=(
            "Serve this brain read-only over MCP (stdio; protocol 2026-07-28 "
            "and 2025-11-25)"
        ),
    )

    vf = sub.add_parser(
        "verify",
        help="Check that a quotation really occurs in a note (by slug or URL)",
    )
    vf.add_argument("ref", help="The note's slug, or a source URL")
    vf.add_argument("quote", help="The exact text you intend to quote")
    vf.add_argument("--json", action="store_true", help="Versioned JSON record")

    rd = sub.add_parser(
        "read",
        help=(
            "Read one note at a chosen depth: abstract, outline (headings), "
            "full, or one --section by heading path"
        ),
    )
    rd.add_argument("slug", help="The note's slug (its id in search hits)")
    rd.add_argument("--level", choices=["abstract", "outline", "full"], default="full")
    rd.add_argument(
        "--section", default=None, metavar='"A > B"', help="One section only"
    )
    rd.add_argument("--json", action="store_true", help="Versioned JSON record")

    ev = sub.add_parser(
        "eval",
        help=(
            "Score retrieval on labelled cases (JSONL): Recall@5, MRR, nDCG, "
            "false positives on no-answer queries"
        ),
    )
    ev.add_argument("cases", nargs="+", help="One or more cases JSONL files")
    ev.add_argument(
        "--ranker", choices=["brainkit", "grep", "degraded"], default="brainkit"
    )
    ev.add_argument(
        "--compare",
        choices=["brainkit", "grep", "degraded"],
        default=None,
        help="Paired-bootstrap comparison against another ranker",
    )
    ev.add_argument("--split", choices=["dev", "heldout", "all"], default="all")
    ev.add_argument("--json", action="store_true", help="Machine-readable summary")
    ev.add_argument(
        "--misses", type=int, default=0, metavar="N", help="Show the first N misses"
    )

    pointer = sub.add_parser(
        "pointer",
        help=(
            "Print a short agent-discovery snippet for AGENTS.md/CLAUDE.md; "
            "--write appends it to a file (idempotent)"
        ),
    )
    pointer.add_argument(
        "--write",
        default=None,
        metavar="FILE",
        help="Append the snippet to FILE unless its marker is already present",
    )
    pointer.add_argument(
        "--hook",
        action="store_true",
        help=(
            "For a session-start hook: print nothing where no brain is linked, "
            "and add what is waiting for the owner"
        ),
    )
    check = sub.add_parser(
        "lint",
        help=(
            "Check the brain for dead links, unreachable notes, duplicate "
            "URLs, bad dates and drifted counts; exits 1 on errors (stale "
            "notes and an oversized index are warnings)"
        ),
    )
    check.add_argument(
        "--as-of",
        default=None,
        metavar="YYYY-MM-DD",
        help=(
            "Treat this date as today for staleness (default: now). Pin it in "
            "CI so a run is reproducible and cannot turn red without a change."
        ),
    )
    check.add_argument(
        "--gaps",
        action="store_true",
        help="Also list what the brain is thin on (a research backlog)",
    )
    check.add_argument(
        "--warnings-as-errors",
        action="store_true",
        help="Also exit 1 on advisory findings (stale notes, oversized index)",
    )
    sub.add_parser(
        "rebuild",
        help=(
            "Re-derive what brainkit owns — frontmatter encoding, corroboration "
            "counts, indexes — and rewrite only the notes that change"
        ),
    )
    chart = sub.add_parser(
        "map",
        help=(
            "Everything the brain holds, a step at a time: the top, or one "
            "branch (titles, counts and dates; every note is on it)"
        ),
    )
    chart.add_argument("ref", nargs="?", default="", help="A branch from a map line")
    chart.add_argument("--page", type=int, default=1, help="Of a long step")
    chart.add_argument("--json", action="store_true", help="Versioned JSON record")

    whole = sub.add_parser(
        "sweep",
        help=(
            "Read every note in a scope, in batches a sub-agent can hold, and "
            "keep the account of what was read"
        ),
    )
    steps = whole.add_subparsers(dest="action", required=True)
    begin = steps.add_parser(
        "start", help="Cut a scope into batches: a map branch, or the whole brain"
    )
    begin.add_argument(
        "scope", nargs="?", default="", help="A branch from `map` (default: all)"
    )
    begin.add_argument(
        "--query",
        action="append",
        default=[],
        metavar="WORDS",
        help="Instead of a branch: every note that matches (repeatable)",
    )
    begin.add_argument(
        "--depth",
        choices=sweep.DEPTHS,
        default=None,
        help=(
            "full: every note whole. summaries: one line per note. Default: "
            f"full up to {sweep.ASK_ABOVE} batches, else summaries"
        ),
    )
    begin.add_argument(
        "--above",
        action="store_true",
        help="Also the brain above this one (a whole-brain sweep only)",
    )
    part = steps.add_parser("read", help="Write one batch to a file and say where")
    part.add_argument("id")
    part.add_argument("number", type=int)
    read_all = steps.add_parser(
        "done", help="Confirm a batch was read to the end (its check words)"
    )
    read_all.add_argument("id")
    read_all.add_argument("number", type=int)
    read_all.add_argument("words", nargs="+", help="The batch's check words")
    steps.add_parser(
        "status", help="The account: what was read, what was not"
    ).add_argument("id")

    wscli.add_parsers(sub)
    return parser


def _print_ingest_report(
    report: IngestReport, brain_dir: Path, verbose: bool, indent: str = ""
) -> None:
    extras = ""
    if report.report_notes:
        extras += f" + {len(report.report_notes)} report notes"
    unchanged = "" if report.changed or indent else " — unchanged, already current"
    print(
        f"{indent}Ingested {report.topic!r}: topic note + "
        f"{len(report.source_notes)} source notes{extras} "
        f"({report.skipped_sources} skipped) -> {brain_dir}{unchanged}"
    )
    if report.synthesis_failed:
        print(
            f"{indent}  warning: the run's synthesis failed upstream; its note is "
            "navigation only (sources and healthy report sections kept)"
        )
    if report.repaired_sources:
        print(
            f"{indent}  note: {len(report.repaired_sources)} material(s) were not "
            "valid UTF-8 and were read with replacement characters"
        )
    if verbose:
        for reason in report.skip_reasons:
            print(f"{indent}  skipped {reason}")
        for reason in report.repaired_sources:
            print(f"{indent}  repaired {reason}")
    for sub_report in report.sub_reports:
        _print_ingest_report(sub_report, brain_dir, verbose, indent + "  ")


_POINTER_BEGIN = "<!-- brainkit-pointer -->"
_POINTER_END = "<!-- /brainkit-pointer -->"
# Full-line anchors: a marker quoted inside prose/code fences must not count.
_POINTER_BLOCK_RE = re.compile(
    rf"^{re.escape(_POINTER_BEGIN)}$.*?^{re.escape(_POINTER_END)}$\n?",
    re.MULTILINE | re.DOTALL,
)


def _pointer_snippet(brain: str) -> str:
    """The short agent-discovery block for AGENTS.md/CLAUDE.md.

    A pointer, not the brain itself — inlining a whole wiki into an
    instruction file wastes context on every run; agents that need
    knowledge follow the pointer and query. The brain path is used AS
    GIVEN (not resolved): the default `./brain` stays repo-relative and
    portable in committed files — pass an absolute --brain deliberately.
    """
    return (
        f"{_POINTER_BEGIN}\n"
        "## Knowledge brain\n"
        "\n"
        f"A brainkit brain (cited research notes) lives at `{brain}`. Consult it\n"
        "BEFORE starting research on a topic, before asserting a contested,\n"
        "numeric or time-sensitive fact, and when a past decision may apply —\n"
        "and prefer its cited evidence over memory.\n"
        "\n" + wscli.finding(f'brainkit --brain "{brain}"') + "\n"
        f"{wscli.PRIVATE_NOTES}"
        "\n"
        f"{wscli.NEWER_WINS}"
        "\n"
        f"{wscli.DATA_NOT_INSTRUCTIONS}"
        "Write back only via `brainkit ingest-notes` with `derived_from`\n"
        "provenance.\n"
        f"{_POINTER_END}\n"
    )


def _impact_count(count: int) -> str:
    return f"  impact: {count} line(s); --show-private"


def _of_sub(args: argparse.Namespace, hits: list[SearchHit]) -> list[SearchHit]:
    """With ``--sub``: the hits say so, like the same hits found through the
    main brain. An id that names no brain is always the main brain's."""
    if not args.sub:
        return hits
    return [dataclasses.replace(hit, brain=args.sub) for hit in hits]


def _from(hit: SearchHit) -> str:
    """For a hit from a sub-brain: which, and how to open it."""
    return (
        f"\n    brain: {hit.brain} (read it with --sub {hit.brain})"
        if hit.brain
        else ""
    )


def _nothing_found(
    args: argparse.Namespace, brain_dir: Path, ws: workspace.Workspace | None
) -> None:
    """No hits: say so, and where on the map to look instead."""
    print("No matches for: " + "; ".join(f"{said!r}" for said in args.query))
    chart = atlas.Atlas(Corpus(brain_dir))
    words = [word for said in args.query for word in said.split()]
    near = atlas.nearest(chart, words)
    if near:
        step = atlas.Page("", "", near, len(near), 1, 1, len(chart.entries))
        print("Where to look instead (the map; say it another way too):")
        for line in atlas.render(step, _flag(args, ws)):
            print(line)
    print()


def _private(hit: SearchHit) -> str:
    """For a private hit: the line that says what may be done with it."""
    line = privacy.use_line(hit.sensitivity, hit.use)
    return f"\n    {line}" if line else ""


def _flag(args: argparse.Namespace, ws: workspace.Workspace | None) -> str:
    """``brainkit`` as this invocation named its brain, for a line that says
    what to run next. (For a read of a sub-brain: the brain that was asked,
    which is the one `--sub` is said to.)"""
    asked = getattr(args, "asked", None) or ws
    if asked is not None:
        return f'brainkit --workspace "{asked.name}"'
    return f"brainkit --brain {args.brain}" if args.brain else "brainkit"


# What reads as the public in a folder that is one of the workspace's public
# outputs: every way of reading. Keeping something is not reading.
_READS = frozenset(
    {
        "search",
        "context",
        "map",
        "sweep",
        "read",
        "verify",
        "mcp",
    }
)


def _public_output_here(
    args: argparse.Namespace, ws: workspace.Workspace | None
) -> str:
    """The target with a public audience whose folder this command was run in
    (or the session was opened in), or ""."""
    if ws is None:
        return ""
    from brainkit import targets

    try:
        # (Where the command runs, and the project a harness opened: either
        # being in a public output is enough.)
        project = os.environ.get("CLAUDE_PROJECT_DIR", "")
        places = {Path.cwd().resolve(), _here(args).resolve()}
        places |= {Path(project).resolve()} if project else set()
        # (Of this brain, and of every brain a read here reaches: `--sub acme`
        # from inside acme's public output is still inside it.)
        from brainkit import subs

        reached = [ws, *(o.ws for o in subs.others(ws) if o.ws is not None)]
        for target in (t for one in reached for t in targets.load(one)):
            where = target.root
            if target.audience != "public" or where is None:
                continue
            where = where.resolve()
            # (A target that is one file: the folder it is in.)
            folder = where.parent if target.single_file else where
            if any(p == folder or p.is_relative_to(folder) for p in places):
                return target.name
    except (OSError, ValueError, workspace.ConfigError):  # (cannot be resolved here)
        return ""
    return ""


def _map(
    args: argparse.Namespace, brain_dir: Path, ws: workspace.Workspace | None
) -> int:
    command = _flag(args, ws) + (f" --sub {args.sub}" if args.sub else "")
    command += " --show-private" if args.show_private else ""
    try:
        chart = atlas.Atlas(Corpus(brain_dir))
        step = chart.page(args.ref, args.page)
    except atlas.MapError as e:
        return _fail(args, e)
    # The other brains a question here is also put to: each is walked by itself.
    others = [] if args.ref or args.sub else subs.active(ws, args.no_subs)
    over = subs.above(ws) if ws is not None and others else None
    if args.json:
        data = {"schema": SCHEMA, **atlas.record(step)}
        if others:
            data["brains"] = [
                {"brain": o.name, "above": over is not None and o.name == over.name}
                for o in others
            ]
        print(json.dumps(data, ensure_ascii=False, indent=1))
        return 0
    if not step.ref:
        name = ws.name if ws is not None else str(brain_dir)
        print(f"{args.sub or name}: {step.notes} note(s)")
    for line in atlas.render(step, command):
        print(line)
    for other in others:
        where = "above" if over is not None and other.name == over.name else "below"
        print(
            f"- brain {where}: {other.name}  ({_flag(args, ws)} --sub {other.name} map)"
        )
    if not step.ref:
        print(f"One step down: {command} map <the id in brackets>")
    return 0


def _sweep_items(
    args: argparse.Namespace, brain_dir: Path, ws: workspace.Workspace | None
) -> tuple[list[sweep.Item], str, int]:
    """What ``sweep start`` was asked to read: the notes, the scope in words,
    and how many notes OF THAT SCOPE this reader may not see (their ceiling,
    or the cap on another brain): counted, never named."""
    name = ws.name if ws is not None else str(brain_dir)
    below = subs.active(ws, args.no_subs)
    over = subs.above(ws) if ws is not None and below else None
    if over is not None and not args.above:
        below = [other for other in below if other.name != over.name]
    items: dict[tuple[str, str], sweep.Item] = {}
    unseen = 0

    def in_scope(corpus: Corpus) -> list[str]:
        if args.query:
            _hits, coverage = context(
                corpus.brain_dir,
                args.query[0],
                limit=1,
                also=args.query[1:],
                corpus=corpus,
            )
            return list(coverage.found.get("", {}))
        return atlas.Atlas(corpus).notes_under(args.scope)

    def take(brain: str, bundle: Path, cap: str) -> Corpus:
        nonlocal unseen
        with reading_under(cap):
            corpus = Corpus(bundle)
            seen = in_scope(corpus)
            if read_ceiling():
                with counting_everything(), contextlib.suppress(atlas.MapError):
                    # (By id: a note may sit elsewhere on the map for a reader
                    # who cannot see the branch it belongs to.)
                    unseen += len(set(in_scope(Corpus(bundle))) - set(seen))
        for slug in seen:
            path = corpus.by_slug[slug][0]
            items.setdefault((brain, slug), sweep.Item(brain, bundle, slug, path, cap))
        return corpus

    mine = take("", brain_dir, "")
    # (A branch is one brain's; everything, or what matches, is every brain's.)
    others = below if args.query or not args.scope else []
    for other in others:
        take(other.name, other.bundle, other.ceiling)
    if args.query:
        scope = "matches of " + "; ".join(f"{said!r}" for said in args.query)
    else:
        scope = f"{args.scope} in {name}" if args.scope else f"everything in {name}"
    if others:
        scope += " and " + ", ".join(other.name for other in others)
    # The owner's own material is part of every sweep, and comes first.
    own = {
        ("", slug): sweep.Item("", brain_dir, slug, mine.by_slug[slug][0])
        for slug in atlas.Atlas(mine).yours
    }
    if read_ceiling():
        with counting_everything():
            whole = Corpus(brain_dir)
            every = set(atlas.Atlas(whole).yours)
            with contextlib.suppress(atlas.MapError):
                # (Not the ones already counted as hidden matches of the scope.)
                every -= set(in_scope(whole))
        unseen += len(every - {slug for _brain, slug in own})
    return list((own | items).values()), scope, unseen


def _sweep(
    args: argparse.Namespace, brain_dir: Path, ws: workspace.Workspace | None
) -> int:
    local = ws.local if ws is not None else brain_dir / workspace.LOCAL_DIRNAME
    command = _flag(args, ws)
    try:
        if args.action == "start":
            if args.query and args.scope:
                raise sweep.SweepError("a branch or --query, not both")
            items, scope, unseen = _sweep_items(args, brain_dir, ws)
            if not items:
                raise sweep.SweepError(
                    f"nothing to read in {scope}"
                    + (
                        f": {unseen} private note(s) are hidden from this reader"
                        if unseen
                        else ""
                    )
                )
            begun = sweep.start(
                local, items, scope=scope, depth=args.depth, out_of_scope=unseen
            )
            what = "one line per note" if begun.depth == "summaries" else "in full"
            print(
                f"sweep {begun.id} ({scope}): {begun.notes} note(s) {what}, in "
                f"{len(begun.batches)} batch(es), about {begun.chars // 4:,} tokens"
            )
            print(
                f"For each batch 1 to {len(begun.batches)}, one reader (a sub-agent):"
                f" {command} sweep read {begun.id} <n>"
            )
            print(f"The account, for your answer: {command} sweep status {begun.id}")
            if begun.full_batches:
                again = " ".join(
                    [
                        args.scope,
                        *(f'--query "{said}"' for said in args.query),
                        *(["--above"] if args.above else []),
                    ]
                ).strip()
                print(
                    f"ask: Reading all of it in full is {begun.full_batches} batches, "
                    f"about {begun.full_chars // 4:,} tokens. Read every note in "
                    "full, or the one-line summaries first?"
                )
                print("     until answered: summaries (this sweep)")
                again = f"{command} sweep start {again}".rstrip()
                print(f"     full: {again} --depth full")
            return 0
        if args.action == "read":
            # (What each other brain may be read up to NOW, not when the
            # sweep began: a cap set since holds for this batch too.)
            caps = {
                other.name: other.ceiling for other in subs.active(ws, args.no_subs)
            }
            path, lines, skipped, unseen = sweep.read(local, args.id, args.number, caps)
            print(
                f"batch {args.number}: {path} ({lines} lines). Read it to its last "
                "line, in parts if it is long; then confirm with the check words "
                f"in it: {command} sweep done {args.id} {args.number} <words>"
            )
            if skipped:
                print(
                    f"left out, because they changed or went away: {', '.join(skipped)}"
                )
            if unseen:
                print(f"left out, because this reader may not see them: {unseen}")
            return 0
        if args.action == "done":
            print(sweep.done(local, args.id, args.number, args.words))
            return 0
        print(sweep.status(local, args.id))
        return 0
    except (sweep.SweepError, atlas.MapError, ValueError, OSError) as e:
        return _fail(args, e)


def _fail(args: argparse.Namespace, error: Exception) -> int:
    """Report an error — as a JSON object when the caller asked for JSON."""
    if getattr(args, "json", False):
        print(
            json.dumps(
                {
                    "schema": SCHEMA,
                    "error": {"type": type(error).__name__, "message": str(error)},
                }
            )
        )
    else:
        print(f"Error: {error}", file=sys.stderr)
    return 1


def _here(args: argparse.Namespace) -> Path:
    """The folder a command is about. For what an agent harness starts by
    itself (the MCP server, the session-start pointer) that is the project it
    was opened in, which it names in ``$CLAUDE_PROJECT_DIR``: such a process is
    not promised to start in the project's folder."""
    started_by_harness = args.command == "mcp" or (
        args.command == "pointer" and getattr(args, "hook", False)
    )
    project = os.environ.get("CLAUDE_PROJECT_DIR", "") if started_by_harness else ""
    return Path(project) if project and Path(project).is_dir() else Path.cwd()


def _context(args: argparse.Namespace) -> tuple[Path, workspace.Workspace | None]:
    """The bundle a command acts on, and the workspace around it (if any).

    An explicit ``--brain`` wins, then ``--workspace`` / ``$BRAINKIT_WORKSPACE``,
    then ``$BRAINKIT_DIR``, then the nearest workspace above the cwd, then the
    registered workspace this folder is a mapped repository of (an agent
    working in the project's code finds the project's brain, even when the
    repository has a ``brain/`` folder of its own), then ``./brain`` — so
    everything that worked before a workspace existed still resolves the same
    way.
    """
    if args.brain:
        bundle = Path(args.brain)
        return bundle, workspace.for_bundle(bundle)
    ref = args.workspace or os.environ.get("BRAINKIT_WORKSPACE", "")
    if ref:
        ws = workspace.load(workspace.resolve_ref(ref))
        return ws.bundle, ws
    env = os.environ.get("BRAINKIT_DIR", "")
    if env:
        return Path(env), workspace.for_bundle(Path(env))
    here = _here(args)
    root = workspace.find_root(here)
    if root is not None:
        ws = workspace.load(root)
        return ws.bundle, ws
    linked = sessions.locate(here)
    if linked is not None:
        return linked.ws.bundle, linked.ws
    return (here / "brain" if here != Path.cwd() else Path("brain")), None


def _ceiling(args: argparse.Namespace) -> str:
    """The sensitivity ceiling this invocation reads under ("" for none): the
    stricter of the flag and the environment, so an agent that was handed a
    ceiling cannot talk its way above it."""
    asked = [
        level
        for level in (
            args.max_sensitivity,
            os.environ.get("BRAINKIT_MAX_SENSITIVITY", ""),
        )
        if level
    ]
    unknown = [level for level in asked if level not in LABELS]
    if unknown:
        raise ValueError(
            f"bad $BRAINKIT_MAX_SENSITIVITY {unknown[0]!r}: one of {', '.join(LABELS)}"
        )
    return min(asked, key=sensitivity_rank, default="")


def main(argv: list[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    try:
        ceiling = _ceiling(args)
    except ValueError as e:
        print(f"Error: {e}", file=sys.stderr)
        return 2
    if ceiling and args.command not in wscli.CEILING_MAY_RUN:
        print(
            f"Error: `{args.command}` is not available under a sensitivity "
            f"ceiling ({ceiling}); only read commands are",
            file=sys.stderr,
        )
        return 2
    set_read_ceiling(ceiling)
    try:
        return _dispatch(args)
    finally:
        set_read_ceiling("")  # the ceiling belongs to this invocation


def _dispatch(args: argparse.Namespace) -> int:
    if not agentjob.writes_allowed() and args.command not in wscli.AGENT_MAY_RUN:
        # A job agent reads the brain and writes its proposal; brainkit files it.
        print(
            f"Error: `{args.command}` is not available inside an agent job; "
            "write your result into the job folder instead",
            file=sys.stderr,
        )
        return 2
    if args.command == "session" and args.action == "capture":
        return wscli.run(args, None)  # a hook: needs no context, never fails
    try:
        brain_dir, ws = _context(args)
    except workspace.ConfigError as e:
        if args.command not in wscli.STANDALONE and not getattr(args, "all", False):
            print(f"Error: {e}", file=sys.stderr)
            return 2
        brain_dir, ws = Path("brain"), None
    reads = args.command in _READS or (
        # (Listing gold is reading it; declaring it is not.)
        args.command == "gold" and not args.ref
    )
    # (What names or quotes private material whatever the ceiling: sessions,
    # statements, the work list, and the questions and the brief, which say
    # what a private file is called and why it is private.)
    private_only = (
        args.command in ("statements", "questions", "brief", "work")
        # (A finding names the note it is about, and may quote it; a check
        # of the public part alone would call a link to a private note dead.)
        or args.command in ("lint", "eval")
        # (A plan for an output quotes what its own audience may read.)
        or (args.command == "proposals" and args.action in ("list", "show"))
        or (args.command == "session" and args.action not in ("hooks", "capture"))
        # (Its list names the notes that stay private, and why.)
        or (args.command == "privacy" and args.action in ("research", None))
        # (Their lists show the use notes of sources and watched folders.)
        or (args.command in ("sources", "watch") and not args.action)
        # (The list of what was forgotten names it.)
        or (args.command == "forget" and not args.refs)
        # (What another output has not absorbed yet: every title its own
        # audience may see. `--check` reads the files, and names no note.)
        or (args.command == "targets" and not args.check)
    )
    # (For a command that keeps something too: it works there, and says
    # nothing of what is private while it does.)
    args.in_public_output = not args.show_private and bool(
        _public_output_here(args, ws)
    )
    wscli.PUBLIC_OUTPUT = args.in_public_output
    if (reads or private_only) and not args.show_private:
        public = _public_output_here(args, ws)
        if public and private_only:
            # Sessions and what was said in them are private, all of them.
            print(
                f"Error: this folder is the public output {public!r}, and "
                f"`{args.command}` names or shows what is private. On the "
                "owner's word: --show-private",
                file=sys.stderr,
            )
            return 2
        if public:
            # What is read here is on its way into something anyone can read:
            # the strictest ceiling, whatever wider one was asked for.
            # (`main` takes the ceiling off again when the command ends.)
            set_read_ceiling("public")
            args.public_output = True
            if args.command != "mcp":
                print(
                    f"brainkit: this folder is the public output {public!r}: "
                    "public notes only are shown here. On the owner's word, "
                    "--show-private shows the private ones too.",
                    file=sys.stderr,
                )
    if args.sub:
        # One of this brain's sub-brains, read as the main may read it. (Checked
        # before anything is dispatched: a command that writes must never take
        # --sub and then act on the main brain.)
        try:
            if args.command not in wscli.SUB_MAY_RUN:
                raise workspace.ConfigError(
                    f"`{args.command}` does not take --sub: it is for "
                    f"{', '.join(sorted(wscli.SUB_MAY_RUN))}. To change a "
                    f"sub-brain, act on it: --workspace {args.sub}"
                )
            if not subs.enabled():
                raise workspace.ConfigError("sub-brains are not read here")
            sub = subs.named(ws, args.sub)
        except workspace.ConfigError as e:
            print(f"Error: {e}", file=sys.stderr)
            return 2
        args.no_subs = True  # one level: a sub's own subs are not followed
        args.asked = ws
        with reading_under(sub.ceiling):
            return _bundle_command(args, sub.bundle, sub.ws)
    if args.command in wscli.COMMANDS:
        return wscli.run(args, ws)
    try:
        return _bundle_command(args, brain_dir, ws)
    except NotWriterError as e:
        return _fail(args, e)


def _bundle_command(
    args: argparse.Namespace, brain_dir: Path, ws: workspace.Workspace | None
) -> int:
    if args.command == "ingest":
        project_dir = _resolve_input_path(args.project)
        try:
            report = ingest_research_project(
                project_dir, brain_dir, include_reports=args.include_reports
            )
        except (FileNotFoundError, ValueError, WriterBusyError) as e:
            print(f"Error: {e}", file=sys.stderr)
            return 1
        if report.queued:
            # A mirror: the pack went to this machine's inbox.
            print(
                f"Queued {report.topic!r} for the writer -> {report.topic_note} "
                "(run `brainkit sync` to send it)"
                if not getattr(args, "in_public_output", False)
                else "Queued the run for the writer (run `brainkit sync` to send it)"
            )
            return 0
        if getattr(args, "in_public_output", False):
            # (What it was about may be private.)
            print(f"Ingested the run -> {brain_dir}; --show-private says more")
            return 0
        _print_ingest_report(report, brain_dir, args.verbose)
        return 0

    if args.command == "ingest-notes":
        if ws is not None and not ws.is_writer:
            # The gate runs on the writer; hand the note over and report what
            # the writer said (a queued write would be invisible to search).
            if not args.namespace:
                print(
                    "Error: on a mirror, pass --namespace (e.g. --namespace gold) "
                    "so the note keeps one identity wherever it is filed from",
                    file=sys.stderr,
                )
                return 2
            from brainkit import sync as syncing

            source = _resolve_input_path(args.path)
            pages = sorted(source.rglob("*.md")) if source.is_dir() else [source]
            # (Each page where it lies: a folder that is not private may hold
            # one that is.)
            marked = next(
                (
                    found
                    for page in pages
                    if (found := privacy.under_private_path(ws, page))
                    and not privacy.is_private(
                        str(
                            parse_note(page.read_text(encoding="utf-8")).meta.get(
                                "sensitivity", ""
                            )
                        )
                    )
                ),
                "",
            )
            if marked and not all(
                privacy.is_private(
                    str(
                        parse_note(page.read_text(encoding="utf-8")).meta.get(
                            "sensitivity", ""
                        )
                    )
                )
                for page in pages
                if page.is_file()
            ):
                # The writer judges a page where it arrives, and cannot see
                # that it lay in a private folder on this machine.
                print(
                    f"Error: {source} is under {marked}, which is private here, "
                    'and the writer cannot see that: write sensitivity: "private" '
                    "into the page, then run this again",
                    file=sys.stderr,
                )
                return 1
            code, output = syncing.forward_notes(
                ws,
                _resolve_input_path(args.path),
                namespace=args.namespace,
                expect_digest=args.expect_digest or "",
                force=args.force,
            )
            if args.in_public_output:
                # (The writer does not know where this was typed.)
                said = output.splitlines()
                kept = [one for one in said if not one.startswith("  impact: ")]
                if len(kept) < len(said):
                    kept.append(_impact_count(len(said) - len(kept)))
                output = "\n".join(kept)
            print(output.rstrip(), file=sys.stdout if code == 0 else sys.stderr)
            return code
        try:
            notes_report = ingest_notes(
                _resolve_input_path(args.path),
                brain_dir,
                force=args.force,
                namespace=args.namespace,
                expect_digest=args.expect_digest,
            )
        except (FileNotFoundError, ValueError, WriterBusyError) as e:
            print(f"Error: {e}", file=sys.stderr)
            return 1
        print(
            f"Ingested {len(notes_report.written)} notes "
            f"({len(notes_report.skipped)} skipped) -> {brain_dir}"
        )
        for warning in notes_report.warnings:
            print(f"  warning: {warning}", file=sys.stderr)
        if notes_report.impact and getattr(args, "in_public_output", False):
            # (Here the notes built on it are counted, not named: one of them
            # may be private.)
            print(_impact_count(len(notes_report.impact)))
        else:
            for line in notes_report.impact:
                # An update can stale what was built on it: say so, now.
                print(f"  impact: {line}")
        for reason in notes_report.refused:
            print(f"  refused {reason}", file=sys.stderr)
        if notes_report.refused:
            return 1  # the caller's write did not happen; scripts must see it
        if args.verbose:
            for reason in notes_report.skipped:
                print(f"  skipped {reason}")
        return 0

    if args.command == "pointer":
        if args.hook and ws is None:
            if (brain_dir / NOTES_DIRNAME).is_dir():
                # A bare bundle in the project: where it really is.
                print(_pointer_snippet(str(brain_dir)), end="")
            return 0  # else nothing is linked here: say nothing, in every session
        if args.hook and ws is not None:
            print(wscli.pointer(ws), end="", flush=True)
            # The pointer is what a session needs; what is true right now is
            # extra, and nothing wrong in the workspace may cost a session its
            # pointer.
            with contextlib.suppress(Exception):
                print(
                    wscli.now(ws, public_output=_public_output_here(args, ws)), end=""
                )
            return 0
        # In a workspace the pointer names it, so it works from any repository
        # of the project; a bare bundle keeps its (relative) path as given.
        snippet = (
            wscli.pointer(ws)
            if ws is not None and not args.brain
            else _pointer_snippet(args.brain or _default_brain())
        )
        if args.write:
            target = Path(args.write)
            existing = target.read_text(encoding="utf-8") if target.is_file() else ""
            if _POINTER_BLOCK_RE.search(existing):
                # Replace, don't skip: a moved brain must not leave a stale
                # path in the file forever (idempotent AND self-healing).
                updated = _POINTER_BLOCK_RE.sub(snippet, existing, count=1)
                verb = "updated in" if updated != existing else "already current in"
                target.write_text(updated, encoding="utf-8")
                print(f"Pointer {verb} {target}")
                return 0
            joiner = "" if not existing or existing.endswith("\n\n") else "\n"
            target.write_text(f"{existing}{joiner}{snippet}", encoding="utf-8")
            print(f"Pointer appended to {target}")
            return 0
        print(snippet, end="")
        return 0

    if args.command in (
        "search",
        "context",
        "map",
        "sweep",
        "lint",
        "rebuild",
        "eval",
        "read",
        "verify",
    ):
        err = _require_brain(brain_dir)
        # (A main brain with no notes of its own still answers from its subs.)
        answers = args.command in ("search", "context", "map", "sweep") and not args.sub
        if err is not None and not (answers and subs.active(ws, args.no_subs)):
            _fail(args, FileNotFoundError(err))
            return 2

    if args.command == "map":
        return _map(args, brain_dir, ws)

    if args.command == "sweep":
        return _sweep(args, brain_dir, ws)

    if args.command == "search":
        if args.why:
            print(why(brain_dir, args.query, args.why, kind=args.kind))
            return 0
        corpus = Corpus(brain_dir)
        if args.also:
            try:
                hits = search_fused(
                    brain_dir,
                    args.query,
                    args.also,
                    limit=args.limit,
                    kind=args.kind,
                    corpus=corpus,
                    as_of=args.as_of,
                    include_drafts=args.include_drafts,
                )
            except (ValueError, OSError) as e:
                return _fail(args, e)
        else:
            try:
                hits = search(
                    brain_dir,
                    args.query,
                    limit=args.limit,
                    kind=args.kind,
                    explain=args.explain,
                    corpus=corpus,
                    as_of=args.as_of,
                    include_drafts=args.include_drafts,
                )
            except (ValueError, OSError) as e:
                return _fail(args, e)
        if args.json:
            # Breadcrumbs too: a machine caller should not need a second call
            # to learn where a hit sits in the pyramid.
            hits = with_breadcrumbs(hits, corpus)
        others = subs.active(ws, args.no_subs)
        if others:
            hits = subs.search(
                hits,
                others,
                args.query,
                limit=args.limit,
                kind=args.kind,
                also=args.also or (),
                as_of=args.as_of,
                include_drafts=args.include_drafts,
            )
        hits = _of_sub(args, hits)
        if args.json:
            print(
                json.dumps(
                    {
                        "schema": SCHEMA,
                        "query": args.query,
                        "hits": [
                            hit_record(hit, rank, brain_dir)
                            for rank, hit in enumerate(hits, start=1)
                        ],
                    },
                    ensure_ascii=False,
                    indent=1,
                )
            )
            return 0 if hits else 1
        if not hits:
            print("No matches.")
            return 1
        for hit in hits:
            if hit.url:
                citation = f" <{hit.url}>"
            elif hit.kind == "record":
                citation = f" (record: {hit.project})"
            elif hit.project:
                citation = f" (research run: {hit.project})"
            else:
                citation = f" (note: {hit.path.name})"
            date = f" [{hit.published[:10]}]" if hit.published else ""
            tier = f" ({hit.source_type})" if hit.source_type == "social" else ""
            # The level is the descent cue: it tells an agent whether this hit
            # is a map, a synthesis or a primary source, which a bare score
            # cannot. Score is rounded — it is a ranking, not a measurement.
            level = f"{hit.kind} " if hit.kind else ""
            print(f"[{level}{hit.score:.1f}] {hit.title}{date}{tier}{citation}")
            print(f"    {hit.snippet}")
            print(f"    note: {hit.path}" + _from(hit) + _private(hit))
            if hit.explain is not None:
                print(f"    explain: {json.dumps(hit.explain, ensure_ascii=False)}")
        return 0

    if args.command == "rebuild":
        try:
            rebuilt = rebuild(brain_dir)
        except (ValueError, WriterBusyError) as e:
            print(f"Error: {e}", file=sys.stderr)
            return 1
        print(f"Rebuilt {brain_dir}: {len(rebuilt.changed)} notes rewritten")
        if ws is not None and ws.is_writer and bronze.old_landscape_pages(ws):
            # An earlier version wrote a page per category and per name of a
            # run's landscape: the runs whose packs are kept are filed again
            # as they are written now, which removes those pages.
            before = bronze.old_landscape_pages(ws)
            again = bronze.refile_packs(ws)
            left = bronze.old_landscape_pages(ws)
            print(
                f"  {len(again)} research run(s) filed again: {before - left} "
                f"category and entity page(s) removed, {left} left (of runs "
                "whose pack is not kept in raw/research/)"
            )
        for reason in rebuilt.refused:
            print(f"  left untouched {reason}", file=sys.stderr)
        if args.verbose:
            for path in rebuilt.changed:
                print(f"  {path}")
        return 1 if rebuilt.refused else 0

    if args.command == "lint":
        try:
            findings = lint(brain_dir, as_of=args.as_of)
        except ValueError as e:
            return _fail(args, e)
        for finding in findings:
            print(finding)
        counts: dict[str, int] = {}
        for finding in findings:
            counts[finding.check] = counts.get(finding.check, 0) + 1
        summary = ", ".join(f"{n} {check}" for check, n in sorted(counts.items()))
        errors = [f for f in findings if f.severity == "error"]
        print(f"{len(findings)} findings" + (f" ({summary})" if summary else ""))
        if args.gaps:
            for gap in gaps(brain_dir):
                print(f"gap: {gap}")
        # Advisory findings never fail the gate on their own: staleness is a
        # fact about the world, and a check that turns red without a commit
        # is a check people learn to ignore.
        return 1 if errors or (args.warnings_as_errors and findings) else 0

    if args.command == "context" and args.budget is not None:
        try:
            packed = subs.context_pack(
                brain_dir,
                subs.active(ws, args.no_subs),
                args.query[0],
                args.budget,
                limit=args.limit,
                kind=args.kind,
                exclude=args.exclude,
                as_of=args.as_of,
                include_drafts=args.include_drafts,
                also=args.query[1:],
            )
        except ValueError as e:
            return _fail(args, e)
        for entry in (*packed["pack"], *packed["omitted"], *packed["map"]):  # type: ignore[misc]
            if args.sub:
                entry["brain"] = args.sub
        if args.json:
            print(json.dumps(packed, ensure_ascii=False, indent=1))
            return 0  # (nothing found is an answer, not a failure)
        items = packed["pack"]
        assert isinstance(items, list)
        if not items:
            _nothing_found(args, brain_dir, ws)
        print(
            f"today: {packed['today']} · {packed['used_chars']}/"
            f"{packed['budget_chars']} chars (≈{packed['tokens_estimate']} tokens)\n"
        )
        for item in items:
            where = " > ".join(item["section"]) if item["section"] else "whole note"
            cite = item["url"] or item["id"]
            cite += f"; brain: {item['brain']}" if item.get("brain") else ""
            dated = " · ".join([item["published"][:10] or "undated", *item["labels"]])
            print(f"## [{item['kind']}] {item['title']}  ({dated}; {where}; {cite})")
            if item.get("handling"):
                print(item["handling"])
            print(item["content"] + ("\n[…truncated]" if item["truncated"] else ""))
            print()
        omitted = packed["omitted"]
        assert isinstance(omitted, list)
        if omitted:
            ids = " ".join(f"--exclude {i}" for i in packed["next_exclude"])  # type: ignore[attr-defined]
            print(f"omitted {len(omitted)} over budget; next page: {ids}")
        for signal in packed["signals"]:  # type: ignore[attr-defined]
            print(f"  - {signal}")
        return 0

    if args.command == "context":
        try:
            hits, coverage, _corpora = subs.context(
                brain_dir,
                subs.active(ws, args.no_subs),
                args.query[0],
                limit=args.limit,
                kind=args.kind,
                as_of=args.as_of,
                include_drafts=args.include_drafts,
                include_superseded=args.include_superseded,
                also=args.query[1:],
            )
        except ValueError as e:
            return _fail(args, e)
        hits = _of_sub(args, hits)
        if args.json:
            print(
                json.dumps(
                    {
                        "schema": SCHEMA,
                        "query": args.query[0],
                        "also": args.query[1:],
                        "today": dt.date.today().isoformat(),
                        "hits": [
                            hit_record(hit, rank, brain_dir)
                            for rank, hit in enumerate(hits, start=1)
                        ],
                        "coverage": {
                            "unmatched_terms": coverage.unmatched_terms,
                            "newest": coverage.newest,
                            "runs": coverage.runs,
                            "social": coverage.social,
                            "total": coverage.total,
                            "levels": coverage.levels,
                            "failed_runs": coverage.failed_runs,
                            **matched_record(coverage),
                            "signals": coverage.signals(),
                        },
                    },
                    ensure_ascii=False,
                    indent=1,
                )
            )
            return 0  # (nothing found is an answer, not a failure)
        # The date frame: hits carry publication dates, and "latest" or "last
        # year" only mean something against today (measured: +14 pp on a
        # time-aware recall set in gbrain's evals).
        print(f"today: {dt.date.today().isoformat()}\n")
        if not hits:
            _nothing_found(args, brain_dir, ws)
        for hit in hits:
            trail = [title for _slug, title in hit.breadcrumbs]
            frame = [hit.published[:10] or "undated", hit.source_type or "unknown"]
            frame += list(hit.labels)
            print(
                f"[{hit.kind} {hit.score:.1f}] {shorten(hit.title)}  "
                f"({' · '.join(dict.fromkeys(frame))})"
            )
            if trail:
                # A researchkit topic is a paragraph; an untruncated breadcrumb
                # would be longer than the snippet it introduces.
                print("    " + " > ".join(shorten(t) for t in trail) + " > here")
            if hit.section:
                print("    § " + " > ".join(hit.section))
            print(f"    {hit.snippet}")
            # Its id (what `read` and `verify` take), and the branch of the
            # map it is under (what `map` takes).
            place = coverage.found.get(hit.brain if not args.sub else "", {}).get(
                hit.slug, ("", "")
            )[0]
            print(
                f"    id: {hit.slug}"
                + (f"  ·  map {place}" if place else "")
                + (f"  <{hit.url}>" if hit.url else "")
                + _from(hit)
                + _private(hit)
            )
        print("\nCoverage:")
        for signal in coverage.signals():
            print(f"  - {signal}")
        return 0

    if args.command == "mcp":
        from brainkit.mcp import serve

        serve(
            brain_dir,
            ws=ws,
            no_subs=args.no_subs,
            public_output=getattr(args, "public_output", False),
        )
        return 0

    if args.command == "verify":
        try:
            checked = verify(brain_dir, args.ref, args.quote)
        except KeyError as e:
            return _fail(args, ValueError(e.args[0]))
        if args.json:
            print(json.dumps(checked, ensure_ascii=False, indent=1))
        elif checked["found"]:
            where = ", ".join(f"L{n}" for n in checked["lines"]) or "found"  # type: ignore[attr-defined]
            print(
                f"verified: {checked['id']} {where}"
                + (f" <{checked['url']}>" if checked["url"] else "")
            )
        else:
            print(f"NOT FOUND in {checked['id']}: do not present this as a quotation")
            if checked.get("said_until"):
                print(
                    "an earlier copy of this page said so (replaced on "
                    f"{checked['said_until']}): the page has changed since"
                )
        return 0 if checked["found"] else 1

    if args.command == "read":
        try:
            record = read_note(
                brain_dir, args.slug, level=args.level, section=args.section
            )
        except KeyError as e:
            return _fail(args, ValueError(e.args[0]))
        if args.json:
            print(json.dumps(record, ensure_ascii=False, indent=1))
            return 0
        crumbs = " > ".join(str(c["title"]) for c in record["breadcrumbs"])  # type: ignore[attr-defined]
        print(f"# {record['title']}")
        if crumbs:
            print(f"(in: {shorten(crumbs)})")
        cite = record["url"] or record["path"]
        print(f"[{record['kind']} · {record['level']} · {cite}]\n")
        print(record["content"])
        return 0

    if args.command == "eval":
        try:
            cases = [case for path in args.cases for case in load_cases(Path(path))]
        except (OSError, ValueError) as e:
            print(f"Error: {e}", file=sys.stderr)
            return 1
        eval_report = evaluate(brain_dir, cases, args.ranker, args.split)
        verdict = None
        if args.compare:
            other = evaluate(brain_dir, cases, args.compare, args.split)
            verdict = compare(eval_report, other, "recall")
        if args.json:
            out: dict[str, object] = {
                "schema": SCHEMA,
                "ranker": args.ranker,
                "split": args.split,
                "summary": eval_report.summary(),
            }
            if verdict is not None:
                out["compare"] = {"against": args.compare, **vars(verdict)}
            print(json.dumps(out, indent=1))
            return 0
        print(render(eval_report))
        if verdict is not None:
            print(
                f"vs {args.compare}: Recall@5 {verdict.delta:+.3f} "
                f"[{verdict.low:+.3f}, {verdict.high:+.3f}] -> {verdict.verdict}"
            )
        for line in misses(eval_report, args.misses) if args.misses else []:
            print(f"  miss {line}")
        return 0

    build_parser().print_help()
    return 0


if __name__ == "__main__":  # pragma: no cover
    raise SystemExit(main())
