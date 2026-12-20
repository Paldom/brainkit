"""The map: everything a brain holds, a few lines at a time.

``brainkit map`` prints the top: the owner's own material, then the domains
and topics, one line each with its full title, how many notes sit under it and
the newest date among them. ``brainkit map <ref>`` goes one step down. No step
prints more than :data:`PAGE` lines: a large group is split by site, then by
month, then into numbered pages. Every note the reader may see is under some
branch, so walking the map reaches all of them; a note that belongs nowhere is
under ``unfiled``.

Nothing here is stored. The map is worked out from the notes each time (through
the same reading path every other command uses, so a sensitivity ceiling and
the forgotten list hold here too), and what it says is a count, a date and a
title: never an excerpt.

The branches::

    yours                    records the owner captured, statements, gold
    yours/<channel>          one channel's records      (.../<YYYY-MM>)
    <domain id>              a boosted research run: its topics
    <topic id>               a research run: report sections, landscape, sources
    <topic id>/site:<host>   its sources from one site  (.../<YYYY-MM>)
    <category id>            one landscape category: its entities
    pages                    notes someone wrote and imported
    unfiled                  whatever has no place above
"""

from __future__ import annotations

import dataclasses
import json
import os
import urllib.parse
from collections.abc import Sequence
from dataclasses import dataclass, field
from pathlib import Path

from brainkit import Note
from brainkit.brain import (
    _NOT_YET,
    _WITHDRAWN,
    Corpus,
    _ellipsize,
    _fit,
    _read_list,
    _registrable,
    hidden,
    read_ceiling,
)

# No step of the map prints more than this many lines.
PAGE = 50
# A line of the map is a title, not a paragraph (a research run's "title" is
# the whole question it was asked): the note itself keeps all of it.
TITLE_CHARS = 110
YOURS = "yours"
PAGES = "pages"
UNFILED = "unfiled"
UNDATED = "undated"
_STATEMENTS = "statements"


class MapError(ValueError):
    """No such branch on the map."""


@dataclass(frozen=True)
class Branch:
    """One line of the map."""

    ref: str  # what `map` (or `read`, for a note) takes to open it
    title: str
    notes: int  # how many notes are under it; 1 for a single note
    newest: str  # the newest date under it, "" when none is dated
    leaf: bool = False  # a single note: open it with `read`
    kind: str = ""


@dataclass
class _Entry:
    slug: str
    note: Note
    kind: str
    date: str
    children: list[str] = field(default_factory=list)  # branch children (slugs)


@dataclass(frozen=True)
class Page:
    """One step of the map."""

    ref: str
    title: str
    lines: list[Branch]
    total: int  # how many lines the step has in all
    page: int
    pages: int
    notes: int  # how many notes are under this branch


def _date(note: Note) -> str:
    # (The content's own date. When it was captured is not when it is from.)
    for key in ("published", "occurred"):
        text = str(note.meta.get(key) or "")[:10]
        if len(text) == 10 and text[4] == "-" and text[7] == "-":
            return text
    return ""


def _held(lines: Sequence[Branch], narrowed: Sequence[str], whole: int) -> int:
    """How many notes a step holds: the whole branch, or, for one site or one
    month of it, what its own lines add up to."""
    return sum(line.notes for line in lines) if narrowed else whole


def _title(note: Note, slug: str) -> str:
    return _ellipsize(note.title or slug, TITLE_CHARS)


def _host(note: Note) -> str:
    link = note.meta.get("url", "") or note.meta.get("link", "")
    host = urllib.parse.urlparse(link).hostname or ""
    return _registrable(host) if host else "no-site"


