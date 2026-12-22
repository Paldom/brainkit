"""The text of the owner's work list, and how two edits of it come together.

The list is a markdown file a person types in: a heading is a thread, whatever
stands under it belongs to the thread, ``next:`` is its next step, ``- [ ]`` a
line to tick. Nothing else is required of it, and nothing in it is reworded.

An edit is kept as *hunks*: which lines went, which came, and what stood around
them. A hunk made against the very text it is applied to gives back exactly
what was typed. Applied to a text that changed meanwhile (somebody typed on
another machine, an agent added a line) it finds its place by its section and
its lines, and it never drops anything: where both sides changed one line, both
lines stay, and the later one says where it was typed.

Pure functions over lists of lines: no files, no clock.
"""

from __future__ import annotations

import difflib
import hashlib
import re
from collections.abc import Iterable, Iterator, Sequence
from dataclasses import dataclass, field

INBOX = "inbox"
_HEADING = re.compile(r"^(#{1,2})[ \t]+(.*?)(?:[ \t]+#+)?[ \t]*$")
_NEXT = re.compile(r"^[ \t]*(?:[-*][ \t]+)?next:[ \t]*(.*?)[ \t]*$", re.IGNORECASE)
_TARGET = re.compile(r"^[ \t]*(?:[-*][ \t]+)?target:[ \t]*(\S+)[ \t]*$", re.IGNORECASE)
_BOX = re.compile(r"^([ \t]*[-*+][ \t]+\[)([ xX])(\][ \t]+)(.*?)[ \t]*$")
# Lines before a change that are kept with it, to find its place again.
_CONTEXT = 3


def key(title: str) -> str:
    """A heading as it is compared: case and spacing do not make two threads."""
    return " ".join(title.split()).casefold()


def digest(lines: Sequence[str]) -> str:
    return hashlib.sha256("\n".join(lines).encode("utf-8")).hexdigest()[:16]


def split(text: str) -> list[str]:
    """The lines of a file, whatever editor saved it."""
    return text.replace("\r\n", "\n").replace("\r", "\n").rstrip("\n").split("\n")


def join(lines: Sequence[str]) -> str:
    return "\n".join(lines).rstrip("\n") + "\n"


def heading(line: str) -> str:
    """The title a line opens a section with, or ``""``."""
    found = _HEADING.match(line)
    return found.group(2) if found else ""


def next_of(line: str) -> str | None:
    found = _NEXT.match(line)
    return found.group(1) if found else None


def box(line: str) -> tuple[bool, str] | None:
    """Whether a checkbox line is ticked, and its words."""
    found = _BOX.match(line)
    return (found.group(2) != " ", found.group(4)) if found else None


@dataclass(frozen=True)
class Section:
    """A heading and what stands under it: ``lines[start:end]``. The text
    before the first heading is a section with no title."""

    title: str
    start: int
    end: int


def sections(lines: Sequence[str]) -> list[Section]:
    """The sections in order. The title of the file (``# Work``, or a first line
    written as ``# ...``) is not a thread, also when one was typed above it."""
    first = next((i for i, line in enumerate(lines) if line.strip()), 0)
    marks: list[tuple[str, int]] = [("", 0)]
    for i, line in enumerate(lines):
        title = heading(line)
        if title:
            own = line.startswith("# ") and (i == first or key(title) == "work")
            marks.append(("" if own else title, i))
    ends = [start for _title, start in marks[1:]] + [len(lines)]
    return [
        Section(title, start, end)
        for (title, start), end in zip(marks, ends, strict=True)
    ]


def preamble(lines: Sequence[str]) -> Section:
    """What stands under the title of the file, before the threads."""
    return [s for s in sections(lines) if not s.title][-1]


def section(lines: Sequence[str], title: str) -> Section | None:
    if not title:
        return preamble(lines)
    wanted = key(title)
    return next((s for s in sections(lines) if key(s.title) == wanted), None)


def body(lines: Sequence[str], title: str) -> list[str]:
    """What stands under a heading (all of them, when it is there twice)."""
    wanted = key(title)
    return [
        line
        for s in sections(lines)
        if s.title and key(s.title) == wanted
        for line in lines[s.start + 1 : s.end]
    ]


def titles(lines: Sequence[str]) -> list[str]:
    """The headings that are threads, in order, each once."""
    found: dict[str, str] = {}
    for s in sections(lines):
        if s.title and key(s.title) != INBOX:
            found.setdefault(key(s.title), s.title)
    return list(found.values())


