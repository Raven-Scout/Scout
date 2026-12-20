"""The one pre-tool hook for an agent CLI other than Claude Code (spec §8.5; plan 2026-11-24 task 2C.3).

``python -m scout.hooks pre-tool --agent-runtime codex`` (or ``gemini``, ``antigravity``), through
``scoutctl hook pre-tool``.
``--agent-runtime`` is the only signal of who is calling: Gemini CLI sets ``CLAUDE_PROJECT_DIR`` in its hooks'
environment, so nothing here guesses the runtime from the environment or the cwd.

1. The runtime's translator (``scout.agent_runtimes.<id>_gate``) turns its payload into a
   :class:`~scout.agent_runtimes.base.GatePayload`, each call in Claude Code's terms.
2. In a scheduled run, an ``unknown`` or ``agent`` call is denied: classing is an allowlist.
3. The runtime's own checks (gemini's ``.env`` files), then the gates Claude Code's ``hooks.json`` runs, in its
   order, on each Claude call: mcp-tool-gate and outbound-gate (``mcp``), then the kb write and read gate (one
   function: ``write``, ``edit``, ``shell``, ``read``, ``search``, ``glob``, ``list``). The first deny wins.
4. Tier L: none of these CLIs can label a read after the fact (Claude's kb-read-label PostToolUse hook), so a
   scheduled run's Read of a KB note is denied in favour of ``scoutctl kb read``.

The decision functions are Claude Code's own and unchanged; so is ``hooks.json``. Every failure denies: a
payload the translator can't read, a gate that raises, and a watchdog that fires at :data:`PRE_TOOL_WATCHDOG_S`,
well inside the generated config's 30 s timeout (Codex and Gemini let a timed-out call through). Nothing reachable
from here imports typer or ``scout.cli`` (``tests/unit/test_hooks_entry.py``).
"""

from __future__ import annotations

import io
import json
import os
import signal
import sys
from collections.abc import Mapping
from importlib import import_module
from types import ModuleType
from typing import Any

from scout import error_log
from scout.agent_runtimes.base import GatePayload, HookReply

NAME = "pre-tool"
MARK = f"[scout:{NAME}]"
PRE_TOOL_WATCHDOG_S = 20  # below the generated hook config's 30 s

RUNTIMES: Mapping[str, str] = {
    "codex": "scout.agent_runtimes.codex_gate",
    "gemini": "scout.agent_runtimes.gemini_gate",
    "antigravity": "scout.agent_runtimes.antigravity_gate",
}
DISPLAY = {"codex": "Codex CLI", "gemini": "Gemini CLI", "antigravity": "Antigravity CLI"}
KB_KINDS = frozenset({"write", "edit", "shell", "read", "search", "glob", "list"})

USAGE = f"usage: python -m scout.hooks {NAME} --agent-runtime {{{','.join(RUNTIMES)}}}"


def _deny_unclassed(rt: str, gp: GatePayload) -> str:
    what = "starts another agent" if gp.tool_kind == "agent" else "isn't one Scout's gates know"
    return (
        f"{MARK} {gp.tool_name} {what}, so a scheduled run on {DISPLAY.get(rt, rt)} can't use it: Scout can't "
        "check what it reads or sends. Do this step with the shell or file tools, or leave it for the owner."
    )


def _deny_kb_note_read(rt: str) -> str:
    return (
        f"{MARK} A scheduled run on {DISPLAY.get(rt, rt)} can't open a knowledge-base note directly: Scout can't "
        "label what it shows. Read it with `scoutctl kb read <path>` (or `scoutctl kb search`) instead."
    )


def _deny_error(exc: BaseException) -> str:
    return f"{MARK} Scout's gate couldn't check this call ({type(exc).__name__}), so it is blocked."


def _deny_reason(decision: Mapping[str, Any] | None) -> str | None:
    """The reason of a Claude-shaped deny; None for an allow or a warning (an owner's outbound warning)."""
    if not decision:
        return None
    spec = decision.get("hookSpecificOutput")
    if not isinstance(spec, Mapping) or spec.get("permissionDecision") != "deny":
        return None
    return str(spec.get("permissionDecisionReason") or MARK)


def _stdin(call: Mapping[str, Any]) -> io.StringIO:
    return io.StringIO(json.dumps(call))


def _kb_note_read(call: Mapping[str, Any]) -> bool:
    """A Read of a note in the session's vault's KB (ontology tooling aside)."""
    from scout.hooks.kb_read_gate import session_vault
    from scout.kb.raw_read import is_kb_note_path

    vault = session_vault(call)
    raw = call["tool_input"].get("file_path")
    if vault is None or not isinstance(raw, str) or not raw:
        return False
    raw = os.path.expanduser(raw)
    target = raw if os.path.isabs(raw) else os.path.join(str(call["cwd"]), raw)
    try:
        rel = os.path.relpath(os.path.realpath(target), os.path.realpath(vault))
    except ValueError:  # pragma: no cover - only Windows has paths on two drives
        return False
    return not rel.startswith("..") and is_kb_note_path(rel)


