"""Antigravity CLI's side of Scout's gates (spec §8.5; Phase 0 findings §1.2-§1.4): its hook payload in, its reply out.

agy's ``PreToolUse`` payload carries the call as ``toolCall: {id, name, args}``, in the names the model is offered
(findings §1.3: ``run_command``, ``read_file`` …, not the display names agy lists at start). Each classed tool is put
in Claude Code's terms, so the gates judge it as they judge Claude's:

- ``run_command`` is a Bash call of its ``CommandLine`` (a string; agy declares no argv form), in the payload's
  ``cwd``: it has no folder argument.
- ``read_file`` is a Read of its ``Path``.
- ``write_file`` is a Write of ``Path`` and ``Content`` (whether it creates, overwrites or appends).
- ``edit_file`` is an Edit of ``Path``, ``Target`` → ``Replacement``, every occurrence.
- ``search_web`` is a WebSearch.
- ``invoke_subagent``, ``define_subagent``, ``manage_subagents``, ``run_workflow`` and ``swarm`` start or steer
  further agents (``agent``). Anything else is ``unknown``: ``send_message``, ``ask_question``, ``manage_task``
  (its ``send_input`` writes to a running command), ``schedule``, ``update_steps``, and an MCP call, whose hook
  shape no run has shown yet. Both are denied in a scheduled run.

The tool names and their arguments are the declarations agy 1.5 offers a model on the gemini-provider path
(recorded with the fake model, ``tests/fixtures/agy/declared-tools.json``).

The reply (findings §1.2, §1.4): ``{"decision": "deny", "reason": …}`` blocks, and the reason reaches the model.
agy blocks on every failure. Empty output with exit 0, like ``allow``, defers to agy's own permission rules:
under a run's flags they hold the call (the live hook probe shows it), and only under
``--dangerously-skip-permissions`` would empty output let it through. So every reply prints a decision, and an
allow in a scheduled run is ``auto_approve`` (the call runs: Scout's gates have judged it); an allow in the
owner's own session is ``allow``, which leaves the call to agy's own permission rules.

Stdlib only: ``python -m scout.hooks pre-tool --agent-runtime antigravity`` imports this on every tool call.
"""

from __future__ import annotations

import json
import os
import shlex
from collections.abc import Mapping
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from scout.agent_runtimes import gate_io
from scout.agent_runtimes.base import GateContext, GatePayload, GeneratedFile, HookReply, ToolKind

EVENT = "PreToolUse"
HOOK_TIMEOUT_S = 30  # agy's hook timeout is in seconds; pre_tool's watchdog denies well before it
HOOK_KEY = "scout"  # the one top-level key of agy's hooks.json that Scout writes; the owner's other hooks stay
CONFIG_REL = Path(".gemini") / "config" / "hooks.json"
MARK = "[scout:pre-tool]"

# Hook-side name → (kind, Claude Code's name).
TOOL_CLASSES: Mapping[str, tuple[ToolKind, str]] = {
    "run_command": ("shell", "Bash"),
    "read_file": ("read", "Read"),
    "write_file": ("write", "Write"),
    "edit_file": ("edit", "Edit"),
    "search_web": ("web", "WebSearch"),
    "invoke_subagent": ("agent", "Agent"),
    "define_subagent": ("agent", "Agent"),
    "manage_subagents": ("agent", "Agent"),
    "run_workflow": ("agent", "Agent"),
    "swarm": ("agent", "Agent"),
}
# Every argument agy 1.5 declares for each classed tool (tests/fixtures/agy/declared-tools.json; a test pins this
# equal). The translation reads only some of them, so a call with any other argument is ``unknown`` (denied in a
# run): an argument an agy upgrade adds (a ``Cwd``, a second path, a list of edits) would otherwise go unjudged
# while the call was auto-approved (review of #899). Names match exactly, case included.
KNOWN_ARGS: Mapping[str, frozenset[str]] = {
    "run_command": frozenset(
        {"CommandLine", "IsDaemon", "NotificationTimeoutSeconds", "WaitMsBeforeAsync", "toolSummary"}
    ),
    "read_file": frozenset({"Path", "StartLine", "EndLine", "ByteOffset"}),
    # ArtifactMetadata describes the same Path (agy refuses it for a path outside its artifact folder, the run
    # home's ~/.gemini/antigravity-cli/brain/<conversation>/). A run can't write there anyway: the write gate
    # protects all of ~/.gemini, so agy artifacts stay out of runs on purpose (plan 2E.2, review of #899 N3).
    "write_file": frozenset({"Path", "Content", "Append", "Overwrite", "ArtifactMetadata"}),
    "edit_file": frozenset({"Path", "Target", "Replacement", "Edits", "ArtifactMetadata"}),
    "search_web": frozenset({"query", "domain"}),
    "invoke_subagent": frozenset({"Model", "Prompt", "Role", "TypeName", "Workspace"}),
    "define_subagent": frozenset(
        {"Description", "EnableMCPTools", "EnableSubagentTools", "EnableWriteTools", "Name", "SystemPrompt"}
    ),
    "manage_subagents": frozenset({"Action", "ConversationIds"}),
    "run_workflow": frozenset({"Args", "Cwd", "Description", "Script", "ScriptPath", "WaitMsBeforeAsync"}),
    "swarm": frozenset({"action", "all", "brief", "fork", "model", "n", "name", "tasks", "title", "workspace"}),
}
# Declared arguments a scheduled run may not use (the owner's session may; review of #899):
# - ``ArtifactMetadata``: runs never make agy artifacts (plan 2E.2), and nothing judges what the object holds.
# - ``IsDaemon`` set: a daemon outlives the call, so it would get round the rule that a run's commands stay in the
#   foreground (``sleep 600 &`` is denied; ``IsDaemon: true`` would not be). ``false`` is the foreground default.
RUN_ONLY_DENY: Mapping[str, frozenset[str]] = {
    "write_file": frozenset({"ArtifactMetadata"}),
    "edit_file": frozenset({"ArtifactMetadata"}),
    "run_command": frozenset({"IsDaemon"}),
}


