"""Gemini CLI's side of Scout's gates (spec §8.5; Phase 0 findings §2.2, §8.2): its hook payload in, its reply out.

Gemini's ``BeforeTool`` payload has ``tool_name`` and ``tool_input`` in its own names (``run_shell_command``,
``read_file`` …), and ``cwd``. Each classed tool is put in Claude Code's terms, so the gates judge it as they
judge Claude's:

- ``run_shell_command`` is a Bash call, in its ``dir_path`` when it names one.
- ``read_file`` is a Read; ``read_many_files`` is a Glob and a Read for each entry it includes.
- ``write_file`` is a Write, ``replace`` an Edit.
- ``glob`` is a Glob, ``grep_search`` a Grep, and ``list_directory`` a Glob of ``*`` in its folder.
- MCP tools (``mcp_<server>_<tool>``) take their server and tool from the payload's ``mcp_context``: the name
  alone can't be split when a server's name has an ``_``. One without that context denies.
- ``invoke_agent`` starts a further agent (``agent``), and anything not listed is ``unknown``. Both are denied
  in a scheduled run.

Gemini also loads ``.env`` files from the vault, every folder above it and the home folder, and one there can
send the next run elsewhere (findings §8.2). A run can't write them (the sandbox). The run home's own
``.gemini/.env`` may hold the run's key, so it is one of Scout's secrets by path (``hook_paths.AGENT_TOKEN_FILES``):
the read gate judges a glob, a recursive search or a ``read_many_files`` include against it as it does any secret.
:func:`extra_deny`'s check of a spelled ``.env`` in a shell command or a file tool's path is a second line only.

The reply: ``{"decision": "deny", "reason": …}`` with exit 0 blocks. Gemini lets a call through on exit 1, on
empty output, on garbage, a kill or a timeout, so an allow prints ``{}`` (no decision: Gemini's own policy
still applies) and the generated hook command turns any failure to start into the deny.

Stdlib only: ``python -m scout.hooks pre-tool --agent-runtime gemini`` imports this on every tool call.
"""

from __future__ import annotations

import fnmatch
import json
import os
import re
import shlex
from collections.abc import Mapping
from pathlib import Path
from typing import Any

from scout.agent_runtimes import gate_io
from scout.agent_runtimes.base import GateContext, GatePayload, GeneratedFile, HookReply, ToolKind
from scout.agent_runtimes.gemini import HOME_DIR_REL, env_files

EVENT = "BeforeTool"
HOOK_TIMEOUT_MS = 30_000  # gemini's hook timeout is in milliseconds; pre_tool's watchdog denies well before it

# Hook-side name → (kind, Claude Code's name).
TOOL_CLASSES: Mapping[str, tuple[ToolKind, str]] = {
    "run_shell_command": ("shell", "Bash"),
    "read_file": ("read", "Read"),
    "read_many_files": ("read", "Read"),
    "write_file": ("write", "Write"),
    "replace": ("edit", "Edit"),
    "glob": ("glob", "Glob"),
    "grep_search": ("search", "Grep"),
    "list_directory": ("list", "Glob"),
    "google_web_search": ("web", "WebSearch"),
    "web_fetch": ("web", "WebFetch"),
    "invoke_agent": ("agent", "Agent"),
}


def _dir(tool_input: Mapping[str, Any], cwd: Path) -> Path:
    raw = tool_input.get("dir_path")
    if raw is None or raw == "":
        return cwd
    return Path(gate_io.absolute(gate_io.text(raw, "dir_path"), cwd))


def _includes(tool_input: Mapping[str, Any]) -> list[str]:
    raw = tool_input.get("include")
    items = [raw] if isinstance(raw, str) else raw
    if not isinstance(items, list) or not items or not all(isinstance(i, str) and i for i in items):
        raise ValueError("read_many_files call without include paths")
    return items


def _mcp_name(payload: Mapping[str, Any]) -> str:
    ctx = payload.get("mcp_context")
    server = ctx.get("server_name") if isinstance(ctx, dict) else None
    tool = ctx.get("tool_name") if isinstance(ctx, dict) else None
    if not isinstance(server, str) or not server or not isinstance(tool, str) or not tool:
        raise ValueError("an MCP call without its server and tool (mcp_context)")
    return f"mcp__{server}__{tool}"