def judge_call(rt: str, kind: str, call: Mapping[str, Any], *, scheduled: bool, env: Mapping[str, str]) -> str | None:
    """One Claude-shaped call through Claude Code's gates, in hooks.json's order. The first deny wins."""
    if kind == "mcp":
        from scout.hooks import mcp_tool_gate, outbound_gate

        reason = _deny_reason(mcp_tool_gate.run(stdin=_stdin(call)))
        if reason is None:
            reason = _deny_reason(outbound_gate.run(stdin=_stdin(call), env=env))
        return reason
    if kind in KB_KINDS:
        from scout.hooks import kb_read_gate

        call_env = env if env.get("SCOUT_AGENT_RUNTIME") else {**env, "SCOUT_AGENT_RUNTIME": rt}
        reason = _deny_reason(kb_read_gate.run(stdin=_stdin(call), env=call_env, defer_audit=True))
        if (
            (reason is None or reason == kb_read_gate._deny_tier_l_read())
            and scheduled
            and call["tool_name"] == "Read"
            and _kb_note_read(call)
        ):
            vault = kb_read_gate.session_vault(call)
            if vault is not None and not kb_read_gate._has_post_tool_context(vault, call_env):
                reason = _deny_kb_note_read(rt)
        return reason
    return None  # web: nothing of the vault leaves through a search query the gates could judge


def decide(rt: str, translator: ModuleType, raw: bytes, env: Mapping[str, str]) -> str | None:
    """The deny reason for one hook payload, or None. May raise: :func:`main` denies."""
    from scout.kb.reader import is_scheduled

    scheduled = is_scheduled(env)
    gp: GatePayload = translator.to_gate_payload(raw)
    if gp.tool_kind in ("unknown", "agent"):
        return _deny_unclassed(rt, gp) if scheduled else None
    extra = getattr(translator, "extra_deny", None)
    if extra is not None:
        reason = extra(gp, scheduled=scheduled, env=env)
        if reason is not None:
            return reason
    for call in gp.claude_payloads:
        reason = judge_call(rt, gp.tool_kind, call, scheduled=scheduled, env=env)
        if reason is not None:
            return reason
    return None


def _emit(out: HookReply) -> None:
    if out.stdout:
        os.write(1, out.stdout.encode())


def _runtime(argv: list[str]) -> str | None:
    if len(argv) == 2 and argv[0] == "--agent-runtime":
        return argv[1]
    if len(argv) == 1 and argv[0].startswith("--agent-runtime="):
        return argv[0].split("=", 1)[1]
    return None


def main(argv: list[str]) -> int:
    rt = _runtime(argv)
    if rt is None or rt not in RUNTIMES:
        # Exit 2 with stderr: every CLI blocks on that, and the generated command's fallback prints a deny too.
        print(USAGE, file=sys.stderr)
        return 2
    translator = import_module(RUNTIMES[rt])

    def on_watchdog(_signum: int, _frame: object) -> None:  # pragma: no cover - exits its process (a subprocess test)
        why = f"{MARK} Scout's gate took too long to check this call, so it is blocked."
        _emit(translator.reply(why, scheduled=True))
        os._exit(0)

    armed = hasattr(signal, "SIGALRM")
    previous = signal.signal(signal.SIGALRM, on_watchdog) if armed else None
    if armed:  # pragma: no branch - every platform Scout runs on has SIGALRM
        signal.alarm(PRE_TOOL_WATCHDOG_S)
    try:
        scheduled = True
        try:
            from scout.kb.reader import is_scheduled

            scheduled = is_scheduled(os.environ)
            reason = decide(rt, translator, sys.stdin.buffer.read(), os.environ)
        except Exception as exc:  # noqa: BLE001 - every failure denies: Codex and Gemini let an error through
            error_log.record("hook:pre-tool", exc)
            reason = _deny_error(exc)
        out = translator.reply(reason, scheduled=scheduled)
        _emit(out)
        try:
            from scout.hooks.kb_read_gate import flush_audit

            flush_audit()  # after the decision, still under the watchdog
        except Exception:  # noqa: BLE001 - the decision is out; a lost audit row can't change it
            error_log.record("hook:pre-tool:audit")
        return out.exit_code
    finally:
        if armed:  # pragma: no branch
            signal.alarm(0)
            signal.signal(signal.SIGALRM, previous)
