"""The proposals an agent puts in its inbox (#550 V4), and the strict check every one passes.

A proposal is one JSON file, ``inbox/<delegate>/<ULID>.json``, in the
delegate's inbox repository. Everything in it comes from outside the laptop,
so it is data, never an instruction, and :func:`parse` accepts only the exact
shape below; anything else is refused with a reason code, never repaired.

``schema_version`` 1, fixed fields:

- ``id``: the ULID in the file name; ``delegate``: the inbox's delegate id;
  ``made_at``: ``YYYY-MM-DDTHH:MM:SSZ``; ``kind``.
- ``kind: observation``: ``text`` (1–4000 characters), optional ``about`` (a
  name or slug, at most 200) and ``source`` (a URL or a note, at most 500).
- ``kind: action_item_op``: ``op``, ``tag`` (the item's ``[#TAG]``), ``date``
  (the daily file's ``YYYY-MM-DD``) and ``args``, whose keys are fixed per op:

  ========================  =============================================
  ``mark-done``             ``undo`` (bool, optional)
  ``snooze``                ``until`` (``YYYY-MM-DD``)
  ``add-comment``           ``comment`` (one line, 1–1000 characters)
  ``set-estimate``          ``minutes`` (1–1440), ``kind`` (optional word)
  ``set-block``             ``day`` (``YYYY-MM-DD``), ``start``/``end`` (``HH:MM``)
  ``clear-block``           nothing
  ========================  =============================================

  The engine's own command checks what the shape can't (an estimate on the
  owner's grid, a block window); its refusal becomes the proposal's outcome.
- ``kind: note_edit``: ``path`` (a ``knowledge-base/<folder>/…/<name>.md`` note in one of
  :data:`NOTE_EDIT_FOLDERS`, the KB's entity and note folders, or on layout v2 in a space's
  :data:`NOTE_EDIT_SPACE_FOLDERS`, the space checked at accept; never Scout's own
  records, no folder or file starting with a dot),
  ``edits`` (1–10 ``{old, new}`` pairs, applied in order) and an optional
  ``reason`` (one line, at most 300). ``old`` (1–2000 characters) is text the
  note holds exactly once; it is matched, never written, but it may hold no
  markup and no hidden character but a newline or a tab. ``new`` (at most 4000; empty
  deletes ``old``) is written, so it passes every text rule below. Nothing is
  applied from a note edit automatically: it waits for the owner's
  ``inbox review``, which checks it against the note and the delegate's mirror.
- ``kind: document``: a whole document the agent holds elsewhere, in one proposal:
  ``document`` (its own id there: 1–64 lower-case letters, digits and hyphens, so a
  UUID fits), ``title`` (one line, at most 200), ``revision`` (a whole number that
  grows with each change), ``text`` (Markdown, at most 100,000 characters) and an
  optional ``url`` (its web address, at most 500). It too waits for ``inbox review``.
  Its file may be larger than any other proposal's (:data:`MAX_DOCUMENT_BYTES`).

Text that can reach the vault can't forge a line there, hide one, or speak
for the owner. A document's ``text`` may hold web links, task checkboxes, code
blocks and rules, since it is filed as a quote in a note of the agent's own
(:func:`scout.delegate_markup.banned_in_document`); every other rule holds for
it too. No text field holds a control, format, surrogate, private-use,
unassigned or invisible character (``text`` alone may keep a newline and a
tab). None holds markup (:func:`scout.delegate_markup.banned`, after NFKC
folding): ``[[`` or ``[#`` (a proposal can neither link a note nor name a
task), ``<!--``, ``-->``, ``![``, ``](``, ``%%`` (an Obsidian comment, or a
``%%privacy:allow%%`` marker), ``[from-agent`` (Scout's own mark), ``[!`` (a
callout), a raw HTML tag or autolink (``<`` before a letter, ``/``, ``!`` or
``?``), ``` or ~~~, ``scout: user:`` (the owner's inline comment), a task
checkbox or a ``[label]:`` link definition at a line's start, or the owner-directive marker ``//==<<`` or
``>>==//``, any case, with whitespace inside or not. A note edit's ``old``
holds none of it either: an edit changes plain text only. No key may repeat, and no float
may be NaN or infinite. Every pattern is anchored with ``\\Z``, so a trailing
newline never passes. ``made_at`` is the agent's claim, shown and never used
for order. The ULID's own time may not be ahead of the laptop's clock
(``parse(now=...)``). Any other failure is ``bad_entry``: parse never raises
anything but :class:`ProposalError`.
"""

