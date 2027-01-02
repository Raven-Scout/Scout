"""``scoutctl kb forget``: list every place that names a person, and, once the owner says so, take the name out.

**The report** (:func:`report`) writes nothing. It lists the files that name them, those that only may (a first name
alone), what the vault's history still holds, and every copy made from the vault: the Agnes repository and who may read
which note there, each agent's mirror, each git remote. :mod:`scout.kb.name_trace` finds all of it.

**The removal** (:func:`apply`) is the owner's alone: a scheduled run gets neither the report nor this. It

- deletes the person's own note, and their row, bullet or section in ``people.md``;
- drops the relationships that point to them, and puts ``(name removed)`` where another note, a task or a log names
  them; a link to their note keeps its text when that doesn't name them;
- renames a file whose own name holds theirs, and every link to it;
- saves the files the vault's history tracks as one commit, whose message names nobody. Logs and caches aren't in the
  history, so they are changed in place after it;
- keeps two lists that name nobody: the imported notes not to bring in again (in ``import_notes.FORGOTTEN``), and the
  earlier changes whose words runs are no longer shown (in ``undone.HIDDEN``);
- deletes this computer's search indexes and agents' cached views of the vault, which Scout builds again when needed.

**What it leaves, and says so:**

- **The history.** Every earlier version stays in git, so this doesn't erase anything for good; it keeps the name out of
  what Scout reads and writes from now on.
- **What a sentence says.** Only the name goes. "(name removed) is moving to Lisbon" is still there, for the owner to
  read and cut.
- **Possible mentions**, until the owner adds the word with ``--also``.
- **Scout's settings and instructions**, state it signs or checks, agents' text the owner hasn't accepted, and files
  that aren't text (:data:`LEFT`).
- **Copies.** Nothing is sent anywhere: the next sync takes the name out of a copy's present files, never its history.

Scout may write the name again when it comes up in a message or a meeting: nothing here tells a run not to.

All of the tracked files change or none do, under the vault's session lock. The owner confirms a preview; ``--confirm``
takes the code that preview printed, so what is removed is what was shown.
"""

from __future__ import annotations

import contextlib
import datetime as dt
import hashlib
import json
import os
import posixpath
import re
import shutil
from collections import Counter
from collections.abc import Callable, Collection, Iterable, Mapping, Sequence
from dataclasses import dataclass, field, replace
from pathlib import Path
from typing import Any

import yaml

from scout import delegate_apply as da
from scout.changes import actions
from scout.changes.actions import ActionRefused, _Op
from scout.errors import ScoutError
from scout.kb import import_notes, rename, undo, undone
from scout.kb import name_trace as nt
from scout.kb.name_uses import NameIndex, Use, file_links, frontmatter_end, links, uses
from scout.kb.outbound import ALLOW_MARKER
from scout.kb.privacy import classifier_block, classify, decode_head
from scout.kb.rename import Refused, _Vault
from scout.plural import agree, count, were
from scout.repo_sync import RepoSyncError, headless_gate

SCHEMA_VERSION = 1
PROSE = "(name removed)"
SHOWN = 20
PEOPLE = "people.md"
CANT_TELL = (
    'Scout doesn\'t recognise nicknames, initials ("S. R.", "srivera"), a first name in small letters, or every ending '
    "another language gives a name. Add those you know of with --also."
)
_PERSON_TYPES = frozenset({"person", "people", "contact"})
_THEM_KEYS = ("target", "name", "person")  # the first one an entry has says who it is about
# Tracked state that is only a copy of task titles and paths: changed with the tasks, so the two still match.
_TITLE_STATE = frozenset({".scout-state/id-map.json", ".scout-state/title-rewrites.jsonl"})

LEFT = {
    "instructions": "one of Scout's own instruction files; change it by hand",
    "settings": "Scout's settings or state; look at it by hand",
    "inbox": "an agent's proposal; accept or reject it in the review",
    "unaccepted": "an agent's text you haven't accepted; accept or delete it first",
    "protected": "a file Scout protects, or one with a second name on disk; change it by hand",
    "link": "a link, or in a folder that is one; change it by hand",
    "not-text": "not a text file, so the name can't be taken out; look at it by hand",
    "unsaved": "not saved to the vault's history yet; save it, then run this again",
    "properties": "its properties can't be changed safely; change them by hand",
    "changed": "it changed just now; run this again",
    "guard": "Scout's record of text shared with you, which keeps that text from being passed on",
}


# ----- who ---------------------------------------------------------------------------------------


def identify(vault: _Vault, asked: str, also: Sequence[str] = ()) -> nt.Person:
    """Who ``asked`` is: a note's path, name or alias, or a name no note has."""
    asked = " ".join(asked.split())
    try:
        rel: str | None = rename._find(vault, asked)
    except Refused as e:
        if e.code != "not_found":
            raise
        rel = None
    display = rename._display(vault, rel) if rel else asked
    if rel is not None:
        kind = _properties(vault.texts[rel]).get("type")
        if isinstance(kind, str) and kind.strip().lower() not in _PERSON_TYPES:
            raise Refused("not_a_person", f"{rel} is a {kind.strip()}, not a person", [rel])
    own = vault.index.notes[rel] if rel else None
    given = [asked] if "/" not in asked and not asked.startswith("[[") and not asked.endswith(".md") else []
    names: list[str] = []
    exact: list[str] = []
    possible: list[str] = []
    joined: list[str] = []
    unspaced: list[str] = []
    added: list[str] = []
    for name in dict.fromkeys([*given, *([display, own.stem, *own.declared] if own else [])]):
        words = nt.words_of(name)
        if "@" in name:
            exact.append(name)
        elif len(words) < 2 or vault.index.owners(name) - {rel}:
            possible.append(name)
        else:
            names.append(name)
    for name in (" ".join(a.split()) for a in also):
        if len(name) < 2 or not nt.words_of(name):
            raise Refused("bad_name", f"{name!r} is too short to look for")
        (exact if nt._is_exact(name) else added).append(name)
    names += added
    for name in names:
        words = nt.words_of(name)
        if len(words) > 1:
            possible += [words[0], words[-1]]
            one = "".join(words)
            if len(one) >= 6 and one.isalpha():
                joined.append(one)
            elif not one.isascii() and one.isalpha() and one == one.upper() == one.lower():
                unspaced.append(one)  # how Japanese and Chinese write a full name, but maybe part of a longer one
    names, exact = _once(names), _once(exact)
    sure = {" ".join(nt.words_of(n)).casefold() for n in names}
    possible = [
        p
        for p in _once([*unspaced, *possible])
        if p.casefold() not in sure and any(c.isalpha() for c in p) and len(p) >= (3 if p.isascii() else 2)
    ]
    person = nt.Person(display, rel, tuple(names), tuple(exact), tuple(possible), tuple(_once(joined)), tuple(added))
    person = replace(person, others=tuple(_longer_names(vault, person)))
    theirs, unsure = _contacts(vault, person)
    exact += theirs
    if own and rel and len(nt.words_of(own.stem)) < 2:
        exact.append(rel.removeprefix(rename.KB)[:-3])
    exact = _once(exact)
    unsure = [c for c in unsure if c not in exact]
    person = replace(person, exact=tuple(exact), possible=(*person.possible, *unsure))
    if rel is None and not (person.names or person.exact or person.possible):
        raise Refused("bad_name", f"{asked!r} is too short to look for")
    return person


