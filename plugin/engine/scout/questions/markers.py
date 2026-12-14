"""The question marker grammar: ``[needs:<reason>: <question>]`` and ``[needs:<reason> by <date>: <question>]``.

The reason comes from one closed list and each reason belongs to one kind, so the kind is never written. A marker
inside fenced or inline code is documentation, not a question. Anything that starts ``[needs:`` and does not parse
is reported as malformed, never silently dropped.

The question is one line of 8 to 300 characters ending in ``?``. It may hold ``[[wikilinks]]`` and action item tags
(``[#RENEW]``, 2 to 12 letters or digits); it holds no other ``[`` or ``]`` and no ``|``.
"""

from __future__ import annotations

import hashlib
import re
from dataclasses import dataclass
from datetime import date

QUESTION_MIN = 8
QUESTION_MAX = 300


@dataclass(frozen=True)
class Reason:
    key: str
    label: str


@dataclass(frozen=True)
class Kind:
    key: str
    label: str
    reasons: tuple[Reason, ...]


KINDS: tuple[Kind, ...] = (
    Kind(
        "gap",
        "Knowledge gap",
        (
            Reason("in-person", "Said in person"),
            Reason("head-only", "Only you know"),
            Reason("private-channel", "Outside Scout's reach"),
            Reason("pre-scout", "Before Scout"),
            Reason("ambiguous-record", "Records disagree"),
        ),
    ),
    Kind(
        "decision",
        "Your decision",
        (
            Reason("go-ahead", "Needs your go-ahead"),
            Reason("pick-one", "Your choice"),
            Reason("keep-or-drop", "Keep or drop"),
            Reason("standing-rule", "Your rule"),
        ),
    ),
    # Not writable in a marker: a row of today's digest that matches no marker.
    Kind("unsorted", "Unsorted", (Reason("digest", "From the digest"),)),
)

_KIND_OF: dict[str, str] = {r.key: k.key for k in KINDS for r in k.reasons}
MARKER_REASONS: tuple[str, ...] = tuple(r.key for k in KINDS if k.key != "unsorted" for r in k.reasons)


def kind_of(reason: str) -> str:
    """The kind key of ``reason``. ``KeyError`` for a reason outside the list."""
    return _KIND_OF[reason]


@dataclass(frozen=True)
class Marker:
    reason: str
    question: str
    line: int  # 1-based
    start: int  # offsets of the whole ``[needs:...]`` text
    end: int
    due: date | None = None


@dataclass(frozen=True)
class Malformed:
    line: int  # 1-based
    text: str


_OPEN = "[needs:"
_MARKER_RE = re.compile(
    r"\[needs:(" + "|".join(re.escape(r) for r in MARKER_REASONS) + r")(?: by (\d{4}-\d\d-\d\d))?:[ \t]*"
    r"((?:[^\[\]|\n]|\[\[[^\[\]\n]*\]\]|\[#[A-Za-z0-9]{2,12}\])+)\]"
)
_FENCE_RE = re.compile(r"^ {0,3}(`{3,}|~{3,})")
_INLINE_CODE_RE = re.compile(r"(?<!`)(`+)(?!`)(.+?)(?<!`)\1(?!`)")
_MALFORMED_CAP = 300


def _mask_code(text: str) -> str:
    """``text`` with fenced blocks and inline code spans blanked (same length, newlines kept)."""
    out: list[str] = []
    fence: str | None = None
    for raw in text.split("\n"):
        m = _FENCE_RE.match(raw)
        if fence is None:
            if m:
                fence = m.group(1)
                out.append(" " * len(raw))
                continue
            out.append(_INLINE_CODE_RE.sub(lambda s: " " * len(s.group(0)), raw))
        else:
            if m and m.group(1)[0] == fence[0] and len(m.group(1)) >= len(fence) and raw.strip() == m.group(1):
                fence = None
            out.append(" " * len(raw))
    return "\n".join(out)


def _valid_date(raw: str) -> date | None:
    try:
        return date.fromisoformat(raw)
    except ValueError:
        return None


def find(text: str) -> tuple[list[Marker], list[Malformed]]:
    """Every marker in ``text`` and every ``[needs:`` that is not a valid one. Code is skipped."""
    masked = _mask_code(text)
    found: list[Marker] = []
    bad: list[Malformed] = []
    pos = 0
    while (at := masked.find(_OPEN, pos)) != -1:
        line = masked.count("\n", 0, at) + 1
        m = _MARKER_RE.match(masked, at)
        marker: Marker | None = None
        if m:
            question = m.group(3).strip()
            due = _valid_date(m.group(2)) if m.group(2) else None
            if QUESTION_MIN <= len(question) <= QUESTION_MAX and question.endswith("?") and (not m.group(2) or due):
                marker = Marker(m.group(1), question, line, m.start(), m.end(), due)
        if marker:
            found.append(marker)
            pos = marker.end
            continue
        eol = masked.find("\n", at)
        eol = len(masked) if eol == -1 else eol
        nxt = masked.find(_OPEN, at + len(_OPEN), eol)  # a later marker on this line is not part of this one
        end = m.end() if m else (eol if nxt == -1 else nxt)
        bad.append(Malformed(line, text[at:end][:_MALFORMED_CAP]))
        pos = max(end, at + len(_OPEN))
    return found, bad


def normalize(text: str) -> str:
    """Lowercase, drop everything but letters, digits and spaces, collapse spaces."""
    kept = "".join(c for c in text.lower() if c.isalnum() or c.isspace())
    return " ".join(kept.split())


def _id(seed: str) -> str:
    return "q-" + hashlib.sha256(seed.encode("utf-8")).hexdigest()[:12]


def question_id(file: str, question: str) -> str:
    """Stable id of a marker question: the vault-relative file and the normalized question; the reason is left out."""
    return _id(f"{file}\n{normalize(question)}")


def digest_id(text: str) -> str:
    """Id of a digest row: no file lasts, so only its normalized text."""
    return _id(f"digest\n{normalize(text)}")