from __future__ import annotations

import datetime as dt
import functools
import json
import re
import unicodedata
from collections.abc import Sequence
from dataclasses import dataclass
from typing import Any

from scout import delegate_markup as markup
from scout.ids import new_ulid

SCHEMA_VERSION = 1
MAX_BYTES = 16 * 1024  # one proposal file, of any kind but a document
MAX_DOCUMENT_BYTES = 256 * 1024  # one document's proposal file: the most any proposal's may hold
DOCUMENT_LIMIT = 100_000  # characters of a document's text
MAX_REVISION = 10**9
MAX_PER_PULL = 50  # proposals taken from one inbox in one pull, in ULID order
KINDS = ("observation", "action_item_op", "note_edit", "document")
# Never applied by inbox apply: the owner reviews them.
REVIEWED_KINDS = frozenset({"observation", "note_edit", "document"})
MAX_EDITS = 10  # {old, new} pairs in one note edit
OLD_LIMIT = 2000
NEW_LIMIT = 4000
REASON_LIMIT = 300
OPS: dict[str, dict[str, bool]] = {  # op -> {arg: required}
    "mark-done": {"undo": False},
    "snooze": {"until": True},
    "add-comment": {"comment": True},
    "set-estimate": {"minutes": True, "kind": False},
    "set-block": {"day": True, "start": True, "end": True},
    "clear-block": {},
}
# Every pattern ends at \Z, never $: $ also matches before a final newline, so "<ULID>.json\n" would alias the
# real file. A ULID's first character is 0-7: 26 Crockford characters hold 130 bits, a ULID 128.
ULID_RE = re.compile(r"^[0-7][0-9A-HJKMNP-TV-Z]{25}\Z")  # Crockford base32, as ids.new_ulid makes them
PATH_RE = re.compile(r"^inbox/([a-z0-9][a-z0-9-]{0,39})/([0-7][0-9A-HJKMNP-TV-Z]{25})\.json\Z")
TAG_RE = re.compile(r"^(?=[A-Z0-9]{2,8}\Z)[A-Z0-9]*[A-Z][A-Z0-9]*\Z")  # ids._TAG_BODY, anchored
# A document's id names its note's file: one case only, since a Mac's disk takes "Ab" and "ab" for one file.
DOCUMENT_RE = re.compile(r"^[a-z0-9][a-z0-9-]{0,63}\Z")
_DATE_RE = re.compile(r"^\d{4}-\d{2}-\d{2}\Z")
_TIME_RE = re.compile(r"^([01]\d|2[0-3]):[0-5]\d\Z")
_MADE_AT_RE = re.compile(r"^\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}Z\Z")
_KIND_WORD_RE = re.compile(r"^[a-z][a-z0-9-]{0,23}\Z")
# A note edit's path: under knowledge-base/, at most 8 folders deep, each part starting with a letter or digit (so
# never `.`, `..` or a dot folder), a .md file, inside one of NOTE_EDIT_FOLDERS.
_NOTE_PART = r"[A-Za-z0-9][A-Za-z0-9 ._,()&'+-]{0,119}"
NOTE_PATH_RE = re.compile(rf"^knowledge-base/(?:{_NOTE_PART}/){{0,8}}{_NOTE_PART}\.md\Z")
# The folders a note edit may target (an allowlist, compared exactly): the KB's entity and note folders, as the
# bootstrap lays them out and agent queries rank them (scout.kb.agent_query's canonical folders). Never Scout's own
# records (session-log/, review and research queues, the mistake audit, connector health, lab/, change maps,
# from-agents/), which runs act on, nor personal/ or recurring-tasks/.
NOTE_EDIT_FOLDERS: tuple[tuple[str, ...], ...] = (
    ("projects",),
    ("people",),
    ("topics",),
    ("sources",),
    ("ontology", "entities"),
)
# On layout v2 (ADR 0011) the note folders sit in a space: knowledge-base/<space>/<one of these>/. Parsing takes
# any space key that isn't a Scout-wide folder; whether the vault has that space, and whether it is one agents may
# edit (visibility normal, never private), is checked at accept (delegate_review), where the vault is known.
NOTE_EDIT_SPACE_FOLDERS: tuple[str, ...] = ("projects", "people", "topics", "sources")
# Scout's record files, which runs read as their state: refused by name at any depth, even inside an allowed
# folder (each part's stem, NFC and case-folded: "Session-Log.md", "projects/x/review-queue/"). The kb-lint
# ``log_globs`` the engine ships (scout/defaults/scout-config.yaml: session log, mistake audit, the queues, a
# project's decision log, nav history and ``knowledge/*-decisions*``) are matched too, case-folded, and their
# names join this list (:func:`record_path`); a vault's own config may add more, checked at accept.
RECORD_STEMS = frozenset(
    {
        "scout-mistake-audit",
        "mistake-audit",
        "review-queue",
        "research-queue",
        "session-log",
        "connector-health",
        "channels",
        "change-map",
        "lab",
        "from-agents",
        "decisions-log",
        "decision-log",
        "nav-history",
        "kg-audits",
        "archive",
    }
)
# Characters that can hide or forge text: every control (Cc; ``text`` alone keeps \n and \t), format (Cf: bidi,
# zero-width, soft hyphen, the tag characters U+E0000-E007F), surrogate (Cs), private-use (Co) and unassigned (Cn)
# character, the line and paragraph separators (Zl, Zp), and invisible marks that aren't in those categories.
_BAD_CATEGORIES = frozenset({"Cc", "Cf", "Cs", "Co", "Cn", "Zl", "Zp"})
_INVISIBLE = frozenset(
    [chr(c) for c in range(0xFE00, 0xFE10)]  # variation selectors
    + [chr(c) for c in range(0xE0100, 0xE01F0)]  # variation selectors supplement
    + ["\u034f", "\u115f", "\u1160", "\u3164", "\uffa0", "\u180e", "\u00ad"]
)
# Markup that means something to Scout or to a renderer is refused in every text field: scout.delegate_markup.
# The task checkbox below is also refused with whitespace (a newline too) between the marker and the box, and the
# owner-directive marker (//==<< … >>==//) with all whitespace removed, as the phases sweep for it.
_CHECKBOX_RE = re.compile(r"^\s*(?:[-*+]|\d+[.)])\s*\[[ xX]\]", re.MULTILINE)
_DIRECTIVES = ("//==<<", ">>==//")
FUTURE_SLACK = dt.timedelta(minutes=10)  # a ULID's time may run this far ahead of the laptop's clock
_CROCKFORD = "0123456789ABCDEFGHJKMNPQRSTVWXYZ"


