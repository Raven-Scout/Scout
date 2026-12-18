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
_PREFIX = re.compile(r"^(?:slack|gmail|gcal|google|linear|github|notion|drive|granola|jira)_")
# A connector call replays as a read only when its verb says it reads. Anything else that a
# connector does (send, react, label, schedule, move …) is a send; an unknown verb is neither.
READ_VERBS = frozenset({"get", "list", "search", "read", "fetch", "find", "query", "view", "describe", "lookup"})
SEND_VERBS = frozenset(
    {
        "send", "post", "reply", "create", "update", "save", "add", "delete", "remove", "schedule", "react",
        "label", "unlabel", "move", "edit", "upload", "archive", "mark", "write", "respond", "comment", "close",
        "merge", "assign", "set", "trash", "forward", "draft", "share", "invite", "complete", "apply",
    }
)  # fmt: skip
# gh: these subcommands read; any other gh command changes something.
_GH_READS = frozenset({"view", "list", "status", "diff", "checks", "search"})
_GH_GROUPS = frozenset({"pr", "issue", "run", "repo", "release", "workflow", "search", "api", "project", "label"})
_REPO = re.compile(r"^[\w.-]+/[\w.-]+$")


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
    """Every tool use, in order. One with no result at all (an aborted run) counts as an error."""
    pending: list[tuple[str, str, dict[str, Any], float | None]] = []
    errors: set[str] = set()
    answered: set[str] = set()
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
                if isinstance(block, dict) and block.get("type") == "tool_result":
                    answered.add(str(block.get("tool_use_id", "")))
                    if block.get("is_error"):
                        errors.add(str(block.get("tool_use_id", "")))
    return [
        ToolUse(i, name, inp, ts, bool(uid) and (uid in errors or uid not in answered), uid)
        for i, (uid, name, inp, ts) in enumerate(pending)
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


def _gh_words(use: ToolUse) -> list[str] | None:
    words = str(use.input.get("command", "")).split()
    return words if words and words[0] == "gh" else None


def action_of(use: ToolUse) -> str | None:
    """``read`` or ``send`` for a connector call, or None when its tool name doesn't say which."""
    if use.name == "Bash":
        words = _gh_words(use)
        if words is None or len(words) < 2:
            return None
        if words[1] == "api":
            changes = {"-f", "-F", "--field", "--raw-field", "--input"} & set(words)
            method = next((words[i + 1] for i, w in enumerate(words[:-1]) if w in ("-X", "--method")), "GET")
            return "send" if changes or method.upper() != "GET" else "read"
        if words[1] == "search" or (len(words) > 2 and words[2] in _GH_READS):
            return "read"
        return "send"
    verb = _PREFIX.sub("", use.name.rsplit("__", 1)[-1]).split("_", 1)[0].lower()
    if verb in READ_VERBS:
        return "read"
    return "send" if verb in SEND_VERBS else None


def _gh_target(words: list[str]) -> str:
    """``example-org/api#57``, or a fixed label (``pr view``). Never a path, query or body."""
    repo = next(
        (words[i + 1] for i, w in enumerate(words[:-1]) if w in ("--repo", "-R") and _REPO.match(words[i + 1])), ""
    )
    group = words[1] if len(words) > 1 and words[1] in _GH_GROUPS else ""
    action = words[2] if group and group != "api" and len(words) > 2 and re.fullmatch(r"[a-z-]+", words[2]) else ""
    number = next((w for w in words[3:] if w.isdigit()), "") if action else ""
    if repo:
        return f"{repo}#{number}" if number else repo
    return " ".join(p for p in (group, action) if p) or "gh"


def target_of(use: ToolUse) -> str:
    """A short, safe description of what was read: a channel, an issue key, a repo. Never a path."""
    if use.name == "Bash":
        words = _gh_words(use)
        return _gh_target(words)[:TARGET_MAX] if words else "command"
    for key in _TARGET_KEYS:
        value = use.input.get(key)
        if isinstance(value, str) and value and "/" not in value.lstrip("#"):
            return value[:TARGET_MAX]
    return tool_label(use.name)


def tool_label(name: str) -> str:
    """``mcp__claude_ai_Slack__slack_search_public_and_private`` → ``search public and private``."""
    return _PREFIX.sub("", name.rsplit("__", 1)[-1]).replace("_", " ")[:TARGET_MAX]
