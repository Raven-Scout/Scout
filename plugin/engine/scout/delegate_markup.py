"""Markup in an agent's text, and in the notes its edits change (#550 V4; Phase 0 of the delegate-inbox
bulk-review spec, holes H1 and H2).

One tokenizer serves two rules:

- **Agent text holds no markup** (:func:`banned`). Every text field of a proposal (an observation's text,
  ``about`` and ``source``, a comment, a note edit's ``new`` and ``reason``) is refused when it holds any token
  below, after NFKC folding, so a full-width ``／／==<<`` counts as ``//==<<``.
- **A note edit keeps the note's structure** (:func:`check_edits`). An edit's ``old`` may not intersect a
  construct (the span a token opens: a whole owner directive, comment or code block, a wikilink, a link's
  target, an HTML tag, a task-tag or callout line), no two edits may touch, and the body's token sequence after
  all the edits must equal the one before. So edits can't change markup one at a time (an ``old`` inside it),
  nor together (three adjacent edits writing ``//==``, ``<< … >>==`` and ``//``), nor with the note's own
  neighbouring bytes (``Talk to Bob`` becoming ``[x] Talk to Bob`` after an existing ``- ``).

The tokens are listed, but the rule they serve fails closed: the composed check compares the whole body's
tokens, whatever an edit's own text looked like, and a construct that never closes runs to the end of the body.

Tokens (case-insensitive; the owner-directive markers and ``scout: user:`` match with any whitespace inside):

==================  =========================================================================
``directive``       ``//==<<`` and ``>>==//``: the owner's instruction to runs
``comment``         ``<!--`` and ``-->``; ``%%`` (an Obsidian comment, or ``%%privacy:allow%%``)
``owner_comment``   ``scout: user:``: the owner's inline comment (``changes/inline.py``)
``agent_mark``      ``[from-agent``: Scout's own mark
``link``            ``[[``, ``]]``, ``![``, ``![[``, ``](``
``tag``, ``callout``  ``[#`` (a task's tag) and ``[!`` (a callout's header)
``html``            ``<`` before a letter, ``/``, ``!`` or ``?``: a raw HTML tag or an autolink
``fence``           a line opening with ``` or ~~~ (in a quote or a list item too)
``checkbox``        a list item's ``[ ]``, ``[x]`` (any one character) at a line's start
==================  =========================================================================

Agent text also may not hold ``` or ~~~ anywhere (:data:`_FENCE_RUN`), where a note would only count them at a
line's start.
"""

from __future__ import annotations

import re
import unicodedata
from collections.abc import Iterator, Sequence


def _spaced(literal: str) -> str:
    return r"\s*".join(re.escape(ch) for ch in literal)


_LIST = r"(?:[-*+]|\d{1,9}[.)])"
_TOKENS: tuple[tuple[str, str], ...] = (
    ("directive_open", _spaced("//==<<")),
    ("directive_close", _spaced(">>==//")),
    ("comment_open", r"<!--"),
    ("comment_close", r"-->"),
    ("obsidian_comment", r"%%"),
    ("owner_comment", r"scout\s*:\s*user\s*:"),
    ("agent_mark", r"\[\s*from-agent"),
    ("embed", r"!\[\[?"),
    ("wikilink_open", r"\[\["),
    ("wikilink_close", r"\]\]"),
    ("link_target", r"\]\("),
    ("tag", r"\[#"),
    ("callout", r"\[!"),
    ("html", r"<[a-z/!?]"),
    ("fence", rf"^[ \t>]*(?:{_LIST}[ \t]+)*(?:`{{3,}}|~{{3,}})"),
    ("checkbox", rf"^[ \t>]*{_LIST}[ \t]*\[[^\]\n]\]"),
)
TOKEN_RE = re.compile("|".join(f"(?P<{name}>{pattern})" for name, pattern in _TOKENS), re.IGNORECASE | re.MULTILINE)
KINDS = tuple(name for name, _ in _TOKENS)
_FENCE_RUN = re.compile(r"`{3}|~{3}")
# A construct a token opens and its closer ends: everything between is the construct's.
_PAIRS = {"directive_open": "directive_close", "comment_open": "comment_close", "obsidian_comment": "obsidian_comment"}
# A construct that is its whole line: an edit may not touch the line, nor the line breaks around it.
_WHOLE_LINE = frozenset({"tag", "callout", "owner_comment", "agent_mark"})


def fold(text: str) -> str:
    """``text`` as the tokens are looked for: NFKC, so a full-width or compatibility form reads as its ASCII."""
    return unicodedata.normalize("NFKC", text)


def tokens(text: str) -> list[str]:
    """The kinds of the tokens in ``text`` (folded), in order."""
    return [m.lastgroup or "" for m in TOKEN_RE.finditer(fold(text))]


def banned(text: str) -> str | None:
    """The first kind of markup ``text`` holds (a :data:`KINDS` name, or ``fence`` for ``` or ~~~ anywhere), or
    None when it holds none."""
    folded = fold(text)
    found = TOKEN_RE.search(folded)
    if found is not None:
        return found.lastgroup
    return "fence" if _FENCE_RUN.search(folded) else None


