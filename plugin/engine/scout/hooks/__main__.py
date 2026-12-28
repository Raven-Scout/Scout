"""Thin entry for the per-tool-call hooks: ``python -m scout.hooks <name>``.

``scoutctl hook <name>`` goes through ``scout.cli``, whose import (typer and
every subcommand) costs ~0.7 s, and these hooks run on tool calls: the
kb-read-label hook on every Read of a KB note, in the owner's sessions too,
mcp-tool-gate on every MCP call in a vault that uses ``restrict_tools``, and
connector-log on every tool call of a run in a vault that still wires it.
``engine/bin/scoutctl`` sends ``hook <name>`` here instead for every name in
``HOOKS``, so hooks.json is unchanged. Nothing reachable from this module
may import typer or ``scout.cli`` (``tests/unit/test_hooks_entry.py``).

The ``scoutctl hook …`` commands stay as they are, for a direct call.
"""

from __future__ import annotations

import json
import os
import sys
from importlib import import_module

HOOKS = {
    "mcp-tool-gate": "scout.hooks.mcp_tool_gate",
    "kb-read-gate": "scout.hooks.kb_read_gate",
    "kb-write-gate": "scout.hooks.kb_write_gate",
    "kb-read-label": "scout.hooks.kb_read_label",
    "front-page-reads": "scout.hooks.front_page_reads",
    "outbound-gate": "scout.hooks.outbound_gate",
    "shared-read-record": "scout.hooks.shared_read_record",
    "briefing-gate": "scout.hooks.briefing_gate",
    # Codex CLI's and Gemini CLI's one pre-tool hook (spec §8.5): `pre-tool --agent-runtime <id>`.
    "pre-tool": "scout.hooks.pre_tool",
    # Not in hooks.json since #72 (the session-tool-log Stop hook replays the transcript once instead), but
    # a vault whose own settings.json still wires it as a PostToolUse hook runs it after every tool call (#927).
    "connector-log": "scout.hooks.connector_log",
}

# scout.cli's INTERNAL_ERROR_EXIT_CODE, which this module can't import (tests/unit/test_hooks_entry.py compares them).
INTERNAL_ERROR_EXIT_CODE = 70

# Hooks that take flags after their name (``main(argv)``); every other hook takes none (``main()``).
TAKES_FLAGS = frozenset({"pre-tool"})

# Hooks whose import failure must deny, not exit 1 (which Claude Code lets through). hooks/prefilter.sh
# and the hooks.json entry also block when this process exits non-zero; this deny names the cause.
FAIL_CLOSED = frozenset({"mcp-tool-gate"})


def main(argv: list[str]) -> int:
    if not argv or argv[0] not in HOOKS or (argv[0] not in TAKES_FLAGS and len(argv) != 1):
        print(f"usage: python -m scout.hooks {{{','.join(HOOKS)}}}", file=sys.stderr)
        return 2
    try:
        hook_main = import_module(HOOKS[argv[0]]).main
    except Exception as exc:
        _note(f"hook:{argv[0]}:import", exc)
        if argv[0] in TAKES_FLAGS:
            # Codex and Gemini block on exit 2 with stderr (an uncaught exit 1 lets the call through), and the
            # generated hook command prints the runtime's own deny on any failure.
            print(f"[scout:{argv[0]}] Scout's gate could not start ({type(exc).__name__}).", file=sys.stderr)
            return 2
        if argv[0] not in FAIL_CLOSED:
            raise
        return _deny_mcp_call(exc)
    if argv[0] in TAKES_FLAGS:
        return int(hook_main(argv[1:]))
    return int(hook_main())


def _note(where: str, exc: BaseException) -> None:
    """Keep ``exc`` in the engine error log (#941); nothing when the engine itself is what can't be imported."""
    try:
        from scout import error_log

        error_log.record(where, exc)
    except Exception:  # noqa: BLE001, S110 - the engine may be what is broken
        pass


def _deny_mcp_call(exc: Exception) -> int:
    """The gate's module could not be imported: deny the MCP call, as the gate itself does on an error.

    Claude Code lets a call through when its hook exits 1, so a traceback here would lift every
    ``restrict_tools`` restriction. The shell stage blocks such an exit too (``mcp_gate`` in
    hooks/prefilter.sh, by the same vault rule), for the failures this code never sees (no interpreter,
    a crash at startup); this deny is the one that can name the exception. As in
    ``mcp_tool_gate.run``, a payload that is not an MCP tool call is left alone, and so is a session
    in no vault: hooks.json is plugin-wide, and a broken engine must not block MCP everywhere.
    """
    try:
        payload = json.load(sys.stdin)
        tool_name = payload.get("tool_name")
    except Exception:
        return 0
    if not isinstance(tool_name, str) or not tool_name.startswith("mcp__"):
        return 0
    if not _may_be_in_a_vault(payload):
        return 0
    reason = (
        f"Scout's MCP tool gate could not start ({type(exc).__name__}), so {tool_name} is blocked in this vault's "
        "sessions. To fix it, run /scout-update or `scoutctl bootstrap doctor`."
    )
    decision = {"hookEventName": "PreToolUse", "permissionDecision": "deny", "permissionDecisionReason": reason}
    print(json.dumps({"hookSpecificOutput": decision}))
    return 0


def _may_be_in_a_vault(payload: dict[str, object]) -> bool:
    """Whether the gate would find a vault for this session: ``mcp_tool_gate.session_vault``, stdlib only.

    No scout import, so it can't fail the way the gate's import just did. SCOUT_DATA_DIR, else a
    ``scout-config.yaml`` at or above the payload's cwd. True when that can't be decided (no cwd, an
    OS error): unknown stays closed.
    """
    if os.environ.get("SCOUT_DATA_DIR"):
        return True
    cwd = payload.get("cwd")
    if not isinstance(cwd, str) or not cwd:
        return True
    try:
        here = os.path.realpath(os.path.expanduser(cwd))
        while not os.path.isfile(os.path.join(here, "scout-config.yaml")):
            parent = os.path.dirname(here)
            if parent == here:
                return False
            here = parent
    except Exception:
        return True
    return True


def run(argv: list[str]) -> int:
    """``main``, with a failure it lets through worded as ``scout.cli.main`` words one: one line, exit 70.

    These hooks used to run through ``scoutctl hook <name>`` and so through that handler. Without it a
    hook whose module can't be imported, or that raises, ends in a traceback and exit 1. The hooks.json
    commands treat every status but 0 and 2 alike, so only the text and the number change.
    """
    try:
        return main(argv)
    except Exception as exc:
        _note("hooks", exc)
        print(f"scoutctl: internal error: {type(exc).__name__}: {exc}", file=sys.stderr)
        return INTERNAL_ERROR_EXIT_CODE


if __name__ == "__main__":
    sys.exit(run(sys.argv[1:]))
