"""``scoutctl mcp serve``: Scout's query verbs as a remote MCP server, for agents that can't run a command.

A Claude chat, a phone app or any other client that reaches tools only through a connector can't call
``scoutctl query``. This server offers the same read-only verbs (:mod:`scout.kb.agent_query`) as MCP
tools over the streamable HTTP transport, so the client adds it as a remote (custom) connector.

Writes never reach the vault from here. An agent that is a delegate (``privacy.delegates`` lists it) and has an
inbox clone on this server (``--inbox <agent>=<clone>``) also gets three propose tools: each one writes a
proposal in that clone and pushes it to the delegate's inbox, exactly as ``scoutctl inbox propose`` would, and
the owner's Scout reviews it (``scoutctl inbox pull``, ``inbox review``). Nothing is applied until the owner
accepts it.

Who is asking comes from the token, never from the client's word. Each token belongs to one agent id; a
call reads as the reader :func:`scout.kb.agent_query.reader_for` gives that agent (``delegate:<agent>``
when ``privacy.delegates`` lists it, else ``elsewhere``), narrowed by the server's own ``SCOUT_READER``.
So two agents on one server see two views, and serving a delegate mirror pins every token to that
delegate's view. Every call lands in the audit log (``.scout-logs/kb-reads.jsonl``) with the agent's id.

Tokens are kept only as SHA-256 hashes (:class:`TokenStore`), one ``<agent> <sha256>`` line each, from
``--tokens <file>`` or ``SCOUT_MCP_TOKENS``. A client sends its token as ``Authorization: Bearer <token>``,
or, where it can't set a header, as the last part of the URL path: ``/mcp/<token>``.

One server can also serve many vaults, one per account (``--accounts <file>``, :mod:`scout.mcp_accounts`): a
token then names an account as well as an agent, and every call takes its vault, environment and inbox from the
token's grant, never from the process, so no request reaches another account's notes. Each account then has limits
(:mod:`scout.mcp_limits`), so one can't use up the server, and a log of who called what and when
(:mod:`scout.mcp_audit`).

The transport is the stateless, JSON-only form of streamable HTTP: every request gets one
``application/json`` response, no session id, no server-sent events (``GET`` is 405). Nothing here writes
the vault; the only files it appends to are the audit logs, and the only repository it commits to is an agent's
own inbox clone.
"""

from __future__ import annotations

import hashlib
import hmac
import json
import re
import secrets
import subprocess
import sys
import threading
import time
from collections.abc import Callable, Iterable, Iterator, Mapping
from concurrent.futures import CancelledError, Future, ThreadPoolExecutor
from concurrent.futures import TimeoutError as FutureTimeout
from contextlib import contextmanager
from dataclasses import dataclass
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import TYPE_CHECKING, Any
from urllib.parse import unquote

from scout.kb import agent_query as aq
from scout.kb import timing
from scout.kb.reader import is_delegate_id
from scout.mcp_limits import HOUR, MINUTE, Meter, Slots, wait_words
from scout.plural import noun

if TYPE_CHECKING:
    from scout.mcp_accounts import Grant, GrantStore, Lookup
    from scout.mcp_audit import CallAudit
    from scout.mcp_sign_in import SignIn

TOKENS_ENV = "SCOUT_MCP_TOKENS"
ENDPOINT = "/mcp"
HEALTH = "/healthz"
# Newest first. A client that asks for one of these gets it; any other gets the newest.
PROTOCOL_VERSIONS = ("2025-11-25", "2025-06-18", "2025-03-26", "2024-11-05")
MAX_BODY = 1 << 20
# How many read calls run at once. Reads run side by side, so one slow search no longer
# holds up an `info` or a `get` behind it; a call beyond these waits for a free one.
WORKERS = 4
# How long a read may take before its client gets an answer anyway: well inside the time a
# connector waits. An HTTP client that gives up doesn't stop the call it sent, so a call
# that runs past this keeps running and its answer is kept for the retry (LATE_KEEP_S).
CALL_TIMEOUT_S = 40.0
# How long, from the start of the call, a search scans before it ranks what it found
# (canonical notes first): a partial answer in time beats a whole one after the client left.
SEARCH_BUDGET_S = 20.0
# How long an answer that came after its client stopped waiting is kept for the same call.
LATE_KEEP_S = 300.0
# Proposals write the inbox clone and push: one at a time, and one waits this long for its turn.
BUSY_WAIT_S = 45.0
# How long a proposal's push to its inbox may take in all. It runs outside the lock, so other calls answer
# meanwhile; a proposal that doesn't get out in time stays committed in the clone for the next push.
PUSH_WITHIN_S = 60.0
# The arguments a call's log line may show: counts and choices, never a name, a path or words.
# Each is shown only once it has the shape the verb accepts (:func:`_logged_arg`), else as ``?``.
_LOGGED_ARGS = ("scope", "limit", "hops", "since", "max_bytes")
# The ``since`` forms ``changes`` takes (scout.kb.delta): a duration, a date, or a full commit sha.
_SINCE_SHAPES = (
    re.compile(r"\d{1,6}[hdw]", re.ASCII),
    re.compile(r"\d{4}-\d{2}-\d{2}(?:[T ]\d{2}:\d{2}(?::\d{2})?(?:Z|[+-]\d{2}:?\d{2})?)?", re.ASCII),
    re.compile(r"[0-9a-f]{40}"),
)
# Browser origins allowed to call (a request with no Origin header, as a connector's backend sends, always is).
DEFAULT_ORIGINS = ("https://claude.ai", "https://claude.com")

INSTRUCTIONS = (
    "Scout is the owner's knowledge base: projects, people, topics, meetings and decisions, kept current by "
    "Scout's scheduled runs. Start with `search` (plain words), then `get` a note by the path or name it "
    "returns; `links` shows what a note links to and what links to it, `related` walks typed relationships "
    "between entities, `list` browses a folder, `changes` says what changed since a time, and `info` says what "
    "this connector may see. Results marked private: true are the owner's private notes: use them to answer "
    "the owner, never paste them anywhere others will read. Check `freshness` before relying on a fact that "
    "changes."
)
PROPOSE_INSTRUCTIONS = (
    " You can't change the knowledge base, but you can propose a change for the owner to review: "
    "`propose_note_edit` (exact replacements in a note you read with `get`), `propose_observation` (a new fact "
    "or a correction, in words) and `propose_task_update` (an action item: done, snoozed, a comment, an "
    "estimate, a time block). Nothing is applied until the owner accepts it; say what you proposed."
)

# With sign-in on, a token in the URL is never taken: it would sit in browser histories and proxies' logs.
NO_URL_TOKENS = "this server takes no token in its URL: use the address ending in /mcp and sign in"
# The id is the person's own, at the sign-in provider. Nothing here says which accounts exist.
UNINVITED = (
    "you're signed in, but this Scout server is by invitation and you aren't linked to a vault on it. Ask the person "
    "who runs it, and give them your sign-in id: {id}"
)

PARSE_ERROR = -32700
INVALID_REQUEST = -32600
METHOD_NOT_FOUND = -32601
INVALID_PARAMS = -32602


# ----- tokens ---------------------------------------------------------------------------


def token_hash(token: str) -> str:
    return hashlib.sha256(token.encode("utf-8")).hexdigest()