def field_of(lines: Iterable[str], name: str) -> str:
    """The value of the first ``next:`` or ``target:`` line."""
    pattern = _NEXT if name == "next" else _TARGET
    for line in lines:
        found = pattern.match(line)
        if found:
            return found.group(1)
    return ""


def _content_end(lines: Sequence[str], s: Section) -> int:
    """Where a section's text stops, before the blank lines that follow it."""
    end = s.end
    while end > s.start + 1 and not lines[end - 1].strip():
        end -= 1
    return max(end, min(s.start + bool(s.title), len(lines)))


def add(lines: Sequence[str], title: str, new: Sequence[str]) -> list[str]:
    """``new`` at the end of a section, which is made when it is not there (a
    thread before the inbox, the inbox last)."""
    out = list(lines)
    s = section(out, title)
    if s is None:
        inbox = section(out, INBOX)
        at = len(out) if inbox is None or key(title) == INBOX else inbox.start
        while at and not out[at - 1].strip():
            at -= 1
        rest = out[at:]
        while rest and not rest[0].strip():
            rest.pop(0)
        block = ([""] if at else []) + [f"## {title}", *new] + ([""] if rest else [])
        return [*out[:at], *block, *rest]
    at = _content_end(out, s)
    return [*out[:at], *new, *out[at:]]


def remove(lines: Sequence[str], title: str) -> tuple[list[str], list[str]]:
    """The text without a section, and what stood under its heading."""
    gone = body(lines, title)
    wanted = key(title)
    out: list[str] = []
    for s in sections(lines):
        if not s.title or key(s.title) != wanted:
            out += lines[s.start : s.end]
    return out, _trim(gone)


def joined(lines: Sequence[str]) -> list[str]:
    """The text with each heading once: two sections with one heading are one
    thread, and what stood under the second goes under the first."""
    out = list(lines)
    heads = [key(s.title) for s in sections(out) if s.title]
    for name in {name for name in heads if heads.count(name) > 1}:
        first, *others = [s for s in sections(out) if key(s.title) == name]
        rows = [x for s in others for x in _trim(out[s.start + 1 : s.end])]
        for s in reversed(others):
            del out[s.start : s.end]
        out = add(out, first.title, rows)
    return out


def _trim(lines: Sequence[str]) -> list[str]:
    out = list(lines)
    while out and not out[-1].strip():
        out.pop()
    while out and not out[0].strip():
        out.pop(0)
    return out


def _under(lines: Sequence[str], title: str) -> Iterator[int]:
    """The lines under a heading, by number (it may stand there twice)."""
    wanted = key(title)
    for s in sections(lines):
        if s.title and key(s.title) == wanted:
            yield from range(s.start + 1, s.end)


def set_next(lines: Sequence[str], title: str, text: str) -> list[str]:
    """The section with this one next step, where the old one stood (directly
    under the heading, and its ``target:``, when there was none)."""
    s = section(lines, title)
    if s is None:
        return add(lines, title, [f"next: {text}"])
    out = list(lines)
    old = [i for i in _under(out, title) if next_of(out[i]) is not None]
    if not old:
        at = s.start + 1
        if at < s.end and _TARGET.match(out[at]):
            at += 1
        return [*out[:at], f"next: {text}", *out[at:]]
    out[old[0]] = f"next: {text}"
    for i in reversed(old[1:]):
        del out[i]
    return out


def tick(lines: Sequence[str], title: str, words: str) -> list[str] | None:
    """The text with that open line ticked; None when there is none."""
    out = list(lines)
    for i in _under(out, title):
        if box(out[i]) == (False, words):
            out[i] = _BOX.sub(r"\1x\3\4", out[i])
            return out
    return None


def retitle(lines: Sequence[str], old: str, new: str) -> list[str]:
    wanted = key(old)
    out = list(lines)
    for s in sections(lines):
        if s.title and key(s.title) == wanted:
            level = _HEADING.match(out[s.start])
            assert level is not None
            out[s.start] = f"{level.group(1)} {new}"
    return out


# --- edits ------------------------------------------------------------------


@dataclass(frozen=True)
class Hunk:
    """One place an edit changed."""

    at: int  # the line it starts at, in the text it was made against
    section: str  # the heading it stands under there
    before: tuple[str, ...]  # what stood just before it, within the section
    old: tuple[str, ...]
    new: tuple[str, ...]

    def to_json(self) -> dict[str, object]:
        return {
            "at": self.at,
            "section": self.section,
            "before": list(self.before),
            "old": list(self.old),
            "new": list(self.new),
        }


