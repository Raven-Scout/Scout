"""Where the vault uses a note's name: its links, the graph's ``target:`` lines and plain mentions.

Only finds; it changes nothing and knows nothing of what a caller does with a use (:mod:`scout.kb.rename` rewrites
them). It works on texts the caller read, so the caller decides which notes are looked at and for which reader.

Links resolve as :mod:`scout.kb.wikilinks` has them: any spelling a note answers to, by path, file name, or a name its
frontmatter declares. One difference, on purpose: where several notes answer to a spelling, that module takes the
first by path, and here the use is **unclear** (``certain`` False). A bare ``[[Alex]]`` with two Alexes says nothing
about which one was meant, and a caller must not guess.

- ``link``: ``[[target#heading|display]]``, embeds included, in the body or the frontmatter;
- ``path``: a Markdown link or reference to the note's file, ``[text](../people/alex.md)``;
- ``target``: a relationship's plain ``target: Alex Smith`` in the frontmatter;
- ``marker``: ``%%privacy:allow alex%%``, which names a private note by its file name.

Links inside code are only counted (:func:`in_code`), and names in running text too (:func:`mentions`): there the same
words may be someone else.
"""

from __future__ import annotations

import posixpath
import re
from collections.abc import Collection, Iterator, Mapping
from dataclasses import dataclass, field
from urllib.parse import unquote

import yaml

from scout.kb.outbound import ALLOW_MARKER
from scout.kb.privacy import classifier_block
from scout.kb.wikilinks import (
    FENCE_RE,
    HEADING_RE,
    INLINE_CODE_RE,
    WIKILINK_RE,
    frontmatter_head_info,
    norm_target,
    path_keys_for_md,
    split_target,
)

KB = "knowledge-base/"
MIN_MENTION_CHARS = 3
_MD_LINK = re.compile(r"\]\([ \t]*(<[^<>\n]*>|[^\s()<>]+)|^[ ]{0,3}\[[^\]\n]+\]:[ \t]*(<[^<>\n]*>|\S+)", re.MULTILINE)
_BLOCK_ID = re.compile(r"(?:^|\s)\^([A-Za-z0-9-]+)\s*$")
_SCHEME = re.compile(r"[A-Za-z][A-Za-z0-9+.-]*:")
_TARGET = re.compile(
    r"(?:^|[\s{,-])target[ \t]*:[ \t]+(\"(?:[^\"\\\n]|\\.)*\"|'(?:[^'\n]|'')*'|[^\s\"'\[{,}#][^,}\n#]*)", re.MULTILINE
)


@dataclass(frozen=True)
class Use:
    """One use of a name: ``text[start:end]`` is what names the note (a link's whole inside, display included)."""

    kind: str  # link | path | target | marker
    start: int
    end: int
    target: str  # the spelling it uses, without heading and display
    line: int
    certain: bool = True


@dataclass(frozen=True)
class Names:
    """What one note is called."""

    rel: str
    name: str | None = None  # frontmatter ``name:``, as declared
    declared: tuple[str, ...] = ()  # every name its frontmatter declares, aliases included

    @property
    def stem(self) -> str:
        return posixpath.basename(self.rel)[:-3]

    @property
    def paths(self) -> frozenset[str]:
        """The spellings of its path that can only be this note."""
        full = self.rel[:-3]
        short = full.removeprefix(KB)
        return frozenset(p for p in (full, short, self.rel, short + ".md") if "/" in p)


@dataclass
class NameIndex:
    """Every spelling of every note given, to the notes that answer to it."""

    notes: dict[str, Names] = field(default_factory=dict)
    keys: dict[str, set[str]] = field(default_factory=dict)
    by_name: dict[str, set[str]] = field(default_factory=dict)

    @classmethod
    def of(cls, texts: Mapping[str, str]) -> NameIndex:
        out = cls()
        for rel, text in texts.items():
            if rel.endswith(".md"):
                out.add(names_of(rel, text))
        return out

    def add(self, names: Names) -> None:
        self.notes[names.rel] = names
        for key in path_keys_for_md(names.rel, list(names.declared)):
            self.keys.setdefault(key, set()).add(names.rel)
        if names.name:
            self.by_name.setdefault(names.name, set()).add(names.rel)

    def without(self, rel: str) -> NameIndex:
        """This index with ``rel`` gone; the original is left as it was."""
        keys = {k: v - {rel} for k, v in self.keys.items()}
        names = {k: v - {rel} for k, v in self.by_name.items()}
        return NameIndex({r: n for r, n in self.notes.items() if r != rel}, keys, names)

    def owners(self, spelling: str) -> set[str]:
        """Every note that answers to ``spelling``, as written or normalized."""
        norm = norm_target(spelling)
        return self.keys.get(spelling, set()) | (self.keys.get(norm, set()) if norm else set())

    def one(self, spelling: str) -> str | None:
        """The one note ``spelling`` can only mean, or None."""
        found = self.owners(spelling)
        if len(found) == 1:
            return next(iter(found))
        exact = [rel for rel in found if spelling in self.notes[rel].paths]
        return exact[0] if len(exact) == 1 else None


