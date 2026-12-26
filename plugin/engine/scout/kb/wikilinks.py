"""Body ``[[wikilink]]`` parsing and resolution between notes: the one implementation.

The property-graph export (:mod:`scout.kb.export_jsonl`, behind ``kb export``,
``kb link-gaps``, the ranked walk and the RelateDB backend) and the note index
(:mod:`scout.kb.note_index`, behind ``kb backlinks``) both call this module, so a
link resolves to the same note whichever of them answers.

A note is linkable by every spelling :func:`path_keys_for_md` gives it: its path
with and without ``.md``, every trailing run of path segments, its stem, the
names its frontmatter declares (``name``, ``aka``, ``title``, ``aliases``), and
each of those through :func:`norm_target`. When several notes share a key, the
first by path wins (:func:`resolve_target`). A link resolves on its target as
written first, then on its normalized form; a markdown note wins over an
attachment.

Other ``[[...]]`` readers have their own rules on purpose and stay apart: the
ontology resolves relationship targets to entities (:mod:`scout.kb.name_resolution`),
lint and the agent query tool follow Obsidian's stem-only resolution, and the
outbound and rendering code only find or rewrite link text.
"""

from __future__ import annotations

import bisect
import os
import re
import unicodedata
from collections.abc import Callable
from dataclasses import dataclass
from functools import lru_cache

FENCE_RE = re.compile(r"^\s*(```|~~~)")
INLINE_CODE_RE = re.compile(r"`[^`\n]*`")
WIKILINK_RE = re.compile(r"\[\[([^\[\]]+?)\]\]")
NEWLINE_RE = re.compile(r"\n")
HEADING_RE = re.compile(r"^(#{1,6})\s+(.+?)\s*#*\s*$")
ISSUE_ID_RE = re.compile(r"^[A-Z][A-Z0-9]{1,7}-\d{1,6}$")
MEMORY_SLUG_RE = re.compile(r"^(project|feedback|user|reference)_[a-z0-9_]+$")

_FM_SCALAR_RE = re.compile(r"^(last_verified|as_of|date|status|visibility):\s*(.+)$")
_FM_NAME_KEYS_RE = re.compile(r"^(name|aka|title|aliases):\s*(.*)$")
_FM_LIST_ITEM_RE = re.compile(r"^\s*-\s+(.+?)\s*$")
_NON_ALNUM_RE = re.compile(r"[^a-z0-9]+")

# Kept per link: the first lines and sections of a note's links to one target.
MAX_LINES = 20
MAX_SECTIONS = 10
SECTION_WIDTH = 120


@lru_cache(maxsize=65536)
def norm_target(value: str) -> str:
    """Normalized lookup key matching Scout's dangling-link convention.

    Cached: a compile asks for the same link targets and stems tens of thousands of times.
    """
    decomposed = unicodedata.normalize("NFKD", value.strip().lower())
    stripped = "".join(ch for ch in decomposed if not unicodedata.combining(ch))
    return _NON_ALNUM_RE.sub("-", stripped).strip("-")


def strip_code(text: str) -> str:
    """Strip fenced code blocks and inline code spans while preserving line numbers."""
    out: list[str] = []
    in_fence = False
    fence_tok = ""
    for line in text.split("\n"):
        m = FENCE_RE.match(line)
        if m:
            tok = m.group(1)
            if not in_fence:
                in_fence = True
                fence_tok = tok
                out.append("")
                continue
            if tok == fence_tok:
                in_fence = False
                fence_tok = ""
                out.append("")
                continue
        out.append("" if in_fence else INLINE_CODE_RE.sub("", line))
    return "\n".join(out)


def split_target(raw: str) -> str:
    """Extract target from ``[[target#anchor|alias]]`` (including table ``\\|`` pipes)."""
    target = raw.replace("\\|", "|").split("|", 1)[0]
    return target.split("#", 1)[0].strip()


def _clean_scalar(raw: str) -> str:
    val = raw.strip()
    if len(val) >= 2 and val[0] == val[-1] and val[0] in "\"'":
        return val[1:-1].strip()
    return val.split(" #", 1)[0].strip()


