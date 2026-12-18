"""Tool uses from a run's session: a Claude Code transcript or a ``claude -p`` stream.

Both are JSONL with ``assistant`` entries holding ``tool_use`` blocks and ``user`` entries holding the
matching ``tool_result``. A transcript entry carries an ISO ``timestamp``; a stream-json event does
not, so its uses get ``ts=None`` and the deriver times them from other evidence.
"""

from __future__ import annotations

import json
import re
from collections.abc import Iterable
from dataclasses import dataclass
from datetime import datetime
from typing import Any

from scout.hooks.connector_log import classify

# classify() already names a known connector binary (gh → "github"); any other Bash is not a read.
_KNOWN = {"github", "slack", "linear", "calendar", "gmail", "granola", "drive", "notion", "jira"}
# Identifiers only. A search query is never shown: it can carry names and private terms.
_TARGET_KEYS = ("channel", "channel_id", "issueId", "issue_id", "id", "threadId", "repo")
TARGET_MAX = 40


@dataclass(frozen=True)
class ToolUse:
    seq: int
    name: str
    input: dict[str, Any]
    ts: float | None
    is_error: bool
    id: str = ""


def _ts(value: Any) -> float | None:
    if not isinstance(value, str):
        return None
    try:
        return datetime.fromisoformat(value.replace("Z", "+00:00")).timestamp()
    except ValueError:
        return None


def parse_tool_uses(lines: Iterable[str]) -> list[ToolUse]:
    pending: list[tuple[str, str, dict[str, Any], float | None]] = []
    errors: set[str] = set()
    for line in lines:
        if not line.strip():
            continue
        try:
            entry = json.loads(line)
        except json.JSONDecodeError:
            continue
        if not isinstance(entry, dict):
            continue
        message = entry.get("message")
        if not isinstance(message, dict):
            continue
        content = message.get("content")
        if not isinstance(content, list):
            continue
        if entry.get("type") == "assistant":
            ts = _ts(entry.get("timestamp"))
            for block in content:
                if isinstance(block, dict) and block.get("type") == "tool_use":
                    raw = block.get("input")
                    pending.append(
                        (str(block.get("id", "")), str(block.get("name", "")), raw if isinstance(raw, dict) else {}, ts)
                    )
        elif entry.get("type") == "user":
            for block in content:
                if isinstance(block, dict) and block.get("type") == "tool_result" and block.get("is_error"):
                    errors.add(str(block.get("tool_use_id", "")))
    return [
        ToolUse(i, name, inp, ts, bool(uid) and uid in errors, uid) for i, (uid, name, inp, ts) in enumerate(pending)
    ]


def connector_of(use: ToolUse) -> str | None:
    """The work connector a tool use reads (slack, linear, github …), or None for vault and engine work."""
    key = classify(use.name, use.input)
    if key.startswith("mcp:"):
        server = key[4:]
        # claude.ai connectors are served as claude_ai_<Name>: mcp__claude_ai_Google_Calendar__…
        if server.startswith("claude_ai_"):
            server = server[len("claude_ai_") :]
        return server.lower().replace("google_", "")
    return key if key in _KNOWN else None


def target_of(use: ToolUse) -> str:
    """A short, safe description of what was read: a channel, an issue key, a repo. Never a path."""
    if use.name == "Bash":
        words = str(use.input.get("command", "")).split()
        if "--repo" in words and words.index("--repo") + 1 < len(words):
            repo = words[words.index("--repo") + 1]
            number = next((w for w in words[3:] if w.isdigit()), "")
            return f"{repo}#{number}" if number else repo
        return " ".join(words[1:3])[:TARGET_MAX]
    for key in _TARGET_KEYS:
        value = use.input.get(key)
        if isinstance(value, str) and value and "/" not in value.lstrip("#"):
            return value[:TARGET_MAX]
    return tool_label(use.name)


def tool_label(name: str) -> str:
    """``mcp__claude_ai_Slack__slack_search_public_and_private`` → ``search public and private``."""
    tool = name.rsplit("__", 1)[-1]
    tool = re.sub(r"^(?:slack|gmail|gcal|linear|github|notion|drive|granola)_", "", tool)
    return tool.replace("_", " ")[:TARGET_MAX]