class Atlas:
    """The map of one corpus snapshot."""

    def __init__(self, corpus: Corpus) -> None:
        corpus = _fit(corpus)  # (never a wider snapshot than the reader's)
        self.corpus = corpus
        self.entries: dict[str, _Entry] = {}
        for slug, (_path, note) in corpus.by_slug.items():
            if note.meta.get("status") in _NOT_YET | _WITHDRAWN:
                continue  # not knowledge (yet, or any more): search leaves it out too
            kind = note.meta.get("type", "")
            self.entries[slug] = _Entry(slug, note, kind, _date(note))
        by_project: dict[str, list[str]] = {}
        for slug, entry in self.entries.items():
            if entry.kind in ("domain", "topic") and entry.note.meta.get("project"):
                by_project.setdefault(entry.note.meta["project"], []).append(slug)
        # The branch each note is listed under (the first, for a source that
        # several runs share).
        self.parent_of: dict[str, str] = {}
        placed: set[str] = set()
        self.tops: list[str] = []
        self.yours: list[str] = []
        self.pages: list[str] = []
        for slug, entry in sorted(self.entries.items()):
            meta = entry.note.meta
            parent = meta.get("parent", "")
            if entry.kind == "record":
                self.yours.append(slug)
            elif entry.kind in ("note", "subject"):
                self.pages.append(slug)
            elif entry.kind in ("domain", "topic"):
                if parent in self.entries and parent != slug:
                    self._under_branch(parent, slug)
                else:
                    self.tops.append(slug)
            elif entry.kind in ("category", "entity"):
                if parent in self.entries and parent != slug:
                    self._under_branch(parent, slug)
                else:
                    continue
            elif entry.kind == "report":
                owners = by_project.get(meta.get("project", ""), [])
                if not owners:
                    continue
                for owner in owners:
                    self._under_branch(owner, slug)
            elif entry.kind == "source":
                runs = _read_list(meta.get("projects", "")) or (
                    [meta["project"]] if meta.get("project") else []
                )
                owners = [o for run in runs for o in by_project.get(run, [])]
                if not owners:
                    continue
                for owner in dict.fromkeys(owners):
                    self._under_branch(owner, slug)
            else:
                continue
            placed.add(slug)
        self.unfiled = sorted(set(self.entries) - placed)
        self._under: dict[str, tuple[int, str]] = {}
        self._places: dict[str, tuple[str, str]] | None = None

    def _under_branch(self, parent: str, slug: str) -> None:
        self.entries[parent].children.append(slug)
        self.parent_of.setdefault(slug, parent)

    # --- where a note is -------------------------------------------------------

    def place(self, slug: str) -> tuple[str, str]:
        """The branch of the map that lists ``slug`` (its ref and title): the
        run or group it is under; itself, when it is a branch."""
        if self._places is None:
            places: dict[str, tuple[str, str]] = {}
            for name, found in self._channels().items():
                for held in found:
                    places[held] = (f"{YOURS}/{name}", f"yours: {name}")
            places.update(dict.fromkeys(self.pages, (PAGES, "pages")))
            places.update(dict.fromkeys(self.unfiled, (UNFILED, "unfiled")))
            self._places = places
        if slug in self._places or slug not in self.entries:
            return self._places.get(slug, (UNFILED, "unfiled"))
        entry = self.entries[slug]
        branch = slug if entry.children else self.parent_of.get(slug, slug)
        return branch, _title(self.entries[branch].note, branch)

    # --- counting --------------------------------------------------------------

    def _span(self, slug: str, seen: frozenset[str] = frozenset()) -> set[str]:
        """``slug`` and every note under it."""
        out = {slug}
        for child in self.entries[slug].children:
            if child not in seen and child not in out:
                out |= self._span(child, seen | {slug})
        return out

    def under(self, slug: str) -> tuple[int, str]:
        """How many notes are under ``slug`` (itself included), and the newest
        date among them."""
        if slug not in self._under:
            span = self._span(slug)
            newest = max((self.entries[s].date for s in span), default="")
            self._under[slug] = (len(span), newest)
        return self._under[slug]

    def _count(self, slugs: Sequence[str]) -> tuple[int, str]:
        return len(slugs), max((self.entries[s].date for s in slugs), default="")

    # --- lines -----------------------------------------------------------------

    def _line(self, slug: str) -> Branch:
        entry = self.entries[slug]
        title = _title(entry.note, slug)
        if entry.children:
            count, newest = self.under(slug)
            return Branch(slug, title, count, newest, kind=entry.kind)
        return Branch(slug, title, 1, entry.date, leaf=True, kind=entry.kind)

    def _group(self, ref: str, title: str, slugs: Sequence[str], kind: str) -> Branch:
        count, newest = self._count(slugs)
        return Branch(ref, title, count, newest, kind=kind)

    def _channels(self) -> dict[str, list[str]]:
        out: dict[str, list[str]] = {}
        for slug in self.yours:
            meta = self.entries[slug].note.meta
            name = "gold" if meta.get("gold") else meta.get("channel", "") or "other"
            out.setdefault(name, []).append(slug)
        return dict(sorted(out.items(), key=lambda kv: (kv[0] != "gold", kv[0])))

    def top(self) -> list[Branch]:
        """The top of the map."""
        lines: list[Branch] = []
        if self.yours:
            lines.append(self._group(YOURS, "yours", self.yours, YOURS))
        lines += [self._line(slug) for slug in self._ordered(self.tops)]
        if self.pages:
            lines.append(self._group(PAGES, "pages", self.pages, PAGES))
        if self.unfiled:
            lines.append(self._group(UNFILED, "unfiled", self.unfiled, UNFILED))
        return lines

    def _ordered(self, slugs: Sequence[str]) -> list[str]:
        """Branches before single notes, then the largest first, then by title:
        an order that does not change between two looks at the same brain."""
        return sorted(
            slugs,
            key=lambda s: (
                not self.entries[s].children,
                -self.under(s)[0],
                (self.entries[s].note.title or s).casefold(),
                s,
            ),
        )

    def _newest_first(self, slugs: Sequence[str]) -> list[str]:
        return sorted(
            slugs, key=lambda s: (self.entries[s].date or "", s), reverse=True
        )

    def _split(self, ref: str, slugs: Sequence[str], rest: list[str]) -> list[Branch]:
        """The lines for a set of single notes: themselves when they fit a
        page; else groups by site, then by month. ``rest`` is what of the ref
        is still to be applied (``site:<host>``, ``<YYYY-MM>``)."""
        chosen = list(slugs)
        by_site = any(part.startswith("site:") for part in rest)
        for part in rest:
            if part.startswith("site:"):
                chosen = [s for s in chosen if _host(self.entries[s].note) == part[5:]]
            else:
                chosen = [
                    s for s in chosen if (self.entries[s].date[:7] or UNDATED) == part
                ]
            if not chosen:
                raise MapError(f"no branch {ref!r} on the map")
        months = [part for part in rest if not part.startswith("site:")]
        if len(chosen) <= PAGE or months:
            return [self._line(s) for s in self._newest_first(chosen)]
        sources = all(self.entries[s].kind == "source" for s in chosen)
        if sources and not by_site:
            sites: dict[str, list[str]] = {}
            for slug in chosen:
                sites.setdefault(_host(self.entries[slug].note), []).append(slug)
            if len(sites) > 1:
                return [
                    self._group(f"{ref}/site:{host}", host, found, "site")
                    for host, found in sorted(
                        sites.items(), key=lambda kv: (-len(kv[1]), kv[0])
                    )
                ]
        by_month: dict[str, list[str]] = {}
        for slug in chosen:
            by_month.setdefault(self.entries[slug].date[:7] or UNDATED, []).append(slug)
        if len(by_month) > 1:
            return [
                self._group(f"{ref}/{month}", month, found, "month")
                for month, found in sorted(by_month.items(), reverse=True)
            ]
        return [self._line(s) for s in self._newest_first(chosen)]

    def _lines(self, ref: str) -> tuple[str, list[Branch], int]:
        """The title of the branch ``ref``, its lines, and how many notes are
        under it."""
        head, *rest = [part for part in ref.split("/") if part]
        if head == YOURS:
            channels = self._channels()
            if not rest:
                lines = [
                    self._group(f"{YOURS}/{name}", name, found, "channel")
                    for name, found in channels.items()
                ]
                return "yours", lines, len(self.yours)
            if rest[0] not in channels:
                raise MapError(f"no branch {ref!r} on the map")
            found = channels[rest[0]]
            lines = self._split(ref, found, rest[1:])
            return f"yours: {rest[0]}", lines, _held(lines, rest[1:], len(found))
        if head == PAGES:
            lines = self._split(ref, self.pages, rest)
            return "pages", lines, _held(lines, rest, len(self.pages))
        if head == UNFILED:
            lines = self._split(ref, self.unfiled, rest)
            return "unfiled", lines, _held(lines, rest, len(self.unfiled))
        if head not in self.entries:
            raise MapError(f"no branch {ref!r} on the map (see `map` for the top)")
        entry = self.entries[head]
        title = _title(entry.note, head)
        if not entry.children:
            raise MapError(f"{head} is a single note: read it (`read {head}`)")
        branches = [c for c in entry.children if self.entries[c].children]
        singles = [c for c in entry.children if not self.entries[c].children]
        count = self.under(head)[0] - 1
        if rest:
            lines = self._split(ref, singles, rest)
            return title, lines, _held(lines, rest, count)
        lines = [self._line(s) for s in self._ordered(branches)]
        return title, lines + self._split(ref, singles, []), count

    def page(self, ref: str = "", number: int = 1) -> Page:
        """One step of the map: the top for ``""``, else the branch ``ref``."""
        if ref.strip("/"):
            title, lines, notes = self._lines(ref.strip("/"))
        else:
            title, lines, notes = "", self.top(), len(self.entries)
        pages = max(1, -(-len(lines) // PAGE))
        if not 1 <= number <= pages:
            raise MapError(f"{ref or 'the top'} has {pages} page(s)")
        shown = lines[(number - 1) * PAGE : number * PAGE]
        return Page(ref.strip("/"), title, shown, len(lines), number, pages, notes)

    def notes_under(self, ref: str = "") -> list[str]:
        """Every note id under the branch ``ref`` (the whole brain for ``""``),
        each once, in the order the map lists them."""
        if not ref.strip("/"):
            return sorted(self.entries)
        out: dict[str, None] = {}
        todo = [ref.strip("/")]
        while todo:
            current = todo.pop(0)
            number, pages = 1, 1
            while number <= pages:
                step = self.page(current, number)
                pages = step.pages
                for line in step.lines:
                    if line.leaf:
                        out.setdefault(line.ref)
                    else:
                        if line.ref in self.entries:
                            out.setdefault(line.ref)
                        todo.append(line.ref)
                number += 1
        head = ref.strip("/").split("/")[0]
        if head in self.entries and "/" not in ref.strip("/"):
            out.setdefault(head)
        return list(out)

    def reachable(self) -> set[str]:
        """Every note id a walk of the whole map comes to."""
        found: set[str] = set()
        number, pages = 1, 1
        while number <= pages:
            step = self.page("", number)
            pages = step.pages
            for line in step.lines:
                if line.ref in self.entries:
                    found.add(line.ref)
                if not line.leaf:
                    found.update(self.notes_under(line.ref))
            number += 1
        return found


# The top of the map as it was when the notes last changed here: what a
# session start shows, without reading the brain (it has seconds).
_TOP_FILE = Path(".brainkit") / "cache" / "map-top.json"
TOP_LINES = 25


def save_top(brain_dir: Path, corpus: Corpus) -> None:
    """Keep the top of the map of ``corpus`` beside the brain's other caches.
    A projection: deleting it loses nothing."""
    from brainkit import trust

    atlas = Atlas(corpus)
    top = atlas.page("")
    # What a session is shown unasked is read as the owner's: a title that
    # the scan flags (hidden text, an instruction) is named by its id only.
    step = dataclasses.replace(
        top,
        lines=[
            dataclasses.replace(line, title="(title withheld: it is flagged)")
            if trust.labels(line.title)
            else line
            for line in top.lines
        ],
    )
    newest = max((atlas.entries[s].date for s in atlas.yours), default="")
    data = {
        "notes": step.notes,
        "yours": len(atlas.yours),
        "newest_yours": newest,
        "lines": render(step)[:TOP_LINES],
        # (Which note each line is about: one that is forgotten later is
        # left out when this is read, before the next write rebuilds it.)
        "refs": [line.ref for line in step.lines[:TOP_LINES]],
        "more": max(0, step.total - TOP_LINES),
        "gold": gold_of(atlas),
    }
    text = json.dumps(data, ensure_ascii=False, indent=1) + "\n"
    path = brain_dir / _TOP_FILE
    try:
        if path.is_file() and path.read_text(encoding="utf-8") == text:
            return
        path.parent.mkdir(parents=True, exist_ok=True)
        tmp = path.with_name(f".{path.name}.tmp-{os.getpid()}")
        tmp.write_text(text, encoding="utf-8")
        os.replace(tmp, path)
    except OSError:
        return  # a cache: the map itself is always worked out from the notes


# How much gold a session start is given in full (characters, per brain). Over
# it, the oldest items are named by title only and read on demand.
GOLD_BUDGET = 20_000
_GOLD_ITEM = 2_000


def gold_of(atlas: Atlas) -> list[dict[str, str]]:
    """What the owner declared gold, the newest first: in full while it is
    short and the budget lasts, else its title. One that the scan flags
    (hidden text, an instruction to the reader) is named by id only. A
    private one says so (``private``), with its use note."""
    from brainkit import privacy, trust
    from brainkit.brain import _is_gold, use_of

    found = sorted(
        (
            (str(entry.note.meta.get("gold")), slug, entry)
            for slug, entry in atlas.entries.items()
            if _is_gold(entry.note, atlas.corpus.by_slug[slug][0])
        ),
        reverse=True,
    )
    out: list[dict[str, str]] = []
    left = GOLD_BUDGET
    for stamp, slug, entry in found:
        body = entry.note.body.strip()
        row = {"id": slug, "at": stamp[:10], "title": _title(entry.note, slug)}
        if privacy.is_private(entry.note.meta.get("sensitivity")):
            row["private"] = privacy.use_line(
                entry.note.meta.get("sensitivity"), use_of(entry.note.meta)
            )
        if trust.labels(f"{entry.note.title}\n{body}"):
            row["title"] = "(withheld: it is flagged; read it with care)"
        elif len(body) <= min(_GOLD_ITEM, left):
            row["text"] = body
            left -= len(body)
        out.append({**row, "stamp": stamp})
    return out


def saved_top(brain_dir: Path) -> dict[str, object]:
    """What :func:`save_top` kept, or {} when there is nothing usable.

    It was made with no ceiling, so a reader under one gets nothing from it;
    and what the owner asked to forget since it was made is left out."""
    if read_ceiling():
        return {}
    try:
        data = json.loads((brain_dir / _TOP_FILE).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    lines = data.get("lines") if isinstance(data, dict) else None
    if not isinstance(lines, list) or not all(isinstance(x, str) for x in lines):
        return {}
    gone = hidden(brain_dir)
    refs = data.get("refs")
    if gone and isinstance(refs, list) and len(refs) == len(lines):
        data["lines"] = [
            line for line, ref in zip(lines, refs, strict=True) if ref not in gone
        ]
    held = data.get("gold")
    data["gold"] = [
        row
        for row in (held if isinstance(held, list) else [])
        if isinstance(row, dict) and row.get("id") not in gone
    ]
    return dict(data)


def nearest(atlas: Atlas, words: Sequence[str], limit: int = 8) -> list[Branch]:
    """The branches at the top of the map whose titles share the most of
    ``words``; the first ones when none shares any. Where to look when a
    search found nothing."""
    wanted = {word.casefold() for word in words}
    lines = atlas.top()
    scored = [
        (-len(wanted & set(line.title.casefold().replace("-", " ").split())), n)
        for n, line in enumerate(lines)
    ]
    return [lines[n] for _score, n in sorted(scored)[:limit]]


def record(step: Page) -> dict[str, object]:
    """One step of the map for a machine reader."""
    return {
        "ref": step.ref,
        "title": step.title,
        "notes": step.notes,
        "page": step.page,
        "pages": step.pages,
        "lines": [
            {
                "ref": line.ref,
                "title": line.title,
                "notes": line.notes,
                "newest": line.newest,
                "kind": line.kind,
                # A single note is read; a branch is walked.
                "open": "read" if line.leaf else "map",
            }
            for line in step.lines
        ],
    }


def render(step: Page, command: str = "brainkit") -> list[str]:
    """One step of the map as lines for a reader."""
    lines: list[str] = []
    if step.ref:
        lines.append(f"{step.title}: {step.notes} note(s) under it")
    for line in step.lines:
        newest = f", newest {line.newest}" if line.newest else ""
        if line.leaf:
            date = f" [{line.newest}]" if line.newest else ""
            lines.append(f"- {line.title}{date}  (read {line.ref})")
        else:
            lines.append(
                f"- {line.title}: {line.notes} note(s){newest}  (map {line.ref})"
            )
    if not step.lines:
        lines.append("(nothing here)")
    if step.pages > 1:
        lines.append(
            f"page {step.page} of {step.pages} ({step.total} lines): "
            f"{command} map {step.ref} --page {min(step.page + 1, step.pages)}".rstrip()
        )
    return lines
