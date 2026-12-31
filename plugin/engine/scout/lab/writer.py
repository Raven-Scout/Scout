"""Pure text transforms for lab front pages and timelines (``str -> str``).

Every front-page writer takes the whole page text and returns the whole page text. Edits are
line-level, located with the parser's line numbers, so hand-written prose in sections an edit
does not touch survives byte-for-byte. Unusable input raises ``LabError`` naming the heading or
ID at fault; nothing here does I/O.
"""

from __future__ import annotations

import datetime as _dt
import functools
import json
import re
from collections.abc import Callable
from typing import TYPE_CHECKING, Any, Concatenate, ParamSpec, TypeVar, cast

import yaml

from scout import plural
from scout.errors import LabError
from scout.kb.frontmatter import frontmatter_block
from scout.kb.privacy import visibility_value
from scout.lab.model import (
    EXPERIMENT_STATUSES,
    SLUG_RE,
    TIMELINE_TAGS,
    Comment,
    ExperimentRef,
    Question,
    Thread,
    TimelineEntry,
)
from scout.lab.parser import fenced, h2_name, parse_front_page, unclosed_fence

if TYPE_CHECKING:
    from scout.lab.vouch import Vouches

MAX_TEXT = 2000

_H1_RE = re.compile(r"^# ")
_QID_FULL = re.compile(r"^Q[1-9]\d{0,3}\Z")
_EID_FULL = re.compile(r"^E[1-9]\d{0,3}\Z")
_AUTHOR_RE = re.compile(r"^[A-Za-z][A-Za-z0-9._-]*\Z")
_KEY_RE = re.compile(r"^[A-Za-z_][A-Za-z0-9_]*\Z")
_STAMP_RE = re.compile(r"^\d{4}-\d\d-\d\d \d\d:\d\d\Z")


# --- line endings ----------------------------------------------------------------------


_P = ParamSpec("_P")
_R = TypeVar("_R")


def keeps_line_endings(fn: Callable[Concatenate[str, _P], _R]) -> Callable[Concatenate[str, _P], _R]:
    """Run a text transform on LF text and give the result back in the page's own line endings.

    A page whose dominant ending is CRLF is edited as LF and written back as CRLF, so the result never mixes the two.
    The text is the first argument; a ``(text, extra)`` result is converted in its first element.
    """

    @functools.wraps(fn)
    def wrapper(text: str, /, *args: _P.args, **kwargs: _P.kwargs) -> _R:
        crlf = text.count("\r\n")
        if crlf == 0 or crlf * 2 < text.count("\n"):  # LF page, or LF is the dominant ending
            return fn(text, *args, **kwargs)
        out: Any = fn(text.replace("\r\n", "\n"), *args, **kwargs)
        if isinstance(out, tuple):
            return cast(_R, (out[0].replace("\n", "\r\n"), *out[1:]))
        return cast(_R, out.replace("\n", "\r\n"))

    return wrapper


# --- normalization ---------------------------------------------------------------------


def _norm(value: str, what: str, *, dot: bool = False) -> str:
    """Collapse whitespace to one line, refuse empty or overlong, optionally defuse ``" · "``.

    ``dot`` is for text that sits left of the ``· status · when`` tail (question text, titles,
    notes, reasons): a middle dot there would move the parser's greedy right-split.
    """
    out = " ".join(value.split())
    if not out:
        raise LabError(f"{what} is empty")
    if len(out) > MAX_TEXT:
        raise LabError(f"{what} is {len(out)} characters; the limit is {MAX_TEXT}")
    if dot:
        out = out.replace(" · ", " - ")
    return out


def _field(value: str, what: str) -> str:
    """A machine-made tail field (a date, ``by``): one line, no tail or note separators."""
    return _norm(value, what, dot=True).replace(" — ", " - ")


def _prose(value: str, what: str) -> list[str]:
    """Multi-line prose for a section body. Refuses lines that would read as headings."""
    out = value.strip()
    if not out:
        raise LabError(f"{what} is empty")
    if len(out) > 20 * MAX_TEXT:
        raise LabError(f"{what} is {len(out)} characters; the limit is {20 * MAX_TEXT}")
    lines = out.replace("\r\n", "\n").split("\n")
    for ln in lines:
        if ln.startswith(("# ", "## ")) or ln.rstrip() == "---":
            raise LabError(f"{what} has a line that would read as a heading or fence: {ln!r}")
    if unclosed_fence(lines):
        raise LabError(f"{what} opens a code fence it does not close; close it or remove it")
    return [ln.rstrip() for ln in lines]


