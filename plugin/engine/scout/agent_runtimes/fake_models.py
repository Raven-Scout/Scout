"""Scripted fakes of OpenAI's Responses API and Google's Gemini API on 127.0.0.1, for the hook probe.

The Codex CLI and Gemini CLI counterparts of :mod:`scout.agent_runtimes.fake_anthropic` (Phase 0 findings §2.1,
§2.2): pointed at one, a CLI runs a fixed script with no model and no spend. The first request that offers the
scripted tool gets that call back; every other request gets a one-word text answer. The CLI's result for each
scripted call is recorded, so the probe can see whether Scout's hook denied it.

- :class:`FakeResponses`: ``POST …/responses``, streamed (``response.created``, ``response.output_item.done``,
  ``response.completed``). Codex reaches it through a ``model_providers`` entry with ``wire_api="responses"``.
- :class:`FakeGemini`: ``POST …/models/<m>:streamGenerateContent?alt=sse`` and ``:generateContent`` (Gemini's
  model router asks first). Gemini CLI reaches it through ``GOOGLE_GEMINI_BASE_URL``.

Stdlib only.
"""

from __future__ import annotations

import json
import threading
import uuid
from collections.abc import Iterable, Iterator, Mapping
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from typing import Any

from scout.agent_runtimes.fake_anthropic import ScriptedTurn

__all__ = ["LOOPBACK_HOSTS", "FakeGemini", "FakeResponses", "ScriptedTurn"]

LOOPBACK_HOSTS = frozenset({"127.0.0.1", "localhost"})


def _as_text(value: object) -> str:
    return value if isinstance(value, str) else json.dumps(value)


class _Fake:
    """The server and the script's bookkeeping. A subclass answers one POST with :meth:`_answer`."""

    name = "fake-model"

    def __init__(self, script: Iterable[ScriptedTurn], *, host: str = "127.0.0.1") -> None:
        if host not in LOOPBACK_HOSTS:
            raise ValueError(f"fake model server only binds loopback, not {host!r}")
        self._host = host
        self._script = list(script)
        self._issued: list[str] = []
        self._results: dict[str, str] = {}
        self._lock = threading.Lock()
        self._requests = 0
        self._paths: list[str] = []
        self._raw_bodies: list[str] = []
        self._server: ThreadingHTTPServer | None = None
        self.base_url = ""

    def start(self) -> str:
        fake = self

        class Handler(BaseHTTPRequestHandler):
            protocol_version = "HTTP/1.1"

            def log_message(self, format: str, *args: Any) -> None:  # noqa: A002 - stdlib signature
                return

            def do_GET(self) -> None:  # noqa: N802 - stdlib name
                self._send(200, "application/json", [b'{"object": "list", "data": [], "models": []}'])

            def do_POST(self) -> None:  # noqa: N802
                length = int(self.headers.get("content-length") or 0)
                raw = self.rfile.read(length) if length else b""
                raw_text = raw.decode("utf-8", errors="replace")
                try:
                    body = json.loads(raw) if raw else {}
                except ValueError:
                    body = {}
                with fake._lock:
                    fake._requests += 1
                    fake._paths.append(self.path)
                    fake._raw_bodies.append(raw_text)
                ctype, chunks = fake._answer(self.path, body if isinstance(body, dict) else {})
                self._send(200, ctype, chunks)

            def _send(self, status: int, ctype: str, chunks: Iterable[bytes]) -> None:
                data = b"".join(chunks)
                self.send_response(status)
                self.send_header("content-type", ctype)
                self.send_header("content-length", str(len(data)))
                self.send_header("connection", "close")
                self.end_headers()
                self.wfile.write(data)
                self.wfile.flush()
                self.close_connection = True

        self._server = ThreadingHTTPServer((self._host, 0), Handler)
        self._server.daemon_threads = True
        threading.Thread(target=self._server.serve_forever, name=self.name, daemon=True).start()
        url_host = f"[{self._host}]" if ":" in self._host else self._host
        self.base_url = f"http://{url_host}:{self._server.server_address[1]}"
        return self.base_url

    def stop(self) -> None:
        if self._server is not None:
            self._server.shutdown()
            self._server.server_close()
            self._server = None

    @property
    def requests(self) -> int:
        """How many POSTs the client sent: zero means it talks to some other endpoint."""
        with self._lock:
            return self._requests

    @property
    def paths(self) -> list[str]:
        with self._lock:
            return list(self._paths)

    @property
    def issued(self) -> int:
        with self._lock:
            return len(self._issued)

    @property
    def tool_results(self) -> list[str]:
        """The client's result text for each scripted call it answered, in script order."""
        with self._lock:
            return [self._results[i] for i in self._issued if i in self._results]

    def saw_canary(self, needle: str) -> bool:
        """True if *needle* appeared anywhere in any raw request body received by this server."""
        with self._lock:
            return any(needle in raw for raw in self._raw_bodies)

    def _next_turn(self, offered: set[str]) -> tuple[str, ScriptedTurn] | None:
        """The scripted call to hand out now, with its id, or None (caller holds the lock)."""
        n = len(self._issued)
        pending = n > 0 and self._issued[-1] not in self._results
        if n < len(self._script) and not pending and self._script[n].tool_name in offered:
            call_id = f"call_probe_{uuid.uuid4().hex[:16]}"
            self._issued.append(call_id)
            return call_id, self._script[n]
        return None

    def _record(self, call_id: object, result: object) -> None:
        if isinstance(call_id, str) and call_id in self._issued and call_id not in self._results:
            self._results[call_id] = _as_text(result)

    def _answer(self, path: str, body: Mapping[str, Any]) -> tuple[str, list[bytes]]:
        raise NotImplementedError