def hunk_from(row: object) -> Hunk:
    """A hunk as it was written to a log. Raises ValueError for anything else."""
    if not isinstance(row, dict):
        raise ValueError("not a hunk")
    at, title = row.get("at"), row.get("section")
    parts = [row.get(name) for name in ("before", "old", "new")]
    if not isinstance(at, int) or not isinstance(title, str):
        raise ValueError("not a hunk")
    rows: list[tuple[str, ...]] = []
    for part in parts:
        if not isinstance(part, list) or not all(isinstance(x, str) for x in part):
            raise ValueError("not a hunk")
        rows.append(tuple(part))
    return Hunk(at, title, *rows)


def diff(old: Sequence[str], new: Sequence[str]) -> list[Hunk]:
    """What an edit changed, in the order of the text it was made against."""
    spans = sections(old)
    hunks: list[Hunk] = []
    matcher = difflib.SequenceMatcher(None, old, new, autojunk=False)
    for tag, i1, i2, j1, j2 in matcher.get_opcodes():
        if tag == "equal":
            continue
        # The section it stands in: for lines typed at the very end of one (or
        # in the place of the next heading), that one, not the next.
        home = [s for s in spans if s.start < i1 or s.start == 0][-1]
        near = [x for x in old[home.start + bool(home.title) : i1] if x.strip()]
        hunks.append(
            Hunk(
                at=i1,
                section=home.title,
                before=tuple(near[-_CONTEXT:]),
                old=tuple(old[i1:i2]),
                new=tuple(new[j1:j2]),
            )
        )
    return hunks


@dataclass
class Merged:
    """The text after an edit, and what could not simply be put in its place."""

    lines: list[str]
    exact: bool = True  # the edit was made against this very text
    # A next step typed while somebody else changed it: (section, typed text).
    nexts: list[tuple[str, str]] = field(default_factory=list)
    # Lines for a section that is not in the text any more.
    homeless: list[tuple[str, list[str]]] = field(default_factory=list)


def merge(
    lines: Sequence[str], base: str, hunks: Sequence[Hunk], where: str = ""
) -> Merged:
    """``hunks`` applied to ``lines``. ``base`` is the digest of the text they
    were made against; ``where`` marks a line that stands beside another
    version of itself (``laptop, 12-17``)."""
    if digest(lines) == base:
        out = list(lines)
        for hunk in reversed(hunks):
            out[hunk.at : hunk.at + len(hunk.old)] = hunk.new
        return Merged(out)
    done = Merged(list(lines), exact=False)
    parts = [(h, _blocks(h.old, h.at), _blocks(h.new, h.at)) for h in hunks]
    _unmove(parts, lines)
    # First what changed inside the sections, under the names they had.
    for hunk, old, new in parts:
        _lines(done, hunk.section, hunk.before, old[0][1], new[0][1], where)
    went: dict[str, tuple[str, list[str]]] = {}
    came: dict[str, tuple[str, list[str]]] = {}
    for _hunk, old, new in parts:
        for title, rows in old[1:]:
            went.setdefault(key(title), (title, []))[1].extend(rows)
        for title, rows in new[1:]:
            came.setdefault(key(title), (title, []))[1].extend(rows)
    # A section that went in one place and came back in another was moved: its
    # lines are compared, its place is not worth an argument.
    for name in [name for name in went if name in came]:
        title, rows = came.pop(name)
        _lines(done, title, (), went.pop(name)[1], rows, where)
    for _hunk, old, new in parts:
        gone = [title for title, _rows in old[1:] if key(title) in went]
        fresh = [title for title, _rows in new[1:] if key(title) in came]
        if len(gone) == len(fresh) == 1 and section(done.lines, gone[0]):
            # One heading for another: the section stays where it is, renamed.
            (before, was), (after, now) = (
                went.pop(key(gone[0])),
                came.pop(key(fresh[0])),
            )
            done.lines = retitle(done.lines, before, after)
            _lines(done, after, (), was, now, where)
    for title, rows in went.values():
        _drop(done, title, rows)
    for title, rows in came.values():
        if section(done.lines, title):
            _lines(done, title, (), (), rows, where)
        else:
            done.lines = add(done.lines, title, _trim(rows))
    return done


_Block = tuple[str, list[str]]


