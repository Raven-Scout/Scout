"""PreToolUse and Stop hook: a briefing's checks run before its Slack message goes out and before the run ends.

The rules are :mod:`scout.briefing_gate`'s. This file only puts its answer in Claude Code's words: a deny for a
Slack send, a block for the end of the session. Anything else, an error included, prints nothing, which lets the
call or the end through.
"""

from __future__ import annotations

import json
import os
import sys
from collections.abc import Mapping
from typing import IO, Any

from scout import error_log


def run(stdin: IO[str] | None = None, env: Mapping[str, str] | None = None) -> dict[str, Any] | None:
    from scout import briefing_gate

    env = os.environ if env is None else env
    if not briefing_gate.applies(env):
        return None
    payload = json.load(stdin or sys.stdin)
    if payload.get("hook_event_name") == "Stop":
        reason = briefing_gate.end_hold(payload, env)
        return None if reason is None else {"decision": "block", "reason": reason}
    reason = briefing_gate.slack_hold(payload, env)
    if reason is None:
        return None
    deny = {"hookEventName": "PreToolUse", "permissionDecision": "deny", "permissionDecisionReason": reason}
    return {"hookSpecificOutput": deny}


def main() -> int:
    """CLI entry point: scoutctl hook briefing-gate. Always exits 0."""
    try:
        answer = run()
        if answer is not None:
            print(json.dumps(answer))
    except Exception as exc:  # noqa: BLE001 - fail open: a broken check never costs the owner a briefing
        error_log.record("hook:briefing-gate", exc)
    return 0