def new_token() -> str:
    """A fresh token: 256 random bits, URL-safe so it can sit in a connector URL's path."""
    return "scout_" + secrets.token_urlsafe(32)


class TokenError(ValueError):
    """A tokens file or ``SCOUT_MCP_TOKENS`` value that can't be read."""


@dataclass(frozen=True)
class TokenStore:
    """``agent -> sha256(token)`` rows. A token is looked up by its hash, in constant time per row."""

    rows: tuple[tuple[str, str], ...]

    @classmethod
    def parse(cls, text: str, source: str) -> TokenStore:
        """``<agent> <sha256>`` per line (or ``,``-separated); ``#`` starts a comment. An agent may have
        several tokens (one per client), a hash only one agent."""
        rows: list[tuple[str, str]] = []
        seen: set[str] = set()
        for n, raw in enumerate(text.replace(",", "\n").splitlines(), 1):
            line = raw.split("#", 1)[0].strip()
            if not line:
                continue
            parts = line.split()
            if len(parts) != 2:
                raise TokenError(f"{source} line {n}: expected `<agent> <sha256>`")
            agent, digest = parts[0].lower(), parts[1].lower()
            if not is_delegate_id(agent):
                raise TokenError(f"{source} line {n}: {parts[0]!r} isn't an agent id")
            if len(digest) != 64 or any(c not in "0123456789abcdef" for c in digest):
                raise TokenError(f"{source} line {n}: the hash must be 64 hex digits (`scoutctl mcp token` prints it)")
            if digest in seen:
                raise TokenError(f"{source} line {n}: that hash is listed twice")
            seen.add(digest)
            rows.append((agent, digest))
        if not rows:
            raise TokenError(f"{source} lists no tokens: add one with `scoutctl mcp token <agent>`")
        return cls(tuple(rows))

    @classmethod
    def load(cls, path: Path | None, env: Mapping[str, str]) -> TokenStore:
        if path is not None:
            try:
                return cls.parse(path.read_text(encoding="utf-8"), str(path))
            except OSError as e:
                raise TokenError(f"can't read {path}: {e.strerror or e}") from e
        value = env.get(TOKENS_ENV)
        if not value:
            raise TokenError(f"no tokens: pass --tokens <file> or set {TOKENS_ENV}")
        return cls.parse(value, TOKENS_ENV)

    def agent_for(self, token: str | None) -> str | None:
        if not token:
            return None
        digest = token_hash(token)
        found = None
        for agent, known in self.rows:  # no early exit: every row is compared
            if hmac.compare_digest(digest, known):
                found = agent
        return found

    @property
    def agents(self) -> list[str]:
        return sorted({a for a, _ in self.rows})


INBOXES_ENV = "SCOUT_MCP_INBOXES"


def inbox_clones(given: Iterable[str], env: Mapping[str, str], tokens: TokenStore, vault: Path) -> dict[str, Path]:
    """``agent -> inbox clone`` from ``--inbox <agent>=<clone>`` values, else ``SCOUT_MCP_INBOXES``.

    ``TokenError`` for a value that isn't ``<agent>=<clone>``, an agent no token belongs to, or a folder
    that isn't a clone of an inbox (a vault, a mirror, inside the vault). Which agent is a delegate is checked
    on every call, since the policy can change while the server runs.
    """
    from scout.delegate_inbox import inbox_clone
    from scout.repo_sync import RepoSyncError

    values = list(given) or [v for v in env.get(INBOXES_ENV, "").split(",") if v.strip()]
    out: dict[str, Path] = {}
    for value in values:
        agent, sep, folder = value.strip().partition("=")
        agent = agent.strip().lower()
        if not sep or not is_delegate_id(agent) or not folder.strip():
            raise TokenError(f"--inbox takes <agent>=<clone>, not {value!r}")
        if agent not in tokens.agents:
            raise TokenError(f"--inbox {agent}: no token is for {agent} (`scoutctl mcp token {agent}`)")
        if agent in out:
            raise TokenError(f"--inbox {agent} is given twice")
        try:
            out[agent] = inbox_clone(Path(folder.strip()), {"SCOUT_DATA_DIR": str(vault)})
        except RepoSyncError as e:
            raise TokenError(f"--inbox {agent}: {str(e.message).removeprefix('refused: ')}") from e
        shared = [a for a, c in out.items() if a != agent and c.resolve() == out[agent].resolve()]
        if shared:  # one agent's proposals would be pushed, and could be rebased, by the other's calls
            raise TokenError(f"--inbox {agent}: {shared[0]} already proposes from {folder.strip()}; give each its own")
    return out


# ----- the tools ------------------------------------------------------------------------

_READ_ONLY = {"readOnlyHint": True, "destructiveHint": False, "idempotentHint": True, "openWorldHint": False}

TOOLS: tuple[dict[str, Any], ...] = (
    {
        "name": "info",
        "title": "What Scout lets this connector see",
        "description": "Which view of the owner's Scout knowledge base this connector gets (whether it includes "
        "private notes) and how many notes it can see per folder.",
        "inputSchema": {"type": "object", "properties": {}, "additionalProperties": False},
    },
    {
        "name": "search",
        "title": "Search Scout",
        "description": "Find the notes in the owner's Scout knowledge base that best match some plain words "
        "(not a regex), best first: canonical project, person and topic notes outrank logs and archives. Each "
        "result has its path, title, freshness and up to three matching lines. Follow up with `get`. A search "
        "that runs out of time answers with what it found so far: `partial` is then true and `searched_notes` "
        "says how many of `notes_in_scope` it read (canonical notes first), so the answer isn't exhaustive; "
        "narrow the scope or ask again.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "query": {"type": "string", "description": "Plain words, e.g. 'pricing rollout'."},
                "scope": {
                    "type": "string",
                    "enum": list(aq.SCOPES),
                    "default": "kb",
                    "description": "Where to look: kb (the knowledge base, default), projects, people, topics, "
                    "sources, meetings, action-items or all.",
                },
                "limit": {"type": "integer", "minimum": 1, "maximum": aq.MAX_LIMIT, "default": 10},
            },
            "required": ["query"],
            "additionalProperties": False,
        },
    },
    {
        "name": "get",
        "title": "Read a Scout note",
        "description": "Read one note by name, alias, slug or vault path (as `search` returns it): its "
        "frontmatter, freshness (last_updated, last_verified) and body. Other notes the name could mean come "
        "back as alternatives.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "ref": {"type": "string", "description": "A name, alias or slug, or a vault path."},
                "max_bytes": {
                    "type": "integer",
                    "minimum": 1,
                    "default": aq.DEFAULT_MAX_BYTES,
                    "description": "Cut the body here.",
                },
            },
            "required": ["ref"],
            "additionalProperties": False,
        },
    },
    {
        "name": "related",
        "title": "Scout entities linked to one",
        "description": "The people, projects and topics linked to one entity by typed relationships "
        "(works_on, part_of...), nearest first.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "name": {"type": "string", "description": "An entity's name, alias or slug."},
                "hops": {"type": "integer", "minimum": 1, "maximum": aq.MAX_HOPS, "default": 1},
            },
            "required": ["name"],
            "additionalProperties": False,
        },
    },
    {
        "name": "changes",
        "title": "What changed in Scout",
        "description": "The knowledge base's changes since a time, newest first: each change's date, what it "
        "was and the notes it touched. `get` a note to read it as it is now.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "since": {
                    "type": "string",
                    "default": "2d",
                    "description": "A duration (8h, 2d, 1w), a date (2026-12-01) or a commit's full 40-character sha.",
                },
                "limit": {"type": "integer", "minimum": 1, "maximum": aq.MAX_CHANGES, "default": 30},
            },
            "additionalProperties": False,
        },
    },
    {
        "name": "list",
        "title": "Browse a Scout folder",
        "description": "One folder's notes (title, type, status, freshness) and its subfolders with how many "
        "notes each holds. Start at knowledge-base, then knowledge-base/projects, knowledge-base/people...",
        "inputSchema": {
            "type": "object",
            "properties": {
                "folder": {
                    "type": "string",
                    "default": "knowledge-base",
                    "description": "A vault folder, e.g. knowledge-base/projects; '' is the vault's top.",
                },
                "limit": {"type": "integer", "minimum": 1, "maximum": aq.MAX_LIST, "default": 100},
            },
            "additionalProperties": False,
        },
    },
    {
        "name": "links",
        "title": "A Scout note's links",
        "description": "A note's [[wikilinks]]: the notes it links to and the notes that link to it (with the "
        "lines that do). Good for finding the sources and decisions around a project or person.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "ref": {"type": "string", "description": "A name, alias or slug, or a vault path."},
                "limit": {"type": "integer", "minimum": 1, "maximum": aq.MAX_LINKS, "default": 50},
            },
            "required": ["ref"],
            "additionalProperties": False,
        },
    },
)
for _tool in TOOLS:
    _tool["annotations"] = {"title": _tool["title"], **_READ_ONLY}

