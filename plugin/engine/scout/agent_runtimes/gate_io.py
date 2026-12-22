"""What the Codex and Gemini CLI gate translators share (spec §8.5): reading a hook payload, building Claude's.

Stdlib only, and nothing here starts a CLI: ``python -m scout.hooks pre-tool`` imports it on every tool call.
"""

from __future__ import annotations

import json
import os
import shlex
from collections.abc import Mapping
from pathlib import Path
from typing import Any

from scout.agent_runtimes.base import GatePayload, ToolKind


def load(raw: bytes, *, event: str, event_key: str) -> dict[str, Any]:
    """The payload as a JSON object for ``event``, or ValueError: a hook that can't read its input denies."""
    try:
        payload = json.loads(raw.decode("utf-8"))
    except (UnicodeDecodeError, ValueError) as exc:
        raise ValueError(f"the hook payload isn't JSON ({type(exc).__name__})") from None
    if not isinstance(payload, dict):
        raise ValueError("the hook payload isn't an object")
    seen = payload.get(event_key)
    if seen is not None and seen != event:
        raise ValueError(f"a {seen!r} payload reached the {event} gate")
    if not isinstance(payload.get("tool_name"), str) or not payload["tool_name"]:
        raise ValueError("the hook payload has no tool_name")
    if not isinstance(payload.get("tool_input", {}), dict):
        raise ValueError("the hook payload's tool_input isn't an object")
    return payload


def cwd_of(payload: Mapping[str, Any]) -> Path:
    """The session's working directory, from the payload alone (spec §8.5: never the hook process's own)."""
    cwd = payload.get("cwd")
    if not isinstance(cwd, str) or not os.path.isabs(cwd):
        raise ValueError("the hook payload has no absolute cwd")
    return Path(cwd)


def text(value: object, what: str) -> str:
    if not isinstance(value, str) or not value:
        raise ValueError(f"the call has no {what}")
    return value


def command_text(value: object) -> str:
    """A shell command given as a string, or as argv words."""
    if isinstance(value, list) and value and all(isinstance(w, str) for w in value):
        return shlex.join(value)
    return text(value, "command")


def absolute(raw: str, cwd: Path) -> str:
    """A path the call names, made absolute against the session's cwd (``~`` is left to the gate to expand)."""
    return raw if os.path.isabs(raw) or raw.startswith("~") else str(cwd / raw)


def claude(tool_name: str, tool_input: Mapping[str, Any], cwd: Path, session: object) -> dict[str, Any]:
    """One call in Claude Code's hook shape, which every gate's ``decide()`` reads."""
    return {
        "tool_name": tool_name,
        "tool_input": dict(tool_input),
        "cwd": str(cwd),
        "session_id": session if isinstance(session, str) else "",
    }


def gate_payload(kind: ToolKind, name: str, payloads: list[dict[str, Any]], cwd: Path) -> GatePayload:
    if not payloads:
        raise ValueError(f"{name}: nothing to judge")
    return GatePayload(kind, name, payloads[0], cwd, tuple(payloads[1:]))


def deny_fallback_command(hook: str, deny_json: str) -> str:
    """The hook command: Scout's entry, or a deny of its own if that can't run at all.

    Both CLIs let a call through when the hook exits 1 or 127 (Phase 0 findings §2.1, §2.2): a missing
    interpreter or an import error would open every gate. The ``||`` turns any failure into the runtime's deny.
    """
    return f"{hook} || printf '%s\\n' {shlex.quote(deny_json)}"