class ProposalError(ValueError):
    """A proposal that isn't the exact shape. ``code`` names why, for the record; never the content."""

    def __init__(self, code: str, detail: str = "") -> None:
        super().__init__(f"{code}: {detail}" if detail else code)
        self.code = code


@dataclass(frozen=True)
class Proposal:
    id: str
    delegate: str
    made_at: str
    kind: str
    body: dict[str, Any]  # the kind's own fields, checked

    def to_json(self) -> dict[str, Any]:
        return {
            "schema_version": SCHEMA_VERSION,
            "id": self.id,
            "delegate": self.delegate,
            "made_at": self.made_at,
            "kind": self.kind,
            **self.body,
        }

    def to_bytes(self) -> bytes:
        return (json.dumps(self.to_json(), indent=2, sort_keys=True, ensure_ascii=False) + "\n").encode("utf-8")

    @property
    def path(self) -> str:
        return f"inbox/{self.delegate}/{self.id}.json"


def _no_repeats(pairs: list[tuple[str, Any]]) -> dict[str, Any]:
    seen: dict[str, Any] = {}
    for key, value in pairs:
        if key in seen:
            raise ProposalError("duplicate_key", key)
        seen[key] = value
    return seen


def _no_nan(token: str) -> float:
    raise ProposalError("not_a_number", token)


def _exact_keys(obj: dict[str, Any], required: set[str], optional: set[str], where: str) -> None:
    keys = set(obj)
    if not required <= keys:
        raise ProposalError("missing_field", f"{where}: {', '.join(sorted(required - keys))}")
    if not keys <= required | optional:
        raise ProposalError("unknown_field", f"{where}: {', '.join(sorted(keys - required - optional))}")


