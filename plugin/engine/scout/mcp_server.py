"""``scoutctl mcp serve``: Scout's query verbs as a remote MCP server, for agents that can't run a command.

A Claude chat, a phone app or any other client that reaches tools only through a connector can't call
``scoutctl query``. This server offers the same four read-only verbs (:mod:`scout.kb.agent_query`) as MCP
tools over the streamable HTTP transport, so the client adds it as a remote (custom) connector.

Who is asking comes from the token, never from the client's word. Each token belongs to one agent id; a
call reads as the reader :func:`scout.kb.agent_query.reader_for` gives that agent (``delegate:<agent>``
when ``privacy.delegates`` lists it, else ``elsewhere``), narrowed by the server's own ``SCOUT_READER``.
So two agents on one server see two views, and serving a delegate mirror pins every token to that
delegate's view. Every call lands in the audit log (``.scout-logs/kb-reads.jsonl``) with the agent's id.

Tokens are kept only as SHA-256 hashes (:class:`TokenStore`), one ``<agent> <sha256>`` line each, from
``--tokens <file>`` or ``SCOUT_MCP_TOKENS``. A client sends its token as ``Authorization: Bearer <token>``,
or, where it can't set a header (a claude.ai custom connector), as the last part of the URL path:
``/mcp/<token>``.

The transport is the stateless, JSON-only form of streamable HTTP: every request gets one
``application/json`` response, no session id, no server-sent events (``GET`` is 405). Nothing here writes
the vault; the only file it appends to is the audit log.
"""

from __future__ import annotations

import hashlib
import hmac
import json
import secrets
import sys
import threading
from collections.abc import Callable, Iterable, Mapping
from dataclasses import dataclass
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any
from urllib.parse import unquote

from scout.kb import agent_query as aq
from scout.kb.reader import is_delegate_id
from scout.plural import noun

TOKENS_ENV = "SCOUT_MCP_TOKENS"
ENDPOINT = "/mcp"
HEALTH = "/healthz"
# Newest first. A client that asks for one of these gets it; any other gets the newest.
PROTOCOL_VERSIONS = ("2025-11-25", "2025-06-18", "2025-03-26", "2024-11-05")
MAX_BODY = 1 << 20
# Browser origins allowed to call (a request with no Origin header, as a connector's backend sends, always is).
DEFAULT_ORIGINS = ("https://claude.ai", "https://claude.com")

INSTRUCTIONS = (
    "Scout is the owner's knowledge base: projects, people, topics, meetings and decisions, kept current by "
    "Scout's scheduled runs. Start with `search` (plain words), then `get` a note by the path or name it "
    "returns; `related` walks typed relationships between entities, and `info` says what this connector may "
    "see. Results marked private: true are the owner's private notes: use them to answer the owner, never "
    "paste them anywhere others will read. Check `freshness` before relying on a fact that changes."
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
        "result has its path, title, freshness and up to three matching lines. Follow up with `get`.",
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
)
for _tool in TOOLS:
    _tool["annotations"] = {"title": _tool["title"], **_READ_ONLY}
_TOOL_NAMES = tuple(t["name"] for t in TOOLS)


def _arg(args: Mapping[str, Any], key: str, kind: type, default: Any = None) -> Any:
    value = args.get(key, default)
    if value is None:
        raise aq.QueryError("bad_arguments", f"`{key}` is required", 2)
    # bool is an int in Python; a JSON true is not a count
    if not isinstance(value, kind) or (kind is int and isinstance(value, bool)):
        raise aq.QueryError("bad_arguments", f"`{key}` must be a {kind.__name__}", 2)
    return value


def _verb(name: str, args: Mapping[str, Any]) -> Callable[[Path, str, str], aq.QueryResult]:
    """The call ``name`` with ``args`` makes: ``body(vault, reader, agent)``. ``QueryError`` (2) on bad args."""
    allowed = set(next(t for t in TOOLS if t["name"] == name)["inputSchema"]["properties"])
    extra = sorted(set(args) - allowed)
    if extra:
        raise aq.QueryError("bad_arguments", f"unknown {noun(len(extra), 'argument')}: {', '.join(extra)}", 2)
    if name == "info":
        return lambda v, who, agent: aq.info(v, who, agent)
    if name == "search":
        words, scope, limit = _arg(args, "query", str), _arg(args, "scope", str, "kb"), _arg(args, "limit", int, 10)
        return lambda v, who, _a: aq.search(v, who, words, scope, limit)
    if name == "get":
        ref, max_bytes = _arg(args, "ref", str), _arg(args, "max_bytes", int, aq.DEFAULT_MAX_BYTES)
        return lambda v, who, _a: aq.get(v, who, ref, max_bytes)
    entity, hops = _arg(args, "name", str), _arg(args, "hops", int, 1)
    return lambda v, who, _a: aq.related(v, who, entity, hops)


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


