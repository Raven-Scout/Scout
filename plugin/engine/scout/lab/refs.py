"""From note names to notes, for the Lab: the one place a name in a thread is turned into a link.

Link spellings follow :mod:`scout.kb.wikilinks`, with two differences. Nothing is guessed: a name that more than
one note answers to gives no link, where the KB export takes the first by path. And only file names and paths
count, not the names a note's frontmatter declares, so a note is read for its title or date alone.

A name is resolved over every note under ``knowledge-base/`` and only then tested for visibility, so a link to a
note the reader may not see is never re-pointed at a visible note of the same name.
"""

from __future__ import annotations

import datetime as _dt
import os
import re
import stat
from collections.abc import Callable, Mapping
from dataclasses import dataclass
from functools import cached_property
from pathlib import Path, PurePosixPath

from scout.kb.privacy import read_head
from scout.kb.wikilinks import WIKILINK_RE, frontmatter_head_info, norm_target, split_target, stem_keys
from scout.lab.model import Thread

_KB = "knowledge-base"
_ISO_DATE_RE = re.compile(r"\d{4}-\d{2}-\d{2}(?!\d)")

# A line's quote markers, then its indent, a list marker if it has one, and the text.
_LINE_RE = re.compile(r"((?:[ \t]*>)*)([ \t]*)((?:(?:[-*+]|\d+[.)])(?=[ \t]|$)[ \t]*)*)(.*)")
_FENCE_RE = re.compile(r"(`{3,}|~{3,})(.*)")
_HEADING_RE = re.compile(r"#{1,6}(?:[ \t]|$)")
_BACKTICKS_RE = re.compile(r"`+")
# What else holds text a plain name must not be linked in, masked after the wikilinks, in this order.
_UNLINKABLE_RES = (
    re.compile(r"\[\[[^\n]*"),  # a wikilink never closed
    re.compile(r"<!--[\s\S]*?(?:-->|\Z)"),
    re.compile(r"(?m)^[ \t]*\[[^\]\n]*\]:.*$"),  # a reference link's definition
    # A bracketed span, with the destination or reference after it if it is a link.
    re.compile(r"!?\[(?:[^\[\]]|\[[^\[\]]*\])*\](?:\([^()]*(?:\([^()]*\)[^()]*)*\)|\[[^\[\]]*\])?"),
    re.compile(r"<[^<>\n]*>"),
    re.compile(r"(?:\b[A-Za-z][A-Za-z0-9+.\-]*://|\bwww\.|\bmailto:)[^\s<>]*"),
)
_MASK = "\0"
_ITEM_RE = re.compile(r"[^,\n]+")


@dataclass(frozen=True)
class NoteRef:
    path: str  # vault-relative, "knowledge-base/…/x.md"
    title: str  # the H1, else the file stem

    def as_json(self) -> dict[str, str]:
        return {"path": self.path, "title": self.title}


@dataclass(frozen=True)
class _Head:
    title: str | None
    as_of: str | None


def _iso_date(value: str) -> str | None:
    """The ISO date ``value`` starts with, if it starts with a real one."""
    m = _ISO_DATE_RE.match(value)
    if m is None:
        return None
    try:
        return _dt.date.fromisoformat(m.group()).isoformat()
    except ValueError:
        return None


def _without_frontmatter(text: str) -> str:
    """``text`` after its frontmatter, so a ``# comment`` in the YAML is not taken for the H1."""
    lines = text.split("\n")
    if lines[0].strip() == "---":
        for i, line in enumerate(lines[1:], 1):
            if line.strip() == "---":
                return "\n".join(lines[i + 1 :])
    return text