def _link_target(target: str) -> str:
    t = target.strip()
    if not t or any(c in t for c in "[]|\n\r"):
        raise LabError(f"bad link target {target!r}")
    return t


# --- locating --------------------------------------------------------------------------


def _split(text: str) -> list[str]:
    return text.removeprefix("\ufeff").split("\n")


def _body_start(lines: list[str]) -> int:
    block = frontmatter_block(lines)
    return 0 if block is None else len(block) + 2


def _section(lines: list[str], name: str) -> tuple[int, int]:
    """``(heading index, end index)``: end is the next ``## `` heading or the end of the file."""
    start = _body_start(lines)
    heading = None
    in_fence = [False] * start + fenced(lines[start:])
    for i in range(start, len(lines)):
        found = None if in_fence[i] else h2_name(lines[i])
        if found is None:
            continue
        if heading is not None:
            return heading, i
        if found == name:
            heading = i
    if heading is None:
        raise LabError(f"front page has no '## {name}' heading; fix the page by hand before writing")
    return heading, len(lines)


def _last_content(lines: list[str], heading: int, end: int) -> int:
    """Index of the last non-blank line in the section, or the heading itself when it is empty."""
    for i in range(end - 1, heading, -1):
        if lines[i].strip():
            return i
    return heading


def _thread(text: str) -> Thread:
    return parse_front_page("", text)


def _join(lines: list[str]) -> str:
    return "\n".join(lines)


def _last_line(item_line: int, comments: list[Comment]) -> int:
    """1-based line of the last comment or reply under an item, or the item's own line."""
    last = item_line
    for c in comments:
        last = max(last, c.line, _last_line(c.line, c.replies))
    return last


def _find_question(t: Thread, qid: str) -> Question:
    if not _QID_FULL.match(qid):
        raise LabError(f"'{qid}' is not a question ID (Q<n>)")
    for q in [*t.open, *t.answered]:
        if q.qid == qid:
            return q
    raise LabError(f"no question {qid} on this page")


def _find_experiment(t: Thread, eid: str) -> ExperimentRef:
    for e in t.experiments:
        if e.eid == eid:
            return e
    raise LabError(f"no experiment {eid} on this page")


def _comment_scope(t: Thread, target: str) -> tuple[list[Comment], int, int]:
    """``(top-level comments, item line, indent)`` for a comment target."""
    if target == "thread":
        return t.comments, 0, 0
    if _QID_FULL.match(target):
        q = _find_question(t, target)
        return q.comments, q.line, 2
    if _EID_FULL.match(target):
        e = _find_experiment(t, target)
        return e.comments, e.line, 2
    raise LabError(f"comment target must be 'thread', a Q<n> or an E<n>, not '{target}'")


# --- frontmatter -----------------------------------------------------------------------


def _scalar(value: str | int) -> str:
    if isinstance(value, int):
        return str(value)
    if "\n" in value or "\r" in value:
        raise LabError("frontmatter values must be one line")
    try:
        got = yaml.safe_load(f"v: {value}")
    except yaml.YAMLError:
        got = None
    if isinstance(got, dict) and set(got) == {"v"}:
        v = got["v"]
        if v == value or isinstance(v, _dt.date):  # datetime is a date subclass
            return value
    return json.dumps(value, ensure_ascii=False)


def _continuation_end(lines: list[str], key_line: int, close: int) -> int:
    """Index just past a key's value: its own line plus any block-list items (``- x``), indented lines and blank
    lines between them, stopping at the next top-level key or the closing fence. Trailing blank lines stay put."""
    end = key_line + 1
    for j in range(key_line + 1, close):
        line = lines[j]
        if line.startswith((" ", "\t", "- ")) or line.rstrip() == "-":
            end = j + 1
        elif line.strip():
            break
    return end


def _put_frontmatter(text: str, rendered: dict[str, str]) -> str:
    """Add or replace top-level frontmatter keys with already-rendered values, keeping order and every other key.

    A replaced key's whole old value goes, so a block-style list (as Obsidian's Properties panel saves one) or a
    folded scalar leaves no stray lines behind under the new one-line value."""
    lines = _split(text)
    block = frontmatter_block(lines)
    if block is None:
        raise LabError("front page has no frontmatter block")
    close = len(block) + 1
    for key, value in rendered.items():
        if not _KEY_RE.match(key):
            raise LabError(f"bad frontmatter key '{key}'")
        new = f"{key}: {value}"
        for i in range(1, close):
            if re.match(rf"^{re.escape(key)}\s*:", lines[i]):
                end = _continuation_end(lines, i, close)
                lines[i:end] = [new]
                close -= end - i - 1
                break
        else:
            lines.insert(close, new)
            close += 1
    return _join(lines)