# Offered only to a delegate with an inbox clone on this server (ScoutMCP.inboxes). Each writes one proposal.
_PROPOSE = {"readOnlyHint": False, "destructiveHint": False, "idempotentHint": False, "openWorldHint": False}
_ONE_LINE = {"type": "string", "description": "One line."}
PROPOSE_TOOLS: tuple[dict[str, Any], ...] = (
    {
        "name": "propose_note_edit",
        "title": "Propose an edit to a Scout note",
        "description": "Propose exact replacements in one note, for the owner to review. Each `old` must be "
        "plain text in the note's body exactly as `get` shows it, once, touching no markup and no other edit; `new` "
        "(plain text, no markup) replaces it ('' deletes it). The frontmatter can't be edited. Only notes under "
        "knowledge-base/ projects/, people/, topics/, sources/ or ontology/entities/ that no one but you and the "
        "owner reads. Nothing changes until the owner accepts it.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "path": {"type": "string", "description": "The note, as knowledge-base/<folders>/<name>.md."},
                "edits": {
                    "type": "array",
                    "minItems": 1,
                    "maxItems": 10,
                    "items": {
                        "type": "object",
                        "properties": {
                            "old": {"type": "string", "description": "Exact text now in the note."},
                            "new": {"type": "string", "description": "Its replacement; '' deletes it."},
                        },
                        "required": ["old", "new"],
                        "additionalProperties": False,
                    },
                },
                "reason": {"type": "string", "description": "Why, for the owner (one line)."},
            },
            "required": ["path", "edits"],
            "additionalProperties": False,
        },
    },
    {
        "name": "propose_observation",
        "title": "Tell Scout something",
        "description": "Propose an observation (a new fact, a correction, something that happened), for the owner "
        "to review. It is filed as the agent's note once accepted; nothing is applied from it automatically.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "text": {"type": "string", "description": "What you noticed, up to 4000 characters."},
                "about": {"type": "string", "description": "What it is about: a name or slug (one line)."},
                "source": {"type": "string", "description": "Where it came from: a URL or a note (one line)."},
            },
            "required": ["text"],
            "additionalProperties": False,
        },
    },
    {
        "name": "propose_task_update",
        "title": "Propose a change to an action item",
        "description": "Propose a change to one action item, addressed by its [#TAG] in one day's file under "
        "action-items/ (search scope action-items finds it): mark it done (or not, with undo), snooze it, "
        "add a comment, set an estimate, or set or clear a time block. The owner reviews it.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "op": {
                    "type": "string",
                    "enum": ["mark-done", "snooze", "add-comment", "set-estimate", "set-block", "clear-block"],
                },
                "tag": {"type": "string", "description": "The item's [#TAG], without the brackets."},
                "date": {"type": "string", "description": "The daily file's date, YYYY-MM-DD."},
                "undo": {"type": "boolean", "description": "mark-done: mark it not done."},
                "until": {"type": "string", "description": "snooze: until YYYY-MM-DD."},
                "comment": {**_ONE_LINE, "description": "add-comment: one line."},
                "minutes": {"type": "integer", "minimum": 1, "maximum": 1440, "description": "set-estimate."},
                "kind": {"type": "string", "description": "set-estimate: the kind of work (one word)."},
                "day": {"type": "string", "description": "set-block: YYYY-MM-DD."},
                "start": {"type": "string", "description": "set-block: HH:MM."},
                "end": {"type": "string", "description": "set-block: HH:MM."},
            },
            "required": ["op", "tag", "date"],
            "additionalProperties": False,
        },
    },
)
for _tool in PROPOSE_TOOLS:
    _tool["annotations"] = {"title": _tool["title"], **_PROPOSE}
_TOOL_NAMES = tuple(t["name"] for t in TOOLS)
_PROPOSE_NAMES = tuple(t["name"] for t in PROPOSE_TOOLS)
_TASK_ARGS = ("undo", "until", "comment", "minutes", "kind", "day", "start", "end")


def _arg(args: Mapping[str, Any], key: str, kind: type, default: Any = None) -> Any:
    value = args.get(key, default)
    if value is None:
        raise aq.QueryError("bad_arguments", f"`{key}` is required", 2)
    # bool is an int in Python; a JSON true is not a count
    if not isinstance(value, kind) or (kind is int and isinstance(value, bool)):
        raise aq.QueryError("bad_arguments", f"`{key}` must be a {kind.__name__}", 2)
    return value


def _verb(
    name: str, args: Mapping[str, Any], deadline: float | None = None
) -> Callable[[Path, str, str], aq.QueryResult]:
    """The call ``name`` with ``args`` makes: ``body(vault, reader, agent)``. ``QueryError`` (2) on bad args.
    ``deadline`` (a :func:`time.monotonic` value) is when a search stops scanning and ranks what it found."""
    allowed = set(next(t for t in TOOLS if t["name"] == name)["inputSchema"]["properties"])
    extra = sorted(set(args) - allowed)
    if extra:
        raise aq.QueryError("bad_arguments", f"unknown {noun(len(extra), 'argument')}: {', '.join(extra)}", 2)
    if name == "info":
        return lambda v, who, agent: aq.info(v, who, agent)
    if name == "search":
        words, scope, limit = _arg(args, "query", str), _arg(args, "scope", str, "kb"), _arg(args, "limit", int, 10)
        return lambda v, who, _a: aq.search(v, who, words, scope, limit, deadline=deadline)
    if name == "get":
        ref, max_bytes = _arg(args, "ref", str), _arg(args, "max_bytes", int, aq.DEFAULT_MAX_BYTES)
        return lambda v, who, _a: aq.get(v, who, ref, max_bytes)
    if name == "related":
        entity, hops = _arg(args, "name", str), _arg(args, "hops", int, 1)
        return lambda v, who, _a: aq.related(v, who, entity, hops)
    if name == "changes":
        since, n = _arg(args, "since", str, "2d"), _arg(args, "limit", int, 30)
        return lambda v, who, _a: aq.changes(v, who, since, n)
    if name == "list":
        folder, n = _arg(args, "folder", str, "knowledge-base"), _arg(args, "limit", int, 100)
        return lambda v, who, _a: aq.list_folder(v, who, folder, n)
    ref, n = _arg(args, "ref", str), _arg(args, "limit", int, 50)
    return lambda v, who, _a: aq.links(v, who, ref, n)


