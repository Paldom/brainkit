"""Privacy: is a new item public or private, and what may be used from it.

Two levels, and everything is public unless something says otherwise. The first
of these that applies decides:

1. the owner said so (``--private``, ``--public``);
2. it came through a private channel: agent sessions, chat, mail, a source an
   agent pulls through a connector (unless that source is marked public);
3. it sits in ``drop/private/``, under a path the owner marked private, or in a
   watched folder marked private (one not asked about yet counts as private);
4. it names a term on the owner's private list (a client's name, say);
5. the brain as a whole is private (``[intake] sensitivity``);
6. a guess: the text marks itself ("confidential", "under NDA", "internal
   only", "bizalmas"). The item is kept private and the owner is asked;
7. none of these: public.

A private item may carry a *use note*: what may be used from it, in the owner's
words ("the numbers; never name the client"). The note guides the agent that
reads the item. It opens no gate: a private item stays out of every public
audience's reads and out of every public push, note or no note.

What already has a label keeps it. The words older versions wrote
(``client``, ``internal``, ``restricted``) are private, each still as far up
the old scale as it was, so an old profile's audiences and sub-brain caps mean
what they meant. Nothing stored is rewritten.

The lists grow from the owner's answers::

    [privacy]
    terms = ["Acme Corp"]
    paths = ["~/Documents/Acme"]
    channels = ["standup"]  # more channels that are private as such
"""

from __future__ import annotations

import html
import json
import re
import unicodedata
from collections.abc import Mapping
from dataclasses import dataclass
from pathlib import Path

from brainkit import workspace
from brainkit.workspace import Workspace

PUBLIC = "public"
PRIVATE = "private"
# What older versions wrote, least to most private: all of them are private.
LEGACY = ("client", "internal", "restricted")
# What the owner and the agent say and see.
LEVELS = (PUBLIC, PRIVATE)
# Channels whose items are private as such: what was said to an agent, or
# between people.
PRIVATE_CHANNELS = frozenset(
    {
        "sessions",
        "statements",
        "threads",
        "slack",
        "email",
        "mail",
        "gmail",
        "outlook",
        "teams",
        "dm",
        "messages",
        "tickets",
    }
)
# The label an older setup wrote into every profile. It is honoured (the brain
# stays private as a whole), and the owner is asked once whether to keep it.
OLD_SETUP_DEFAULT = "restricted"

# A text that marks itself. Each is a phrase people write ON a document, not a
# word a document may be about ("confidential computing" is not one).
# The work list and its overview say what they are, wherever a copy ends up.
_WORK = re.compile(r"<!-- brainkit (?:list|overview)\b")
_MARKERS = (
    _WORK,
    re.compile(r"\bCONFIDENTIAL\b"),
    re.compile(
        r"\b(?:strictly|highly|private and|company|commercial in) confidential\b", re.I
    ),
    re.compile(
        r"\bconfidential (?:information|document|draft|material|and proprietary)\b",
        re.I,
    ),
    re.compile(r"\b(?:under|subject to|covered by)(?: an?| the)? NDA\b", re.I),
    re.compile(r"\bnon-?disclosure agreement\b", re.I),
    re.compile(r"\b(?:for )?internal(?: use)? only\b", re.I),
    re.compile(r"\bfor internal use\b", re.I),
    re.compile(r"\bdo not (?:distribute|share|forward|circulate)\b", re.I),
    re.compile(r"\bnot for (?:distribution|publication|release)\b", re.I),
    re.compile(r"\btrade secrets?\b", re.I),
    re.compile(r"\bunder embargo\b|\bembargoed until\b", re.I),
    # Hungarian
    re.compile(r"\bbizalmas\b", re.I),
    re.compile(r"\bszigorúan titkos\b|\büzleti titok\b", re.I),
    re.compile(r"\bbelső használatra\b|\bnem nyilvános\b", re.I),
    re.compile(r"\btitoktartási\b", re.I),
)


@dataclass(frozen=True)
class Decision:
    """How private a new item is, and why."""

    level: str  # the label to store
    reason: str = ""  # why, in words ("" for the default)
    guess: bool = False  # a guess: the owner is asked
    use: str = ""  # a use note that comes with the item's source
    found: str = ""  # the term or the words that decided it

    @property
    def private(self) -> bool:
        return self.level != PUBLIC