def _text(value: Any, field: str, limit: int, *, one_line: bool, minimum: int = 1, addresses: bool = False) -> str:
    """``value`` checked as agent text. ``addresses``: a web address is allowed, for an observation's ``source``,
    which is kept in the note's frontmatter (``agent_source``) and shown as text, never in its body."""
    if not isinstance(value, str):
        raise ProposalError("bad_field", f"{field} isn't a string")
    if not minimum <= len(value) <= limit or not value.strip():
        raise ProposalError("bad_field", f"{field} must be {minimum}-{limit} characters, not blank")
    if _hidden(value, keep="" if one_line else "\n\t"):
        raise ProposalError("bad_field", f"{field} holds a control, format, invisible or unassigned character")
    allow = frozenset({"url"}) if addresses else frozenset()
    found = markup.banned(value, allow) or ("checkbox" if _CHECKBOX_RE.search(markup.fold(value)) else None)
    squeezed = re.sub(r"\s+", "", markup.fold(value))
    if found is None and any(d in squeezed for d in _DIRECTIVES):
        found = "directive_open"
    if found is not None:
        raise ProposalError(
            "bad_field",
            f"{field} holds markup ({markup.name(found)}): no [[, [#, [!, <!--, -->, ![, ](, %%, [from-agent, HTML "
            "tags, ``` or ~~~, scout: user:, task checkboxes, [label]: link definitions, web addresses (http:, www., "
            "//), lines of only --- or ... or owner-directive markers",
        )
    return value


def _lines(numbers: list[int]) -> str:
    """Line numbers as an agent reads them, the first ten: they say where, never what."""
    listed = [str(n) for n in dict.fromkeys(numbers)]
    more = f" and {len(listed) - 10} more" if len(listed) > 10 else ""
    return f"{'line' if len(listed) == 1 else 'lines'} {', '.join(listed[:10])}{more}"


def _document_text(value: Any) -> str:
    """A document's Markdown: checked as :func:`_text` checks other text, with what a document may also hold."""
    if not isinstance(value, str):
        raise ProposalError("bad_field", "text isn't a string")
    if not 1 <= len(value) <= DOCUMENT_LIMIT or not value.strip():
        raise ProposalError("bad_field", f"text must be 1-{DOCUMENT_LIMIT} characters, not blank")
    if _hidden(value, keep="\n\t"):
        lines = [n for n, line in enumerate(value.split("\n"), 1) if _hidden(line, keep="\t")]
        raise ProposalError(
            "bad_field",
            f"text holds a control, format, invisible or unassigned character on {_lines(lines)} "
            "(an emoji can hold one)",
        )
    found = markup.refused_in_document(value)
    squeezed = re.sub(r"\s+", "", markup.fold(value))
    if not found and any(d in squeezed for d in _DIRECTIVES):
        found = [(1, "directive_open")]
    if found:
        kinds = dict.fromkeys(kind for _line, kind in found)
        where = "; ".join(f"{markup.name(k)} on {_lines([n for n, kind in found if kind == k])}" for k in kinds)
        raise ProposalError(
            "bad_field",
            f"text holds markup a document may not ({where}): no [[, ]], [#, [!, ][, ]:, <!--, -->, ![, "
            "%%, [from-agent, HTML tags but <br>, scout: user: or owner-directive markers, and only links "
            "that start with http:// or https://",
        )
    return value


def _web_address(value: Any) -> str:
    url = _text(value, "url", 500, one_line=True, addresses=True)
    if not re.match(r"https?://[^\s/]", url) or re.search(r"\s", url):
        raise ProposalError("bad_field", "url must start with http:// or https://")
    return url


def _document(doc: dict[str, Any]) -> dict[str, Any]:
    key, revision = doc["document"], doc["revision"]
    if not isinstance(key, str) or not DOCUMENT_RE.match(key):
        raise ProposalError("bad_field", "document must be 1-64 lower-case letters, digits and hyphens")
    if isinstance(revision, bool) or not isinstance(revision, int) or not 0 <= revision <= MAX_REVISION:
        raise ProposalError("bad_field", f"revision must be a whole number from 0 to {MAX_REVISION}")
    body = {"document": key, "title": _text(doc["title"], "title", 200, one_line=True), "revision": revision,
            "text": _document_text(doc["text"])}  # fmt: skip
    if "url" in doc:
        body["url"] = _web_address(doc["url"])
    return body


