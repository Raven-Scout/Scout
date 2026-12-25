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
``ref_colon``       ``]:`` anywhere, and ``ref_link`` ``][``: labels may span lines or escape a bracket
``fm_line``         a line that is only ``---`` or ``...``: where a frontmatter may end
``url``             ``http:``, ``https:``, ``ftp:``, ``mailto:``, ``//host`` or ``www.``: an address the app links
==================  =========================================================================

Agent text also may not hold ``` or ~~~ anywhere (:data:`_FENCE_RUN`), where a note would only count them at a
line's start, nor start a line with ``[`` (:data:`_LINE_BRACKET`). In a note, a CommonMark parser's code and HTML
blocks are regions besides the ones below. A lone CR counts as a line break throughout.
"""

from __future__ import annotations

import bisect
import re
import unicodedata
from collections.abc import Iterator, Sequence
from typing import Any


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
    ("ref_link", r"\]\["),
    ("ref_colon", r"\]:"),
    ("tag", r"\[#"),
    ("callout", r"\[!"),
    ("html", r"<[a-z/!?]"),
    ("url", r"(?:https?|ftp|mailto):|//(?=\w)|www\."),
    # A line that is only --- or ... (around any spaces): it can close a frontmatter, for the engine (either)
    # or the app's reader (---, after trimming), so an edit could hide the owner's text as properties (#1043).
    ("fm_line", r"^[^\S\n]*(?:---|\.\.\.)[^\S\n]*$"),
    ("fence", rf"^[ \t>]*(?:{_LIST}[ \t]+)*(?:`{{3,}}|~{{3,}})"),
    ("checkbox", rf"^[ \t>]*{_LIST}[ \t]*\[[^\]\n]\]"),
    ("linkref", rf"^[ \t>]*(?:{_LIST}[ \t]+)*\[[^\]\n]*\]:"),
)
TOKEN_RE = re.compile("|".join(f"(?P<{name}>{pattern})" for name, pattern in _TOKENS), re.IGNORECASE | re.MULTILINE)
KINDS = tuple(name for name, _ in _TOKENS)
# The owner's own words to a run, each searched for on its own (:func:`owner_marker`).
_OWNER_MARKERS = tuple(
    (name, re.compile(pattern, re.IGNORECASE))
    for name, pattern in _TOKENS
    if name in ("directive_open", "directive_close", "owner_comment")
)
_FENCE_RUN = re.compile(r"`{3}|~{3}")
# Agent text never starts a line with "[": a link (or footnote) definition's label may hold an escaped "\]" or a
# line break (CommonMark), so no pattern for the label is safe; with ``]:`` and ``][`` tokens, a label can't be
# finished either (#1043 B1).
_LINE_BRACKET = re.compile(rf"^[ \t>]*(?:{_LIST}[ \t]+)*\[", re.MULTILINE)
# Default_Ignorable_Code_Point, from Unicode's DerivedCoreProperties.txt for unicodedata.unidata_version (14.0.0;
# the same in 15.0 to 16.0): characters that show nothing, so one inside a marker hides it from the eye.
_IGNORABLE = re.compile(
    "[\u00ad\u034f\u061c\u115f-\u1160\u17b4-\u17b5\u180b-\u180f\u200b-\u200f\u202a-\u202e\u2060-\u206f"
    "\u3164\ufe00-\ufe0f\ufeff\uffa0\ufff0-\ufff8\U0001bca0-\U0001bca3\U0001d173-\U0001d17a\U000e0000-\U000e0fff]"
)
_LONE_CR = re.compile(r"\r(?!\n)")
_SPACE = re.compile(r"\s")
# Past this many tokens a note's structure isn't checked: every edit is refused (fail closed, and bounded).
MAX_TOKENS = 10_000
# How far a link's target is followed for its closing ")"; past it, the target runs to the end of its line.
_MAX_TARGET = 1_000
# A construct a token opens and its closer ends: everything between is the construct's.
_PAIRS = {"directive_open": "directive_close", "comment_open": "comment_close", "obsidian_comment": "obsidian_comment"}
# A construct that is its whole line: an edit may not touch the line, nor the line breaks around it.
_WHOLE_LINE = frozenset({"tag", "callout", "owner_comment", "agent_mark", "linkref", "fm_line"})