def _once(names: Iterable[str]) -> list[str]:
    """``names`` without a second spelling that finds nothing more. One in small letters and with spaces does: it says
    the name is written so."""
    out: dict[tuple[str, bool], str] = {}
    for n in names:
        same = n if "/" in n or "@" in n else " ".join(nt.words_of(n)).casefold()
        out.setdefault((same, " " in n and n.islower()), n)
    return list(out.values())


def _longer_names(vault: _Vault, person: nt.Person) -> list[str]:
    """Every name of another note that is a longer name than the person's: Sam Rivera-Lopez, the Sam Rivera Fund. Not
    of a meeting with them, "Sam Rivera 1-1", unless its name can't be told from a longer one."""
    if not person.names:
        return []
    finder = nt.Finder(replace(person, exact=(), joined=(), given=(), others=()))
    given = {nt._folded(n) for n in person.given}
    out: list[str] = []
    for rel, note in vault.index.notes.items():
        if rel == person.rel:
            continue
        called = [n for n in dict.fromkeys([note.stem, *note.declared]) if nt._folded(n) not in given]
        spans = {
            n: [h for hits in finder.find(n) for h in hits if len(nt.words_of(n[h.start : h.end])) > 1] for n in called
        }
        if not any(spans.values()):
            continue
        kind = _properties(vault.texts[rel]).get("type")
        is_person = isinstance(kind, str) and kind.strip().lower() in _PERSON_TYPES
        if any(nt._longer(n, h.start, h.end, person=is_person) for n, hits in spans.items() for h in hits):
            out += [n for n, hits in spans.items() if hits and any(h.start or h.end < len(n) for h in hits)]
    return _once(out)


def _contacts(vault: _Vault, person: nt.Person) -> tuple[list[str], list[str]]:
    """The addresses and ids in their note's properties and their entry in ``people.md``: ``(theirs, maybe theirs)``.
    One is theirs where it stands under a key, a column or a label that says so and no other note's properties hold it.
    ``manager: pat@example.org`` is somebody else's. The settings' own are left out."""
    sure: list[str] = []
    seen: list[str] = []
    if person.rel:
        sure += nt.own_details(_properties(vault.texts[person.rel]))
        seen += nt.contact_details("\n".join(classifier_block(vault.texts[person.rel]) or []))
    scrub = _Scrub(vault.index, person, nt.Finder(person), 1)
    for rel, text in vault.texts.items():
        if posixpath.basename(rel) == PEOPLE:
            lines = text.split("\n")
            gone = sorted(scrub.entries(rel, text))
            seen += nt.contact_details("\n".join(lines[n] for n in gone))
            sure += _labelled(lines, gone)
    seen = list(dict.fromkeys([*sure, *seen]))
    if not seen:
        return [], []
    with contextlib.suppress(OSError):
        settings = (vault.root / "scout-config.yaml").read_text(encoding="utf-8", errors="replace").casefold()
        seen = [c for c in seen if c.casefold() not in settings]
    others = "\n".join(
        "\n".join(classifier_block(t) or []) for r, t in vault.texts.items() if r != person.rel and "@" in t[:4096]
    ).casefold()
    theirs = [c for c in seen if c in sure and c.casefold() not in others]
    return theirs, [c for c in seen if c not in theirs]


_LABELLED = re.compile(r"[ \t]*(?:[-*+][ \t]+)?[*_]*([^:|*_]{2,30})[*_]*:[*_]*[ \t]+(.*)$")


def _labelled(lines: Sequence[str], entry: Sequence[int]) -> list[str]:
    """In the person's ``entry`` of ``people.md``, the addresses in a table's ``Email`` column or on a line that starts
    ``Email:``, up to a heading inside it, which may start someone else."""
    out: list[str] = []
    in_section = inner = False
    for at, n in enumerate(entry):
        line = lines[n].rstrip("\r")
        if at and entry[at - 1] != n - 1:
            in_section = inner = False
        if re.match(r"[ \t]*\|", line):
            top = n
            while top and re.match(r"[ \t]*\|", lines[top - 1]):
                top -= 1
            cells = zip(_cells(lines[top]), _cells(line), strict=False)
            out += [c for head, cell in cells if nt.own_key(head) for c in nt.contact_details(cell)]
        elif line.startswith("#"):
            inner, in_section = in_section, True
        elif not inner and (m := _LABELLED.match(line)) and nt.own_key(m.group(1)):
            out += nt.contact_details(m.group(2))
    return out


def _cells(line: str) -> list[str]:
    return [c.strip() for c in re.split(r"(?<!\\)\|", line.strip().strip("|"))]


def _properties(text: str) -> dict[str, Any]:
    try:
        return rename._properties(text)
    except (yaml.YAMLError, ValueError, TypeError):
        return {}


# ----- taking the name out of a text ---------------------------------------------------------------


class _Unsafe(Exception):
    """The text's properties would not read back."""


Edit = tuple[int, int, str]


def _replaced(text: str, edits: Iterable[Edit]) -> str:
    """``text`` with ``edits`` made; one that starts inside an earlier one is dropped."""
    out, at = [], 0
    for start, end, new in sorted(edits, key=lambda e: (e[0], -e[1])):
        if start < at:
            continue
        out += [text[at:start], new]
        at = end
    return "".join([*out, text[at:]])


