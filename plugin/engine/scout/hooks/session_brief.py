"""UserPromptSubmit and SessionStart (``compact``) hook: a session about a client or project gets its brief.

On each prompt, a brief (:mod:`scout.session_briefs`) whose name the prompt uses, or whose folder the session works
in, is added to the session's context, once per session and at most two at a time. After the conversation is
shortened ("compacted"), the briefs the session had are added again, since the shortening may have dropped them.

**It only ever adds.** A UserPromptSubmit hook that exits 2 throws the owner's prompt away, so every failure here
ends in exit 0 with nothing printed, and the hooks.json entry turns any other exit into 0 as well (an engine older
than its plugin doesn't know this hook and exits 2).

It does nothing in a scheduled run, which has its own instructions, and nothing in a cloud session.
"""

from __future__ import annotations

import json
import os
import sys
from collections.abc import Mapping
from pathlib import Path
from typing import IO, Any

from scout import error_log
from scout import session_briefs as sb
from scout.hooks import run_context

GATE = "session-brief"
MARK = f"[scout:{GATE}]"


def _vault(env: Mapping[str, str], cwd: str | None) -> Path | None:
    """The configured vault, never one found from the session's folder: a cloned repository could hold a planted one."""
    from scout.kb.locate import locate_vault

    return locate_vault(env, Path(cwd) if cwd else None).vault


def _scoutctl() -> str:
    launcher = Path(sb.__file__).resolve().parent.parent / "bin" / "scoutctl"
    return str(launcher) if launcher.is_file() else "scoutctl"


def context(payload: Mapping[str, Any], env: Mapping[str, str]) -> str | None:
    """The text to add for one payload, or None."""
    if sb.in_a_run(env) or env.get("CLAUDE_CODE_REMOTE") == "true":
        return None
    session_id, raw_cwd = payload.get("session_id"), payload.get("cwd")
    if not isinstance(session_id, str) or not session_id:
        return None
    cwd = raw_cwd if isinstance(raw_cwd, str) and raw_cwd else None
    vault = _vault(env, cwd)
    if vault is None:
        return None
    briefs, _ = sb.load(vault)
    if not briefs:
        return None
    if payload.get("hook_event_name") == "SessionStart":
        if payload.get("source") != "compact":
            return None
        had = sb.handed(vault, session_id)
        # The newest ones: what the session is about now.
        found = [sb.Match(b, "again", b.title) for name in had for b in briefs if b.name == name][-sb.MAX_HANDED :]
        return f"{MARK} {sb.render(vault, found, _scoutctl(), cwd)}" if found else None
    raw_prompt = payload.get("prompt")
    prompt = raw_prompt if isinstance(raw_prompt, str) else ""
    if run_context._SLOT.search(prompt) or run_context._NAMED.search(prompt):
        return None  # a run started without a runner: its prompt names its mode
    found = sb.match(briefs, prompt, cwd)
    if not found:
        return None
    had = sb.handed(vault, session_id)
    found = [m for m in found if m.brief.name not in had][: sb.MAX_HANDED]
    if not found:
        return None
    text = f"{MARK} {sb.render(vault, found, _scoutctl(), cwd)}"
    for m in found:
        sb.record(vault, session_id, m.brief.name, m.why)
    return text


def run(*, stdin: IO[str] | None = None, env: Mapping[str, str] | None = None) -> dict[str, Any] | None:
    env = os.environ if env is None else env
    try:
        payload = json.load(stdin if stdin is not None else sys.stdin)
        text = context(payload, env) if isinstance(payload, dict) else None
    except Exception:  # noqa: BLE001 - the prompt goes through without a brief
        error_log.record(f"hook:{GATE}")
        return None
    if text is None:
        return None
    event = "SessionStart" if payload.get("hook_event_name") == "SessionStart" else "UserPromptSubmit"
    return {"hookSpecificOutput": {"hookEventName": event, "additionalContext": text}}


def main() -> int:
    """CLI entry point: scoutctl hook session-brief."""
    out = run()
    if out is not None:
        print(json.dumps(out))
    return 0