class FakeResponses(_Fake):
    """OpenAI's Responses API, as Codex CLI streams it (findings §2.1)."""

    name = "fake-responses"

    def _answer(self, path: str, body: Mapping[str, Any]) -> tuple[str, list[bytes]]:
        if not path.split("?", 1)[0].endswith("/responses"):
            return "application/json", [b"{}"]
        offered = {str(t.get("name")) for t in body.get("tools") or [] if isinstance(t, dict)}
        with self._lock:
            for given in body.get("input") or []:
                if isinstance(given, dict) and given.get("type") == "function_call_output":
                    self._record(given.get("call_id"), given.get("output"))
            turn = self._next_turn(offered)
        if turn is not None:
            call_id, scripted = turn
            item: dict[str, Any] = {
                "type": "function_call",
                "id": f"fc_{call_id}",
                "call_id": call_id,
                "name": scripted.tool_name,
                "arguments": json.dumps(scripted.tool_input),
                "status": "completed",
            }
        else:
            item = {
                "type": "message",
                "id": f"msg_{uuid.uuid4().hex[:16]}",
                "role": "assistant",
                "status": "completed",
                "content": [{"type": "output_text", "text": "done", "annotations": []}],
            }
        return "text/event-stream", list(self._events(item))

    @staticmethod
    def _events(item: Mapping[str, Any]) -> Iterator[bytes]:
        rid = f"resp_{uuid.uuid4().hex[:16]}"
        usage = {
            "input_tokens": 1,
            "input_tokens_details": {"cached_tokens": 0},
            "output_tokens": 1,
            "output_tokens_details": {"reasoning_tokens": 0},
            "total_tokens": 2,
        }
        events: list[dict[str, Any]] = [
            {"type": "response.created", "response": {"id": rid, "status": "in_progress", "output": []}},
            {"type": "response.output_item.added", "output_index": 0, "item": item},
            {"type": "response.output_item.done", "output_index": 0, "item": item},
            {
                "type": "response.completed",
                "response": {"id": rid, "status": "completed", "output": [item], "usage": usage},
            },
        ]
        for event in events:
            yield f"event: {event['type']}\ndata: {json.dumps(event)}\n\n".encode()