def fold(text: str) -> str:
    """``text`` as the tokens are looked for: NFKC, so a full-width or compatibility form reads as its ASCII."""
    return unicodedata.normalize("NFKC", text)


class _Folded:
    """``raw`` folded one character at a time (NFKC), with the way back: ``start[k]`` is the raw index of folded
    character ``k``'s source, ``end[k]`` the raw index just after folded character ``k - 1``'s source. So a token
    found in the folded text has a position in the raw one, and a full-width marker in a note counts where it
    stands."""

    def __init__(self, raw: str) -> None:
        raw = _LONE_CR.sub("\n", raw)  # a lone CR ends a line (CommonMark); same length, so positions hold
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


def _both_folds(text: str) -> tuple[str, str]:
    """``text`` folded whole and one character at a time: a token can hide from either way alone."""
    return _LONE_CR.sub("\n", fold(text)), _Folded(text).text


def _without_invisible(text: str) -> str:
    """``text`` without format characters (a zero-width space) and the other characters Unicode says show nothing."""
    return "".join(ch for ch in _IGNORABLE.sub("", text) if unicodedata.category(ch) != "Cf")


def owner_marker(text: str) -> str | None:
    """The kind of the first owner's marker ``text`` holds (an owner directive's open or close, ``scout: user:``), or
    None. :func:`tokens` can miss one: its matches don't overlap, so in ``<//==<<`` the tag's ``</`` takes the
    marker's first character. ``text`` is searched as it is, and without the characters that show nothing."""
    folds = (*_both_folds(text), *_both_folds(_without_invisible(text)))
    return next((kind for kind, pattern in _OWNER_MARKERS if any(pattern.search(f) for f in folds)), None)


def banned(text: str, allow: frozenset[str] = frozenset()) -> str | None:
    """The first kind of markup ``text`` holds (a :data:`KINDS` name, or ``fence`` for ``` or ~~~ anywhere), or
    None when it holds none; ``allow`` names kinds a field may hold. Folded whole and one character at a time,
    so neither way hides a token."""
    for folded in _both_folds(text):
        found = next((m for m in TOKEN_RE.finditer(folded) if m.lastgroup not in allow), None)
        if found is not None:
            return found.lastgroup
        if _FENCE_RUN.search(folded):
            return "fence"
        if _LINE_BRACKET.search(folded):
            return "linkref"
    return None


# What a whole document (``kind: document``) may hold that other agent text may not: a web link, a checklist, a rule
# and a code block. Its text is filed as a block quote in the agent's own note, never beside the owner's words.
DOCUMENT_MARKUP = frozenset({"link_target", "url", "checkbox", "fence", "fm_line"})
# Three forms a document's Markdown export writes, and no others of their kind: a link named after an issue
# ("[#123](https://…)") is no tag, as a task's tag always holds a letter; and "<br>", "<https://…>" and a link's
# target in angle brackets (:data:`_WEB_ADDRESS` checks that one) are no other HTML tag.
_DOCUMENT_PATTERNS = {
    "tag": r"\[#(?!\d+\]\()",
    "html": r"(?<!\]\()<(?!br *\/?>|https?://[^\s/()<>\\][^\s<>\\]*>)[a-z/!?]",
}
# The other tokens on their own, so an allowed one can't take a refused one's first characters.
_NOT_IN_DOCUMENTS = tuple(
    (name, re.compile(_DOCUMENT_PATTERNS.get(name, pattern), re.IGNORECASE | re.MULTILINE))
    for name, pattern in _TOKENS
    if name not in DOCUMENT_MARKUP
)
_LINK_TARGET = re.compile(r"\]\(")
_WEB_ADDRESS = re.compile(r"https?://[^\s/()<>\\]|<https?://[^\s/()<>\\][^\n<>\\]*>", re.IGNORECASE)