@dataclass
class _Scrub:
    """Takes ``person`` out of texts and paths. The same spelling always becomes the same words, so the link to a file
    whose name holds the person's still names it. ``number``: tells those words from a file already named so."""

    index: NameIndex
    person: nt.Person
    finder: nt.Finder
    number: int = 1

    def _plain(self, matched: str, join: str) -> str:
        folder, slash, _last = matched.rpartition("/")
        words = ["name", "removed", *([str(self.number)] if self.number > 1 else [])]
        return folder + slash + (join or "-").join(words)

    def path(self, rel: str) -> str:
        return self._names(rel, plain=True)

    def _names(
        self, text: str, *, plain: bool = False, spans: Sequence[tuple[int, int]] = (), too: bool = False
    ) -> str:
        return _replaced(text, self._name_edits(text, plain=plain, spans=spans, too=too))

    def _name_edits(
        self, text: str, *, plain: bool = False, spans: Sequence[tuple[int, int]] = (), too: bool = False
    ) -> list[Edit]:
        """Every sure mention, and with ``too`` the possible ones. In ``spans`` (links' targets), an address or a file
        name the words have no brackets."""
        out = []
        sure, maybe = self.finder.find(text)
        for hit in [*sure, *(maybe if too else [])]:
            matched = text[hit.start : hit.end]
            bare = plain or any(s <= hit.start < e for s, e in spans) or _in_address(text, hit.start)
            wordy = hit.join in ("", " ") or "@" in matched
            keeps = "/" in matched
            new = self._plain(matched, "-" if "@" in matched else hit.join) if bare or keeps or not wordy else PROSE
            # Bold on one word of the name (``**Sam** Rivera``) starts or ends inside it: its marks stay outside.
            opens = "".join(re.findall(r"\s([*_]+)", matched))
            closes = "".join(re.findall(r"([*_]+)\s", matched))
            out.append((hit.start, hit.end, opens + new + closes))
        return out

    # ----- a note -----

    def note(self, rel: str, text: str) -> str:
        """The note at ``rel`` without the person. :class:`_Unsafe` when its properties wouldn't read back."""
        return rename._plainly(text, lambda t: self._note(rel, t))

    def _note(self, rel: str, text: str) -> str:
        before = self._readable(text) if frontmatter_end(text) else {}
        text = self._without_entries(rel, text)
        end = frontmatter_end(text)
        found = [u for u in self._uses(rel, text) if u.certain]
        if not found and not self.finder.sure(text):
            return text
        spans = [(s, _target_end(text, s, e)) for s, e, _t in links(text)]
        spans += [(s, e) for s, e, _raw, _path in file_links(rel, text)]
        head = [self._link_edit(text, u, plain=True) for u in found if u.start < end]
        head += self._name_edits(text[:end], plain=True)
        body = [self._link_edit(text, u, plain=False) for u in found if u.start >= end]
        body += [e for e in self._name_edits(text, spans=spans) if e[0] >= end]
        out = _replaced(text, [*head, *body])
        if end:
            after = self._readable(out)
            if not set(after) <= {self._names(str(k), plain=True) for k in before}:
                raise _Unsafe
        return out

    @staticmethod
    def _readable(text: str) -> dict[str, Any]:
        try:
            block = classifier_block(text)
            data = rename._properties(text)
        except (yaml.YAMLError, ValueError, TypeError) as e:
            raise _Unsafe from e
        if any(line.strip() for line in block or []) and not data:
            raise _Unsafe
        return data

    def _uses(self, rel: str, text: str) -> list[Use]:
        return uses(self.index, rel, text, self.person.rel) if self.person.rel else []

    def _link_edit(self, text: str, use: Use, *, plain: bool) -> Edit:
        """A link to the person's note: its own words stay when they don't name them."""
        gone = self._plain("", " ") if plain else PROSE
        start, end = use.start, use.end
        if use.kind == "marker":
            m = next(m for m in ALLOW_MARKER.finditer(text) if m.start(1) == start)
            return m.start(), m.end(), ""
        if use.kind == "link":
            bar = re.search(r"\\?\|", text[start:end])
            shown = text[start + bar.end() : end] if bar else ""
            start, end = start - 2, end + 2
        elif use.kind == "path":
            opened, closed = _markdown_link(text, start, end)
            if opened < 0:
                return start, end, self._names(text[start:end], plain=True)
            shown = text[opened + 1 : text.rfind("](", opened, start)]
            start, end = opened, closed
        else:
            return start, end, gone
        if start and text[start - 1] == "!":
            start -= 1
        return start, end, self._names(shown, plain=plain, too=True) if shown.strip() else gone

    # ----- whole entries about the person -----

    def _is_them(self, value: Any) -> bool:
        """Whether ``value`` (a property, a heading, a table's cell) names the person and nothing else."""
        if not isinstance(value, str):
            return False
        text = value.strip()
        if m := re.fullmatch(r"\[\[([^\]]+)\]\]", text):
            target = re.split(r"\\?\||#", m.group(1))[0].strip()
            return self.person.rel is not None and self.index.one(target) == self.person.rel
        text = re.sub(r"\s*\([^()]*\)$", "", text.strip("*_ "))
        hits = self.finder.sure(text)
        if hits and hits[0].start == 0 and hits[0].end == len(text):
            return True
        return bool(text) and self.person.rel is not None and self.index.by_name.get(text) == {self.person.rel}

    def _without_entries(self, rel: str, text: str) -> str:
        lines = text.split("\n")
        gone = self._relations(lines, text) | self.entries(rel, text)
        return "\n".join(line for n, line in enumerate(lines) if n not in gone) if gone else text

    def _relations(self, lines: Sequence[str], text: str) -> set[int]:
        """The lines of each list item in the frontmatter that is the person, or a relationship to them; and of a list
        with nothing left in it."""
        from scout.delegate_mirror import _is_item, _yaml_block

        end = text.count("\n", 0, frontmatter_end(text)) - 1
        gone: set[int] = set()
        n = 1
        while n < end:
            if not _is_item(lines[n]):
                n += 1
                continue
            block = _yaml_block(lines, n, 1, end)
            try:
                entry = yaml.safe_load("\n".join(lines[i] for i in block))
            except yaml.YAMLError:
                entry = None
            one = entry[0] if isinstance(entry, list) and entry else None
            if isinstance(one, dict):
                one = next((one[k] for k in _THEM_KEYS if k in one), None)
            them = self._is_them(one)
            if them:
                gone.update(block)
                n = block.stop
            else:
                n += 1
        for n in range(1, end):
            if gone and re.fullmatch(r"[^\s#-][^:]*:[ \t]*", lines[n]):
                under = []
                for i in range(n + 1, end):
                    if lines[i].strip() and lines[i][0] not in " \t-":
                        break
                    under.append(i)
                filled = [i for i in under if lines[i].strip()]
                if filled and set(filled) <= gone:
                    gone |= {n, *under}
        return gone

    def entries(self, rel: str, text: str) -> set[int]:
        """In ``people.md``, the lines of the person's own table row, bullet or section (0-based)."""
        if posixpath.basename(rel) != PEOPLE:
            return set()
        lines = text.split("\n")
        gone: set[int] = set()
        for n, line in enumerate(lines):
            line = line.rstrip("\r")
            if n in gone:
                continue
            if m := re.match(r"(#{1,6})[ \t]+(.+?)[ \t#]*$", line):
                if self._is_them(m.group(2)):
                    level = len(m.group(1))
                    stop = n + 1
                    while stop < len(lines) and not re.match(rf"#{{1,{level}}}[ \t]", lines[stop]):
                        stop += 1
                    gone.update(range(n, stop))
            elif re.match(r"[ \t]*\|", line):
                cells = [c.strip() for c in re.split(r"(?<!\\)\|", line)]
                if self._is_them(next((c for c in cells if c), "")):
                    gone.add(n)
            elif m := re.match(r"([ \t]*)[-*+][ \t]+(.*)$", line):
                lead = re.split(r"\s+[—–-]\s|:|\s\(", m.group(2), maxsplit=1)[0]
                if self._is_them(lead.strip("*_ ")):
                    stop = n + 1
                    while stop < len(lines) and re.match(rf"{m.group(1)}[ \t]+\S", lines[stop]):
                        stop += 1
                    gone.update(range(n, stop))
        return gone