class ScoutMCP:
    """The MCP server's logic, without the socket: :meth:`handle` takes one HTTP request's parts."""

    def __init__(
        self,
        vault: Path,
        tokens: TokenStore,
        env: Mapping[str, str],
        origins: Iterable[str] = DEFAULT_ORIGINS,
    ) -> None:
        self.vault = vault
        self.tokens = tokens
        self.env = dict(env)
        self.origins = frozenset(o.rstrip("/").lower() for o in origins)
        # One call at a time: the reads share caches and the audit log is appended line by line.
        self._lock = threading.Lock()

    # -- HTTP -----------------------------------------------------------------------

    def handle(self, method: str, path: str, headers: Mapping[str, str], body: bytes) -> Response:
        h = {k.lower(): v for k, v in headers.items()}
        route = path.split("?", 1)[0]
        if route == HEALTH and method in ("GET", "HEAD"):
            return Response(200, {"ok": True})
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

        agent = self._authenticate(h.get("authorization"), path_token)
        if agent is None:
            return Response(
                401,
                _rpc_error(None, INVALID_REQUEST, "a valid Scout token is required"),
                (("WWW-Authenticate", 'Bearer realm="scout"'),),
            )
        if method != "POST":
            return Response(405, _rpc_error(None, INVALID_REQUEST, "POST JSON-RPC here"), (("Allow", "POST"),))

        version = h.get("mcp-protocol-version")
        if version is not None and version not in PROTOCOL_VERSIONS:
            return Response(400, _rpc_error(None, INVALID_REQUEST, f"unsupported MCP-Protocol-Version {version}"))
        try:
            message = json.loads(body.decode("utf-8"))
        except (UnicodeDecodeError, json.JSONDecodeError):
            return Response(400, _rpc_error(None, PARSE_ERROR, "the body isn't JSON"))
        if not isinstance(message, dict) or message.get("jsonrpc") != "2.0":
            return Response(400, _rpc_error(None, INVALID_REQUEST, "send one JSON-RPC 2.0 message (no batches)"))
        if "method" not in message:  # a response or an error from the client: nothing to answer
            return Response(202)
        if "id" not in message:  # a notification
            return Response(202)
        msg_id = message["id"]
        try:
            result = self.dispatch(agent, str(message["method"]), message.get("params") or {})
        except RpcError as e:
            return Response(200, _rpc_error(msg_id, e.code, str(e)))
        return Response(200, {"jsonrpc": "2.0", "id": msg_id, "result": result})

    def _authenticate(self, authorization: str | None, path_token: str | None) -> str | None:
        if path_token is not None:
            return self.tokens.agent_for(path_token)
        if authorization is None:
            return None
        scheme, _, token = authorization.partition(" ")
        if scheme.lower() != "bearer":
            return None
        return self.tokens.agent_for(token.strip())

    # -- JSON-RPC -------------------------------------------------------------------

    def dispatch(self, agent: str, method: str, params: Any) -> Any:
        if not isinstance(params, dict):
            raise RpcError(INVALID_PARAMS, "params must be an object")
        if method == "initialize":
            asked = params.get("protocolVersion")
            from scout import __version__

            return {
                "protocolVersion": asked if asked in PROTOCOL_VERSIONS else PROTOCOL_VERSIONS[0],
                "capabilities": {"tools": {"listChanged": False}},
                "serverInfo": {"name": "scout", "title": "Scout", "version": __version__},
                "instructions": INSTRUCTIONS,
            }
        if method == "ping":
            return {}
        if method == "tools/list":
            return {"tools": list(TOOLS)}
        if method == "tools/call":
            name = params.get("name")
            if name not in _TOOL_NAMES:
                raise RpcError(INVALID_PARAMS, f"unknown tool {name!r}: one of {', '.join(_TOOL_NAMES)}")
            args = params.get("arguments")
            args = {} if args is None else args
            if not isinstance(args, dict):
                raise RpcError(INVALID_PARAMS, "arguments must be an object")
            envelope, code = self.call(agent, str(name), args)
            return {
                "content": [{"type": "text", "text": json.dumps(envelope, indent=2)}],
                "structuredContent": envelope,
                # nothing found (1) is an answer; a bad call (2) or a refusal (3) is an error
                "isError": code >= 2,
            }
        raise RpcError(METHOD_NOT_FOUND, f"method {method!r} isn't offered")

    def call(self, agent: str, name: str, args: Mapping[str, Any]) -> tuple[dict[str, Any], int]:
        """Run one verb as ``agent``: ``(envelope, exit code)``, audited like ``scoutctl query``."""
        from scout.errors import KBError
        from scout.kb.read import Output, audit
        from scout.kb.reader import resolve_reader

        command = f"mcp-{name}"
        audit_args = [command, *(f"{k}={args[k]}" for k in sorted(args))]
        who: str | None = None
        with self._lock:
            try:
                body = _verb(name, args)
                who = aq.reader_for(agent, self.vault, self.env)
                result = body(self.vault, who, agent)
            except (aq.QueryError, KBError) as e:
                err = e if isinstance(e, aq.QueryError) else aq.QueryError("kb_error", str(e), 2)
                audit(
                    self.vault,
                    who or resolve_reader(None, self.env),
                    command,
                    audit_args,
                    Output(data=None, denied=1 if err.code == 3 else 0),
                    agent=agent,
                )
                return aq.envelope(name, agent, who, error=err), err.code
            audit(
                self.vault,
                who,
                command,
                audit_args,
                Output(data=None, labels=result.labels, denied=result.denied),
                agent=agent,
            )
        # through JSON once, so dates and paths come out as the strings the text form shows
        envelope = json.loads(json.dumps(aq.envelope(name, agent, who, result), default=str))
        return envelope, result.code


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

        def log_message(self, format: str, *args: Any) -> None:  # noqa: A002
            # Never the path: a connector's URL carries its token there.
            route = self.path.split("?", 1)[0]
            shown = ENDPOINT + "/…" if route.startswith(ENDPOINT + "/") else route
            log(f"{self.address_string()} {self.command} {shown} {args[1] if len(args) > 1 else ''}".rstrip())

    return Handler


def make_server(app: ScoutMCP, host: str, port: int, log: Callable[[str], None] | None = None) -> ThreadingHTTPServer:
    """A bound, not yet serving, HTTP server for ``app``. ``port=0`` picks a free port."""
    out = log or (lambda line: print(line, file=sys.stderr, flush=True))
    server = ThreadingHTTPServer((host, port), _handler(app, out))
    server.daemon_threads = True
    return server