def to_gate_payload(raw: bytes) -> GatePayload:
    """Gemini's BeforeTool payload as Scout's, or ValueError (which the entry turns into a deny)."""
    payload = gate_io.load(raw, event=EVENT, event_key="hook_event_name")
    name: str = payload["tool_name"]
    ti: dict[str, Any] = payload.get("tool_input") or {}
    cwd = gate_io.cwd_of(payload)
    sid = payload.get("session_id")

    def call(tool: str, tool_input: Mapping[str, Any], where: Path = cwd) -> dict[str, Any]:
        return gate_io.claude(tool, tool_input, where, sid)

    if name.startswith("mcp_") and name not in TOOL_CLASSES:
        return gate_io.gate_payload("mcp", name, [call(_mcp_name(payload), ti)], cwd)
    kind, claude_name = TOOL_CLASSES.get(name, ("unknown", name))
    if name == "run_shell_command":
        calls = [call("Bash", {"command": gate_io.command_text(ti.get("command"))}, _dir(ti, cwd))]
    elif name == "read_file":
        calls = [call("Read", {"file_path": gate_io.absolute(gate_io.text(ti.get("file_path"), "file_path"), cwd)})]
    elif name == "read_many_files":
        calls = []
        for item in _includes(ti):
            calls += [
                call("Glob", {"pattern": item, "path": str(cwd)}),
                call("Read", {"file_path": gate_io.absolute(item, cwd)}),
            ]
    elif name in ("write_file", "replace"):
        path = gate_io.absolute(gate_io.text(ti.get("file_path"), "file_path"), cwd)
        body = {"file_path": path, "content": ti.get("content", "")} if name == "write_file" else {"file_path": path}
        calls = [call(claude_name, body)]
    elif name == "glob":
        calls = [call("Glob", {"pattern": gate_io.text(ti.get("pattern"), "pattern"), "path": str(_dir(ti, cwd))})]
    elif name == "grep_search":
        grep: dict[str, Any] = {"pattern": gate_io.text(ti.get("pattern"), "pattern"), "path": str(_dir(ti, cwd))}
        if isinstance(ti.get("include_pattern"), str) and ti["include_pattern"]:
            grep["glob"] = ti["include_pattern"]
        calls = [call("Grep", grep)]
    elif name == "list_directory":
        calls = [call("Glob", {"pattern": "*", "path": str(_dir(ti, cwd))})]
    else:
        calls = [call(claude_name, ti)]
    return gate_io.gate_payload(kind, name, calls, cwd)


# -- the .env files gemini loads (findings §8.2) ----------------------------------------------------------------

MARK = "[scout:pre-tool]"
_ENV_WORD = re.compile(r"""(?:^|[\s/'"=<>;|&(:])\.env(?=$|[\s'"<>;|&)])""")


def _deny_env() -> str:
    return (
        f"{MARK} A Gemini CLI run can't read or change a .env file: Gemini CLI loads them, and one can point the "
        "next run at another endpoint or hold its key. Nothing in this run needs one; go on without it."
    )


def _watched(gp: GatePayload, env: Mapping[str, str]) -> tuple[Path, ...]:
    homes = [Path(env["HOME"])] if env.get("HOME") else []
    roots = [gp.cwd] + ([Path(env["SCOUT_DATA_DIR"])] if env.get("SCOUT_DATA_DIR") else [])
    out: list[Path] = []
    for root in roots:
        out += env_files(Path(os.path.abspath(root)), homes)
    return tuple(dict.fromkeys(out))


def _norm(raw: str, cwd: Path, env: Mapping[str, str]) -> Path:
    if raw.startswith("~") and env.get("HOME"):
        raw = env["HOME"] + raw[1:]
    return Path(os.path.normpath(raw if os.path.isabs(raw) else cwd / raw))