def _hidden(value: str, *, keep: str) -> bool:
    """Whether ``value`` holds a character that can hide or forge text (``keep`` excepted)."""
    return any(ch not in keep and (unicodedata.category(ch) in _BAD_CATEGORIES or ch in _INVISIBLE) for ch in value)


def ulid_time(ulid: str) -> dt.datetime:
    """The time a canonical ULID was made (its first 10 characters, milliseconds since the epoch)."""
    ms = 0
    for ch in ulid[:10]:
        ms = ms * 32 + _CROCKFORD.index(ch)
    return dt.datetime.fromtimestamp(ms / 1000, dt.UTC)


def _date(value: Any, field: str) -> str:
    if not isinstance(value, str) or not _DATE_RE.match(value):
        raise ProposalError("bad_field", f"{field} isn't YYYY-MM-DD")
    try:
        dt.date.fromisoformat(value)
    except ValueError as e:
        raise ProposalError("bad_field", f"{field} isn't a real date") from e
    return value


def _args(op: str, args: Any) -> dict[str, Any]:
    if not isinstance(args, dict):
        raise ProposalError("bad_field", "args isn't an object")
    spec = OPS[op]
    _exact_keys(args, {k for k, req in spec.items() if req}, {k for k, req in spec.items() if not req}, "args")
    out: dict[str, Any] = {}
    if "undo" in args:
        if not isinstance(args["undo"], bool):
            raise ProposalError("bad_field", "undo isn't true or false")
        out["undo"] = args["undo"]
    if "until" in args:
        out["until"] = _date(args["until"], "until")
    if "comment" in args:
        out["comment"] = _text(args["comment"], "comment", 1000, one_line=True)
    if "minutes" in args:
        minutes = args["minutes"]
        if isinstance(minutes, bool) or not isinstance(minutes, int) or not 1 <= minutes <= 1440:
            raise ProposalError("bad_field", "minutes must be a whole number from 1 to 1440")
        out["minutes"] = minutes
    if "kind" in args:
        if not isinstance(args["kind"], str) or not _KIND_WORD_RE.match(args["kind"]):
            raise ProposalError("bad_field", "kind must be a short lowercase word")
        out["kind"] = args["kind"]
    if "day" in args:
        out["day"] = _date(args["day"], "day")
    for key in ("start", "end"):
        if key in args:
            if not isinstance(args[key], str) or not _TIME_RE.match(args[key]):
                raise ProposalError("bad_field", f"{key} isn't HH:MM")
            out[key] = args[key]
    return out


def _note_path(value: Any) -> str:
    if not isinstance(value, str) or not NOTE_PATH_RE.match(value) or _hidden(value, keep=""):
        raise ProposalError("bad_field", "path isn't a knowledge-base/…/<name>.md note")
    parts = value.split("/")
    stem = parts[-1][: -len(".md")]
    folders = tuple(parts[1:-1])
    inside = any(folders[: len(allowed)] == allowed for allowed in NOTE_EDIT_FOLDERS) or note_space(value) is not None
    if any(part.endswith(".") or part != part.strip() for part in [*parts[:-1], stem]) or not inside:
        raise ProposalError(
            "bad_field",
            "path isn't a note a delegate may edit: only notes under knowledge-base/ "
            + ", ".join("/".join(f) + "/" for f in NOTE_EDIT_FOLDERS)
            + ", or in a space's "
            + ", ".join(f + "/" for f in NOTE_EDIT_SPACE_FOLDERS),
        )
    if record_path(value):
        raise ProposalError("bad_field", "path names one of Scout's record files, which agents can't edit")
    return value


def note_space(rel: str) -> str | None:
    """The space key when ``rel`` is ``knowledge-base/<space>/<note folder>/…`` (layout v2), else None. A key is
    a name a space may have (:data:`scout.config.SPACE_KEY_RE`, no Scout-wide folder); the vault's registry is
    not consulted here."""
    from scout.config import RESERVED_SPACE_KEYS, SPACE_KEY_RE

    parts = rel.split("/")
    if len(parts) < 4 or parts[0] != "knowledge-base" or parts[2] not in NOTE_EDIT_SPACE_FOLDERS:
        return None
    space = parts[1]
    return space if SPACE_KEY_RE.match(space) and space not in RESERVED_SPACE_KEYS else None