def _target_end(text: str, start: int, end: int) -> int:
    m = re.search(r"\\?\||#", text[start:end])
    return start + m.start() if m else end


def _markdown_link(text: str, start: int, end: int) -> tuple[int, int]:
    """The span of the whole ``[text](path)`` whose path is ``text[start:end]``, or ``(-1, -1)``."""
    close = re.compile(r"[^)\n]*\)").match(text, end)
    middle = text.rfind("](", 0, start)
    if close is None or middle < 0 or text[middle + 2 : start].strip(" \t<"):
        return -1, -1
    depth = 0
    for at in range(middle, -1, -1):
        depth += (text[at] == "]") - (text[at] == "[")
        if depth == 0:
            return at, close.end()
    return -1, -1


def _in_address(text: str, at: int) -> bool:
    """Whether ``at`` is inside a web address or a path."""
    token = re.split(r"[\s\"'`<>]", text[max(0, at - 300) : at])[-1]
    return "://" in token or token.endswith("/") or "mailto:" in token


# ----- what would change -------------------------------------------------------------------------


@dataclass
class Removal:
    """The removal worked out against the vault as it is now. Nothing is written yet."""

    ops: list[_Op] = field(default_factory=list)  # one save
    files: list[undo.FileUndo] = field(default_factory=list)
    unsaved: list[_Op] = field(default_factory=list)  # written after the save: the vault's .gitignore covers them
    untracked: list[str] = field(default_factory=list)  # logs and caches, changed in place after the save
    left: dict[str, str] = field(default_factory=dict)  # path -> a key of LEFT
    notices: list[str] = field(default_factory=list)
    commit: str | None = None
    changed: list[str] = field(default_factory=list)  # of ``untracked``, once done
    done: bool = False
    scrub: _Scrub | None = None  # what it changes texts with
    moved: dict[str, str] = field(default_factory=dict)  # files whose name holds theirs -> their new path

    @property
    def code(self) -> str:
        """Names this very change: the same only while the same files would become the same."""
        digest = hashlib.sha256()
        for op in [*self.ops, *self.unsaved]:
            digest.update(json.dumps([op.path, op.data is None, len(op.data or b"")]).encode() + (op.data or b""))
        if not self.ops and not self.unsaved:
            digest.update(json.dumps(self.untracked).encode())
        return digest.hexdigest()[:10]

    @property
    def any(self) -> bool:
        return bool(self.ops or self.unsaved or self.untracked)

    def preview(self) -> list[str]:
        """Every change, for the owner to read before they say yes."""
        out = []
        for f in self.files:
            if f.diff:
                out.append(
                    f"--- {f.old_path or f.path}\n+++ {'(deleted)' if f.action == 'removed' else f.path}\n{f.diff}"
                )
                if f.diff_cut:
                    out.append("(the rest of this file's changes isn't shown)")
        return [*out, *self._rows()]

    def _rows(self) -> list[str]:
        does = {"removed": "deleted", "moved": "renamed", "edited": "name taken out"}
        would = "" if self.done else "to be "
        out = [f"{count(len(self.files), 'file')} {would}changed, in one save:"] if self.files else []
        for f in self.files:
            out.append(f"  {f.old_path or f.path}: {does[f.action]}" + (f", now {f.path}" if f.old_path else ""))
        rows = self.changed if self.done else self.untracked
        if rows:
            out.append(f"{count(len(rows), 'log, cache or other file')} outside the history {would}changed for good:")
            out += [f"  {rel}" for rel in rows]
        if self.left:
            out.append("Left as they are, for you to look at:")
            out += [f"  {rel}: {LEFT[why]}" for rel, why in sorted(self.left.items())]
        return out + self.notices

    def summary(self) -> list[str]:
        """What was done, and how to take it back."""
        out = ["Removed.", *self._rows()]
        if self.commit:
            out.append(f"If this was a mistake: git revert {self.commit}, in the vault, brings the saved files back.")
        return out

    def to_json(self) -> dict[str, Any]:
        return {
            "code": self.code,
            "commit": self.commit,
            "files": [f.to_json() for f in self.files],
            "logs_and_caches": self.changed if self.done else self.untracked,
            "left": [{"path": p, "reason": why, "message": LEFT[why]} for p, why in sorted(self.left.items())],
            "notices": self.notices,
        }


def _reason_left(vault: _Vault, person: nt.Person, trace: nt.FileTrace, state: actions._State) -> str | None:
    """Why the removal doesn't touch this file, as a key of :data:`LEFT`."""
    from scout.kb.hook_paths import protected_write

    rel = trace.path
    if state[0] != "file" or not actions._inside(vault.root, rel):
        return "link"
    if trace.area == "instructions" or rename._engine_file(rel):
        return "instructions"
    if rel.startswith(".scout-cache/shared-reads/"):
        return "guard"
    if rel.startswith(".scout-inbox/"):
        return "inbox"
    if trace.area == "state" and rel not in _TITLE_STATE:
        return "settings"
    label = vault.labels.get(rel)
    if label is not None and label.unaccepted:
        return "unaccepted"
    if (
        trace.area in ("notes", "tasks")
        and protected_write(vault.root / rel, vault.root, os.environ, file_tool=True) is not None
    ):
        return "protected"
    if trace.in_bytes and rel != person.rel:
        return "not-text"
    return None