def frontmatter_head_info(text: str) -> tuple[dict[str, str], list[str]]:
    """Extract scalar properties, first H1 title, and resolvable frontmatter names."""
    props: dict[str, str] = {}
    names: list[str] = []
    lines = text.split("\n")
    if lines and lines[0].strip() == "---":
        in_list = False
        for line in lines[1:80]:
            if line.strip() == "---":
                break
            if in_list:
                item = _FM_LIST_ITEM_RE.match(line)
                if item:
                    cleaned = _clean_scalar(item.group(1))
                    if cleaned:
                        names.append(cleaned)
                    continue
                in_list = False
            sm = _FM_SCALAR_RE.match(line)
            if sm and sm.group(1) not in props:
                cleaned = _clean_scalar(sm.group(2))
                if cleaned:
                    props[sm.group(1)] = cleaned
            nm = _FM_NAME_KEYS_RE.match(line)
            if nm:
                val = nm.group(2).strip()
                if not val or val.startswith("#"):
                    in_list = True
                elif val.startswith("[") and "]" in val:
                    inner = val[1 : val.index("]")]
                    for part in inner.split(","):
                        cleaned = _clean_scalar(part)
                        if cleaned:
                            names.append(cleaned)
                else:
                    cleaned = _clean_scalar(val)
                    if cleaned and cleaned not in ("null", "~", "[]", "|", ">"):
                        names.append(cleaned)
    for line in lines:
        if line.startswith("# "):
            props["title"] = line[2:].strip()
            break
    return props, names


def stem_keys(rel: str) -> set[str]:
    """The keys by which a bare ``[[stem]]`` names the note at ``rel``: two notes sharing one make it ambiguous."""
    stem = os.path.basename(rel)[:-3]
    return {k for k in (stem, norm_target(stem)) if k}


def path_keys_for_md(rel: str, extra_names: list[str]) -> set[str]:
    """Every spelling by which a markdown note at ``rel`` can be linked."""
    no_ext = rel[:-3]
    stem = os.path.basename(no_ext)
    keys: set[str] = {rel, no_ext, stem, norm_target(stem)}
    parts_no_ext = no_ext.split("/")
    parts_full = rel.split("/")
    for i in range(len(parts_no_ext)):
        sub_no_ext = "/".join(parts_no_ext[i:])
        sub_full = "/".join(parts_full[i:])
        keys.add(sub_no_ext)
        keys.add(norm_target(sub_no_ext))
        keys.add(sub_full)
        keys.add(norm_target(sub_full))
    for nm in extra_names:
        keys.add(nm)
        keys.add(norm_target(nm))
    keys.discard("")
    return keys


def path_keys_for_attachment(rel: str) -> set[str]:
    parts = rel.split("/")
    keys: set[str] = set()
    for i in range(len(parts)):
        sub = "/".join(parts[i:])
        keys.add(sub)
        keys.add(norm_target(sub))
    keys.discard("")
    return keys


@dataclass(frozen=True)
class BodyLink:
    """One ``[[...]]`` in a note's body, outside code: its target (``""`` for ``[[#anchor]]``), line and section."""

    target: str
    line: int
    section: str


def body_links(text: str) -> list[BodyLink]:
    """Every body wikilink of ``text`` in reading order, code blocks and inline code left out."""
    stripped = strip_code(text)
    line_starts = [0] + [m.end() for m in NEWLINE_RE.finditer(stripped)]
    headings_by_line: list[str] = []
    current_heading = ""
    for ln in stripped.split("\n"):
        hm = HEADING_RE.match(ln)
        if hm:
            current_heading = hm.group(2)[:SECTION_WIDTH]
        headings_by_line.append(current_heading)
    out: list[BodyLink] = []
    for m in WIKILINK_RE.finditer(stripped):
        lineno = bisect.bisect_right(line_starts, m.start())
        section = headings_by_line[lineno - 1] if lineno >= 1 else ""
        out.append(BodyLink(split_target(m.group(1)), lineno, section))
    return out


def resolve_target(target: str, owner: Callable[[str], str | None]) -> str | None:
    """The note ``target`` resolves to: as written, else normalized.

    ``owner`` maps a key to the first note by path holding it, among the notes the reader sees.
    """
    norm = norm_target(target)
    return owner(target) or (owner(norm) if norm else None)


def is_ambiguous(target: str, stem_candidates: Callable[[str], set[str]]) -> bool:
    """A bare ``[[name]]`` (no ``/``) that more than one note's stem answers to."""
    if "/" in target:
        return False
    norm = norm_target(target)
    return len(stem_candidates(target) | stem_candidates(norm)) > 1


class LinkAggregate:
    """A note's links to one target, as ``kb backlinks`` and the export report them."""

    __slots__ = ("ambiguous", "count", "lines", "sections")

    def __init__(self) -> None:
        self.count = 0
        self.lines: list[int] = []
        self.sections: list[str] = []
        self.ambiguous = False

    def add(self, line: int, section: str, ambiguous: bool) -> None:
        self.count += 1
        if len(self.lines) < MAX_LINES:
            self.lines.append(line)
        if section and section not in self.sections and len(self.sections) < MAX_SECTIONS:
            self.sections.append(section)
        self.ambiguous = self.ambiguous or ambiguous

    def to_json(self) -> dict[str, object]:
        return {"count": self.count, "lines": self.lines, "sections": self.sections, "ambiguous": self.ambiguous}