@keeps_line_endings
def set_frontmatter(text: str, /, **fields: str | int) -> str:
    """Add or replace top-level frontmatter keys, keeping order and every other key."""
    return _put_frontmatter(text, {key: _scalar(value) for key, value in fields.items()})


@keeps_line_endings
def set_frontmatter_list(text: str, key: str, values: list[str]) -> str:
    """Add or replace one frontmatter key as a one-line JSON flow list: ``key: ["a", "b"]``."""
    return _put_frontmatter(text, {key: json.dumps(values, ensure_ascii=False)})


# --- comments --------------------------------------------------------------------------


def _comment_line(indent: int, author: str, stamp: str, body: str) -> str:
    if not _AUTHOR_RE.match(author):
        raise LabError(f"bad comment author {author!r}")
    stamp = stamp.strip()
    if "\n" in stamp or ")" in stamp:
        raise LabError(f"bad comment stamp {stamp!r}")
    text = _norm(body, "comment")
    who = f"{author} ({stamp})" if stamp else author
    return f"{' ' * indent}- {who}: {text}"


@keeps_line_endings
def add_comment(text: str, target: str, author: str, body: str, stamp: str) -> str:
    """Append a top-level comment after the target's last comment or reply."""
    t = _thread(text)
    lines = _split(text)
    comments, item_line, indent = _comment_scope(t, target)
    new = _comment_line(indent, author, stamp, body)
    if target == "thread":
        heading, end = _section(lines, "Comments")
        at = _last_content(lines, heading, end) + 1
    else:
        at = _last_line(item_line, comments)  # 1-based line == 0-based index of the next line
    lines.insert(at, new)
    return _join(lines)


@keeps_line_endings
def add_reply(text: str, target: str, index: int, body: str, stamp: str) -> str:
    """Scout's reply to the ``index``-th (1-based) top-level comment of ``target``."""
    t = _thread(text)
    lines = _split(text)
    comments, _, indent = _comment_scope(t, target)
    if not 1 <= index <= len(comments):
        raise LabError(f"{target} has {plural.count(len(comments), 'comment')}; there is no comment {index}")
    parent = comments[index - 1]
    new = _comment_line(indent + 2, "scout", stamp, body)
    lines.insert(_last_line(parent.line, parent.replies), new)
    return _join(lines)


# --- questions -------------------------------------------------------------------------


@keeps_line_endings
def add_question(text: str, qtext: str, raised: str, by: str | None = None) -> tuple[str, str]:
    """Append an open question, taking its ID from ``next_q``. Returns ``(text, qid)``."""
    t = _thread(text)
    lines = _split(text)
    heading, end = _section(lines, "Open questions")
    raw = t.frontmatter.get("next_q")
    if isinstance(raw, bool) or not isinstance(raw, int) or not 1 <= raw <= 9999:
        raise LabError(f"frontmatter next_q is {raw!r}; it must be an integer from 1 to 9999")
    qid = f"Q{raw}"
    when = f"raised {_field(raised, 'raised date')}"
    if by is not None:
        when += f" by {_field(by, 'by')}"
    line = f"- **{qid}** {_norm(qtext, 'question text', dot=True)} · open · {when}"
    lines.insert(_last_content(lines, heading, end) + 1, line)
    return set_frontmatter(_join(lines), next_q=raw + 1), qid


def _move_to_answered(text: str, q: Question, status: str, day: str, note: str) -> str:
    lines = _split(text)
    last = _last_line(q.line, q.comments)
    block = lines[q.line - 1 : last]
    block[0] = f"- **{q.qid}** {q.text} · {status} · {_field(day, 'day')} — {note}"
    del lines[q.line - 1 : last]
    heading, _ = _section(lines, "Answered questions")
    lines[heading + 1 : heading + 1] = block
    return _join(lines)


def _open_question(t: Thread, qid: str) -> Question:
    q = _find_question(t, qid)
    if q not in t.open:
        raise LabError(f"question {qid} is not open")
    return q


@keeps_line_endings
def answer_question(text: str, qid: str, note: str, day: str) -> str:
    """Move an open question and its comments to the top of ``## Answered questions``."""
    t = _thread(text)
    _section(_split(text), "Answered questions")  # refuse before touching anything
    q = _open_question(t, qid)
    return _move_to_answered(text, q, "answered", day, _norm(note, "answer note", dot=True))