@functools.cache
def _shipped_log_globs() -> tuple[str, ...]:
    """The kb-lint ``log_globs`` the engine ships, case-folded: Scout's dated records. Never a vault's config,
    which a run can write; an unreadable default refuses nothing more than :data:`RECORD_STEMS` does."""
    from scout.config import _read_packaged_defaults

    try:
        globs = (_read_packaged_defaults().get("kb_lint") or {}).get("log_globs") or ()
    except Exception:  # noqa: BLE001 - the stems below still hold
        return ()
    return tuple(g.casefold() for g in globs if isinstance(g, str))


def record_path(rel: str, extra_globs: Sequence[str] = ()) -> bool:
    """Whether ``rel`` is (or sits in) one of Scout's record files: a part whose stem, NFC and case-folded, is a
    :data:`RECORD_STEMS` name or holds ``-decisions``, or a path a shipped (or ``extra_globs``) ``log_globs``
    glob matches, case-folded."""
    from scout.kb.lint_config import glob_match

    folded = unicodedata.normalize("NFC", rel).casefold()
    parts = folded.split("/")
    names = [p[: -len(".md")] if p.endswith(".md") else p for p in parts[1:]]
    if any(n in RECORD_STEMS or "-decisions" in n for n in names):
        return True
    return any(glob_match(g.casefold(), folded) for g in (*_shipped_log_globs(), *extra_globs))


def _edits(value: Any) -> list[dict[str, str]]:
    if not isinstance(value, list) or not 1 <= len(value) <= MAX_EDITS:
        raise ProposalError("bad_field", f"edits must be a list of 1-{MAX_EDITS} {{old, new}} pairs")
    out: list[dict[str, str]] = []
    for edit in value:
        if not isinstance(edit, dict):
            raise ProposalError("bad_field", "an edit isn't an object")
        _exact_keys(edit, {"old", "new"}, set(), "edit")
        old, new = edit["old"], edit["new"]
        if not isinstance(old, str) or not 1 <= len(old) <= OLD_LIMIT or not old.strip():
            raise ProposalError("bad_field", f"old must be 1-{OLD_LIMIT} characters, not blank")
        if _hidden(old, keep="\n\t"):
            raise ProposalError("bad_field", "old holds a control, format, invisible or unassigned character")
        if (found := markup.banned(old)) is not None:
            raise ProposalError(
                "bad_field", f"old holds markup ({markup.name(found)}): an edit changes plain text only"
            )
        if not isinstance(new, str) or len(new) > NEW_LIMIT:
            raise ProposalError("bad_field", f"new must be a string of at most {NEW_LIMIT} characters")
        if new:
            _text(new, "new", NEW_LIMIT, one_line=False)
        if new == old:
            raise ProposalError("bad_field", "an edit's new is its old: it changes nothing")
        if any(ch in text for text in (old, new) for ch in "`\\"):
            # A backslash escapes the note's markup next to it and a backtick can make it code (#1043 N4): an
            # edit's text holds neither, so it never changes how the owner's links, comments or directives render.
            raise ProposalError("bad_field", "an edit's old and new may hold no backtick or backslash")
        out.append({"old": old, "new": new})
    return out


def parse(path: str, data: bytes, delegate: str, *, now: dt.datetime | None = None) -> Proposal:
    """The proposal at inbox ``path`` holding ``data``, from ``delegate``'s inbox, or :class:`ProposalError`.

    With ``now``, a ULID made more than :data:`FUTURE_SLACK` after it is refused (``future_id``). Any other
    failure (deep nesting, an odd type) is refused as ``bad_entry``: nothing an agent writes can raise past here.
    """
    try:
        return _parse(path, data, delegate, now=now)
    except ProposalError:
        raise
    except Exception as e:  # noqa: BLE001 - the input is hostile; every failure is a refusal
        raise ProposalError("bad_entry", type(e).__name__) from None