def extra_deny(gp: GatePayload, *, scheduled: bool, env: Mapping[str, str]) -> str | None:
    """A run's call that reads or writes a ``.env`` gemini loads (§8.2's list): the deny reason, else None."""
    if not scheduled:
        return None
    watched = set(_watched(gp, env))
    for call in gp.claude_payloads:
        tool, ti = call["tool_name"], call["tool_input"]
        cwd = Path(call["cwd"])
        if tool == "Bash":
            command = str(ti.get("command", ""))
            if _ENV_WORD.search(command) or f"{HOME_DIR_REL}/.env" in command:
                return _deny_env()
        elif tool in ("Read", "Write", "Edit"):
            if _norm(str(ti.get("file_path", "")), cwd, env) in watched:
                return _deny_env()
        elif tool in ("Glob", "Grep"):
            root = _norm(str(ti.get("path") or cwd), cwd, env)
            filt = str(ti.get("glob") or ti.get("pattern") or "") if tool == "Glob" else str(ti.get("glob") or "")
            for f in watched:
                if root == f or root in f.parents:
                    rel = f.relative_to(root).as_posix() if root != f else f.name
                    if not filt or fnmatch.fnmatch(rel, filt) or fnmatch.fnmatch(f.name, filt.rsplit("/", 1)[-1]):
                        return _deny_env()
    return None


# -- the reply and the generated config ------------------------------------------------------------------------


def deny_json(reason: str) -> str:
    return json.dumps({"decision": "deny", "reason": reason})


def reply(deny_reason: str | None, *, scheduled: bool) -> HookReply:
    """A deny is ``{"decision": "deny"}`` with exit 0; an allow is ``{}``, so Gemini's own policy still decides."""
    del scheduled
    return HookReply(("{}" if deny_reason is None else deny_json(deny_reason)) + "\n", 0)


FALLBACK_REASON = f"{MARK} Scout's gate couldn't start, so this call is blocked."


def hook_command(scoutctl: Path) -> str:
    entry = f"{shlex.quote(str(scoutctl))} hook pre-tool --agent-runtime gemini"
    return gate_io.deny_fallback_command(entry, deny_json(FALLBACK_REASON))


def hooks_block(scoutctl: Path) -> dict[str, Any]:
    """The ``hooks`` value for gemini's ``settings.json``: every tool, Scout's entry, a 30 s timeout."""
    hook = {"name": "scout", "type": "command", "command": hook_command(scoutctl), "timeout": HOOK_TIMEOUT_MS}
    return {EVENT: [{"matcher": "*", "hooks": [hook]}]}


# The key Scout owns in settings.json. Gemini CLI reads hooks only from ``hooks``, so in a run template (Scout's own
# folder, ``agent-runtime install gemini``) Scout owns that whole key; every other setting (the sign-in's
# ``security.auth``) is the owner's and kept.
HOOK_KEY = "hooks"
# The other settings.json values Scout manages in a run template (#889 review, S3), by their path in the file: hooks
# on (``hooksConfig.enabled: false`` would turn Scout's hook off with the key still in place, so the whole
# ``hooksConfig`` is Scout's), and the telemetry, usage statistics and self-update the gate probe turns off
# (``hook_probe.write_home``; a test pins the two together). ``install`` writes them, every other setting kept, and
# ``install --check`` and the runners' check (``install.gate_drift``) count any other value as drift.
MANAGED_SETTINGS: Mapping[tuple[str, ...], Any] = {
    ("hooksConfig",): {"enabled": True},
    ("telemetry", "enabled"): False,
    ("privacy", "usageStatisticsEnabled"): False,
    ("general", "disableAutoUpdate"): True,
    ("general", "disableUpdateNag"): True,
}


def gate_config(ctx: GateContext) -> list[GeneratedFile]:
    """Scout's ``BeforeTool`` hook in ``<home>/.gemini/settings.json``. ``home`` is a run template's (``install``) or
    the probe's throwaway home, never the owner's own."""
    content = json.dumps({HOOK_KEY: hooks_block(ctx.scoutctl)}, indent=2) + "\n"
    return [GeneratedFile(path=ctx.home / HOME_DIR_REL / "settings.json", marker=HOOK_KEY, content=content)]