@dataclass(frozen=True)
class AgyGatePayload(GatePayload):
    """A :class:`GatePayload` that also names the declared arguments :data:`RUN_ONLY_DENY` keeps out of runs."""

    run_only: tuple[str, ...] = ()


def _printable(name: str) -> str:
    """An argument name as a deny reason shows it: printable characters only, at most 40 (the model chose it)."""
    return "".join(c for c in name if c.isprintable())[:40] or "?"


def _load(raw: bytes) -> tuple[dict[str, Any], str, dict[str, Any]]:
    """The payload, the tool's name and its args, or ValueError: a hook that can't read its input denies."""
    try:
        payload = json.loads(raw.decode("utf-8"))
    except (UnicodeDecodeError, ValueError) as exc:
        raise ValueError(f"the hook payload isn't JSON ({type(exc).__name__})") from None
    if not isinstance(payload, dict):
        raise ValueError("the hook payload isn't an object")
    seen = payload.get("hookEventName")
    if seen is not None and seen != EVENT:
        raise ValueError(f"a {seen!r} payload reached the {EVENT} gate")
    call = payload.get("toolCall")
    if not isinstance(call, dict):
        raise ValueError("the hook payload has no toolCall")
    name = call.get("name")
    if not isinstance(name, str) or not name:
        raise ValueError("the hook payload's toolCall has no name")
    args = call.get("args")
    if args is None:
        args = {}
    if not isinstance(args, dict):
        raise ValueError("the hook payload's toolCall args aren't an object")
    return payload, name, args


def cwd_of(payload: Mapping[str, Any]) -> Path:
    """``cwd``, else the first workspace path; never the hook process's own (it runs in agy's config folder)."""
    cwd = payload.get("cwd")
    if not cwd:
        spaces = payload.get("workspacePaths")
        cwd = spaces[0] if isinstance(spaces, list) and spaces else None
    if not isinstance(cwd, str) or not os.path.isabs(cwd):
        raise ValueError("the hook payload has no absolute cwd or workspace path")
    return Path(cwd)