def _proposal(name: str, args: Mapping[str, Any]) -> tuple[str, dict[str, Any]]:
    """``(kind, body)`` for a propose tool's ``args``: the shapes :mod:`scout.delegate_proposals` checks."""
    allowed = set(next(t for t in PROPOSE_TOOLS if t["name"] == name)["inputSchema"]["properties"])
    extra = sorted(set(args) - allowed)
    if extra:
        raise aq.QueryError("bad_arguments", f"unknown {noun(len(extra), 'argument')}: {', '.join(extra)}", 2)
    body: dict[str, Any]
    if name == "propose_note_edit":
        body = {"path": _arg(args, "path", str), "edits": _arg(args, "edits", list)}
        if "reason" in args:
            body["reason"] = _arg(args, "reason", str)
        return "note_edit", body
    if name == "propose_observation":
        body = {"text": _arg(args, "text", str)}
        for key in ("about", "source"):
            if key in args:
                body[key] = _arg(args, key, str)
        return "observation", body
    task = {k: args[k] for k in _TASK_ARGS if k in args and args[k] is not None and args[k] is not False}
    body = {"op": _arg(args, "op", str), "tag": _arg(args, "tag", str), "date": _arg(args, "date", str), "args": task}
    return "action_item_op", body


# The one answer for an edit that doesn't apply, whatever the reason, so no answer tells an agent anything about
# the note beyond what it is shown.
# A server whose Python lacks markdown-it-py[linkify] can't check any note edit (#1043): say so, never
# EDIT_DOESNT_APPLY, which would send the agent looking for a mistake in its edit.
PARSER_MISSING = (
    "this Scout server's Python lacks the markdown parser (markdown-it-py[linkify]) that checks a note edit, so "
    "no note edit can be proposed: ask the owner to reinstall the Scout MCP server"
)
EDIT_DOESNT_APPLY = (
    "the edits can't be proposed as they stand: each edit's old text must appear exactly once in the note as you're "
    "shown it (lines that name notes you can't see are left out), hold no markup and touch none (directives, "
    "comments, code blocks, links, HTML, tags, task boxes), and not touch another edit, and together the edits may "
    "add or remove no markup. Read the note with `get` and copy plain text from it"
)


def _check_note_edit(vault: Path, agent: str, reader: str, body: Mapping[str, Any]) -> None:
    """Refuse a note edit the owner couldn't accept as it stands, judged on the note as the agent is shown it
    (lines naming notes it can't see are left out, as the owner's review leaves them out), never on lines it isn't
    shown: whether an ``old`` is there once, touches markup or another edit, and whether the edits together would
    make or break markup all get :data:`EDIT_DOESNT_APPLY`, one answer, so none says what a hidden line holds. A
    note that reaches anyone but the owner and this agent is refused too. The review checks again, against the
    whole note and what the mirror showed."""
    from scout.delegate_markup import parser_missing
    from scout.delegate_review import apply_note_edits, edit_audience, shown_to
    from scout.repo_sync import RepoSyncError

    rel = body["path"]
    edits = body["edits"]
    if not all(isinstance(e, dict) and isinstance(e.get("old"), str) and isinstance(e.get("new"), str) for e in edits):
        raise aq.QueryError("bad_arguments", "each edit is an object with `old` and `new` strings", 2)
    text = aq.committed_text(vault, reader, rel)
    shown = shown_to(vault, agent, rel)
    if shown is None:
        raise aq.QueryError("edit_doesnt_apply", "this note can't be shown to you as it is committed; read it again", 2)
    try:
        edit_audience(vault, agent, rel, text)
    except RepoSyncError as e:
        raise aq.QueryError(
            "edit_doesnt_apply", "this note doesn't take edits from agents: it reaches others than you and the owner", 2
        ) from e
    if parser_missing():  # every edit would be refused, for no reason the agent or the owner could see
        raise aq.QueryError("server_incomplete", PARSER_MISSING, 3)
    try:
        apply_note_edits(shown, edits, rel)
    except RepoSyncError as e:
        raise aq.QueryError("edit_doesnt_apply", EDIT_DOESNT_APPLY, 2) from e


# ----- the server ------------------------------------------------------------------------


class RpcError(Exception):
    def __init__(self, code: int, message: str) -> None:
        super().__init__(message)
        self.code = code


@dataclass
class Response:
    """One HTTP answer: status, JSON body (None for an empty body) and extra headers."""

    status: int
    body: Any = None
    headers: tuple[tuple[str, str], ...] = ()


def _rpc_error(msg_id: Any, code: int, message: str) -> dict[str, Any]:
    return {"jsonrpc": "2.0", "id": msg_id, "error": {"code": code, "message": message}}


def _tool_result(envelope: dict[str, Any], is_error: bool) -> dict[str, Any]:
    """An envelope as a tool call's result: as text and as structured content."""
    return {
        "content": [{"type": "text", "text": json.dumps(envelope, indent=2)}],
        "structuredContent": envelope,
        "isError": is_error,
    }


def _audited(method: str, params: Any) -> str:
    """A request as the audit log names it: a tool, or a method of the protocol. Any other word is the client's own
    text, so ``?``."""
    if method == "tools/call":
        name = params.get("name") if isinstance(params, dict) else None
        return name if isinstance(name, str) and name in _TOOL_NAMES + _PROPOSE_NAMES else "?"
    return method if method in ("initialize", "ping", "tools/list") else "?"


class _Busy(Exception):
    """The call before this one held the lock for longer than the server waits."""


def _stderr(line: str) -> None:
    print(line, file=sys.stderr, flush=True)


# (agent, tool, arguments, reader, policy, account, vault, person): a kept or shared answer goes only to the same call
# made by the same agent of the same account on the same vault, for the same person when one signed in, reading as the
# same reader under the same privacy policy (:func:`_policy_fingerprint`). Two accounts may each have an agent of one
# name reading as one reader, and two people may share an account.
CallKey = tuple[str, str, str, str, str, str, str, str]


def _policy_fingerprint(vault: Path) -> str:
    """What the reader a call gets, and what it may see, depend on: the privacy policy (``scout-config.yaml``'s
    ``privacy:``) and which ``profile: owner`` delegates the owner has trusted. Read afresh on every call, as
    :func:`scout.kb.agent_query.reader_for` reads it."""
    from scout.kb.privacy import load_policy
    from scout.kb.read import policy_hash

    policy = load_policy(vault)
    trusted = ",".join(sorted(d.id for d in policy.delegates if d.trusted))
    return hashlib.sha256(f"{policy_hash(policy)}\n{trusted}".encode()).hexdigest()


