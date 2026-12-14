"""The scripted Responses API and Gemini API fakes the hook probe points Codex and Gemini at."""

from __future__ import annotations

import json
import urllib.request
from collections.abc import Iterator
from typing import Any

import pytest

from scout.agent_runtimes.fake_models import FakeGemini, FakeResponses, ScriptedTurn


def _post(base: str, path: str, body: dict[str, Any]) -> bytes:
    req = urllib.request.Request(
        base + path, data=json.dumps(body).encode(), headers={"content-type": "application/json"}, method="POST"
    )
    with urllib.request.urlopen(req, timeout=10) as resp:  # noqa: S310 - loopback only
        return resp.read()


def _sse(raw: bytes) -> list[dict[str, Any]]:
    return [json.loads(line[5:]) for line in raw.decode().splitlines() if line.startswith("data:")]


@pytest.fixture
def responses() -> Iterator[FakeResponses]:
    fake = FakeResponses([ScriptedTurn("exec_command", {"cmd": "cat k.md"})])
    fake.start()
    yield fake
    fake.stop()


@pytest.fixture
def gemini() -> Iterator[FakeGemini]:
    fake = FakeGemini([ScriptedTurn("run_shell_command", {"command": "cat k.md"})])
    fake.start()
    yield fake
    fake.stop()


def _tools(*names: str) -> list[dict[str, Any]]:
    return [{"type": "function", "name": n} for n in names]


def test_responses_hands_out_the_scripted_call_then_records_its_output(responses: FakeResponses) -> None:
    first = _sse(_post(responses.base_url, "/v1/responses", {"tools": _tools("exec_command"), "input": []}))
    assert [e["type"] for e in first] == [
        "response.created",
        "response.output_item.added",
        "response.output_item.done",
        "response.completed",
    ]
    item = first[2]["item"]
    assert (item["type"], item["name"], json.loads(item["arguments"])) == (
        "function_call",
        "exec_command",
        {"cmd": "cat k.md"},
    )
    output = {"type": "function_call_output", "call_id": item["call_id"], "output": "[scout:x] denied"}
    second = _sse(_post(responses.base_url, "/v1/responses", {"tools": _tools("exec_command"), "input": [output]}))
    assert second[2]["item"]["type"] == "message"
    assert responses.tool_results == ["[scout:x] denied"]
    assert (responses.requests, responses.issued) == (2, 1)


def test_responses_answers_text_when_the_scripted_tool_isnt_offered(responses: FakeResponses) -> None:
    out = _sse(_post(responses.base_url, "/v1/responses", {"tools": _tools("other"), "input": []}))
    assert out[2]["item"]["type"] == "message" and responses.issued == 0


def test_responses_ignores_an_output_for_a_call_it_never_made(responses: FakeResponses) -> None:
    forged = {"type": "function_call_output", "call_id": "call_x", "output": "SCOUT"}
    _post(responses.base_url, "/v1/responses", {"tools": [], "input": [forged]})
    assert responses.tool_results == []


def _decl(*names: str) -> list[dict[str, Any]]:
    return [{"functionDeclarations": [{"name": n} for n in names]}]


@pytest.mark.parametrize("route", [":streamGenerateContent?alt=sse", ":generateContent"])
def test_gemini_hands_out_the_scripted_call_then_records_its_response(gemini: FakeGemini, route: str) -> None:
    path = f"/v1beta/models/gemini-2.5-pro{route}"
    raw = _post(gemini.base_url, path, {"tools": _decl("run_shell_command"), "contents": []})
    reply = _sse(raw)[0] if "stream" in route else json.loads(raw)
    (part,) = reply["candidates"][0]["content"]["parts"]
    call = part["functionCall"]
    assert (call["name"], call["args"]) == ("run_shell_command", {"command": "cat k.md"})
    resp = {"functionResponse": {"id": call["id"], "name": call["name"], "response": {"output": "[scout:x] no"}}}
    raw = _post(gemini.base_url, path, {"tools": _decl("run_shell_command"), "contents": [{"parts": [resp]}]})
    reply = _sse(raw)[0] if "stream" in route else json.loads(raw)
    assert reply["candidates"][0]["content"]["parts"] == [{"text": "done"}]
    assert gemini.tool_results == [json.dumps({"output": "[scout:x] no"})]


def test_gemini_matches_a_response_without_an_id_by_name(gemini: FakeGemini) -> None:
    path = "/v1beta/models/m:generateContent"
    _post(gemini.base_url, path, {"tools": _decl("run_shell_command"), "contents": []})
    resp = {"functionResponse": {"name": "run_shell_command", "response": {"error": "blocked"}}}
    _post(gemini.base_url, path, {"contents": [{"parts": [resp]}]})
    assert gemini.tool_results == [json.dumps({"error": "blocked"})]


def test_gemini_counts_tokens_and_answers_other_routes(gemini: FakeGemini) -> None:
    assert json.loads(_post(gemini.base_url, "/v1beta/models/m:countTokens", {})) == {"totalTokens": 1}
    assert json.loads(_post(gemini.base_url, "/v1beta/other", {})) == {}
    assert gemini.issued == 0


def test_the_fakes_answer_get_bad_bodies_and_stray_items(responses: FakeResponses) -> None:
    with urllib.request.urlopen(responses.base_url + "/v1/models", timeout=10) as resp:  # noqa: S310
        assert json.loads(resp.read())["data"] == []
    req = urllib.request.Request(responses.base_url + "/v1/responses", data=b"{not json", method="POST")
    with urllib.request.urlopen(req, timeout=10) as resp:  # noqa: S310
        assert resp.status == 200
    assert json.loads(_post(responses.base_url, "/v1/other", {})) == {}
    stray = [{"type": "message"}, "text"]
    _post(responses.base_url, "/v1/responses", {"tools": ["x"], "input": stray})
    assert responses.paths == ["/v1/responses", "/v1/other", "/v1/responses"]
    assert responses.tool_results == []


def test_gemini_skips_tools_and_parts_it_cant_read(gemini: FakeGemini) -> None:
    body = {"tools": ["x", *_decl("other")], "contents": [{"parts": [{"text": "hi"}, "x"]}, "y"]}
    _post(gemini.base_url, "/v1beta/models/m:generateContent", body)
    assert (gemini.issued, gemini.tool_results) == (0, [])


def test_a_fake_that_never_started_stops_quietly() -> None:
    FakeGemini([]).stop()