class Notes:
    """The notes of a vault by name, and what a reader for whom ``visible(path)`` answers may be told of them."""

    def __init__(self, vault: Path, visible: Callable[[str], bool]) -> None:
        self._vault = vault
        self._visible = visible
        self._heads: dict[str, _Head] = {}

    @cached_property
    def _index(self) -> tuple[set[str], dict[str, set[str]]]:
        """Every note's path, and the paths behind each stem key. Symlinks and dot entries are not notes."""
        paths: set[str] = set()
        by_stem: dict[str, set[str]] = {}
        root = self._vault / _KB
        if root.is_symlink():
            return paths, by_stem
        for folder, dirs, files in os.walk(root, followlinks=False):
            dirs[:] = [d for d in dirs if not d.startswith(".")]
            for name in files:
                if name.startswith(".") or not name.endswith(".md"):
                    continue
                full = os.path.join(folder, name)
                try:
                    if not stat.S_ISREG(os.lstat(full).st_mode):
                        continue
                except OSError:
                    continue
                rel = Path(full).relative_to(self._vault).as_posix()
                paths.add(rel)
                for key in stem_keys(rel):
                    by_stem.setdefault(key, set()).add(rel)
        return paths, by_stem

    @property
    def paths(self) -> list[str]:
        """Every note's path, sorted."""
        return sorted(self._index[0])

    def candidates(self, target: str) -> list[str]:
        """Every path ``target`` could mean, sorted. ``#anchor``, ``|alias`` and ``.md`` are not part of the name."""
        name = split_target(target)
        if name.lower().endswith(".md"):
            name = name[:-3]
        *folders, stem = name.split("/")
        by_stem = self._index[1]
        found = by_stem.get(stem, set()) | by_stem.get(norm_target(stem), set())
        if folders:
            # Segment by segment: normalizing the whole path would let "a/b" name a note "a-b".
            want = [norm_target(part) or part for part in (*folders, stem)]
            found = {rel for rel in found if [norm_target(p) or p for p in rel[:-3].split("/")][-len(want) :] == want}
        return sorted(found)

    def resolve(self, target: str) -> str | None:
        """The one note ``target`` names, visible or not; None if there is none or more than one."""
        found = self.candidates(target)
        return found[0] if len(found) == 1 else None

    def ref(self, target: str) -> NoteRef | None:
        """The note ``target`` resolves to, if the reader may see it."""
        path = self.resolve(target)
        return None if path is None else self._ref_at(path)

    def as_of(self, path: str) -> str | None:
        """The date of the visible note at ``path``: its ``last_verified``, else its ``as_of``."""
        return self._head(path).as_of if self._may_name(path) else None

    def _may_name(self, path: str) -> bool:
        return path in self._index[0] and self._visible(path)

    def _ref_at(self, path: str) -> NoteRef | None:
        if not self._may_name(path):
            return None
        return NoteRef(path, self._head(path).title or PurePosixPath(path).stem)

    def _head(self, path: str) -> _Head:
        head = self._heads.get(path)
        if head is None:
            text = read_head(self._vault / path)[0] or ""
            props = frontmatter_head_info(text)[0]
            as_of = _iso_date(props.get("last_verified", "")) or _iso_date(props.get("as_of", ""))
            title = frontmatter_head_info(_without_frontmatter(text))[0].get("title")
            head = self._heads[path] = _Head(title, as_of)
        return head


def _blank(match: re.Match[str]) -> str:
    """The match masked out, its length and line breaks kept so positions in the text still hold."""
    return "".join("\n" if ch == "\n" else _MASK for ch in match.group())


def _mask_spans(block: str) -> str:
    """One block's text with its code spans masked: a run of backticks up to the next run of the same length."""
    runs = [m.span() for m in _BACKTICKS_RE.finditer(block)]
    i = 0
    while i < len(runs):
        start, end = runs[i]
        i += 1
        before = block[:start]
        if (len(before) - len(before.rstrip("\\"))) % 2:
            start += 1  # an escaped backtick is text; the rest of its run may still open a span
        if start == end:
            continue
        for j in range(i, len(runs)):
            if runs[j][1] - runs[j][0] == end - start:
                stop = runs[j][1]
                inside = "".join("\n" if ch == "\n" else _MASK for ch in block[start:stop])
                block = block[:start] + inside + block[stop:]
                i = j + 1
                break
    return block


@dataclass(frozen=True)
class _Fence:
    mark: str
    quotes: int  # how many ">" it is under
    indent: int  # the column of the fence, after the quote markers
    in_list: bool  # opened on a list marker's line, so it ends where the list item does

    def closed_by(self, quotes: int, indent: str, marker: str, rest: str) -> bool:
        m = _FENCE_RE.match(rest)
        return (
            m is not None
            and not marker
            and quotes == self.quotes
            and len(indent) <= self.indent + 3
            and m.group(1).startswith(self.mark)
            and not m.group(2).strip()
        )

    def ran_out(self, quotes: int, indent: str, rest: str) -> bool:
        """Whether the quote or list item holding the fence has ended, and the fence with it."""
        return quotes < self.quotes or (self.in_list and bool(rest) and len(indent) < self.indent)