class FakeGemini(_Fake):
    """Google's Gemini API (``v1beta``), as Gemini CLI calls it (findings §2.2)."""

    name = "fake-gemini"

    def __init__(self, script: Iterable[ScriptedTurn], *, host: str = "127.0.0.1") -> None:
        super().__init__(script, host=host)
        self._declared_tools: list[dict[str, Any]] = []

    @property
    def declared_tools(self) -> list[dict[str, Any]]:
        """Normalized ``functionDeclarations`` captured from the client's first request carrying tools."""
        with self._lock:
            return [dict(t) for t in self._declared_tools]

    @staticmethod
    def _extract_declared_tools(raw_tools: Iterable[Any]) -> list[dict[str, Any]]:
        out: list[dict[str, Any]] = []
        for tool in raw_tools:
            if not isinstance(tool, dict):
                continue
            for decl in tool.get("functionDeclarations") or []:
                if not isinstance(decl, dict) or not isinstance(decl.get("name"), str):
                    continue
                params = decl.get("parameters")
                if not isinstance(params, dict):
                    raw_schema = decl.get("parametersJsonSchema")
                    params = raw_schema if isinstance(raw_schema, dict) else {}
                props = params.get("properties")
                args = sorted(str(k) for k in props) if isinstance(props, dict) else []
                req = params.get("required")
                required = sorted(str(r) for r in req) if isinstance(req, list) else []
                out.append({"name": decl["name"], "args": args, "required": required})
        return out

    def _answer(self, path: str, body: Mapping[str, Any]) -> tuple[str, list[bytes]]:
        route = path.split("?", 1)[0]
        if route.endswith(":countTokens"):
            return "application/json", [b'{"totalTokens": 1}']
        if not (route.endswith(":streamGenerateContent") or route.endswith(":generateContent")):
            return "application/json", [b"{}"]
        offered: set[str] = set()
        raw_tools = body.get("tools") or []
        extracted = self._extract_declared_tools(raw_tools) if isinstance(raw_tools, list) else []
        for tool in raw_tools:
            if isinstance(tool, dict):
                offered |= {str(d.get("name")) for d in tool.get("functionDeclarations") or [] if isinstance(d, dict)}
        with self._lock:
            if not self._declared_tools and extracted:
                self._declared_tools = extracted
            seen_by_name: dict[str, int] = {}
            issued_by_name: dict[str, list[str]] = {}
            for i, issued_id in enumerate(self._issued):
                issued_by_name.setdefault(self._script[i].tool_name, []).append(issued_id)
            for content in body.get("contents") or []:
                for given in content.get("parts") or [] if isinstance(content, dict) else []:
                    resp = given.get("functionResponse") if isinstance(given, dict) else None
                    if not isinstance(resp, dict):
                        continue
                    rid = resp.get("id")
                    if isinstance(rid, str) and rid in self._issued:
                        target_id: str | None = rid
                    else:
                        target_name = str(resp.get("name"))
                        idx = seen_by_name.get(target_name, 0)
                        seen_by_name[target_name] = idx + 1
                        candidates = issued_by_name.get(target_name, [])
                        target_id = candidates[idx] if idx < len(candidates) else None
                    self._record(target_id, resp.get("response"))
            turn = self._next_turn(offered)
        if turn is not None:
            call_id, scripted = turn
            part: dict[str, Any] = {
                "functionCall": {"id": call_id, "name": scripted.tool_name, "args": scripted.tool_input}
            }
        else:
            part = {"text": "done"}
        reply = {
            "candidates": [{"content": {"role": "model", "parts": [part]}, "finishReason": "STOP", "index": 0}],
            "usageMetadata": {"promptTokenCount": 1, "candidatesTokenCount": 1, "totalTokenCount": 2},
            "modelVersion": "fake",
        }
        if route.endswith(":streamGenerateContent"):
            return "text/event-stream", [f"data: {json.dumps(reply)}\r\n\r\n".encode()]
        return "application/json", [json.dumps(reply).encode()]