def _ignored(root: Path, rels: Sequence[str]) -> set[str]:
    if not rels:
        return set()
    out = da.git(root, "check-ignore", "-z", "--stdin", input="\0".join(rels) + "\0", check=False)
    if out.returncode not in (0, 1):
        raise RepoSyncError("git_unreadable", "refused: git can't say which files the vault ignores")
    return {p for p in out.stdout.split("\0") if p}


def _scrubbed(scrub: _Scrub, rel: str, data: bytes) -> bytes:
    """The file's bytes without the person; one that isn't text (only its name holds theirs) as it is."""
    try:
        text = data.decode("utf-8")
    except UnicodeDecodeError:
        return data
    if b"\0" in data[:8192]:
        return data
    if rel.endswith(".md") and not rel.startswith("."):
        return scrub.note(rel, text).encode("utf-8")
    return scrub._names(text).encode("utf-8")


def work_out(vault: _Vault, person: nt.Person, traces: Sequence[nt.FileTrace], history: nt.History) -> Removal:
    """What the removal would change. Writes nothing."""
    out = Removal()
    saved = rename._saved(vault.root)
    sure = [t for t in traces if t.sure]
    ignored = _ignored(vault.root, [t.path for t in sure if t.path not in saved])
    states = {t.path: vault.states.get(t.path) or actions._current(vault.root / t.path) for t in sure}
    tracked: list[str] = []
    for t in sure:
        if why := _reason_left(vault, person, t, states[t.path]):
            out.left[t.path] = why
        elif t.path in saved:
            tracked.append(t.path)
        elif t.path in ignored:
            if not t.path.startswith(".scout-logs/.scout-session.lock"):
                out.untracked.append(t.path)
        else:
            out.left[t.path] = "unsaved"
    if person.rel and person.rel in out.left:
        why = LEFT[out.left[person.rel]]
        raise Refused("not_movable", f"their own note, {person.rel}, can't be deleted: {why}", [person.rel])

    finder = nt.Finder(person)
    scrub = _Scrub(vault.index, person, finder)
    out.scrub, out.moved = scrub, _new_paths(vault, person, scrub, [*tracked, *out.untracked])
    moved = out.moved
    final = dict(vault.texts)
    for rel in tracked:
        kind, was, mode = states[rel]
        if rel == person.rel:
            out.ops.append(_Op(rel, None, mode, expect=states[rel]))
            out.files.append(undo._file("removed", rel, was, b"", None))
            final.pop(rel, None)
            continue
        try:
            data = _scrubbed(scrub, rel, was)
        except _Unsafe:
            out.left[rel] = "properties"
            continue
        new = moved.get(rel, rel)
        if new == rel:
            if data != was:
                out.ops.append(_Op(rel, data, mode, expect=states[rel]))
                out.files.append(undo._file("edited", rel, was, data, None))
        else:
            out.ops += [_Op(new, data, mode), _Op(rel, None, mode, expect=states[rel])]
            out.files.append(undo._file("moved", new, was, data, rel))
        if rel in final:
            del final[rel]
            final[new] = data.decode("utf-8")
            _check_private(vault, rel, new, data)
    _remember(vault, person, finder, states, history, out)
    out.ops.sort(key=lambda op: op.path)
    _check_links(vault, person, moved, final)
    if covered := undo.ignored(vault.root, out.ops):
        raise Refused("ignored", f"{', '.join(covered)}: the vault's .gitignore covers the new name", covered)
    rename._check_saved(vault, [op.path for op in out.ops])
    _notices(vault, person, traces, out)
    return out


def _remember(
    vault: _Vault,
    person: nt.Person,
    finder: nt.Finder,
    states: Mapping[str, actions._State],
    history: nt.History,
    out: Removal,
) -> None:
    """Add to ``out`` what keeps the person from coming back: the two lists of the module's docstring."""
    gone: set[str] = set()
    copies = 0
    for op in [op for op in out.ops if op.expect[0] == "file"]:  # each file as it was
        was = import_notes.copies_of(op.path, op.expect[1])
        copies += bool(was)
        theirs = [c.source for c in was if op.path == person.rel or finder.sure(c.source)]
        gone |= set(map(import_notes.forgotten_line, theirs))
        if not was and op.data is None and op.path.startswith("/".join(import_notes.IMPORTED) + "/"):
            gone.add(import_notes.forgotten_line(op.path))
    if gone:
        _keep_list(vault, person, import_notes.FORGOTTEN, "", lambda new: "".join(f"{i}\n" for i in new), gone, out)
        out.notices.append("A later `kb import` of the same folder leaves out the notes and pictures that name them.")
    if copies:
        out.notices.append(
            "The folder you imported still names them: a note that is new or changed there brings the name in again."
        )
    try:
        found = undone.naming(vault.root, lambda t: bool(finder.sure(t)))
    except undone.Unreadable as e:
        raise RepoSyncError("git_unreadable", f"refused: {e}") from e
    versions = {undone.version_of(blob) for blob, theirs in history.judged.items() if theirs}
    as_json = lambda items: json.dumps(  # noqa: E731
        {"undos": [i for i in items if i in found], "versions": [i for i in items if i in versions]}, indent=1
    )
    if _keep_list(vault, person, undone.HIDDEN, ".json", as_json, {*found, *versions}, out):
        if found:
            out.notices.append(
                f"{count(len(found), 'change')} you undid before {agree(len(found), 'names', 'name')} them: runs are "
                "no longer shown what it said."
            )
        if versions:
            out.notices.append(
                "`kb delta --diff`, where runs see what changed lately, leaves out the text of files that named them. "
                "File names, save messages and `git show` can still name them."
            )
    if not history.readable:
        out.notices.append("The history couldn't be read, so `kb delta --diff` may still show runs what named them.")
    if out.unsaved:
        out.notices.append(
            f"The vault's .gitignore covers {', '.join(op.path for op in out.unsaved)}, so the save leaves it out. If "
            "you take this removal back, delete that too."
        )