def names_of(rel: str, text: str) -> Names:
    _props, declared = frontmatter_head_info(text.removeprefix("\ufeff").replace("\r\n", "\n"))
    return Names(rel, _name_field(text), tuple(declared))


def _name_field(text: str) -> str | None:
    from scout.kb.privacy import load_frontmatter_yaml

    block = classifier_block(text)
    if not block or not any(line.startswith("name") for line in block):
        return None
    try:
        data = load_frontmatter_yaml("\n".join(block))
    except (yaml.YAMLError, ValueError, TypeError):
        return None
    name = data.get("name") if isinstance(data, dict) else None
    return name.strip() or None if isinstance(name, str) else None


def frontmatter_end(text: str) -> int:
    """The offset right after the frontmatter's closing fence line, 0 when there is none."""
    block = classifier_block(text)
    if block is None:
        return 0
    return sum(len(line) for line in text.splitlines(keepends=True)[: len(block) + 2])


def mask_code(text: str) -> str:
    """``text`` with what :func:`~scout.kb.wikilinks.strip_code` strips blanked out instead, every offset kept."""
    out: list[str] = []
    fence = ""
    for line in text.split("\n"):
        m = FENCE_RE.match(line)
        if m and (not fence or m.group(1) == fence):
            fence = "" if fence else m.group(1)
            out.append(" " * len(line))
        elif fence:
            out.append(" " * len(line))
        else:
            out.append(INLINE_CODE_RE.sub(lambda c: " " * len(c.group(0)), line))
    return "\n".join(out)


def links(text: str) -> Iterator[tuple[int, int, str]]:
    """``(start, end, target)`` of the inside of every ``[[...]]`` outside code."""
    if "[[" not in text:
        return
    for m in WIKILINK_RE.finditer(mask_code(text)):
        target = split_target(text[m.start(1) : m.end(1)])
        if target:
            yield m.start(1), m.end(1), target


def file_links(rel: str, text: str) -> Iterator[tuple[int, int, str, str]]:
    """``(start, end, as written, vault path it names)`` of every Markdown link to a file, outside code. The span
    leaves out a ``#heading`` and any ``<>``."""
    if "](" not in text and "]:" not in text:
        return
    folder = posixpath.dirname(rel)
    for m in _MD_LINK.finditer(mask_code(text)):
        group = 1 if m.group(1) is not None else 2
        start, end = m.span(group)
        if text[start] == "<":
            start, end = start + 1, end - 1
        raw = text[start:end].split("#", 1)[0]
        if not raw or _SCHEME.match(raw) or raw.startswith("//"):
            continue
        path = unquote(raw)
        full = path.lstrip("/") if path.startswith("/") else posixpath.join(folder, path)
        yield start, start + len(raw), raw, posixpath.normpath(full)


def without_links(text: str) -> str:
    """``text`` with the inside of every link, ``target:`` and marker taken out: equal for two versions of a file
    that differ only in what their links say."""
    masked = mask_code(text)
    spans = [(start, end) for start, end, _target in links(text)]
    spans += [m.span(1 if m.group(1) is not None else 2) for m in _MD_LINK.finditer(masked)]
    spans += [(start, end) for start, end, _value in _targets(text)]
    spans += [m.span(1) for m in ALLOW_MARKER.finditer(text)]
    out, at = [], 0
    for start, end in sorted(spans):
        if start >= at:
            out.append(text[at:start])
        at = max(at, end)
    return "\0".join([*out, text[at:]])


def headings(text: str) -> set[str]:
    """What a ``#heading`` in a link may name in this note: its headings and block ids, as :func:`heading_key`."""
    lines = mask_code(text[frontmatter_end(text) :]).split("\n")
    found = {heading_key(m.group(2)) for line in lines if (m := HEADING_RE.match(line.rstrip("\r")))}
    return found | {"^" + m.group(1).casefold() for line in lines if (m := _BLOCK_ID.search(line))}


def heading_key(heading: str) -> str:
    """One form for a heading as written, as Obsidian links it and as a Markdown link's ``#slug``."""
    heading = unquote(heading).rsplit("#", 1)[-1].strip()
    if heading.startswith("^"):
        return heading.casefold()
    return "".join(c for c in heading.casefold() if c.isalnum())