def _mask_code(text: str) -> str:
    """``text`` with its fenced blocks and code spans masked. An unclosed fence runs to the end of what holds it.

    A code span is looked for within one block only: a blank line, a list marker, a heading, a fence or a change
    of quote depth ends it.
    """
    out: list[str] = []
    block: list[str] = []
    depth = 0
    fence: _Fence | None = None

    def end_block() -> None:
        if block:
            out.append(_mask_spans("\n".join(block)))
            block.clear()

    for line in text.split("\n"):
        parts = _LINE_RE.fullmatch(line.rstrip("\r"))
        assert parts is not None  # every part of the pattern may be empty
        quote_marks, indent, marker, rest = parts.groups()
        quotes = quote_marks.count(">")
        if fence is not None and not fence.ran_out(quotes, indent, marker + rest):
            if fence.closed_by(quotes, indent, marker, rest):
                fence = None
            out.append(_MASK * len(line))
            continue
        fence = None
        opener = _FENCE_RE.match(rest)
        if opener and not (opener.group(1)[0] == "`" and "`" in opener.group(2)):
            end_block()
            fence = _Fence(opener.group(1), quotes, len(indent) + len(marker), bool(marker))
            out.append(_MASK * len(line))
            continue
        heading = _HEADING_RE.match(rest) is not None
        if heading or marker or quotes != depth or not rest:
            end_block()
        depth = quotes
        block.append(line)
        if heading:
            end_block()
    end_block()
    return "\n".join(out)


def _mask_unlinkable(text: str) -> str:
    """``text`` (its code already masked) with links, URLs and markup masked too: what is left is prose."""
    text = WIKILINK_RE.sub(_blank, text)
    for pattern in _UNLINKABLE_RES:
        text = pattern.sub(_blank, text)
    return text


def _plain_mentions(prose: str, names: Mapping[str, str]) -> list[re.Match[str]]:
    """Where a name of ``names`` stands as a whole word: not part of a longer word, path, file name or tag."""
    if not names:
        return []
    either = "|".join(map(re.escape, sorted(names, key=len, reverse=True)))
    return list(re.finditer(rf"(?<![\w\-./\\#@!\[])(?:{either})(?![\w\-/\\#@]|\.\w)", prose))


def evidence_names(thread: Thread, notes: Notes) -> dict[str, str]:
    """``{file stem: path}`` of the thread's visible Evidence notes whose stem contains ``-``.

    A stem two notes share is left out: the plain word would not say which.
    """
    out: dict[str, str] = {}
    for evidence in thread.evidence:
        ref = notes.ref(evidence.target)
        if ref is None:
            continue
        stem = PurePosixPath(ref.path).stem
        if "-" in stem and notes.resolve(stem) == ref.path:
            out[stem] = ref.path
    return out


def refs_in(text: str, notes: Notes, names: Mapping[str, str], *, bare: bool = False) -> list[NoteRef]:
    """The visible notes ``text`` names, in reading order, each once.

    A note is named by a ``[[link]]`` or by a plain word of ``names``; with ``bare``, a comma-separated item of
    the prose is a link target too. Nothing inside code counts.
    """
    code_free = _mask_code(text)
    prose = _mask_unlinkable(code_free)
    found: list[tuple[int, str | None]] = [
        (m.start(), notes.resolve(m.group(1))) for m in WIKILINK_RE.finditer(code_free)
    ]
    found += [(m.start(), names[m.group()]) for m in _plain_mentions(prose, names)]
    if bare:
        found += [
            (m.start(), notes.resolve(m.group().strip())) for m in _ITEM_RE.finditer(prose) if _MASK not in m.group()
        ]
    refs: dict[str, NoteRef] = {}
    for _, path in sorted(found, key=lambda hit: hit[0]):
        ref = None if path is None else notes._ref_at(path)
        if ref is not None:
            refs.setdefault(ref.path, ref)
    return list(refs.values())


def link_plain_names(text: str, names: Mapping[str, str]) -> str:
    """``text`` with each plain mention of a name in ``names`` written as ``[[name]]``."""
    for m in reversed(_plain_mentions(_mask_unlinkable(_mask_code(text)), names)):
        text = f"{text[: m.start()]}[[{m.group()}]]{text[m.end() :]}"
    return text