def _owner_comments(comments: list[Comment]) -> list[Comment]:
    """Each comment and reply attributed to the owner, but none the owner's record found unvouched."""
    out: list[Comment] = []
    for c in comments:
        if not c.is_scout and c.verified is not False:
            out.append(c)
        out.extend(_owner_comments(c.replies))
    return out


@keeps_line_endings
def drop_question(
    text: str,
    qid: str,
    reason: str,
    day: str,
    owner_comment: int | None = None,
    *,
    slug: str = "",
    vouches: Vouches | None = None,
) -> str:
    """Move an open question to Answered as ``dropped``.

    A question the owner has commented on is dropped only when ``owner_comment`` (1-based among
    its top-level comments) names one of the owner's comments. With ``vouches`` (the owner's record,
    :mod:`scout.lab.vouch`, for thread ``slug``), a comment it doesn't vouch for is plain text: it
    neither needs naming nor counts when named.
    """
    t = _thread(text)
    if vouches is not None:
        from scout.lab import vouch

        t.slug = slug
        vouch.annotate(t, vouches)
    _section(_split(text), "Answered questions")
    q = _open_question(t, qid)
    if _owner_comments(q.comments):
        named = owner_comment is not None and 1 <= owner_comment <= len(q.comments)
        chosen = q.comments[owner_comment - 1] if owner_comment is not None and named else None
        if chosen is None or chosen.is_scout or chosen.verified is False:
            raise LabError(
                f"question {qid} has an owner comment; dropping it needs owner_comment=<n> naming one of "
                "the owner's top-level comments"
            )
    return _move_to_answered(text, q, "dropped", day, _norm(reason, "drop reason", dot=True))


# --- understanding, evidence, experiments ----------------------------------------------


@keeps_line_endings
def set_understanding(text: str, prose: str) -> str:
    """Replace the body of ``## Current understanding``, keeping the blank lines after it."""
    lines = _split(text)
    heading, end = _section(lines, "Current understanding")
    new = _prose(prose, "understanding")
    trailing = 0
    for ln in reversed(lines[heading + 1 : end]):
        if ln.strip():
            break
        trailing += 1
    lines[heading + 1 : end] = [*new, *([""] * trailing)]
    return _join(lines)


STANDING_MAX_LINES = 5
STANDING_MAX_CHARS = 800


@keeps_line_endings
def set_standing(text: str, prose: str) -> str:
    """Replace the body of ``## Where it stands``, or insert the section just before ``## Current understanding``.

    At most :data:`STANDING_MAX_LINES` non-empty lines and :data:`STANDING_MAX_CHARS` characters, counted after
    ``\\r\\n`` and a lone ``\\r`` become ``\\n``."""
    prose = prose.replace("\r\n", "\n").replace("\r", "\n")
    new = _prose(prose, "where it stands")
    body = [ln for ln in new if ln.strip()]
    if len(body) > STANDING_MAX_LINES:
        raise LabError(f"where it stands has {len(body)} lines; the limit is {STANDING_MAX_LINES}")
    chars = len(prose.strip())
    if chars > STANDING_MAX_CHARS:
        raise LabError(f"where it stands is {chars} characters; the limit is {STANDING_MAX_CHARS}")
    lines = _split(text)
    try:
        heading, end = _section(lines, "Where it stands")
    except LabError:
        at, _ = _section(lines, "Current understanding")
        lines[at:at] = ["## Where it stands", *new, ""]
        return _join(lines)
    trailing = 0
    for ln in reversed(lines[heading + 1 : end]):
        if ln.strip():
            break
        trailing += 1
    lines[heading + 1 : end] = [*new, *([""] * (max(trailing, 1) if end < len(lines) else trailing))]
    return _join(lines)


@keeps_line_endings
def add_evidence(text: str, target: str, why: str) -> str:
    """List ``[[target]] — why`` under Evidence. A no-op when the target is already listed."""
    t = _thread(text)
    lines = _split(text)
    heading, end = _section(lines, "Evidence")
    name = _link_target(target)
    line = f"- [[{name}]] — {_norm(why, 'evidence reason')}"
    if any(e.target == name for e in t.evidence):
        return text
    lines.insert(_last_content(lines, heading, end) + 1, line)
    return _join(lines)