def refused_in_document(text: str) -> list[tuple[int, str]]:
    """``(line, kind)`` of each piece of markup a document's ``text`` may not hold (a :data:`KINDS` name), in order:
    all of them, so its agent can mend them in one go. As :func:`banned`, less :data:`DOCUMENT_MARKUP`; a link's
    target must be a web address, so a document links no note and no file. The owner's markers are looked for with
    the characters that show nothing taken out too (:func:`owner_marker`)."""
    found: set[tuple[int, str]] = set()
    for folded in _both_folds(text):  # folding adds and removes no line break
        breaks = [i for i, ch in enumerate(folded) if ch == "\n"]
        for name_, pattern in _NOT_IN_DOCUMENTS:
            found |= {(bisect.bisect_left(breaks, m.start()) + 1, name_) for m in pattern.finditer(folded)}
        for m in _LINK_TARGET.finditer(folded):
            if not _WEB_ADDRESS.match(folded, m.end()):
                found.add((bisect.bisect_left(breaks, m.start()) + 1, "link_target"))
    if not found and (marker := owner_marker(text)) is not None:
        found.add((1, marker))
    return sorted(found)


def banned_in_document(text: str) -> str | None:
    """The first kind of markup a document's ``text`` may not hold (:func:`refused_in_document`), or None."""
    found = refused_in_document(text)
    return found[0][1] if found else None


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


# The options the app's note reader renders with (apps/macos/Scout/KnowledgeBase/Web/kb-reader.js, ``markdownit``
# and ``md.linkify.set``): markdown-it's default preset, so tables and strikethrough too, raw HTML and bare
# links. Change both together; tests/unit/test_delegate_markup.py checks they match.
READER_OPTIONS: dict[str, bool] = {"html": True, "linkify": True, "typographer": False, "breaks": False}
READER_LINKIFY: dict[str, bool] = {"fuzzyLink": False, "fuzzyEmail": False}


PARSER_MODULES = ("markdown_it", "linkify_it")  # markdown-it-py[linkify]


def parser_missing() -> list[str]:
    """The modules :func:`_parse` needs that this Python can't import (none when it can check an edit). Cheap:
    it looks for them, never imports them. ``bootstrap doctor`` and the MCP server name the fix with it."""
    import importlib.util

    return [name for name in PARSER_MODULES if importlib.util.find_spec(name) is None]


def _parse(body: str) -> list[Any]:
    """``body``'s block tokens as the app's reader parses it (:data:`READER_OPTIONS`; markdown-it-py with
    linkify-it-py). A note this can't parse is refused whole."""
    try:
        import linkify_it  # noqa: F401 - markdown-it's linkify needs it
        from markdown_it import MarkdownIt
    except ImportError as e:
        raise MarkupError("the note's structure can't be read here, so no edit to it can be checked") from e
    md = MarkdownIt("js-default", dict(READER_OPTIONS))
    if md.linkify is None:  # pragma: no cover - set whenever linkify-it-py imports
        raise MarkupError("the note's structure can't be read here, so no edit to it can be checked")
    md.linkify.set({"fuzzy_link": READER_LINKIFY["fuzzyLink"], "fuzzy_email": READER_LINKIFY["fuzzyEmail"]})
    return list(md.parse(body))


# Inline tokens that are the note's own words: an edit may add, remove or join them freely.
_PLAIN_INLINE = frozenset({"text", "softbreak", "hardbreak"})
# Blocks whose text is the owner's verbatim: an edit may not change it (#1043 B2, B3).
_VERBATIM = frozenset({"fence", "code_block", "html_block"})