def heading_links(index: NameIndex, rel: str, text: str, note: str) -> Iterator[tuple[int, str]]:
    """``(line, heading_key)`` of every link to a heading or block of ``note`` in the file at ``rel``; when that is the
    note itself, those that name only the heading too."""
    masked = mask_code(text)
    for m in WIKILINK_RE.finditer(masked):
        whole = text[m.start(1) : m.end(1)].replace("\\|", "|").split("|", 1)[0]
        target, _hash, heading = whole.partition("#")
        if heading and (index.one(target.strip()) == note if target.strip() else rel == note):
            yield text.count("\n", 0, m.start()) + 1, heading_key(heading)
    folder = posixpath.dirname(rel)
    for m in _MD_LINK.finditer(masked):
        raw = text[m.start(1) : m.end(1)] if m.group(1) is not None else text[m.start(2) : m.end(2)]
        path, _hash, heading = raw.strip("<>").partition("#")
        if not heading or _SCHEME.match(path) or path.startswith("//"):
            continue
        path = unquote(path)
        full = path.lstrip("/") if path.startswith("/") else posixpath.join(folder, path)
        if posixpath.normpath(full) == note if path else rel == note:
            yield text.count("\n", 0, m.start()) + 1, heading_key(heading)


def _targets(text: str) -> Iterator[tuple[int, int, str]]:
    """``(start, end, value)`` of each plain ``target:`` in the frontmatter; one holding a link is a link."""
    end = frontmatter_end(text)
    if not end:
        return
    for m in _TARGET.finditer(text, 0, end):
        raw = m.group(1).rstrip()
        if "[[" in raw:
            continue
        try:
            value = yaml.safe_load(raw)
        except yaml.YAMLError:
            continue
        if isinstance(value, str) and value.strip():
            yield m.start(1), m.start(1) + len(raw), value.strip()


def uses(index: NameIndex, rel: str, text: str, note: str) -> list[Use]:
    """Every use of ``note``'s name in ``text`` (the file at ``rel``), in reading order. Those another note answers to
    as well are not ``certain``."""
    out: list[Use] = []

    def add(kind: str, start: int, end: int, target: str, certain: bool) -> None:
        out.append(Use(kind, start, end, target, text.count("\n", 0, start) + 1, certain))

    for start, end, target in links(text):
        if note in index.owners(target):
            meant = index.one(target)
            if meant in (None, note):
                add("link", start, end, target, meant == note)
    for start, end, raw, path in file_links(rel, text):
        if path == note:
            add("path", start, end, raw, True)
    for start, end, value in _targets(text):
        named = index.by_name.get(value, set())  # the graph takes an entity's own name first
        if named and note not in named:
            continue
        if note in index.owners(value):
            add("target", start, end, value, named == {note} or index.one(value) == note)
    stem = index.notes[note].stem
    if "%%" in text:
        same = {n.rel for n in index.notes.values() if n.stem.casefold() == stem.casefold()}
        for m in ALLOW_MARKER.finditer(text):
            if m.group(1).casefold() == stem.casefold():
                add("marker", m.start(1), m.end(1), m.group(1), same == {note})
    return sorted(out, key=lambda u: u.start)


def in_code(index: NameIndex, text: str, note: str) -> int:
    """How many links to ``note`` stand in code, where they are an example and no link."""
    if "[[" not in text or "`" not in text and "~~~" not in text:
        return 0
    masked = mask_code(text)
    return sum(
        masked[m.start()] != "["
        for m in WIKILINK_RE.finditer(text)
        if (target := split_target(m.group(1))) and index.one(target) == note
    )


def name_pattern(names: Collection[str]) -> re.Pattern[str] | None:
    """The names as whole words in any letter case, their parts apart by spaces, ``-`` or ``_``."""
    forms = []
    for name in names:
        words = [w for w in re.split(r"[\s_-]+", name) if w]
        if len(name) >= MIN_MENTION_CHARS and words:
            forms.append(r"[\s_-]+".join(re.escape(w) for w in words))
    if not forms:
        return None
    longest_first = sorted(set(forms), key=len, reverse=True)
    return re.compile(rf"(?<![^\W_])(?:{'|'.join(longest_first)})(?![^\W_])", re.IGNORECASE)


def mentions(pattern: re.Pattern[str], text: str) -> list[int]:
    """The line of each mention in ``text`` outside ``[[links]]``. The same words may mean someone else."""
    if not pattern.search(text):
        return []
    plain = WIKILINK_RE.sub(lambda m: re.sub(r"[^\n]", "\0", m.group(0)), text)
    return [text.count("\n", 0, m.start()) + 1 for m in pattern.finditer(plain)]
