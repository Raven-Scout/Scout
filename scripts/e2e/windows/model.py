"""A stand-in for the model: it asks for one scripted tool call, and keeps what the tool answered."""

from __future__ import annotations

import http.server
import json
import threading


class Model:
    """``with Model("Read", {...}) as m``: point ANTHROPIC_BASE_URL at ``m.url``; ``m.results`` fills up."""

    def __init__(self, tool: str, arguments: dict) -> None:
        self.results: list[tuple[bool, str]] = []  # (is_error, text) of each tool result
        model = self

        class Handler(http.server.BaseHTTPRequestHandler):
            def log_message(self, *_args: object) -> None:
                pass

            def _send(self, kind: str, body: bytes) -> None:
                self.send_response(200)
                self.send_header("content-type", kind)
                self.send_header("content-length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)

            def do_HEAD(self) -> None:  # noqa: N802
                self._send("text/plain", b"")

            def do_POST(self) -> None:  # noqa: N802
                ask = json.loads(self.rfile.read(int(self.headers["content-length"])))
                if "count_tokens" in self.path or "messages" not in ask:
                    return self._send("application/json", b'{"input_tokens": 1}')
                last = ask["messages"][-1]["content"]
                results = [b for b in last if isinstance(b, dict) and b.get("type") == "tool_result"]
                model.results += [(bool(r.get("is_error")), json.dumps(r.get("content"))) for r in results]
                offered = tool in [t.get("name") for t in ask.get("tools", [])]
                if offered and not results:
                    block = {"type": "tool_use", "id": "toolu_1", "name": tool, "input": {}}
                    delta, stop = {"type": "input_json_delta", "partial_json": json.dumps(arguments)}, "tool_use"
                else:
                    block, delta, stop = {"type": "text", "text": ""}, {"type": "text_delta", "text": "ok"}, "end_turn"
                message = {
                    "id": "msg_1", "type": "message", "role": "assistant", "model": ask.get("model"), "content": [],
                    "stop_reason": None, "usage": {"input_tokens": 1, "output_tokens": 1},
                }  # fmt: skip
                if not ask.get("stream"):
                    done = {**message, "content": [{"type": "text", "text": "ok"}], "stop_reason": "end_turn"}
                    return self._send("application/json", json.dumps(done).encode())
                events = [
                    {"type": "message_start", "message": message},
                    {"type": "content_block_start", "index": 0, "content_block": block},
                    {"type": "content_block_delta", "index": 0, "delta": delta},
                    {"type": "content_block_stop", "index": 0},
                    {
                        "type": "message_delta",
                        "delta": {"stop_reason": stop, "stop_sequence": None},
                        "usage": {"output_tokens": 1},
                    },
                    {"type": "message_stop"},
                ]
                stream = "".join(f"event: {e['type']}\ndata: {json.dumps(e)}\n\n" for e in events)
                return self._send("text/event-stream", stream.encode())

        self._server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        self.url = f"http://127.0.0.1:{self._server.server_address[1]}"

    def __enter__(self) -> Model:
        threading.Thread(target=self._server.serve_forever, daemon=True).start()
        return self

    def __exit__(self, *_exc: object) -> None:
        self._server.shutdown()