def _fence_run(line: str) -> str:
    """A fence line's backtick or tilde run."""
    found = re.search(r"`{3,}|~{3,}", line)
    return found.group() if found else ""


def _closes(body: str, t: re.Match[str], run: str) -> bool:
    """Whether fence token ``t`` closes a block ``run`` opened: the same character, at least as long, and
    nothing but spaces after it on its line (CommonMark's closing fence)."""
    if t.lastgroup != "fence":
        return False
    other = _fence_run(t.group())
    stop = body.find("\n", t.end())
    rest = body[t.end() : len(body) if stop < 0 else stop]
    return other[:1] == run[:1] and len(other) >= len(run) and not rest.strip()


def constructs(body: str) -> Iterator[tuple[int, int, str]]:
    """``(start, end, kind)`` of each construct in ``body`` (raw, not folded: positions are the body's). A pair
    (directive, comment, ``%%``, code fence) spans its opener to its closer, or to the end of the body when it
    never closes; tokens between them belong to it and open nothing. Line-based tokens (a fence, a checkbox, a
    whole-line construct) take the line break before them, so an ``old`` can't join their line to the one above."""
    found = list(TOKEN_RE.finditer(body))
    end = len(body)

    def line(a: int, b: int) -> tuple[int, int]:
        start = body.rfind("\n", 0, a)
        stop = body.find("\n", b)
        return max(start, 0), end if stop < 0 else stop + 1

    i = 0
    while i < len(found):
        m = found[i]
        kind, (a, b) = m.lastgroup or "", m.span()
        if kind in _PAIRS:
            j = next((k for k in range(i + 1, len(found)) if found[k].lastgroup == _PAIRS[kind]), None)
            if j is None:
                yield a, end, kind
                return
            yield a, found[j].end(), kind
            i = j + 1
            continue
        if kind == "fence":
            run = _fence_run(m.group())
            start = line(a, b)[0]
            j = next((k for k in range(i + 1, len(found)) if _closes(body, found[k], run)), None)
            if j is None:
                yield start, end, kind
                return
            yield start, line(*found[j].span())[1], kind
            i = j + 1
            continue
        if kind == "wikilink_open" or (kind == "embed" and m.group().endswith("[[")):
            _start, line_end = line(a, b)
            close = body.find("]]", b, line_end)
            yield a, (close + 2 if close >= 0 else line_end), kind
        elif kind == "link_target":
            _start, line_end = line(a, b)
            depth, at = 1, b
            while at < line_end and depth:
                depth += {"(": 1, ")": -1}.get(body[at], 0)
                at += 1
            yield a, at if depth == 0 else line_end, kind
        elif kind == "html":
            close = body.find(">", b)
            yield a, (close + 1 if close >= 0 else end), kind
        elif kind in _WHOLE_LINE:
            yield *line(a, b), kind
        elif kind == "checkbox":
            yield line(a, b)[0], b, kind
        else:  # a closer with no opener, an image's ![
            yield a, b, kind
        i += 1


class MarkupError(ValueError):
    """An edit that would touch or make markup. ``edit`` is the 1-based edit it is about, or None for the
    composed result. The message names no text from the note."""

    def __init__(self, message: str, edit: int | None = None) -> None:
        super().__init__(message)
        self.edit = edit


def check_edits(text: str, body_start: int, spans: Sequence[tuple[int, int]], result: str) -> None:
    """Refuse (:class:`MarkupError`) edits of ``text``, at ``spans`` (``(start, end)`` of each ``old``, in edit
    order, all at or after ``body_start``), whose ``result`` (the text with every edit made) would change the
    note's markup: two edits that touch, an ``old`` that intersects a construct, or a body whose token sequence
    isn't the one before. ``result``'s body starts at ``body_start`` too: the edits leave the frontmatter alone."""
    ordered = sorted((a, b, n) for n, (a, b) in enumerate(spans, 1))
    for (_a, end, _n), (nxt, _b, m) in zip(ordered, ordered[1:], strict=False):
        if nxt <= end:
            raise MarkupError("two edits overlap or touch: make them one edit", m)
    body = text[body_start:]
    found = list(constructs(body))
    for a, b, n in ordered:
        for s, e, kind in found:
            if a - body_start < e and s < b - body_start:
                raise MarkupError(f"edit {n} touches markup ({_NAMES.get(kind, kind)}); edit plain text only", n)
    if tokens(result[body_start:]) != tokens(body):
        raise MarkupError("the edits together would add or remove markup (a directive, comment, link, task or tag)")


_NAMES = {
    "directive_open": "an owner directive",
    "directive_close": "an owner directive",
    "comment_open": "a comment",
    "comment_close": "a comment",
    "obsidian_comment": "an Obsidian comment or privacy marker",
    "owner_comment": "an owner's inline comment",
    "agent_mark": "an agent's mark",
    "embed": "an embed or image",
    "wikilink_open": "a wikilink",
    "wikilink_close": "a wikilink",
    "link_target": "a link's target",
    "tag": "a task's tag",
    "callout": "a callout",
    "html": "an HTML tag",
    "fence": "a code block",
    "checkbox": "a task checkbox",
}


def name(kind: str) -> str:
    """A token kind as the owner reads it."""
    return _NAMES.get(kind, kind)