def _keep_list(
    vault: _Vault,
    person: nt.Person,
    folder: str,
    ending: str,
    write: Callable[[list[str]], str],
    items: Collection[str],
    out: Removal,
) -> bool:
    """Add a list to ``out`` as a file of its own; False when this person's files there have every item already.

    Its name is a hash of the person and one of what it says, so two people never share a file, and no removal changes
    another's: taking one back would then show the other person again, or not work at all."""
    who = hashlib.sha256(person.name.casefold().encode()).hexdigest()[:8]
    listed: set[str] = set()
    for path in (vault.root / folder).glob(f"{who}-*{ending}"):
        kind, data, _mode = actions._current(path)
        if kind == "file":
            listed |= set(re.findall(r'[^"\n]+', data.decode("utf-8", "replace")))
    if set(items) <= listed:
        return False
    text = write(sorted(items))
    rel = f"{folder}/{who}-{hashlib.sha256(text.encode()).hexdigest()[:16]}{ending}"
    state = actions._current(vault.root / rel)
    op = _Op(rel, text.encode(), state[2] or 0o644, expect=state)
    (out.unsaved if _ignored(vault.root, [rel]) else out.ops).append(op)
    return True


def _new_paths(vault: _Vault, person: nt.Person, scrub: _Scrub, rels: Sequence[str]) -> dict[str, str]:
    """The new name of each file whose name holds the person's, free on disk and among the notes' names. Sets
    ``scrub.number`` to the first number that gives all of them one."""
    old = [r for r in rels if r != person.rel and scrub.path(r) != r]
    for number in range(1, 100):
        scrub.number = number
        new = {r: scrub.path(r) for r in old}
        if len({p.casefold() for p in new.values()}) != len(new):
            twice = [p for p, n in Counter(p.casefold() for p in new.values()).items() if n > 1]
            rows = sorted(r for r, p in new.items() if p.casefold() in twice)
            raise Refused(
                "taken", f"without the name, these files would be called the same: {', '.join(rows)}; rename one", rows
            )
        names = {posixpath.basename(p)[:-3]: r for r, p in new.items() if p.endswith(".md")}
        if not any(rename._exists(vault.root, p) for p in new.values()) and not any(
            vault.index.owners(stem) - {r} for stem, r in names.items()
        ):
            return new
    raise Refused("taken", "no free name was found for the files whose name holds theirs", old)


def _check_private(vault: _Vault, rel: str, new: str, data: bytes) -> None:
    after = classify(new, decode_head(data), vault.policy)
    if undo._opens(vault.labels[rel], after):
        raise Refused("would_open_up", f"{rel} would be readable by more people than now; set its privacy first", [rel])


def _check_links(vault: _Vault, person: nt.Person, moved: Mapping[str, str], final: Mapping[str, str]) -> None:
    """Refuse when a link that is left would reach another note than it did, or none."""
    after = NameIndex.of(final)
    back = {new: old for old, new in moved.items()}

    def reached(index: NameIndex, text: str) -> Counter[str]:
        return Counter(rel for _s, _e, target in links(text) if (rel := index.one(target)) is not None)

    for rel, text in final.items():
        old = back.get(rel, rel)
        was = Counter({moved.get(r, r): n for r, n in reached(vault.index, vault.texts[old]).items()})
        now = reached(after, text)
        was.pop(person.rel or "", None)
        wrong = now - was if posixpath.basename(rel) == PEOPLE else (now - was) + (was - now)
        if wrong:
            what = ", ".join(sorted(wrong)[:SHOWN])
            raise Refused("links_change", f"{old}: links to {what} would change; look at them first", [old])


def _notices(vault: _Vault, person: nt.Person, traces: Sequence[nt.FileTrace], out: Removal) -> None:
    maybe = [t for t in traces if t.possible and t.path != person.rel]
    label = vault.labels.get(person.rel or "")
    if label is not None and label.visibility == "private" and maybe:
        words = ", ".join(person.possible)
        out.notices.insert(
            0,
            f"Their note is private, so until now Scout kept lines naming them ({words}) out of shared copies. Once it "
            "is gone, the possible mentions listed can be shared. Go through those first.",
        )
    if out.files:
        out.notices.append(
            f"Only the name goes. Read what is left around {PROSE}: a sentence can still say who it is about."
        )


# ----- the report --------------------------------------------------------------------------------