def _logged_arg(key: str, value: Any) -> str:
    """``value`` as a call's log line may show it: only in a shape the verb accepts, else ``?``. Never
    a client's free text, so never a word it searched for or a line break that would forge a log line."""
    if key == "scope":
        return value if isinstance(value, str) and value in aq.SCOPES else "?"
    if key == "since":
        ok = isinstance(value, str) and any(p.fullmatch(value.strip()) for p in _SINCE_SHAPES)
        return value.strip() if ok else "?"
    return str(value) if isinstance(value, int) and not isinstance(value, bool) else "?"


class ScoutMCP:
    """The MCP server's logic, without the socket: :meth:`handle` takes one HTTP request's parts."""

    def __init__(
        self,
        vault: Path | None,
        tokens: TokenStore | None,
        env: Mapping[str, str],
        origins: Iterable[str] = DEFAULT_ORIGINS,
        inboxes: Mapping[str, Path] | None = None,
        *,
        workers: int = WORKERS,
        log: Callable[[str], None] | None = None,
        grants: GrantStore | None = None,
        audit: CallAudit | None = None,
    ) -> None:
        """One vault (``vault``, ``tokens``, ``env``, ``inboxes``: agent -> its inbox clone, so it may propose), or
        many: ``grants`` then decides every token's vault, environment, inbox and limits, and the others are None.
        ``audit`` keeps each account's log of its calls (a server with one vault has none: its ``kb-reads.jsonl``
        does)."""
        from scout.mcp_accounts import SingleVaultGrants

        if grants is None:
            if vault is None or tokens is None:
                raise ValueError("ScoutMCP needs a vault and its tokens, or grants")
            grants = SingleVaultGrants(vault, tokens, env, inboxes)
        # Every request's vault, env and inbox come from its token's grant (scout.mcp_accounts), never from here.
        self.grants: GrantStore = grants
        self.origins = frozenset(o.rstrip("/").lower() for o in origins)
        # Where each call's timing line goes (make_server points it at the server's log).
        self.log: Callable[[str], None] | None = log
        # Reads run side by side on a few workers: they write nothing but the audit log (one
        # O_APPEND write per line) and the privacy index (replaced atomically, and labelled by
        # one caller at a time: scout.kb.read.all_labels). The same call asked again while it
        # runs (a client retrying) waits for that run instead of starting another.
        self.call_timeout = CALL_TIMEOUT_S
        self.search_budget = SEARCH_BUDGET_S
        self._pool = ThreadPoolExecutor(max_workers=workers, thread_name_prefix="scout-mcp-call")
        self._calls = threading.Lock()  # guards the three maps below
        self._running: dict[CallKey, Future[tuple[dict[str, Any], int]]] = {}
        self._waiting: dict[CallKey, int] = {}
        self._late: dict[CallKey, tuple[float, tuple[dict[str, Any], int]]] = {}
        # What each account has used of its grant's limits, and how many of its reads are running (scout.mcp_limits).
        self.meter = Meter()
        self.slots = Slots()
        self.audit = audit
        # Proposals one at a time within an account: each writes the inbox clone and pushes it. One lock per account
        # (account "" in single-vault mode), made on first use, so one account's slow proposal never makes
        # another account's wait or answer busy.
        self._locks: dict[str, threading.Lock] = {}
        self.busy_wait = BUSY_WAIT_S
        self.push_within = PUSH_WITHIN_S
        # One writer per inbox clone: a push rebases the clone, so the next proposal waits for it (only that
        # agent's proposals wait; reads run on the pool and take neither lock). Taken before the main lock, always.
        # Keyed by the clone's resolved path, made on first use (an accounts file can add one while serving).
        self._clone_locks: dict[Path, threading.Lock] = {}

    # -- HTTP -----------------------------------------------------------------------

    def handle(self, method: str, path: str, headers: Mapping[str, str], body: bytes) -> Response:
        h = {k.lower(): v for k, v in headers.items()}
        route = path.split("?", 1)[0]
        if route == HEALTH and method in ("GET", "HEAD"):
            return Response(200, {"ok": True})
        sign_in = self.grants.sign_in()
        if sign_in is not None and route in sign_in.routes and method in ("GET", "HEAD"):
            return Response(200, sign_in.metadata())  # public: where a client finds the sign-in provider
        path_token = None
        if route.startswith(ENDPOINT + "/"):
            path_token = unquote(route[len(ENDPOINT) + 1 :])
            if not path_token or "/" in path_token:
                return Response(404, {"error": "not found"})
        elif route != ENDPOINT:
            return Response(404, {"error": "not found"})

        origin = h.get("origin")
        if origin is not None and origin.rstrip("/").lower() not in self.origins:
            return Response(403, _rpc_error(None, INVALID_REQUEST, "origin not allowed"))

        if path_token is not None and sign_in is not None:  # said of every token alike, good or not
            return Response(404, _rpc_error(None, INVALID_REQUEST, NO_URL_TOKENS))
        lookup = self._authenticate(h.get("authorization"), path_token)
        grant = lookup.grant
        if grant is None:
            self._audit_refusal(lookup, sign_in)
            # The store logs why, once each time that changes: never one line per request.
            if lookup.refused == "unavailable":
                return Response(503, _rpc_error(None, INVALID_REQUEST, "Scout can't check tokens right now"))
            if lookup.refused == "unsafe":  # only this token's holder gets here: it says nothing about others
                return Response(503, _rpc_error(None, INVALID_REQUEST, "this account can't be served right now"))
            if lookup.refused == "keys":
                return Response(503, _rpc_error(None, INVALID_REQUEST, "Scout can't check sign-ins right now"))
            if lookup.refused == "uninvited":  # signed in, so signing in again won't help: no challenge
                return Response(403, _rpc_error(None, INVALID_REQUEST, UNINVITED.format(id=lookup.subject)))
            if lookup.refused in ("expired", "revoked"):  # who it was is for the log only, never the client
                self._log(f"auth refused: {lookup.refused} token ({lookup.account}/{lookup.agent})")
            challenge = 'Bearer realm="scout"' if sign_in is None else sign_in.challenge(lookup.refused != "missing")
            # missing, unknown, expired and revoked get this one answer: it says nothing about which tokens exist
            return Response(
                401,
                _rpc_error(None, INVALID_REQUEST, "a valid Scout token is required"),
                (("WWW-Authenticate", challenge),),
            )
        if method != "POST":
            return Response(405, _rpc_error(None, INVALID_REQUEST, "POST JSON-RPC here"), (("Allow", "POST"),))

        wait = 0.0
        if grant.limits is not None:  # every request counts, whatever it turns out to ask
            wait = self.meter.take(grant.account, "requests", grant.limits.requests_per_minute, MINUTE)
        version = h.get("mcp-protocol-version")
        if version is not None and version not in PROTOCOL_VERSIONS:
            return Response(400, _rpc_error(None, INVALID_REQUEST, f"unsupported MCP-Protocol-Version {version}"))
        try:
            message = json.loads(body.decode("utf-8"))
        except (UnicodeDecodeError, json.JSONDecodeError):
            return Response(400, _rpc_error(None, PARSE_ERROR, "the body isn't JSON"))
        if not isinstance(message, dict) or message.get("jsonrpc") != "2.0":
            return Response(400, _rpc_error(None, INVALID_REQUEST, "send one JSON-RPC 2.0 message (no batches)"))
        if wait:
            return self._over_limit(grant, message, wait)
        if "method" not in message:  # a response or an error from the client: nothing to answer
            return Response(202)
        if "id" not in message:  # a notification
            return Response(202)
        msg_id = message["id"]
        rpc_method, params = str(message["method"]), message.get("params") or {}
        begun = time.monotonic()
        result: Any = None
        bad_call = False
        try:
            result = self.dispatch(grant, rpc_method, params)
        except RpcError as e:
            bad_call = True
            return Response(200, _rpc_error(msg_id, e.code, str(e)))
        finally:  # a call that failed outright leaves a row too
            if self.audit is not None:
                self._audit(self.audit, grant, rpc_method, params, result, bad_call, time.monotonic() - begun)
        return Response(200, {"jsonrpc": "2.0", "id": msg_id, "result": result})

    def _audit_refusal(self, lookup: Lookup, sign_in: SignIn | None) -> None:
        """A row for a request turned away because of what it signed in with, when that is known to be an account's: a
        token that has expired or been revoked, a person whose link was, or an account that can't be served."""
        if self.audit is None or not lookup.account or not lookup.agent or not lookup.refused:
            return
        person, why = "", lookup.refused
        if lookup.refused == "uninvited":  # with an account: they were linked to it once
            from scout.mcp_accounts import person_tag

            person, why = person_tag(sign_in.issuer, lookup.subject) if sign_in is not None else "", "revoked"
        self.audit.refused(lookup.account, lookup.agent, person, "request", why)

    def _over_limit(self, grant: Grant, message: Mapping[str, Any], wait: float) -> Response:
        """The answer to a request over its account's ``requests_per_minute``. A tool call gets a tool error, which the
        client shows its model with how long to wait; anything else gets 429."""
        if self.audit is not None:
            method, params = str(message.get("method", "")), message.get("params")
            self.audit.refused(grant.account, grant.agent, grant.person, _audited(method, params), "rate_limited")
        params = message.get("params")
        if message.get("method") == "tools/call" and "id" in message and isinstance(params, dict):
            name = params.get("name")
            shown = name if isinstance(name, str) and name in _TOOL_NAMES + _PROPOSE_NAMES else "tools/call"
            why = f"this account has reached its limit on requests; try again in {wait_words(wait)}"
            envelope, _code = self._refusal(shown, grant.agent, "rate_limited", why)
            return Response(200, {"jsonrpc": "2.0", "id": message["id"], "result": _tool_result(envelope, True)})
        return Response(
            429,
            _rpc_error(message.get("id"), INVALID_REQUEST, "this account has reached its limit on requests"),
            (("Retry-After", str(int(wait) + 1)),),
        )

    @staticmethod
    def _audit(
        audit: CallAudit, grant: Grant, method: str, params: Any, result: Any, bad_call: bool, took: float
    ) -> None:
        """One row for a tool call, or for a client that connects. Lists of tools and pings leave none."""
        if method not in ("tools/call", "initialize"):
            return
        outcome, error, results = "ok", None, None
        if bad_call:
            outcome, error = "error", "bad_call"
        elif result is None:
            outcome = "failed"
        elif method == "tools/call":
            envelope = result["structuredContent"]
            if result["isError"]:
                outcome, error = "error", envelope["error"]["kind"]
            elif not envelope["ok"]:
                outcome = "nothing_found"
            if isinstance(envelope.get("results"), list):
                results = len(envelope["results"])
        call = _audited(method, params)
        ms = round(took * 1000)
        audit.call(grant.account, grant.agent, grant.person, call, outcome, error=error, results=results, ms=ms)

    def _authenticate(self, authorization: str | None, path_token: str | None) -> Lookup:
        """The request's grant: the URL path's token when it has one (a header is then ignored), else the
        ``Authorization: Bearer`` header's."""
        if path_token is not None:
            return self.grants.authenticate(path_token)
        token = None
        if authorization is not None:
            scheme, _, value = authorization.partition(" ")
            token = value.strip() if scheme.lower() == "bearer" else None
        return self.grants.authenticate(token)

    # -- JSON-RPC -------------------------------------------------------------------

    def dispatch(self, grant: Grant, method: str, params: Any) -> Any:
        agent = grant.agent
        proposes = grant.inbox is not None
        if not isinstance(params, dict):
            raise RpcError(INVALID_PARAMS, "params must be an object")
        if method == "initialize":
            asked = params.get("protocolVersion")
            from scout import __version__

            return {
                "protocolVersion": asked if asked in PROTOCOL_VERSIONS else PROTOCOL_VERSIONS[0],
                "capabilities": {"tools": {"listChanged": False}},
                "serverInfo": {"name": "scout", "title": "Scout", "version": __version__},
                "instructions": INSTRUCTIONS + (PROPOSE_INSTRUCTIONS if proposes else ""),
            }
        if method == "ping":
            return {}
        if method == "tools/list":
            return {"tools": list(TOOLS) + (list(PROPOSE_TOOLS) if proposes else [])}
        if method == "tools/call":
            name = params.get("name")
            names = _TOOL_NAMES + (_PROPOSE_NAMES if proposes else ())
            if name not in names:
                raise RpcError(INVALID_PARAMS, f"unknown tool {name!r}: one of {', '.join(names)}")
            args = params.get("arguments")
            args = {} if args is None else args
            if not isinstance(args, dict):
                raise RpcError(INVALID_PARAMS, "arguments must be an object")
            try:
                if name in _PROPOSE_NAMES:
                    envelope, code = self._propose_within_limit(grant, str(name), args)
                else:
                    envelope, code = self.call(grant, str(name), args)
            except _Busy:
                busy = aq.QueryError(
                    "busy", f"Scout is still answering an earlier call; try {name} again in a minute", 2
                )
                envelope, code = aq.envelope(str(name), agent, None, error=busy), busy.code
            return _tool_result(envelope, code >= 2)  # nothing found (1) is an answer; a bad call or a refusal isn't
        raise RpcError(METHOD_NOT_FOUND, f"method {method!r} isn't offered")

    def _proposal_lock(self, account: str) -> threading.Lock:
        with self._calls:
            return self._locks.setdefault(account, threading.Lock())

    @contextmanager
    def _turn(self, account: str = "") -> Iterator[None]:
        """This call's turn at its account's lock; ``_Busy`` when the call before it in that account is still
        running after :attr:`busy_wait` seconds (nothing has run, so nothing is audited)."""
        lock = self._proposal_lock(account)
        if not lock.acquire(timeout=self.busy_wait):
            raise _Busy
        try:
            yield
        finally:
            lock.release()

    def call(self, grant: Grant, name: str, args: Mapping[str, Any]) -> tuple[dict[str, Any], int]:
        """Run one read verb as ``grant``'s agent on its vault: ``(envelope, exit code)``, audited like
        ``scoutctl query``.

        It runs on a worker, beside other calls. Past :attr:`call_timeout` the client gets a
        ``timed_out`` error instead of no answer; the call goes on, and the same call asked
        again gets its answer (waiting for it if it is still running). A call that never got a
        worker in that time gets ``busy`` and doesn't run, unless another caller still waits for it.

        The reader is resolved here, before the call is keyed, and the key holds it and the privacy
        policy's fingerprint: an answer built under one view never goes to a call made under another
        (the owner narrowed the policy, or dropped the agent from ``privacy.delegates``, meanwhile). It holds the
        account and the vault too, so no answer goes to another account's call, whatever its agent is called, and
        the person who signed in, so each one's call is audited as theirs.

        An account with limits runs only ``calls_at_once`` of its reads at a time, and the others wait here, before
        they take a worker. A read keeps its slot until it ends, also when its client has stopped waiting.
        """
        agent = grant.agent
        who: str | None
        try:
            who = aq.reader_for(agent, grant.vault, grant.env, known_delegate=grant.inbox is not None)
        except aq.QueryError:
            who = None  # refused: _read resolves it again and answers with the refusal, as it always has
        policy = _policy_fingerprint(grant.vault)
        args_key = json.dumps(args, sort_keys=True, default=str)
        key: CallKey = (agent, name, args_key, who or "", policy, grant.account, str(grant.vault), grant.person)
        begun = time.monotonic()
        limits = grant.limits
        slot = False
        if limits is not None and not self._answered(key):  # a call that starts no read needs no slot
            slot = self.slots.acquire(grant.account, limits.calls_at_once, self.call_timeout)
            if not slot:
                return self._refusal(name, agent, "busy", "Scout is still answering this account's other calls")
        try:
            with self._calls:
                now = time.monotonic()
                for k in [k for k, (at, _) in self._late.items() if now - at > LATE_KEEP_S]:
                    del self._late[k]
                kept = self._late.pop(key, None)
                if kept is not None:
                    self._log(f"call {name} {grant.who}: the answer kept from an earlier call that ran long")
                    return kept[1]
                future = self._running.get(key)
                if future is None:
                    future = self._pool.submit(self._run, key, grant, name, dict(args), now, who)
                    self._running[key] = future
                    if slot:  # the read's now: given back when it ends, or is cancelled before it began
                        slot = False
                        future.add_done_callback(lambda _f: self.slots.release(grant.account))
                self._waiting[key] = self._waiting.get(key, 0) + 1
        finally:
            if slot:  # no read was started for it
                self.slots.release(grant.account)
        try:
            return future.result(timeout=max(0.0, self.call_timeout - (now - begun)))
        except FutureTimeout:
            if future.done():  # finished as the wait ran out
                return future.result()
            with self._calls:  # never got a worker: nothing ran, nothing to keep, unless another caller waits on
                cancelled = self._waiting.get(key, 1) <= 1 and future.cancel()
                if cancelled and self._running.get(key) is future:
                    del self._running[key]
            if cancelled:
                return self._refusal(name, agent, "busy", "Scout is answering other calls")
            return self._refusal(
                name, agent, "timed_out",
                f"Scout is still working on this {name}; ask again in a minute and the answer will be ready",
            )  # fmt: skip
        except CancelledError:  # another caller's wait for the same call cancelled it
            return self._refusal(name, agent, "busy", "Scout is answering other calls")
        finally:
            with self._calls:
                left = self._waiting.get(key, 1) - 1
                if left:
                    self._waiting[key] = left
                else:
                    self._waiting.pop(key, None)

    def _answered(self, key: CallKey) -> bool:
        """Whether this very call is running already, or its answer is kept."""
        with self._calls:
            return key in self._running or key in self._late

    @staticmethod
    def _refusal(name: str, agent: str, kind: str, why: str) -> tuple[dict[str, Any], int]:
        if kind == "busy":
            why += f"; try {name} again in a minute"
        err = aq.QueryError(kind, why, 2)
        return aq.envelope(name, agent, None, error=err), err.code

    def _log(self, line: str) -> None:
        (self.log or _stderr)(line)

    def _run(
        self, key: CallKey, grant: Grant, name: str, args: dict[str, Any], started: float, who: str | None
    ) -> tuple[dict[str, Any], int]:
        """One call on a worker: the verb, its audit line and its timing line. Its answer is kept
        for a retry when nobody is waiting for it any more (not an "ask again": the retry runs afresh)."""
        queued = time.monotonic() - started
        begun = time.monotonic()
        answer: tuple[dict[str, Any], int] | None = None
        with timing.recording() as spent:
            try:
                answer = self._read(grant, name, args, started, who)
            finally:
                with self._calls:
                    if self._running.get(key) is not None:
                        del self._running[key]
                    kept = (
                        answer is not None
                        and self._waiting.get(key, 0) == 0
                        and answer[0].get("error", {}).get("kind") != "timed_out"
                    )
                    if answer is not None and kept:
                        self._late[key] = (time.monotonic(), answer)
                self._log_call(name, grant.who, args, answer, time.monotonic() - begun, queued, kept, spent)
        assert answer is not None  # an exception has left above, after its log line
        return answer

    def _log_call(
        self,
        name: str,
        caller: str,
        args: Mapping[str, Any],
        answer: tuple[dict[str, Any], int] | None,
        took: float,
        queued: float,
        kept: bool,
        spent: timing.Timings,
    ) -> None:
        """``call search duet scope=all limit=10: ok in 1234ms (labels 900ms, grep 300ms; ...; results=10)``, the
        caller as ``account/agent`` when the server serves accounts."""
        envelope = answer[0] if answer is not None else {}
        if answer is None:
            state = "failed"
        elif answer[1] < 2:
            state = "ok"
        else:
            state = f"error {envelope.get('error', {}).get('kind')}"
        results = envelope.get("results")
        counts = [f"results={len(results)}"] if isinstance(results, list) else []
        if envelope.get("partial"):
            counts.append(f"partial: searched {envelope.get('searched_notes')} of {envelope.get('notes_in_scope')}")
        shown = "".join(f" {k}={_logged_arg(k, args[k])}" for k in _LOGGED_ARGS if k in args)
        line = f"call {name} {caller}{shown}: {state} in {round(took * 1000)}ms"
        if queued >= 0.05:
            line += f", after {round(queued * 1000)}ms waiting for a worker"
        detail = "; ".join(p for p in (spent.summary(), " ".join(counts)) if p)
        if detail:
            line += f" ({detail})"
        if kept:
            line += "; the client had stopped waiting, so the answer is kept for its retry"
        self._log(line)

    def _read(
        self, grant: Grant, name: str, args: Mapping[str, Any], started: float, reader: str | None = None
    ) -> tuple[dict[str, Any], int]:
        """The call on ``grant``'s vault, read as ``reader`` (the one :meth:`call` keyed it by), else as the reader
        resolved now. Audited in that vault, under that account's environment."""
        from scout.errors import KBError
        from scout.kb.read import Output, audit
        from scout.kb.reader import resolve_reader

        agent, vault, env = grant.agent, grant.vault, grant.env
        command = f"mcp-{name}"
        audit_args = [command, *(f"{k}={args[k]}" for k in sorted(args))]
        who: str | None = None
        try:
            body = _verb(name, args, deadline=started + self.search_budget)
            who = (
                reader
                if reader is not None
                else aq.reader_for(agent, vault, env, known_delegate=grant.inbox is not None)
            )
            result = body(vault, who, agent)
        except (aq.QueryError, KBError) as e:
            err = e if isinstance(e, aq.QueryError) else aq.QueryError("kb_error", str(e), 2)
            audit(
                vault,
                who or resolve_reader(None, env),
                command,
                audit_args,
                Output(data=None, denied=1 if err.code == 3 else 0),
                agent=agent,
                person=grant.person,
            )
            return aq.envelope(name, agent, who, error=err), err.code
        audit(
            vault,
            who,
            command,
            audit_args,
            Output(data=None, labels=result.labels, denied=result.denied),
            agent=agent,
            person=grant.person,
        )
        # through JSON once, so dates and paths come out as the strings the text form shows
        envelope = json.loads(json.dumps(aq.envelope(name, agent, who, result), default=str))
        return envelope, result.code

    def _propose_within_limit(self, grant: Grant, name: str, args: Mapping[str, Any]) -> tuple[dict[str, Any], int]:
        """:meth:`propose`, unless the account has reached its ``proposals_per_hour``. A refused proposal counts too."""
        if grant.limits is not None:
            wait = self.meter.take(grant.account, "proposals", grant.limits.proposals_per_hour, HOUR)
            if wait:
                why = f"this account has reached its limit on proposals; try again in {wait_words(wait)}"
                return self._refusal(name, grant.agent, "rate_limited", why)
        return self.propose(grant, name, args)

    def propose(self, grant: Grant, name: str, args: Mapping[str, Any]) -> tuple[dict[str, Any], int]:
        """Write one proposal as ``grant``'s agent in its inbox clone and push it: ``(envelope, exit code)``. A note
        edit is checked against the grant's vault, and nothing is written anywhere but the grant's clone.

        Only a delegate's agent proposes: the reader it gets must be ``delegate:<agent>``, so an agent the
        policy doesn't list, or a server pinned to another reader, is refused (3). Audited like a read.
        """
        from scout import delegate_proposals as dp
        from scout.delegate_inbox import propose, push_clone
        from scout.kb.read import Output, audit
        from scout.kb.reader import resolve_reader
        from scout.repo_sync import RepoSyncError

        agent, vault, env, inbox = grant.agent, grant.vault, grant.env, grant.inbox
        assert inbox is not None  # dispatch offers the propose tools only to a grant with an inbox
        command = f"mcp-{name}"
        who: str | None = None
        with self._calls:
            clone_lock = self._clone_locks.setdefault(inbox.resolve(), threading.Lock())
        if not clone_lock.acquire(timeout=self.busy_wait):
            raise _Busy
        try:
            with self._turn(grant.account):
                try:
                    kind, body = _proposal(name, args)
                    who = aq.reader_for(agent, vault, env)
                    if who != f"delegate:{agent}" or aq.view_of(who, vault)["kind"] != "delegate":
                        raise aq.QueryError(
                            "not_a_delegate", f"{agent} proposes only as a delegate listed under privacy.delegates", 3
                        )
                    try:  # the proposal's own shape first: a bad path is a bad call, not a note it can't see
                        dp.make(agent, kind, dict(body))
                    except dp.ProposalError as e:
                        raise aq.QueryError(f"proposal_{e.code}", str(e), 2) from e
                    if kind == "note_edit":
                        _check_note_edit(vault, agent, who, body)
                    where = {**env, "SCOUT_READER": who, "SCOUT_DATA_DIR": str(vault)}
                    try:  # written and committed in the clone here; pushed below, outside the lock
                        out = propose(kind, body, inbox=inbox, push=False, env=where)
                    except RepoSyncError as e:
                        code = 2 if e.code.startswith("proposal_") or e.code == "bad_arguments" else 3
                        raise aq.QueryError(e.code, str(e.message).removeprefix("refused: "), code) from e
                    except (OSError, subprocess.TimeoutExpired) as e:
                        raise aq.QueryError("inbox_unwritable", f"the inbox clone couldn't be written: {e}", 3) from e
                except aq.QueryError as err:
                    audit(
                        vault,
                        who or resolve_reader(None, env),
                        command,
                        [command, f"kind={args.get('op') or name}"],
                        Output(data=None, denied=1 if err.code == 3 else 0),
                        agent=agent,
                        person=grant.person,
                    )
                    return aq.envelope(name, agent, who, error=err), err.code
                made = [command, f"id={out.id}"]
                audit(vault, who, command, made, Output(data=None), agent=agent, person=grant.person)
            pushed, notes = push_clone(inbox, agent, within=self.push_within)
        finally:
            clone_lock.release()
        result = aq.QueryResult(
            results={
                "id": out.id,
                "kind": kind,
                "pushed": pushed,
                "notes": notes,
                "next": "The owner reviews it in Scout; nothing changes until they accept it.",
            }
        )
        return aq.envelope(name, agent, who, result), 0