def is_private(level: object) -> bool:
    """Whether a stored label means private. No label is public (research from
    the web carried none); a word brainkit does not know is private."""
    text = str(level or "").strip().casefold()
    return bool(text) and text != PUBLIC


def shown(level: object) -> str:
    """A stored label as one of the two words a person reads."""
    return PRIVATE if is_private(level) else PUBLIC


def use_line(level: object, use: str) -> str:
    """What a hit says about a private note ("" for a public one): the use
    note, or the careful default when it has none."""
    if not is_private(level):
        return ""
    if use.strip():
        return f"private · use: {' '.join(use.split())}"
    return "private · no note: do not quote or reuse; ask first"


def _words(text: str) -> str:
    """``text`` as its letters and digits, space-separated and padded: one
    phrase is then found inside another whatever joins the words."""
    # (Composed: "u" and a combining diaeresis are the one letter a reader sees.)
    text = unicodedata.normalize("NFC", text)
    return " " + " ".join(re.findall(r"[^\W_]+", text.casefold())) + " "


def _strings(ws: Workspace, key: str) -> list[str]:
    return [item for item in ws.strings("privacy", key) if item.strip()]


def terms(ws: Workspace) -> list[str]:
    """The owner's private list: names and words that make an item private."""
    return _strings(ws, "terms")


def paths(ws: Workspace) -> list[Path]:
    """Folders (and files) the owner marked private, on this machine: the
    ones on the list, the private folders of the drop folder, and every
    watched folder that is not marked public (a file captured from there by
    hand is as private as one the watcher takes)."""
    marked = listed_paths(ws)
    marked += [
        ws.root / workspace.DROP_DIRNAME / level
        for level in (PRIVATE, "restricted", "internal", "client")
    ]
    for entry in ws.table("watch").values():
        if not isinstance(entry, Mapping):
            continue
        where = entry.get("path")
        if isinstance(where, str) and where and source_rule(entry)[0] != PUBLIC:
            marked.append(ws.place(where))
    return marked


def listed_paths(ws: Workspace) -> list[Path]:
    """The folders the owner put on the private list (``[privacy] paths``)."""
    return [ws.place(item) for item in _strings(ws, "paths")]


def brain_default(ws: Workspace) -> str:
    """The label everything new takes in a brain that is private as a whole,
    or "" in one where new material is public unless something says otherwise."""
    level = ws.text("intake", "sensitivity").strip().casefold()
    return "" if level in ("", PUBLIC) else level


_TAGS = re.compile(r"<[^>]{0,200}>")
_ESCAPED = re.compile(r"\\u([0-9a-fA-F]{4})")
_BREAKS = re.compile(r"\\[nrtbf/\"]")


def readable(text: str) -> str:
    """``text`` as it is, and again as a reader of the note will see it: with
    markup taken out and character references spelled out. A term that markup
    splits (``Project <b>Heron</b>``, ``H&#101;ron``) reads whole there."""
    plain = html.unescape(_TAGS.sub("", text))
    spaced = html.unescape(_TAGS.sub(" ", text))

    # (And as JSON holds it: a letter it does not write out, "M\u00fcller",
    # and a line break written as two characters, which would otherwise glue
    # the "n" to the next word. What parses as JSON is read as its strings,
    # which is what the note will say; what does not is unspelled by rule.)
    def letters(said: str) -> str:
        return _ESCAPED.sub(lambda found: chr(int(found.group(1), 16)), said)

    # (Each reading is one more chance to find a term, never one fewer: with
    # the escapes for line breaks taken out, and with them left alone, since
    # `\\f` may be a backslash and an "f".)
    spelled = f"{letters(text)}\n{letters(_BREAKS.sub(' ', text))}"
    try:
        held = " ".join(_strings_in(json.loads(text)))
    except (ValueError, RecursionError):
        held = ""
    return f"{text}\n{plain}\n{spaced}\n{spelled}\n{held}"


def _strings_in(value: object) -> list[str]:
    """Everything a parsed JSON value says, in order: keys, strings, numbers."""
    if isinstance(value, str):
        return [value]
    if isinstance(value, dict):
        return [s for k, v in value.items() for s in (str(k), *_strings_in(v))]
    if isinstance(value, list):
        return [s for item in value for s in _strings_in(item)]
    # (A number is part of what it says too: "Müller 2026".)
    return [] if value is None or isinstance(value, bool) else [str(value)]