def _structure(body: str, folded: bool) -> list[tuple[Any, ...]]:
    """The structure of ``body`` (raw, or folded one character at a time) as the app's reader parses it: each
    block token's type, tag, nesting, markup, info and whether it is hidden (a tight list's paragraph), the raw
    position its first line starts at, the markup of its inline content (a code
    span, emphasis, strikethrough, a link and its target, a bare link, an image, inline HTML; never plain text
    or a line break) and, for a
    code or HTML block, its text."""
    f = _Folded(body)
    text = f.text if folded else _LONE_CR.sub("\n", body)
    to_raw = f.start if folded else range(len(text) + 1)
    starts = [0, *(i + 1 for i, ch in enumerate(text) if ch == "\n")]
    end = len(text)
    out: list[tuple[Any, ...]] = []
    for tok in _parse(text):
        start = None  # where it starts; a block's text is compared whole, a paragraph's lines may change
        if tok.map:
            start = to_raw[starts[tok.map[0]] if tok.map[0] < len(starts) else end]
        inline = tuple(
            (
                c.type,
                c.tag,
                c.nesting,
                c.markup,
                c.content if c.type in ("code_inline", "html_inline") else None,
                tuple(sorted((k, str(v)) for k, v in (c.attrs or {}).items())),
            )
            for c in tok.children or ()
            if c.type not in _PLAIN_INLINE
        )
        verbatim = tok.content if tok.type in _VERBATIM else None
        out.append((tok.type, tok.tag, tok.nesting, tok.markup, tok.info, tok.hidden, start, inline, verbatim))
    return out


def _block_regions(body: str, line_starts: Sequence[int]) -> Iterator[tuple[int, int, str]]:
    """The code blocks (fenced or indented) and HTML blocks a CommonMark parser finds in ``body``, from the line
    break before their first line through their last line's break (#1043 B2: a closer's indent, a tab or a
    ``>`` decide where a fence ends, which no regex here models). A note this can't parse is refused whole."""
    end = len(body)
    for tok in _parse(body):
        if tok.type in ("fence", "code_block", "html_block") and tok.map:
            first, last = tok.map
            start = line_starts[first] - 1 if 0 < first < len(line_starts) else 0
            stop = line_starts[last] if last < len(line_starts) else end
            yield max(start, 0), stop, ("html" if tok.type == "html_block" else "fence")