def _unmove(
    parts: Sequence[tuple[Hunk, list[_Block], list[_Block]]], lines: Sequence[str]
) -> None:
    """A line that went from one place of a section to another is left where it
    is: which of the two places it has is not worth losing it for. (One that
    somebody else deleted comes back in its new place: it was still wanted.)"""
    for hunk, old, _new in parts:
        s = section(lines, hunk.section)
        inside = lines[s.start : s.end] if s is not None else []
        for other, _old, new in parts:
            if other is hunk or key(other.section) != key(hunk.section):
                continue
            for line in [x for x in old[0][1] if x.strip()]:
                # (As often as it stands in both.)
                if line in new[0][1] and line in inside:
                    old[0][1].remove(line)
                    new[0][1].remove(line)


def heading_in(line: str, at: int) -> str | None:
    """The heading that ``line`` is at line ``at`` of a text: the ``# `` title
    of the whole list, at its top, is none (as in :func:`sections`)."""
    return None if at == 0 and line.lstrip().startswith("# ") else heading(line)


def _blocks(lines: Sequence[str], at: int) -> list[_Block]:
    """Lines cut at their headings: what belongs to the section around them
    first (title ``""``), then each section they bring. ``at`` is where in the
    text they start."""
    out: list[tuple[str, list[str]]] = [("", [])]
    for i, line in enumerate(lines, at):
        title = heading_in(line, i)
        if title:
            out.append((title, []))
        else:
            out[-1][1].append(line)
    return out


def _drop(done: Merged, title: str, rows: Sequence[str]) -> None:
    """A section that was deleted. What somebody else wrote into it since stays,
    under its heading: it was not seen when the section was taken out."""
    s = section(done.lines, title)
    if s is None:
        return
    seen = {line.strip() for line in rows}
    inside = done.lines[s.start + 1 : s.end]
    unseen = [x for x in inside if x.strip() and x.strip() not in seen]
    kept = [done.lines[s.start], *unseen, ""] if unseen else []
    done.lines[s.start : s.end] = kept


def _lines(
    done: Merged,
    title: str,
    before: Sequence[str],
    old: Sequence[str],
    new: Sequence[str],
    where: str,
) -> None:
    """Replace ``old`` by ``new`` within one section."""
    if not any(x.strip() for x in (*old, *new)):
        return  # only blank lines: not worth a guess
    lines = done.lines
    found = section(lines, title)
    if found is None:
        rows = [x for x in new if x.strip()]
        if rows:
            done.homeless.append((title, rows))
        return
    start = found.start + bool(found.title)
    inside = list(lines[start : found.end])
    # Where the edit was made: after the last of the lines that stood before it.
    anchor = 0
    for line in before:
        if line in inside[anchor:]:
            anchor = inside.index(line, anchor) + 1
    missing: list[str] = []
    at = -1
    for line in old:
        if not line.strip():
            continue
        if line in inside:
            # (The same words can stand there twice: the one that was meant.)
            spot = inside.index(line, anchor if line in inside[anchor:] else 0)
            del inside[spot]
            at = spot if at < 0 else min(at, spot)
        else:
            missing.append(line)
    typed = [next_of(x) for x in new if next_of(x) is not None]
    if (
        typed
        and key(title) not in ("", INBOX)
        and any(next_of(x) is not None for x in (*missing, *inside))
    ):
        # Somebody else wrote another next step: which one counts is decided
        # by who and when, not by where the line stands.
        done.nexts += [(title, str(step)) for step in typed]
        new = [x for x in new if next_of(x) is None]
    if at < 0:
        at = anchor or len(_trim_end(inside))
    fresh: list[str] = []
    beside = [x for x in missing if next_of(x) is None]
    # What both sides typed in one place, or instead of one line, is one line.
    near = inside[at : at + len(new)]
    for line in new:
        if not line.strip():
            if fresh:
                fresh.append(line)
        elif line in near or (line in inside and _like(line, missing)):
            continue
        elif beside and where and _like(line, beside):
            fresh.append(f"{line.rstrip()}  ({where})")
        else:
            fresh.append(line)
    inside[at:at] = _trim(fresh)
    done.lines = [*lines[:start], *inside, *lines[found.end :]]


def _trim_end(lines: Sequence[str]) -> list[str]:
    out = list(lines)
    while out and not out[-1].strip():
        out.pop()
    return out


def _like(line: str, others: Sequence[str]) -> bool:
    """Whether a line is another version of one that is not there any more."""
    return bool(difflib.get_close_matches(line, others, n=1, cutoff=0.5))