def _parse(path: str, data: bytes, delegate: str, *, now: dt.datetime | None) -> Proposal:
    match = PATH_RE.match(path)
    if match is None:
        raise ProposalError("bad_path")
    if match[1] != delegate:
        raise ProposalError("wrong_delegate", "the path names another delegate")
    if len(data) > MAX_DOCUMENT_BYTES:
        raise ProposalError("too_big", f"{len(data)} bytes")
    try:
        text = data.decode("utf-8")
        doc = json.loads(text, object_pairs_hook=_no_repeats, parse_constant=_no_nan)
    except ProposalError:
        raise
    except (UnicodeDecodeError, ValueError) as e:
        raise ProposalError("not_json") from e
    if not isinstance(doc, dict):
        raise ProposalError("not_an_object")
    if doc.get("schema_version") != SCHEMA_VERSION or isinstance(doc.get("schema_version"), bool):
        raise ProposalError("bad_schema_version")
    kind = doc.get("kind")
    if kind not in KINDS:
        raise ProposalError("bad_kind")
    if kind != "document" and len(data) > MAX_BYTES:
        raise ProposalError("too_big", f"{len(data)} bytes")
    common = {"schema_version", "id", "delegate", "made_at", "kind"}
    if kind == "observation":
        _exact_keys(doc, common | {"text"}, {"about", "source"}, "proposal")
    elif kind == "note_edit":
        _exact_keys(doc, common | {"path", "edits"}, {"reason"}, "proposal")
    elif kind == "document":
        _exact_keys(doc, common | {"document", "title", "revision", "text"}, {"url"}, "proposal")
    else:
        _exact_keys(doc, common | {"op", "tag", "date", "args"}, set(), "proposal")
    if doc["id"] != match[2] or not isinstance(doc["id"], str) or not ULID_RE.match(doc["id"]):
        raise ProposalError("bad_id", "id isn't the ULID in the file name")
    if now is not None and ulid_time(doc["id"]) > now + FUTURE_SLACK:
        raise ProposalError("future_id", "the ULID's time is ahead of this computer's clock")
    if doc["delegate"] != delegate:
        raise ProposalError("wrong_delegate", "the proposal names another delegate")
    if not isinstance(doc["made_at"], str) or not _MADE_AT_RE.match(doc["made_at"]):
        raise ProposalError("bad_field", "made_at isn't YYYY-MM-DDTHH:MM:SSZ")
    try:
        dt.datetime.strptime(doc["made_at"], "%Y-%m-%dT%H:%M:%SZ")
    except ValueError as e:
        raise ProposalError("bad_field", "made_at isn't a real time") from e
    body: dict[str, Any]
    if kind == "observation":
        body = {"text": _text(doc["text"], "text", 4000, one_line=False)}
        if "about" in doc:
            body["about"] = _text(doc["about"], "about", 200, one_line=True)
        if "source" in doc:
            body["source"] = _text(doc["source"], "source", 500, one_line=True, addresses=True)
    elif kind == "note_edit":
        body = {"path": _note_path(doc["path"]), "edits": _edits(doc["edits"])}
        if "reason" in doc:
            body["reason"] = _text(doc["reason"], "reason", REASON_LIMIT, one_line=True)
    elif kind == "document":
        body = _document(doc)
    else:
        op = doc["op"]
        if not isinstance(op, str) or op not in OPS:
            raise ProposalError("bad_op")
        if not isinstance(doc["tag"], str) or not TAG_RE.match(doc["tag"]):
            raise ProposalError("bad_field", "tag isn't an item's [#TAG]")
        body = {"op": op, "tag": doc["tag"], "date": _date(doc["date"], "date"), "args": _args(op, doc["args"])}
    return Proposal(id=doc["id"], delegate=delegate, made_at=doc["made_at"], kind=kind, body=body)


def make(delegate: str, kind: str, body: dict[str, Any], *, now: dt.datetime | None = None) -> Proposal:
    """A new proposal from the agent's side, checked exactly as the laptop will check it."""
    when = (now or dt.datetime.now(dt.UTC)).strftime("%Y-%m-%dT%H:%M:%SZ")
    draft = Proposal(id=new_ulid(), delegate=delegate, made_at=when, kind=kind, body=body)
    return parse(draft.path, draft.to_bytes(), delegate)