@keeps_line_endings
def set_experiment_line(
    text: str, eid: str, target: str, title: str, status: str, when: str, note: str | None = None
) -> str:
    """Insert an experiment line at the top of ``## Experiments``, or update it in place."""
    if not _EID_FULL.match(eid):
        raise LabError(f"'{eid}' is not an experiment ID (E<n>)")
    if status not in EXPERIMENT_STATUSES:
        raise LabError(f"unknown experiment status '{status}'")
    t = _thread(text)
    lines = _split(text)
    heading, _ = _section(lines, "Experiments")
    line = f"- [[{_link_target(target)}|{eid}]] {_norm(title, 'experiment title', dot=True)} · {status} · "
    line += _field(when, "experiment when")
    if note is not None:
        line += f" — {_norm(note, 'experiment note', dot=True)}"
    existing = next((e for e in t.experiments if e.eid == eid), None)
    if existing is not None:
        lines[existing.line - 1] = line
    else:
        lines.insert(heading + 1, line)
    return _join(lines)


# --- new files -------------------------------------------------------------------------


def _check_slug(slug: str) -> None:
    if not re.fullmatch(SLUG_RE, slug):
        raise LabError(f"bad thread slug '{slug}'")


def new_front_page(
    slug: str,
    title: str,
    question: str,
    open_questions: list[str],
    evidence: list[tuple[str, str]],
    created: str,
    visibility: str,
) -> str:
    """A fresh ``proposed`` front page with every heading present. ``visibility`` is written as the privacy layer
    reads it (:func:`scout.kb.privacy.visibility_value`): ``Private`` or ``secret`` is written ``private``."""
    _check_slug(slug)
    name = _norm(title, "title", dot=True)
    day = _field(created, "created date")
    fm = [
        "---",
        "type: lab-thread",
        f"title: {_scalar(name)}",
        "status: proposed",
        f"created: {_scalar(day)}",
        f"visibility: {visibility_value(_field(visibility, 'visibility'))}",
        f"next_q: {len(open_questions) + 1}",
        "next_e: 1",
        "---",
    ]
    qs = [
        f"- **Q{n}** {_norm(q, 'question text', dot=True)} · open · raised {day}"
        for n, q in enumerate(open_questions, 1)
    ]
    ev = [f"- [[{_link_target(tgt)}]] — {_norm(why, 'evidence reason')}" for tgt, why in evidence]
    out = [
        *fm,
        f"# {name}",
        "",
        "## Question",
        *_prose(question, "question"),
        "",
        "## Current understanding",
        "",
        "## Open questions",
        *qs,
        "",
        "## Answered questions",
        "",
        "## Experiments",
        "",
        "## Evidence",
        *ev,
        "",
        "## Comments",
        "",
    ]
    return _join(out)


def new_timeline(slug: str, title: str, visibility: str = "normal") -> str:
    """A fresh timeline. A private thread's says so in its frontmatter: the privacy layer labels each file by
    its own frontmatter, so a timeline without it would label normal and name the thread to a delegate."""
    _check_slug(slug)
    h1 = f"# {_norm(title, 'title', dot=True)} — timeline\n"
    return with_visibility(h1, visibility)


@keeps_line_endings
def with_visibility(text: str, visibility: str) -> str:
    """``text`` (a timeline) carrying ``visibility: private`` when ``visibility`` is private: a frontmatter
    block is added, or the key set in the one there. A normal thread's text comes back unchanged; any value but
    ``normal`` counts as private, as the privacy layer reads it."""
    if visibility_value(visibility) == "normal":
        return text
    if frontmatter_block(_split(text)) is not None:
        return set_frontmatter(text, visibility="private")
    return f"---\nvisibility: private\n---\n{text.removeprefix(chr(0xFEFF))}"


@keeps_line_endings
def prepend_timeline(text: str, entry: TimelineEntry) -> str:
    """Insert an entry directly under the H1, so the file stays newest first."""
    if not _STAMP_RE.match(entry.stamp):
        raise LabError(f"bad timeline stamp {entry.stamp!r}; expected YYYY-MM-DD HH:MM")
    if entry.tag not in TIMELINE_TAGS:
        raise LabError(f"unknown timeline tag '{entry.tag}'")
    if not entry.bullets:
        raise LabError("timeline entry has no bullets")
    bullets = [f"- {_norm(b, 'timeline bullet')}" for b in entry.bullets]
    lines = _split(text)
    in_fence = fenced(lines)
    h1 = next((i for i, ln in enumerate(lines) if not in_fence[i] and _H1_RE.match(ln)), None)
    if h1 is None:
        raise LabError("timeline has no '# <title> — timeline' heading")
    rest = lines[h1 + 1 :]
    while rest and not rest[0].strip():
        rest.pop(0)
    block = [f"### {entry.stamp} · {entry.tag}", *bullets]
    out = [*lines[: h1 + 1], "", *block]
    out += ["", *rest] if rest else [""]
    return _join(out)
