"""Markup in an agent's text, and in the notes its edits change (#550 V4; Phase 0 of the delegate-inbox
bulk-review spec, holes H1 and H2).

One tokenizer serves two rules:

- **Agent text holds no markup** (:func:`banned`). Every text field of a proposal (an observation's text,
  ``about`` and ``source``, a comment, a note edit's ``new`` and ``reason``) is refused when it holds any token
  below, after NFKC folding, so a full-width ``／／==<<`` counts as ``//==<<``.
- **A note edit keeps the note's structure** (:func:`check_edits`). The frontmatter and every construct are
  regions an edit may not lie inside, overlap or contain (a whole owner directive, comment or code block, a
  ``scout: user:``, task-tag, callout or link-definition line, a wikilink, a link's target, an HTML tag, a lone
  closer), no two edits may touch, and the body's tokens after all the edits must be the ones before, in order,
  each where the edits moved it. So edits can't change markup one at a time (an ``old`` inside it, or around
  it), nor together (three adjacent edits writing ``//==``, ``<< … >>==`` and ``//``), nor with the note's own
  neighbouring bytes (``Talk to Bob`` becoming ``[x] Talk to Bob`` after an existing ``- ``).

The tokens are listed, but the rule they serve fails closed: the composed check compares the whole body's
tokens by position, whatever an edit's own text looked like, and a construct that never closes runs to the end
of the note. Notes are read folded one character at a time (:class:`_Folded`), so a full-width marker in the
note is a token where it stands.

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
``linkref``         ``[label]:`` at a line's start: a link (or footnote) definition, hidden when rendered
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
    ("linkref", rf"^[ \t>]*(?:{_LIST}[ \t]+)*\[[^\]\n]*\]:"),
)
TOKEN_RE = re.compile("|".join(f"(?P<{name}>{pattern})" for name, pattern in _TOKENS), re.IGNORECASE | re.MULTILINE)
KINDS = tuple(name for name, _ in _TOKENS)
_FENCE_RUN = re.compile(r"`{3}|~{3}")
# A construct a token opens and its closer ends: everything between is the construct's.
_PAIRS = {"directive_open": "directive_close", "comment_open": "comment_close", "obsidian_comment": "obsidian_comment"}
# A construct that is its whole line: an edit may not touch the line, nor the line breaks around it.
_WHOLE_LINE = frozenset({"tag", "callout", "owner_comment", "agent_mark", "linkref"})


def fold(text: str) -> str:
    """``text`` as the tokens are looked for: NFKC, so a full-width or compatibility form reads as its ASCII."""
    return unicodedata.normalize("NFKC", text)


class _Folded:
    """``raw`` folded one character at a time (NFKC), with the way back: ``start[k]`` is the raw index of folded
    character ``k``'s source, ``end[k]`` the raw index just after folded character ``k - 1``'s source. So a token
    found in the folded text has a position in the raw one, and a full-width marker in a note counts where it
    stands."""

    def __init__(self, raw: str) -> None:
        parts: list[str] = []
        self.start: list[int] = []
        for i, ch in enumerate(raw):
            f = ch if ch < "\x80" else unicodedata.normalize("NFKC", ch)
            parts.append(f)
            self.start += [i] * len(f)
        self.text = "".join(parts)
        self.raw_len = len(raw)
        self.end = [0, *(i + 1 for i in self.start)]
        self.start.append(len(raw))

    def raw(self, a: int, b: int) -> tuple[int, int]:
        """The raw span of folded span ``a``–``b``."""
        return self.start[a], (self.end[b] if b > a else self.start[a])


def located(text: str) -> list[tuple[int, int, str, str]]:
    """``(start, end, kind, token)`` of each token in ``text``, in order: positions are ``text``'s own (raw),
    ``token`` the folded text matched."""
    f = _Folded(text)
    return [(*f.raw(*m.span()), m.lastgroup or "", m.group()) for m in TOKEN_RE.finditer(f.text)]


def tokens(text: str) -> list[str]:
    """The kinds of the tokens in ``text`` (folded), in order."""
    return [kind for _a, _b, kind, _t in located(text)]


def banned(text: str) -> str | None:
    """The first kind of markup ``text`` holds (a :data:`KINDS` name, or ``fence`` for ``` or ~~~ anywhere), or
    None when it holds none. Folded whole and one character at a time, so neither way hides a token."""
    for folded in (fold(text), _Folded(text).text):
        found = TOKEN_RE.search(folded)
        if found is not None:
            return found.lastgroup
        if _FENCE_RUN.search(folded):
            return "fence"
    return None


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
    """``(start, end, kind)`` of each construct in ``body``, at ``body``'s own (raw) positions; found in the
    folded text (:func:`_constructs`), so a full-width marker opens one too."""
    f = _Folded(body)
    for a, b, kind in _constructs(f.text):
        yield (*f.raw(a, b), kind)


def _constructs(body: str) -> Iterator[tuple[int, int, str]]:
    """``(start, end, kind)`` of each construct in ``body`` (folded). A pair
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


def check_edits(text: str, body_start: int, edits: Sequence[tuple[int, int, str]], result: str) -> None:
    """Refuse (:class:`MarkupError`) edits of ``text`` (``(start, end, new)``: each ``old``'s span and its
    replacement, in edit order) whose ``result`` (the text with every edit made) would change the note's
    structure:

    - an edit in the frontmatter (before ``body_start``): the frontmatter is a region too;
    - two edits that overlap or touch;
    - an ``old`` that lies inside, overlaps or contains a construct (:func:`constructs`: an owner directive,
      comment or code block from its opener to its closer, or to the end of the note when it never closes; a
      ``scout: user:``, tag, callout or link-definition line; a link, an HTML tag, a checkbox, a lone closer);
    - a result whose tokens, in order, aren't the original's, each at the place the edits moved it to, of the
      same kind and text. Compared by position, never as a multiset, so a token can't be swapped for another of
      its kind; and since no ``new`` holds a token, any token the edits make with each other or the note's own
      neighbouring bytes (a ``[x]`` after an existing ``- ``) shows here."""
    ordered = sorted((a, b, len(new), n) for n, (a, b, new) in enumerate(edits, 1))
    for a, _b, _len, n in ordered:
        if a < body_start:
            raise MarkupError(f"edit {n} would change the note's frontmatter", n)
    for (_a, end, _l, _n), (nxt, _b, _l2, m) in zip(ordered, ordered[1:], strict=False):
        if nxt <= end:
            raise MarkupError("two edits overlap or touch: make them one edit", m)
    body = text[body_start:]
    found = list(constructs(body))
    for a, b, _len, n in ordered:
        for s, e, kind in found:
            if a - body_start < e and s < b - body_start:
                raise MarkupError(f"edit {n} touches markup ({_NAMES.get(kind, kind)}); edit plain text only", n)
    expected: list[tuple[int, str, str]] = []
    for s, _e, kind, token in located(body):
        shift = sum(size - (b - a) for a, b, size, _n in ordered if b - body_start <= s)
        expected.append((s + shift, kind, token))
    if [(s, kind, token) for s, _e, kind, token in located(result[body_start:])] != expected:
        raise MarkupError(
            "the edits together would add, move or remove markup (a directive, comment, link, task or tag)"
        )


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
    "linkref": "a link definition",
}


def name(kind: str) -> str:
    """A token kind as the owner reads it."""
    return _NAMES.get(kind, kind)