def marker(text: str) -> str:
    """The words with which ``text`` marks itself private, or ""."""
    for pattern in _MARKERS:
        found = pattern.search(text)
        if found:
            return " ".join(found.group().split())
    return ""


def named_term(ws: Workspace, *texts: str) -> str:
    """The first term of the owner's private list that any of ``texts`` names."""
    # (In every reading of it: markup, character references and escapes
    # split a term for the eye of a program, not for a reader's.)
    spoken = [_words(readable(text)) for text in texts if text]
    for term in terms(ws):
        wanted = _words(term)
        if wanted.strip() and any(wanted in said for said in spoken):
            return term
    return ""


def under_private_path(ws: Workspace, path: Path | None) -> str:
    """The private folder ``path`` is in, or ""."""
    if path is None:
        return ""
    try:
        where = path.expanduser().resolve()
    except OSError:
        return ""
    for marked in paths(ws):
        try:
            base = marked.expanduser().resolve()
        except OSError:
            continue
        if where == base or where.is_relative_to(base):
            return str(marked)
    return ""


def private_channels(ws: Workspace) -> set[str]:
    """The channels whose items are private: brainkit's own, and the owner's."""
    return {*PRIVATE_CHANNELS, *_strings(ws, "channels")}


def brainkits_own(path: Path) -> bool:
    """Whether ``path`` is one of the files brainkit keeps for itself in a
    workspace: logs, sessions, originals, records. What is private in a brain
    is in there in plain text."""
    try:
        where = path.expanduser().resolve()
    except OSError:
        return False
    root = workspace.find_root(where.parent)
    if root is None:
        return False
    inside = where.relative_to(root.resolve())
    if inside.as_posix() in workspace.untracked_files(root):
        return True
    top, *below = inside.parts
    if top in workspace.UNTRACKED:
        return top != workspace.DROP_DIRNAME
    return "/".join(below[:2]) in workspace.UNTRACKED_IN_BUNDLE


def source_rule(entry: Mapping[str, object] | None) -> tuple[str, str]:
    """What a source's own table says about everything that comes from it:
    (``"public"``, ``"private"`` or ``""`` for not said yet, its use note). An
    older table's ``sensitivity`` counts as its answer."""
    if not isinstance(entry, Mapping):
        return "", ""
    said = str(entry.get("privacy") or entry.get("sensitivity") or "").strip()
    use = entry.get("use")
    return said.casefold(), " ".join(use.split()) if isinstance(use, str) else ""


def decide(
    ws: Workspace,
    *,
    said: str = "",
    channel: str = "",
    path: Path | None = None,
    name: str = "",
    text: str = "",
    source: Mapping[str, object] | None = None,
    connector: bool = False,
) -> Decision:
    """How private a new item is. ``said`` is the owner's own word for it;
    ``source`` the table of the watched folder or connector source it came
    from; ``connector`` says an agent pulled it through a connector."""
    if said:
        level = said.strip().casefold()
        return Decision(level, "you said so")
    asked, use = source_rule(source)
    whole = brain_default(ws)
    private = whole or PRIVATE
    if _WORK.search(text):
        return Decision(private, "it is a copy of the work list or its overview")
    if path is not None and brainkits_own(path):
        return Decision(private, "it is a file of brainkit's own, not a document")
    kept_private = private_channels(ws)
    told_public = source is not None and asked == PUBLIC
    if (channel in kept_private and not told_public) or (connector and asked != PUBLIC):
        why = (
            "it came through a connector" if connector else f"it came through {channel}"
        )
        return Decision(asked if is_private(asked) else private, why, use=use)
    if source is not None and asked != PUBLIC:
        if asked:
            return Decision(asked, "its source is marked private", use=use)
        return Decision(private, "its source has not been asked about yet")
    marked = under_private_path(ws, path)
    if marked:
        return Decision(private, f"it is under {marked}, which you marked private")
    term = named_term(ws, name, text)
    if term:
        return Decision(
            private, f'it names "{term}", which is on your private list', found=term
        )
    if whole:
        return Decision(whole, "this brain is private as a whole")
    words = marker(text)
    if words:
        return Decision(PRIVATE, f'it says "{words}"', guess=True, found=words)
    return Decision(PUBLIC)
