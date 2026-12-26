"""Codex CLI's side of Scout's gates (spec §8.5; Phase 0 findings §2.1, §8.1): its hook payload in, its reply out.

Codex's PreToolUse payload is Claude Code's shape already (``tool_name: "Bash"`` for ``exec_command``,
``tool_input.command``), so most calls go to the gates unchanged. What differs:

- **Classing is an allowlist.** Only the names below are classed; anything else is ``unknown``, and a
  scheduled run's call to it is denied. ``multi_agent_v1`` starts further agents (``agent``): denied in a run
  until a conformance test shows their calls reach the same hook.
- **``apply_patch``** is one call that may touch several files: each file becomes its own Edit (or Write, for an
  added or moved-to file), and every one must pass the write gate.
- **The reply.** Codex blocks only on a ``hookSpecificOutput`` deny, or on exit 2 with stderr; a crash, empty
  output, garbage, a kill or a timeout lets the call through. So a deny is always that JSON with exit 0, an
  allow prints nothing, and the generated hook command turns any failure to start into the same deny.

Stdlib only: ``python -m scout.hooks pre-tool --agent-runtime codex`` imports this on every tool call.
"""

from __future__ import annotations

import json
import re
import shlex
from collections.abc import Mapping
from pathlib import Path
from typing import Any

from scout.agent_runtimes import gate_io
from scout.agent_runtimes.base import GateContext, GatePayload, GeneratedFile, HookReply, ToolKind

EVENT = "PreToolUse"
# The generated config's timeout, in seconds; pre_tool's watchdog denies well before it (a timeout allows).
HOOK_TIMEOUT_S = 30

# Hook-side name → (kind, Claude Code's name). What the hook sees, which can differ from the model's tool names
# (exec_command reaches the hook as Bash, findings §2.1).
TOOL_CLASSES: Mapping[str, tuple[ToolKind, str]] = {
    "Bash": ("shell", "Bash"),
    "apply_patch": ("edit", "Edit"),
    "view_image": ("read", "Read"),
    "web_search": ("web", "WebSearch"),
    "multi_agent_v1": ("agent", "Agent"),
}

_PATCH_FILE = re.compile(r"^\*\*\* (Add File|Update File|Delete File|Move to): (.+?)\s*$", re.MULTILINE)


def _patch_text(tool_input: Mapping[str, Any]) -> str:
    for key in ("command", "patch", "input"):
        value = tool_input.get(key)
        if isinstance(value, str) and value:
            return value
        if isinstance(value, list) and value and isinstance(value[-1], str):
            return value[-1]  # ["apply_patch", "<patch>"]
    raise ValueError("apply_patch call without a patch")


def patch_files(patch: str) -> list[tuple[str, str]]:
    """``(Claude tool, path)`` for every file a patch adds, changes, deletes or moves to."""
    found = [("Write" if op in ("Add File", "Move to") else "Edit", path) for op, path in _PATCH_FILE.findall(patch)]
    if not found:
        raise ValueError("apply_patch call names no file")
    return found


def to_gate_payload(raw: bytes) -> GatePayload:
    """Codex's PreToolUse payload as Scout's, or ValueError (which the entry turns into a deny)."""
    payload = gate_io.load(raw, event=EVENT, event_key="hook_event_name")
    name: str = payload["tool_name"]
    tool_input: dict[str, Any] = payload.get("tool_input") or {}
    cwd = gate_io.cwd_of(payload)
    session = payload.get("session_id")
    if name.startswith("mcp__"):
        return gate_io.gate_payload("mcp", name, [gate_io.claude(name, tool_input, cwd, session)], cwd)
    kind, claude_name = TOOL_CLASSES.get(name, ("unknown", name))
    if kind == "shell":
        command = gate_io.command_text(tool_input.get("command"))
        calls = [gate_io.claude("Bash", {"command": command}, cwd, session)]
    elif name == "apply_patch":
        calls = [
            gate_io.claude(tool, {"file_path": gate_io.absolute(path, cwd)}, cwd, session)
            for tool, path in patch_files(_patch_text(tool_input))
        ]
    elif kind == "read":
        path = gate_io.text(tool_input.get("path"), "path")
        calls = [gate_io.claude("Read", {"file_path": gate_io.absolute(path, cwd)}, cwd, session)]
    else:
        calls = [gate_io.claude(claude_name, tool_input, cwd, session)]
    return gate_io.gate_payload(kind, name, calls, cwd)


def deny_json(reason: str) -> str:
    decision = {"hookEventName": EVENT, "permissionDecision": "deny", "permissionDecisionReason": reason}
    return json.dumps({"hookSpecificOutput": decision})


def reply(deny_reason: str | None, *, scheduled: bool) -> HookReply:
    """A deny is Codex's hookSpecificOutput with exit 0; an allow prints nothing (``scheduled`` changes neither)."""
    del scheduled
    return HookReply("" if deny_reason is None else deny_json(deny_reason) + "\n", 0)


FALLBACK_REASON = "[scout:pre-tool] Scout's gate couldn't start, so this call is blocked."


def hook_command(scoutctl: Path) -> str:
    entry = f"{shlex.quote(str(scoutctl))} hook pre-tool --agent-runtime codex"
    return gate_io.deny_fallback_command(entry, deny_json(FALLBACK_REASON))


# The key Scout owns in the hooks file. Codex reads hooks only from ``hooks``, so in a run template (Scout's own
# folder, ``agent-runtime install codex``) Scout owns that whole key; any other top-level key is kept.
HOOK_KEY = "hooks"


def gate_config(ctx: GateContext) -> list[GeneratedFile]:
    """The PreToolUse hook for ``<home>/.codex/hooks.json``: every tool (no matcher), Scout's entry, a 30 s timeout.
    ``home`` is a run template's (``install``) or the probe's throwaway home, never the owner's own."""
    entry = {"hooks": [{"type": "command", "command": hook_command(ctx.scoutctl), "timeout": HOOK_TIMEOUT_S}]}
    content = json.dumps({HOOK_KEY: {EVENT: [entry]}}, indent=2) + "\n"
    return [GeneratedFile(path=ctx.home / ".codex" / "hooks.json", marker=HOOK_KEY, content=content)]
