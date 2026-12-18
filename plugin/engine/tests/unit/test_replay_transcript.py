from __future__ import annotations

import json

import pytest

from scout.replay.transcript import ToolUse, connector_of, parse_tool_uses, target_of


def _use(uid: str, name: str, inp: dict, ts: str | None = None) -> str:
    entry = {"type": "assistant", "message": {"content": [{"type": "tool_use", "id": uid, "name": name, "input": inp}]}}
    if ts:
        entry["timestamp"] = ts
    return json.dumps(entry)


def _result(uid: str, *, error: bool = False) -> str:
    block = {"type": "tool_result", "tool_use_id": uid, "content": "ok", "is_error": error}
    return json.dumps({"type": "user", "message": {"content": [block]}})


def test_parses_transcript_with_timestamps() -> None:
    lines = [_use("a", "Read", {"file_path": "x.md"}, "2026-12-18T08:00:00.000Z"), _result("a")]
    (use,) = parse_tool_uses(lines)
    assert (use.seq, use.name, use.is_error) == (0, "Read", False)
    assert use.ts == pytest.approx(1797580800.0)


def test_parses_stream_without_timestamps() -> None:
    uses = parse_tool_uses([_use("a", "Read", {}), _result("a"), _use("b", "Write", {}), _result("b")])
    assert [(u.seq, u.name, u.ts) for u in uses] == [(0, "Read", None), (1, "Write", None)]


def test_error_result_marks_use() -> None:
    (use,) = parse_tool_uses([_use("a", "Bash", {"command": "gh pr list"}), _result("a", error=True)])
    assert use.is_error


def test_unmatched_tool_use_kept() -> None:
    (use,) = parse_tool_uses([_use("a", "mcp__slack__slack_read_channel", {"channel_id": "C0123456789"})])
    assert use.name.endswith("read_channel") and not use.is_error


def test_malformed_lines_skipped() -> None:
    lines = ["", "not json", "[1]", '{"type": "assistant", "message": "x"}', _use("a", "Read", {})]
    assert [u.name for u in parse_tool_uses(lines)] == ["Read"]


@pytest.mark.parametrize(
    ("name", "inp", "want"),
    [
        ("mcp__slack__slack_read_channel", {}, "slack"),
        ("mcp__claude_ai_Linear__list_issues", {}, "linear"),
        ("mcp__claude_ai_Google_Calendar__list_events", {}, "calendar"),
        ("Bash", {"command": "gh pr list --repo example-org/api"}, "github"),
        ("Bash", {"command": "git commit -m x"}, None),
        ("Bash", {"command": "scripts/scoutctl health --json"}, None),
        ("Read", {"file_path": "x.md"}, None),
    ],
)
def test_connector_of(name: str, inp: dict, want: str | None) -> None:
    assert connector_of(ToolUse(0, name, inp, None, False)) == want


def test_target_of_is_short_and_never_a_path() -> None:
    assert target_of(ToolUse(0, "mcp__linear__get_issue", {"id": "PROJ-1241"}, None, False)) == "PROJ-1241"
    assert target_of(
        ToolUse(0, "Bash", {"command": "gh pr view 57 --repo example-org/api --json state"}, None, False)
    ) == ("example-org/api#57")
    assert "/" not in target_of(ToolUse(0, "mcp__x__read", {"id": "/Users/alex/secret"}, None, False))


def test_search_query_is_never_shown() -> None:
    use = ToolUse(
        0, "mcp__claude_ai_Slack__slack_search_public_and_private", {"query": "from:priya budget"}, None, False
    )
    assert target_of(use) == "search public and private"