def to_gate_payload(raw: bytes) -> GatePayload:
    """agy's PreToolUse payload as Scout's, or ValueError (which the entry turns into a deny)."""
    payload, name, args = _load(raw)
    cwd = cwd_of(payload)
    sid = payload.get("conversationId")

    def call(tool: str, tool_input: Mapping[str, Any]) -> dict[str, Any]:
        return gate_io.claude(tool, tool_input, cwd, sid)

    def path() -> str:
        return gate_io.absolute(gate_io.text(args.get("Path"), "Path"), cwd)

    def string(key: str) -> str:
        """A text argument, possibly empty; anything but a string is a ValueError (the entry denies)."""
        value = args.get(key, "")
        if not isinstance(value, str):
            raise ValueError(f"{name}'s {key} isn't text")
        return value

    kind, claude_name = TOOL_CLASSES.get(name, ("unknown", name))
    # Not for agent tools: every one is denied in a run whatever it's given, and its args go to the gates whole.
    extra = sorted(set(args) - KNOWN_ARGS[name]) if kind not in ("agent", "unknown") else []
    if extra:
        shown = ", ".join(_printable(e) for e in extra[:3]) + (", …" if len(extra) > 3 else "")
        return gate_io.gate_payload("unknown", f"{name} (with {shown})", [call(name, args)], cwd)
    run_only = tuple(sorted(k for k in RUN_ONLY_DENY.get(name, ()) if k in args and _used(k, args[k])))
    if name == "run_command":
        # Not gate_io.command_text: that also takes argv words, which agy never sends (a join could misquote them).
        calls = [call("Bash", {"command": gate_io.text(args.get("CommandLine"), "command")})]
    elif name == "read_file":
        calls = [call("Read", {"file_path": path()})]
    elif name == "write_file":
        calls = [call("Write", {"file_path": path(), "content": string("Content")})]
    elif name == "edit_file":
        has_single = "Target" in args and "Replacement" in args
        raw_edits = args.get("Edits")
        if raw_edits is not None and not (raw_edits == [] and has_single):
            if args.get("Target") is not None or args.get("Replacement") is not None:
                raise ValueError("edit_file cannot mix Edits with Target or Replacement")
            if not isinstance(raw_edits, list) or not raw_edits:
                raise ValueError("edit_file's Edits must be a non-empty list")
            edits: list[dict[str, Any]] = []
            for item in raw_edits:
                if not isinstance(item, dict) or set(item) != {"Target", "Replacement"}:
                    raise ValueError("edit_file's Edits items must have exactly Target and Replacement")
                old, new = item["Target"], item["Replacement"]
                if not isinstance(old, str) or not old or not isinstance(new, str):
                    raise ValueError("edit_file's Edits Target must be non-empty text and Replacement must be text")
                edits.append({"old_string": old, "new_string": new, "replace_all": True})
            calls = [call("MultiEdit", {"file_path": path(), "edits": edits})]
        else:
            edit = {
                "file_path": path(),
                "old_string": string("Target"),
                "new_string": string("Replacement"),
                "replace_all": True,
            }
            calls = [call("Edit", edit)]
    elif name == "search_web":
        calls = [call("WebSearch", {"query": string("query")})]
    else:
        calls = [call(claude_name, args)]
    gp = gate_io.gate_payload(kind, name, calls, cwd)
    return AgyGatePayload(gp.tool_kind, gp.tool_name, gp.claude_payload, gp.cwd, gp.extra_payloads, run_only)


def _used(key: str, value: object) -> bool:
    """Whether a :data:`RUN_ONLY_DENY` argument asks for what it names: ``IsDaemon`` only when not false or null."""
    if key == "IsDaemon":
        return value is not None and value is not False
    return True


def extra_deny(gp: GatePayload, *, scheduled: bool, env: Mapping[str, str]) -> str | None:
    """A run's call carrying an argument of :data:`RUN_ONLY_DENY`: the deny reason, else None."""
    del env
    if not scheduled or not isinstance(gp, AgyGatePayload) or not gp.run_only:
        return None
    return (
        f"{MARK} A scheduled run on Antigravity CLI can't call {gp.tool_name} with {', '.join(gp.run_only)}: "
        "a run's commands stay in the foreground, and it makes no artifacts. Call it without that argument."
    )


# -- the reply and the generated config ------------------------------------------------------------------------


def deny_json(reason: str) -> str:
    return json.dumps({"decision": "deny", "reason": reason})


def reply(deny_reason: str | None, *, scheduled: bool) -> HookReply:
    """Always one decision, exit 0: empty output defers to agy's own rules, which never run Scout's (findings §1.4)."""
    if deny_reason is not None:
        return HookReply(deny_json(deny_reason) + "\n", 0)
    return HookReply(json.dumps({"decision": "auto_approve" if scheduled else "allow"}) + "\n", 0)


FALLBACK_REASON = f"{MARK} Scout's gate couldn't start, so this call is blocked."


def hook_command(scoutctl: Path) -> str:
    entry = f"{shlex.quote(str(scoutctl))} hook pre-tool --agent-runtime antigravity"
    return gate_io.deny_fallback_command(entry, deny_json(FALLBACK_REASON))


def hook_block(scoutctl: Path) -> dict[str, Any]:
    """Scout's value in agy's ``hooks.json``: every tool (an empty matcher), Scout's entry, a 30 s timeout."""
    hook = {"type": "command", "command": hook_command(scoutctl), "timeout": HOOK_TIMEOUT_S}
    return {"enabled": True, EVENT: [{"matcher": "", "hooks": [hook]}]}


def gate_config(ctx: GateContext) -> list[GeneratedFile]:
    """``~/.gemini/config/hooks.json`` holding Scout's key only; ``install`` (2C.4) merges it, keeping other keys."""
    content = json.dumps({HOOK_KEY: hook_block(ctx.scoutctl)}, indent=2) + "\n"
    return [GeneratedFile(path=ctx.home / CONFIG_REL, marker=HOOK_KEY, content=content)]