def _constructs(body: str) -> Iterator[tuple[int, int, str]]:
    """``(start, end, kind)`` of each construct in ``body`` (folded). A pair (directive, comment, ``%%``, code
    fence) spans its opener to its closer, or to the end of the body when it never closes; tokens between them
    belong to it and open nothing. Line-based tokens (a fence, a checkbox, a whole-line construct) take the line
    break before them, so an ``old`` can't join their line to the one above. A CommonMark parser's code and HTML
    blocks are regions too (:func:`_block_regions`): where it and the fence pairing here disagree, both regions
    stand, so the union is never smaller than either. Linear in ``body`` (bisected line breaks and closers)."""
    found = list(TOKEN_RE.finditer(body))
    if len(found) > MAX_TOKENS:
        raise MarkupError(f"the note holds more than {MAX_TOKENS} markup tokens: edits to it aren't checked")
    end = len(body)
    breaks = [i for i, ch in enumerate(body) if ch == "\n"]
    closes = [m.start() for m in re.finditer(r"(?=\]\])", body)]
    angles = [i for i, ch in enumerate(body) if ch == ">"]
    # The parser's blocks come after the constructs found here, so an edit is refused under its own name first.
    blocks = list(_block_regions(body, [0, *(i + 1 for i in breaks)]))

    def line(a: int, b: int) -> tuple[int, int]:
        k = bisect.bisect_left(breaks, a)
        stop = bisect.bisect_left(breaks, b)
        return (breaks[k - 1] if k else 0), (breaks[stop] + 1 if stop < len(breaks) else end)

    i = 0
    while i < len(found):
        m = found[i]
        kind, (a, b) = m.lastgroup or "", m.span()
        if kind in _PAIRS:
            j = next((k for k in range(i + 1, len(found)) if found[k].lastgroup == _PAIRS[kind]), None)
            if j is None:
                yield a, end, kind
                break
            yield a, found[j].end(), kind
            i = j + 1
            continue
        if kind == "fence":
            run = _fence_run(m.group())
            start = line(a, b)[0]
            j = next((k for k in range(i + 1, len(found)) if _closes(body, found[k], run)), None)
            if j is None:
                yield start, end, kind
                break
            yield start, line(*found[j].span())[1], kind
            i = j + 1
            continue
        if kind == "wikilink_open" or (kind == "embed" and m.group().endswith("[[")):
            line_end = line(a, b)[1]
            k = bisect.bisect_left(closes, b)
            close = closes[k] if k < len(closes) and closes[k] + 2 <= line_end else -1
            yield a, (close + 2 if close >= 0 else line_end), kind
        elif kind == "link_target":
            line_end = line(a, b)[1]
            limit = min(line_end, b + _MAX_TARGET)
            depth, at = 1, b
            while at < limit and depth:
                depth += {"(": 1, ")": -1}.get(body[at], 0)
                at += 1
            yield a, at if depth == 0 else line_end, kind
        elif kind == "url":  # the app's reader links a bare address up to the next space
            # With the character before it and the space after it: either one decides where the link starts or
            # ends, so an edit there would disable or redirect the owner's link (#1043 B4).
            stop = _SPACE.search(body, b, min(line(a, b)[1], b + _MAX_TARGET))
            yield max(a - 1, 0), (stop.end() if stop else line(a, b)[1]), kind
        elif kind == "html":
            k = bisect.bisect_left(angles, b)
            yield a, (angles[k] + 1 if k < len(angles) else end), kind
        elif kind in _WHOLE_LINE:
            yield *line(a, b), kind
        elif kind == "checkbox":
            yield line(a, b)[0], b, kind
        else:  # a closer with no opener, an image's ![, a reference's ][ or ]:
            yield a, b, kind
        i += 1
    yield from blocks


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
    - a result whose CommonMark structure (:func:`_structure`) isn't the original's, each block at the place the
      edits moved it to: so an edit can't make or dissolve a code or HTML block, a list or a heading, even from
      the blank line above it (#1043 B3), nor join two of the owner's backtick runs into a code span;
    - a result whose tokens, in order, aren't the original's, each at the place the edits moved it to, of the
      same kind and text, and backslash-escaped only if it was. Compared by position, never as a multiset, so a
      token can't be swapped for another of its kind; and since no ``new`` holds a token, any token the edits
      make with each other or the note's own neighbouring bytes (a ``[x]`` after an existing ``- ``, a ``]:``
      after an owner's ``[label``) shows here.

    A web address (``http:``, ``https:``, ``ftp:``, ``mailto:``, ``//host``, ``www.``) is a token and runs to the
    next space, so an edit can neither write one nor change the owner's (#1043 N5: the app's reader links them).
    A bare ``[label]`` (a shortcut reference) links only where the owner's note defines that label, and the
    structure check refuses an edit that makes one a link."""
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
    after = result[body_start:]
    expected: list[tuple[int, str, str, bool]] = []
    for s, _e, kind, token in located(body):
        shift = sum(size - (b - a) for a, b, size, _n in ordered if b - body_start <= s)
        expected.append((s + shift, kind, token, _escaped(body, s)))
    if [(s, kind, token, _escaped(after, s)) for s, _e, kind, token in located(after)] != expected:
        raise MarkupError(
            "the edits together would add, move or remove markup (a directive, comment, link, task or tag)"
        )

    def moved(p: int) -> int:
        return p + sum(size - (b - a) for a, b, size, _n in ordered if b - body_start <= p)

    for folded in (False, True):  # what a renderer reads, and what the folded tokens above read
        if folded and _plain_fold(body) and _plain_fold(after):
            break  # folding changes neither: the folded structure is the raw one
        before = [(*t[:6], t[6] if t[6] is None else moved(t[6]), *t[7:]) for t in _structure(body, folded)]
        if _structure(after, folded) != before:
            raise MarkupError(
                "the edits would change the note's structure (a paragraph, list, table, heading, code or HTML "
                "block, emphasis, strikethrough, a code span or a link); edit plain text only"
            )


def _plain_fold(text: str) -> bool:
    """Whether folding leaves ``text`` as it is (bar lone CRs), so its folded structure is its raw one."""
    return _Folded(text).text == _LONE_CR.sub("\n", text)


def _escaped(text: str, at: int) -> bool:
    """Whether the token at ``at`` follows a backslash, which makes CommonMark read it as text."""
    return at > 0 and text[at - 1] == "\\"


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
    "ref_link": "a reference link",
    "ref_colon": "a link definition",
    "url": "a web address",
    "fm_line": "a --- or ... line",
}


def name(kind: str) -> str:
    """A token kind as the owner reads it."""
    return _NAMES.get(kind, kind)
