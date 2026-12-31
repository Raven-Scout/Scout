"""A stand-in for Telegram's Bot API on localhost: the calls Scout makes, answered as Telegram documents them.

Tests point Scout's API address at :attr:`Standin.url`; no real bot, token or network is involved. It keeps an update
until a later ``getUpdates`` asks past it (that is how Telegram confirms), holds a long poll until something arrives,
and refuses a second reader and a reader while a webhook is set (409), a wrong token (401) and a message to someone
who never wrote to the bot (400).
"""

from __future__ import annotations

import json
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from typing import Any

TOKEN = "123456789:" + "AAstandinTokenForTestsOnly_not-real"


class Standin:
    def __init__(self, token: str = TOKEN, username: str = "example_scout_bot") -> None:
        self.token, self.username = token, username
        self.webhook = ""
        self.blocked: set[int] = set()
        self.known: set[int] = set()
        self.sent: list[dict[str, Any]] = []
        self.calls: list[tuple[str, dict[str, Any]]] = []
        self.fail_next: list[int] = []  # HTTP statuses for the next getUpdates calls
        self._updates: list[dict[str, Any]] = []
        self._next = 501
        self._reading = False
        self._cond = threading.Condition()
        standin = self

        class Handler(BaseHTTPRequestHandler):
            def do_POST(self) -> None:
                body = json.loads(self.rfile.read(int(self.headers["Content-Length"])) or b"{}")
                _, bot, method = self.path.split("/")
                status, out = standin.answer(bot.removeprefix("bot"), method, body)
                data = json.dumps(out).encode()
                self.send_response(status)
                self.send_header("Content-Length", str(len(data)))
                self.end_headers()
                self.wfile.write(data)

            def log_message(self, *a: Any) -> None:
                pass

        self._server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        self._server.daemon_threads = True
        self.url = f"http://127.0.0.1:{self._server.server_port}"

    def __enter__(self) -> Standin:
        threading.Thread(target=self._server.serve_forever, kwargs={"poll_interval": 0.02}, daemon=True).start()
        return self

    def __exit__(self, *exc: object) -> None:
        self._server.shutdown()
        self._server.server_close()

    def message(self, user: int, text: str, *, chat: int | None = None, kind: str = "private", **extra: Any) -> None:
        """Someone writes to the bot, in their private chat unless ``chat``/``kind`` say otherwise."""
        sender = {"id": user, "is_bot": False, "first_name": extra.pop("name", "Alex")}
        with self._cond:
            chat_id = user if chat is None else chat
            self.known.add(chat_id)
            message = {"message_id": self._next, "date": int(time.time()), "text": text, "from": sender}
            message["chat"] = {"id": chat_id, "type": kind}
            self._updates.append({"update_id": self._next, "message": {**message, **extra}})
            self._next += 1
            self._cond.notify_all()

    @property
    def waiting(self) -> list[str]:
        """The texts nobody has confirmed yet."""
        return [u["message"]["text"] for u in self._updates]

    def answer(self, token: str, method: str, body: dict[str, Any]) -> tuple[int, dict[str, Any]]:
        def no(code: int, why: str) -> tuple[int, dict[str, Any]]:
            return code, {"ok": False, "error_code": code, "description": why}

        self.calls.append((method, body))
        if token != self.token:
            return no(401, "Unauthorized")
        if method == "getMe":
            return 200, {"ok": True, "result": {"id": 123456789, "is_bot": True, "username": self.username}}
        if method == "getWebhookInfo":
            return 200, {"ok": True, "result": {"url": self.webhook}}
        if method == "sendMessage":
            if body["chat_id"] not in self.known:
                return no(400, "Bad Request: chat not found")
            if body["chat_id"] in self.blocked:
                return no(403, "Forbidden: bot was blocked by the user")
            self.sent.append(body)
            return 200, {"ok": True, "result": {"message_id": len(self.sent)}}
        if method == "getUpdates":
            if self.fail_next:
                return no(self.fail_next.pop(0), "made to fail")
            if self.webhook or self._reading:
                return no(409, "Conflict: another reader")
            return 200, {"ok": True, "result": self._read(body)}
        return no(404, "Not Found")

    def _read(self, body: dict[str, Any]) -> list[dict[str, Any]]:
        with self._cond:
            self._reading = True
            try:
                self._updates = [u for u in self._updates if u["update_id"] >= body.get("offset", 0)]
                self._cond.wait_for(lambda: bool(self._updates), timeout=body.get("timeout", 0))
                return self._updates[:100]
            finally:
                self._reading = False