@dataclass
class Report:
    person: nt.Person
    files: list[nt.FileTrace]
    blind: nt.Unsearched
    history: nt.History
    copies: list[nt.Copy]
    problems: list[str]
    shared: dict[str, list[str]]
    records: tuple[Path, int]
    removal: Removal | None = None
    refused: Refused | None = None  # why there is no removal

    @property
    def sure(self) -> list[nt.FileTrace]:
        return [f for f in self.files if f.sure]

    @property
    def possible(self) -> list[nt.FileTrace]:
        return [f for f in self.files if (f.possible or f.maybe_in_name) and f.path != self.person.rel]

    @property
    def found(self) -> bool:
        return bool(self.sure or self.possible or self.history.any or self.records[1])

    def to_json(self) -> dict[str, Any]:
        p, h = self.person, self.history
        return {
            "schema_version": SCHEMA_VERSION,
            "removed": bool(self.removal and self.removal.done),
            "person": {
                "name": p.name,
                "note": p.rel,
                "sure": [*p.names, *p.joined, *p.exact],
                "possible": list(p.possible),
            },
            "files": [
                {
                    "path": f.path,
                    "area": f.area,
                    "lines": f.lines,
                    "in_name": f.in_name,
                    "not_text": f.in_bytes,
                    "possible_lines": f.possible,
                    "possible_in_name": f.maybe_in_name,
                }
                for f in self.files
            ],
            "not_searched": {
                "opaque": self.blind.opaque,
                "unreadable": self.blind.unreadable,
                "folders": self.blind.folders,
            },
            "history": {
                "readable": h.readable,
                "old_versions": len(h.old),
                "files": h.files,
                "messages": h.messages,
                "branches_and_tags": h.refs,
                "old_names": h.paths,
                "too_large": h.too_large,
            },
            "copies": [
                {"kind": c.kind, "name": c.name, "where": c.where, "files": c.files, "history": c.history}
                for c in self.copies
            ],
            "copies_unread": self.problems,
            "shared_with": self.shared,
            "session_records": {"folder": str(self.records[0]), "files": self.records[1]},
            "removal": self.removal.to_json() if self.removal else None,
            "removal_refused": {"error": self.refused.code, "message": self.refused.message} if self.refused else None,
        }

    def lines(self) -> list[str]:
        """The report for people: what names them now, what may, the history, the copies, and what nobody looked in."""
        p = self.person
        out = [f"{p.name}: {p.rel or 'no note of their own'}"]
        out.append(f"Looked for: {', '.join([*p.names, *p.joined, *p.exact]) or '(nothing that can only be them)'}")
        if p.possible:
            out.append(f'May be them: {", ".join(p.possible)}. To count one as them: --also "{p.possible[0]}"')
        out += ["", *self._file_lines()]
        out += ["", *self.stays()]
        out += ["", CANT_TELL]
        if self.blind.opaque or self.blind.unreadable or self.blind.folders:
            out.append("")
            if n := len(self.blind.opaque):
                out.append(f"Not searched, look yourself: {count(n, 'picture, PDF or other closed file')}")
                out += _some([f"  {rel}" for rel in self.blind.opaque])
            if n := len(self.blind.unreadable):
                out.append(f"{count(n, 'file')} couldn't be read:")
                out += _some([f"  {rel}" for rel in self.blind.unreadable])
            if n := len(self.blind.folders):
                out.append(f"{count(n, 'folder')} not searched (installed code, or another repository's history):")
                out += _some([f"  {rel}" for rel in self.blind.folders])
        return out

    def _file_lines(self) -> list[str]:
        out = []
        if self.sure:
            out.append(f"{count(len(self.sure), 'file')} {agree(len(self.sure), 'names', 'name')} them now:")
        else:
            out.append("No file that could be read names them now." if self.blind.opaque else "No file names them now.")
        titles = {
            "notes": "Notes",
            "tasks": "Tasks",
            "instructions": "Scout's instructions",
            "state": "Settings and state",
            "logs": "Logs",
            "caches": "Caches",
        }
        for area in nt.AREAS:
            rows = [f for f in self.sure if f.area == area]
            if rows:
                out.append(f"  {titles[area]}")
                out += [f"    {f.path}{_where(f, self.person)}" for f in rows]
        if self.possible:
            out += ["", f"{count(len(self.possible), 'file')} may name them. Left as written; check these lines:"]
            out += _some([f"  {f.path}: {_maybe_where(f)}" for f in self.possible])
        return out

    def stays(self) -> list[str]:
        """What a removal doesn't reach, in plain words."""
        out = []
        h = self.history
        if not h.readable:
            out.append("The vault's history couldn't be read, so it isn't in this report.")
        elif h.any:
            versions = len(h.old)
            out.append(
                f"In the history: {count(versions, 'older version')} of {count(h.files, 'file')}"
                + (f" and {count(h.messages, 'save message')}" if h.messages else "")
                + ". A removal keeps them all, and today's versions join them."
            )
        if h.refs:
            out.append(f"Branches and tags whose name does, or may: {', '.join(h.refs[:SHOWN])}. A removal keeps them.")
        if h.too_large:
            out.append(f"{count(h.too_large, 'very large old file')} in the history {were(h.too_large)} not searched.")
        for c in self.copies:
            out += _copy_lines(c)
        out += [f"Couldn't check {p}" for p in self.problems]
        for who, notes in self.shared.items():
            out.append(
                f"Shared with {who} through Agnes: {', '.join(notes[:SHOWN])}"
                + (" and more" if len(notes) > SHOWN else "")
            )
        folder, n = self.records
        if n:
            out.append(
                f"Claude Code's records of its sessions: {count(n, 'file')} in {folder}. Scout doesn't change those. "
                "Claude Code deletes old ones itself; to do it now, delete them by hand."
            )
        out.append(
            "Not looked at, outside the vault: the Mac app's caches (~/Library/Caches/Scout) and agents' own folders "
            "(~/.scout-agent-homes)."
        )
        out.append(
            "Scout can't see backups, other computers' copies, or messages already sent (Slack, Telegram, mail)."
        )
        return out


def _copy_lines(copy: nt.Copy) -> list[str]:
    what = {
        "remote": f"The git remote {copy.name} ({copy.where})",
        "agnes": f"Your repository on Agnes ({copy.where})",
        "agent": f"The copy for the agent {copy.name} ({copy.where})",
    }[copy.kind]
    if copy.files is None:
        return [f"{what} may name them: this computer has no record of what is there."]
    if not copy.holds:
        return [f"{what} doesn't name them."]
    out = [
        f"{what}: {count(len(copy.files), 'file')} there now, {count(copy.history, 'older version')} in its history."
    ]
    out += _some([f"  {rel}" for rel in copy.files])
    after = {
        "remote": "A push updates its files, never its history.",
        "agnes": "The next sync updates its files, never its history.",
        "agent": (
            "The next sync updates its files, never its history. To start the copy over: scoutctl delegate link "
            f"{copy.name} --remote <url> --replace-remote --confirm-account-unshared"
        ),
    }[copy.kind]
    return [*out, f"  {after}"]


def _where(f: nt.FileTrace, person: nt.Person) -> str:
    if f.path == person.rel:
        return " (their own note)"
    parts = ["the file's name"] if f.in_name else []
    if f.lines:
        parts.append(_line_list(f.lines))
    if f.in_bytes:
        parts.append("not a text file")
    return f": {', '.join(parts)}"


def _maybe_where(f: nt.FileTrace) -> str:
    parts = ["the file's name"] if f.maybe_in_name else []
    return ", ".join([*parts, _line_list(f.possible)] if f.possible else parts)


def _line_list(lines: Sequence[int]) -> str:
    shown = ", ".join(map(str, lines[:SHOWN]))
    more = len(lines) - SHOWN
    return f"{agree(len(lines), 'line', 'lines')} {shown}" + (f" and {more} more" if more > 0 else "")


_some = rename._some


def next_step(found: Report) -> list[str]:
    """The report's last lines: how to go on to the removal, or why that can't be done."""
    if found.refused:
        return [f"A removal isn't possible yet: {found.refused.message}"]
    if found.removal is None or not found.removal.any:
        return ["Nothing was changed, and nothing here can be removed."]
    return ["Nothing was changed. To see what a removal would do, and confirm it, run this again with --remove."]


def _open(root: Path, reader: str) -> _Vault:
    """The whole vault, for the owner alone: the report names private notes, logs and history no run may read."""
    if reader != "owner":
        raise RepoSyncError("not_the_owner", f"refused: only the owner may do this, not {reader}")
    root = root.resolve()
    if not actions._at_top(root):
        raise RepoSyncError("git_unreadable", f"refused: {root} isn't the top folder of a git repository")
    return rename._read_vault(root, reader)


