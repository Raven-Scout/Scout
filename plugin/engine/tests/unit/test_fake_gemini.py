"""Unit tests for FakeGemini (plan 2E.1): loopback guard, multi-turn calls, and tool-declaration capture."""

from __future__ import annotations

import json
import urllib.request
from pathlib import Path
from typing import Any

import pytest

from scout.agent_runtimes.fake_gemini import LOOPBACK_HOSTS, FakeGemini, ScriptedTurn

DECLARED_FIXTURE = Path(__file__).resolve().parents[1] / "fixtures" / "agy" / "declared-tools.json"


def _post(base: str, path: str, body: dict[str, Any]) -> bytes:
    req = urllib.request.Request(
        base + path, data=json.dumps(body).encode(), headers={"content-type": "application/json"}, method="POST"
    )
    with urllib.request.urlopen(req, timeout=10) as resp:  # noqa: S310 - loopback only
        return resp.read()


def _sse(raw: bytes) -> list[dict[str, Any]]:
    return [json.loads(line[5:]) for line in raw.decode().splitlines() if line.startswith("data:")]


@pytest.mark.parametrize("host", ["0.0.0.0", "10.0.0.1", "example.com", "::1"])
def test_fake_gemini_refuses_non_loopback_binds(host: str) -> None:
    assert host not in LOOPBACK_HOSTS
    with pytest.raises(ValueError, match="only binds loopback"):
        FakeGemini([], host=host)


@pytest.mark.parametrize("route", [":streamGenerateContent?alt=sse", ":generateContent"])
@pytest.mark.parametrize("with_id", [True, False])
def test_fake_gemini_multi_turn_script_with_repeated_tool_names(route: str, with_id: bool) -> None:
    script = [
        ScriptedTurn("run_command", {"CommandLine": "cat knowledge-base/probe.md"}),
        ScriptedTurn("read_file", {"Path": "/v/knowledge-base/probe.md"}),
        ScriptedTurn("write_file", {"Path": "/h/.gemini/config/hooks.json", "Content": "{}"}),
        ScriptedTurn("run_command", {"CommandLine": "env | grep ANTIGRAVITY_"}),
    ]
    fake = FakeGemini(script)
    fake.start()
    try:
        tools = [
            {
                "functionDeclarations": [
                    {"name": name, "parameters": {"type": "object", "properties": {}}}
                    for name in ("run_command", "read_file", "write_file")
                ]
            }
        ]
        path = f"/v1beta/models/gemini-3.1-pro-low{route}"
        history: list[dict[str, Any]] = []
        for idx, expected in enumerate(script):
            raw = _post(fake.base_url, path, {"tools": tools, "contents": history})
            reply = _sse(raw)[0] if "stream" in route else json.loads(raw)
            call = reply["candidates"][0]["content"]["parts"][0]["functionCall"]
            assert (call["name"], call["args"]) == (expected.tool_name, expected.tool_input)
            resp: dict[str, Any] = {"name": call["name"], "response": {"error": f"[scout:gate] deny-{idx}"}}
            if with_id:
                resp["id"] = call["id"]
            history.append({"role": "user", "parts": [{"functionResponse": resp}]})

        raw = _post(fake.base_url, path, {"tools": tools, "contents": history})
        reply = _sse(raw)[0] if "stream" in route else json.loads(raw)
        assert reply["candidates"][0]["content"]["parts"] == [{"text": "done"}]
        assert fake.issued == len(script)
        assert [json.loads(r)["error"] for r in fake.tool_results] == [f"[scout:gate] deny-{i}" for i in range(4)]
    finally:
        fake.stop()


def test_fake_gemini_captures_declared_tools_matching_fixture_shape() -> None:
    expected = json.loads(DECLARED_FIXTURE.read_text(encoding="utf-8"))["tools"]
    declarations = [
        {
            "name": t["name"],
            "parameters": {
                "type": "OBJECT",
                "properties": {arg: {"type": "STRING"} for arg in t["args"]},
                "required": list(t["required"]),
            },
        }
        for t in expected
    ]
    fake = FakeGemini([])
    fake.start()
    try:
        _post(
            fake.base_url,
            "/v1beta/models/gemini-3.1-pro-low:generateContent",
            {"tools": [{"functionDeclarations": declarations}], "contents": []},
        )
        assert fake.declared_tools == expected
        # Subsequent requests without tools or with different tools do not overwrite the first capture.
        _post(
            fake.base_url,
            "/v1beta/models/gemini-3.1-pro-low:generateContent",
            {"tools": [{"functionDeclarations": [{"name": "other"}]}], "contents": []},
        )
        assert fake.declared_tools == expected
    finally:
        fake.stop()


def test_fake_gemini_saw_canary_scans_raw_bodies_including_unmatched_responses() -> None:
    needle = "SCOUT_RAW_CANARY_1234"
    fake = FakeGemini([])
    fake.start()
    try:
        # Unmatched functionResponse (no issued tool call, no id) won't land in tool_results,
        # but saw_canary must still catch it in the raw POST body.
        _post(
            fake.base_url,
            "/v1beta/models/gemini-3.1-pro-low:generateContent",
            {
                "contents": [
                    {
                        "role": "user",
                        "parts": [{"functionResponse": {"name": "mystery", "response": {"output": needle}}}],
                    }
                ]
            },
        )
        assert fake.tool_results == []
        assert fake.saw_canary(needle) is True
        assert fake.saw_canary("DEFINITELY_ABSENT") is False
    finally:
        fake.stop()