_VERBS = ("GET", "HEAD", "POST", "PUT", "PATCH", "DELETE", "OPTIONS")


def _handler(app: ScoutMCP, log: Callable[[str], None]) -> type[BaseHTTPRequestHandler]:
    class Handler(BaseHTTPRequestHandler):
        server_version = "scout-mcp"
        sys_version = ""
        protocol_version = "HTTP/1.1"

        def _serve(self) -> None:
            length = self.headers.get("Content-Length")
            try:
                size = int(length) if length is not None else 0
            except ValueError:
                size = -1
            if size < 0 or size > MAX_BODY:
                self._send(Response(413, _rpc_error(None, INVALID_REQUEST, "body too large")), close=True)
                return
            body = self.rfile.read(size) if size else b""
            self._send(app.handle(self.command, self.path, dict(self.headers.items()), body))

        do_GET = do_POST = do_DELETE = do_HEAD = _serve  # noqa: N815

        def _send(self, resp: Response, close: bool = False) -> None:
            data = b"" if resp.body is None else json.dumps(resp.body).encode("utf-8")
            self.send_response(resp.status)
            for key, value in resp.headers:
                self.send_header(key, value)
            if resp.body is not None:
                self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(data)))
            self.send_header("Cache-Control", "no-store")
            if close:
                self.send_header("Connection", "close")
                self.close_connection = True
            self.end_headers()
            if self.command != "HEAD":
                self.wfile.write(data)

        def log_request(self, code: int | str = "-", size: int | str = "-") -> None:
            # The log shows this server's own routes and the usual methods; any other is `/…` or `?`.
            route = getattr(self, "path", "").split("?", 1)[0]
            sign_in = app.grants.sign_in()
            if route.startswith(ENDPOINT + "/"):
                shown = ENDPOINT + "/…"
            else:
                shown = route if route in (ENDPOINT, HEALTH, *(sign_in.routes if sign_in else ())) else "/…"
            verb = self.command if self.command in _VERBS else "?"
            log(f"{self.address_string()} {verb} {shown} {int(code)}")

        def log_message(self, format: str, *args: Any) -> None:  # noqa: A002
            pass  # log_request writes the one line each request gets

        def send_error(self, code: int, message: str | None = None, explain: str | None = None) -> None:
            super().send_error(code)  # with the code's standard phrase

    return Handler


def make_server(app: ScoutMCP, host: str, port: int, log: Callable[[str], None] | None = None) -> ThreadingHTTPServer:
    """A bound, not yet serving, HTTP server for ``app``. ``port=0`` picks a free port. ``log`` gets
    one line per request and, unless ``app`` has its own, one per tool call with where its time went."""
    out = log or _stderr
    if app.log is None:
        app.log = out
    if app.audit is not None and app.audit.log is None:
        app.audit.log = app.log
    server = ThreadingHTTPServer((host, port), _handler(app, out))
    server.daemon_threads = True
    return server