def _linked(vault: _Vault, person: nt.Person) -> dict[str, tuple[set[int], set[int]]]:
    if person.rel is None:
        return {}
    out = {}
    for rel, text in vault.texts.items():
        found = uses(vault.index, rel, text, person.rel)
        if found:
            out[rel] = ({u.line for u in found if u.certain}, {u.line for u in found if not u.certain})
    return out


def report(
    root: Path, asked: str, also: Sequence[str] = (), *, reader: str = "owner", env: Mapping[str, str] | None = None
) -> Report:
    """Everything that names the person, and what a removal would change. Writes nothing."""
    headless_gate(os.environ if env is None else env, "Looking a person up everywhere")
    vault = _open(root, reader)
    person = identify(vault, asked, also)
    out = _look(vault, person)
    try:
        out.removal = work_out(vault, person, out.files, out.history)
    except Refused as e:
        out.refused = e
    return out


def _look(vault: _Vault, person: nt.Person, before: nt.History | None = None) -> Report:
    finder = nt.Finder(person)
    files, blind = nt.trace_files(vault.root, finder, _linked(vault, person))
    history = nt.trace_history(vault.root, finder, before)
    copies, problems = nt.trace_copies(vault.root, history)
    try:
        shared = nt.shared_with(vault.root, [f.path for f in files if f.sure])
    except (ScoutError, OSError) as e:
        shared = {}
        problems.append(f"who the notes are shared with: {e}")
    return Report(person, files, blind, history, copies, problems, shared, nt.session_records(vault.root, finder))


# ----- the removal -------------------------------------------------------------------------------


def _commit(vault: Path, message: str, paths: list[str]) -> str:
    """Through the vault's own script. A long line isn't this change's to fix; a privacy finding stops the save."""
    from scout.action_items import retitle

    try:
        return retitle.git_safe_commit(vault, message, paths, lint_override="removing a name adds no text of its own")
    except (retitle.RetitleError, OSError) as e:
        raise RepoSyncError("commit_failed", f"refused: no commit landed ({e})") from e


def apply(
    root: Path,
    asked: str,
    also: Sequence[str] = (),
    *,
    confirm: str,
    reader: str = "owner",
    env: Mapping[str, str] | None = None,
    commit: da.Committer | None = None,
) -> Report:
    """Take the person out of the vault's present files. ``confirm`` is the :attr:`Removal.code` the owner saw. The
    result's ``removal`` says what was done; the rest of it is the vault looked through again afterwards."""
    from scout.repo_research import _git_busy

    headless_gate(os.environ if env is None else env, "Removing a person")
    root = root.resolve()
    with da._session(root, "removing a person"):
        if _git_busy(root):
            raise RepoSyncError(
                "git_busy",
                "refused: the vault is on no branch, or in the middle of a merge, rebase, cherry-pick or revert; "
                "finish that first. Nothing was changed",
            )
        vault = _open(root, reader)
        person = identify(vault, asked, also)
        files, _blind = nt.trace_files(root, nt.Finder(person), _linked(vault, person))
        history = nt.trace_history(root, nt.Finder(person))
        removal = work_out(vault, person, files, history)
        if not removal.any:
            raise Refused("nothing_to_do", "nothing here can be removed")
        if removal.code != confirm:
            raise Refused(
                "changed_since", "the files changed after the preview. Nothing was removed; run it again to see it anew"
            )
        if removal.ops:
            actions._sweep(root, [op.path for op in removal.ops], now=dt.datetime.now(dt.UTC))
            removal.commit = undo.commit_ops(
                root,
                removal.ops,
                f"scout: removed a person's name from {count(len(removal.files), 'file')}"
                if removal.files
                else "scout: stopped showing runs earlier changes that name a person",
                commit or _commit,
            )
        try:
            actions._write(root, removal.unsaved)
        except (ActionRefused, OSError):
            removal.notices.append(
                f"{', '.join(op.path for op in removal.unsaved)} couldn't be written: runs may still be shown what "
                "you undid, or a later import may bring the person back."
            )
        _untracked(vault, person, removal)
        removal.done = True
        _forget_derived(root, removal)
    after = _look(_open(root, reader), replace(person, rel=None), history)
    after.removal = removal
    return after


def _untracked(vault: _Vault, person: nt.Person, removal: Removal) -> None:
    """Change the logs and caches one by one: git has no copy of them, so one that changed meanwhile is left."""
    scrub = removal.scrub
    assert scrub is not None
    for rel in removal.untracked:
        state = actions._current(vault.root / rel)
        if state[0] == "absent":
            continue
        new = removal.moved.get(rel, rel)
        try:
            if rel == person.rel:
                ops = [_Op(rel, None, state[2], expect=state)]
            else:
                data = _scrubbed(scrub, rel, state[1])
                ops = [_Op(new, data, state[2], expect=state if new == rel else actions._ABSENT)]
                if new != rel:
                    ops.append(_Op(rel, None, state[2], expect=state))
            actions._write(vault.root, ops)
            removal.changed.append(new)
        except _Unsafe:
            removal.left[rel] = "properties"
        except (ActionRefused, OSError):
            removal.left[rel] = "changed"


def _forget_derived(root: Path, removal: Removal) -> None:
    """Delete what Scout made from the notes and makes again when asked: this vault's search indexes, in the owner's own
    folder, and agents' views under the git folder."""
    from scout import delegate_view
    from scout.kb import owner_folder
    from scout.kb.hook_paths import NOTE_INDEX_NAME

    failed = False
    try:
        if owner_folder.folder_path(NOTE_INDEX_NAME).is_dir():
            fd, _path = owner_folder.open_owner_folder(NOTE_INDEX_NAME)
            try:
                for name in os.listdir(fd):
                    if name.startswith(owner_folder.vault_key(root)):
                        os.unlink(name, dir_fd=fd)
            finally:
                os.close(fd)
    except OSError:
        failed = True
    views = delegate_view._git_dir(root) / delegate_view.VIEWS_DIR
    for base in sorted(views.iterdir()) if views.is_dir() and not views.is_symlink() else []:
        if base.is_symlink() or not base.is_dir():
            continue
        with delegate_view._locked(base):
            for folder in base.iterdir():
                if folder.is_dir() and not folder.is_symlink():
                    shutil.rmtree(folder, ignore_errors=True)
                    failed |= folder.exists()
    if failed:
        removal.notices.append(
            "Some of Scout's search indexes couldn't be deleted; they may hold the name until rebuilt."
        )
