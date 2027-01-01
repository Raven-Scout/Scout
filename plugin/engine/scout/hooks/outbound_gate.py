"""PreToolUse hook — private content never leaves through a Slack or connector write tool.

``kb check-outbound`` (#453) is what keeps a private note's text, title or link
off shared surfaces, but before this gate a run had to remember to call it on a
draft file before every Slack send (one of 24 eval runs sent without it; hard-rule
audit 2026-10, row 2b). This gate runs the same matcher
(:func:`scout.kb.outbound.check_outbound`) on the tool call's own input, so the
check can't be skipped:

  - **Which tools**: every MCP tool except one whose name says it only reads
    (:func:`is_clear_read`: its first word is get, list, search, read …, in any
    spelling, and no other word writes). A tool with any other name is checked,
    known or not; being checked only means its input is looked at. A Slack
    tool is checked as surface ``slack``, any other as ``connector_write``.
    Both are shared in the default policy. Every string in the input is
    checked, field by field. Queries (``connector_query``) are not gated here.
  - **Scheduled runs fail closed** (#504 option B, with #517's rule:
    ``SCOUT_MODE`` set, or a reader other than exactly ``owner``): a hit
    denies the call with the field and line numbers only, records the block in
    ``.scout-logs/kb-reads.jsonl`` and a ``privacy.outbound_blocked`` event;
    a payload or vault that can't be checked denies too, and so does a check
    that runs past :data:`DEADLINE_S` (Claude Code lets a timed-out hook's call
    through, so the gate can't leave that to hooks.json's timeout).
  - **The owner's interactive sessions get a warning, not a block**: a hit
    shows a warning to the owner and to the session and lets the call go on
    (normal permission prompts still apply), with an audit row
    (``event: privacy.outbound_warned``). Tools that only act inside the desktop
    app or draw on this screen (:data:`ON_THIS_SCREEN`) are left out.

Every connector write a scheduled run tries is also noted, without its text, in
``.scout-logs/outbound-writes.jsonl`` (:mod:`scout.outbound_log`): where it was
going and whether a block on writing to other people would have stopped it. The
note never changes the decision. ``scoutctl protection writes`` reads it.

Telegram groups are checked at the source (``notify telegram`` refuses a shared
chat with private content), not here. hooks.json finds the vault in the shell
the way the restrict_tools gate does: a session in no vault that isn't a run
never starts Python.
"""

from __future__ import annotations

import json
import os
import re
import sys
import threading
from collections.abc import Iterator, Mapping
from pathlib import Path
from typing import IO, Any

from scout import error_log, paths

GATE = "outbound-gate"
MARK = f"[scout:{GATE}]"
DEADLINE_S = 10.0  # hooks.json gives the hook 15 s; a timed-out hook lets the call through

# Which names are reads: ``is_clear_read`` says how the four patterns are used. hooks/prefilter.sh's
# ``outbound_patterns`` builds the same four, character for character, and skips a clear read before Python starts;
# its comment says what each is for.
_SERVER = r"^mcp__([a-z0-9-]|_[a-z0-9-])+__"
_SERVICE = "slack|gmail|gcal|google|calendar|linear|github|gh|drive|notion|jira|confluence"
_MORE_SERVICES = "asana|hubspot|clickup"
_VERB = "get|list|search|read|find|fetch|query|lookup|view|describe|count"
_MORE_VERBS = "retrieve|aggregate|browse"
_WRITES = "create|add|delete|remove|send|save|edit|write|insert|append|upsert|replace|modify|destroy|publish|mark"
_AFTER_AND = (
    "update|set|post|reply|comment|share|upload|schedule|merge|close|reopen|archive|forward|move|apply|run"
    "|label|assign|invite|notify|trash|submit|respond|pin"
)
_AFTER_NOUN = "update|set|move|rename|reset|clear|execute"
_HINTS = (
    "send|create|update|save|post|add|delete|remove|schedule|comment|reply|draft|upload"
    "|edit|merge|close|reopen|set|archive|review|forward|complete|write|publish|share|invite"
)
CLEAR_READ = (
    rf"{_SERVER}_?((({_SERVICE}|{_MORE_SERVICES})[_-])*({_VERB}|{_MORE_VERBS})([_-][a-z0-9]+)*|related|links|info)$"
)
DOUBT = (
    rf"{_SERVER}(.*[_-])?(({_WRITES})|({_VERB}|{_MORE_VERBS})[_-](and|or|then)|(and|or|then)[_-]({_AFTER_AND})"
    rf"|(list|view|query|search|count)[_-]({_AFTER_NOUN})"
    rf"|({_MORE_VERBS})[_-](.*[_-])?({_HINTS}|{_AFTER_AND}))([_-]|$)"
)
PLAIN = rf"{_SERVER}(({_SERVICE})_)?({_VERB})(_|$)"
HINT = rf"{_SERVER}.*[_-]({_HINTS})"
_CLEAR_READ, _DOUBT, _PLAIN, _HINT = (re.compile(p) for p in (CLEAR_READ, DOUBT, PLAIN, HINT))

# Servers whose tools only act inside the desktop app or draw on this screen, by exact name. The owner isn't warned
# about them; a run's call is checked like any other. A server that can type into a website, start or message a
# session, or run a command doesn't belong here.
ON_THIS_SCREEN = frozenset({"ccd_sidebar", "ccd_turn", "ccd_view", "ccd_window", "visualize"})


def is_clear_read(tool_name: str) -> bool:
    """Whether an MCP tool's name says that it only reads, however it is spelled (``list_issues``, ``ListIssues``,
    ``list-issues``). A name nobody has seen is not a clear read, so its input is checked."""
    name = tool_name.lower()
    if not tool_name.isascii() or (_HINT.search(name) and not _PLAIN.search(name)):
        return False
    words = re.sub(r"([a-z0-9])([A-Z])", r"\1_\2", tool_name)
    words = re.sub(r"([A-Z])([A-Z][a-z])", r"\1_\2", words).lower()
    return bool(_CLEAR_READ.fullmatch(words)) and not _DOUBT.search(words)


def stays_on_this_screen(tool_name: str) -> bool:
    """Whether a tool's server is one of :data:`ON_THIS_SCREEN`, exactly. ``__`` separates server and tool, so a name
    that could be cut in more than one place names no server for certain, and isn't one of them."""
    parts = tool_name.split("__")
    return len(parts) == 3 and parts[1] in ON_THIS_SCREEN and not parts[2].startswith("_")


def surface_for(tool_name: str) -> str | None:
    """The shared surface an MCP tool may write to (``slack`` or ``connector_write``), or None for a read."""
    parts = tool_name.split("__", 2)
    if len(parts) < 3 or parts[0] != "mcp" or not parts[2] or is_clear_read(tool_name):
        return None
    return "slack" if "slack" in tool_name.casefold() else "connector_write"


def _strings(value: Any, field: str = "") -> Iterator[tuple[str, str]]:
    """``(field, text)`` for every string in a tool input; nested fields are dotted (``blocks.0.text``)."""
    if isinstance(value, str):
        yield field or "input", value
    elif isinstance(value, Mapping):
        for key, inner in value.items():
            yield from _strings(inner, f"{field}.{key}" if field else str(key))
    elif isinstance(value, list):
        for i, inner in enumerate(value):
            yield from _strings(inner, f"{field}.{i}" if field else str(i))


def flagged_fields(vault: Path, tool_input: Mapping[str, Any], surface: str) -> dict[str, list[int]]:
    """Field → line numbers that name a private note. Never the matched text."""
    from scout.kb import outbound

    # Once for the call, not once per field: building the terms walks the vault (about a second on
    # a mature one), so a call with eleven strings used to run past DEADLINE_S.
    terms = outbound.outbound_terms(vault, surface)
    out: dict[str, list[int]] = {}
    if terms is None:
        return out
    for field, text in _strings(tool_input):
        lines = outbound.find_mentions(text, terms, allow_markers=False)
        if lines:
            out[field] = lines
    return out


def _where(found: Mapping[str, list[int]]) -> str:
    return "; ".join(
        f"`{field}` line{'s' if len(lines) > 1 else ''} {', '.join(map(str, lines))}" for field, lines in found.items()
    )


def session_vault(payload: Mapping[str, Any]) -> Path | None:
    """SCOUT_DATA_DIR, else the vault containing the session's cwd (the payload's, else ours), else None."""
    env = os.environ.get("SCOUT_DATA_DIR")
    if env:
        vault = paths.resolve_path(env)
        return vault if (vault / paths.VAULT_MARKER).is_file() else None
    cwd = payload.get("cwd")
    return paths.vault_containing(cwd if isinstance(cwd, str) and cwd else os.getcwd())


def _record(
    vault: Path, *, reader: str, tool: str, surface: str, found: Mapping[str, list[int]], blocked: bool
) -> None:
    """The audit row (no content) and, for a block, the run-health event. Never raises."""
    from scout.kb.read_log import log_event

    try:
        log_event(
            vault,
            reader=reader,
            command=f"hook {GATE}",
            surface=surface,
            args=[surface, tool],
            returned=0,
            denied=0,
            private_paths=0,
            blocked=blocked,
            event=None if blocked else "privacy.outbound_warned",
        )
        if blocked:
            from scout.events import append_event

            append_event(
                paths.logs_dir(vault),
                kind="privacy.outbound_blocked",
                source=f"hook:{GATE}",
                payload={"surface": surface, "tool": tool, "fields": dict(found)},
            )
    except Exception:  # noqa: BLE001 - the decision stands without its record
        error_log.record("hook:outbound-gate:record", vault=vault)


def _deny(reason: str) -> dict[str, Any]:
    return {
        "hookSpecificOutput": {
            "hookEventName": "PreToolUse",
            "permissionDecision": "deny",
            "permissionDecisionReason": reason,
        }
    }


def _warn(text: str) -> dict[str, Any]:
    """Shown to the owner and to the session; the call goes on through the normal permission flow."""
    return {
        "systemMessage": text,
        "hookSpecificOutput": {"hookEventName": "PreToolUse", "additionalContext": text},
    }


def _blocked_reason(tool: str, surface: str, found: Mapping[str, list[int]]) -> str:
    return (
        f"{MARK} Not sent: {_where(found)} of this {tool} call name a private note, and {surface} is a shared "
        "surface. Move those lines to the daily file or the owner's Telegram chat, or rephrase them without "
        "private names, titles or links, then send again; if it still fails, send only the lines that pass plus "
        '"Some items are in your daily file." Never drop the wrap.'
    )


def decide(payload: Mapping[str, Any], *, scheduled: bool, reader: str) -> dict[str, Any] | None:
    """The hook's output for one payload, or None to let the call through."""
    tool = payload.get("tool_name")
    surface = surface_for(tool) if isinstance(tool, str) else "unknown"
    if surface is None:
        return None  # a clear read, or not an MCP tool: nothing leaves through it
    if not scheduled and isinstance(tool, str) and stays_on_this_screen(tool):
        return None  # the owner's own app or screen: nothing leaves through it
    try:
        tool_input = payload.get("tool_input")
        if not isinstance(tool, str) or not isinstance(tool_input, Mapping):
            raise ValueError("not a tool-call payload")
        vault = session_vault(payload)
        if vault is None:
            if not scheduled:
                return None  # the owner, in no vault: no private notes to check against
            raise LookupError("no Scout vault to check against")
        found = flagged_fields(vault, tool_input, surface)
    except Exception as exc:  # noqa: BLE001 — a run fails closed, the owner is warned
        error_log.record("hook:outbound-gate", exc)
        why = f"Scout's outbound privacy check could not run ({type(exc).__name__})"
        if scheduled:
            return _deny(
                f"{MARK} {why}, so this call is blocked in a scheduled run. Put the content in the daily "
                "file or the owner's Telegram chat instead, and say so in the run notes."
            )
        return _warn(f"{MARK} Warning: {why}; this call was not checked for private content.")
    if not found:
        return None
    _record(vault, reader=reader, tool=tool, surface=surface, found=found, blocked=scheduled)
    if scheduled:
        return _deny(_blocked_reason(tool, surface, found))
    return _warn(
        f"{MARK} Privacy warning: {_where(found)} of this {tool} call name a private note, and {surface} is a "
        "shared surface. It is not blocked because this is the owner's own session; check the text before it goes."
    )


def run(*, stdin: IO[str] | None = None, env: Mapping[str, str] | None = None) -> dict[str, Any] | None:
    """Read one PreToolUse payload; return the hook output, or None to let the call through."""
    from scout.kb.reader import is_scheduled, resolve_reader

    env = os.environ if env is None else env
    scheduled = is_scheduled(env)
    src = stdin if stdin is not None else sys.stdin
    try:
        payload = json.load(src)
    except Exception:  # noqa: BLE001
        error_log.record("hook:outbound-gate:payload")
        payload = None
    if not isinstance(payload, dict):
        payload = {}
    decision = decide(payload, scheduled=scheduled, reader=resolve_reader(None, env))
    if scheduled:
        _log_write(payload, decision, env)
    return decision


def _log_write(payload: Mapping[str, Any], decision: Mapping[str, Any] | None, env: Mapping[str, str]) -> None:
    """Note a run's connector write in :mod:`scout.outbound_log`. Never raises, never changes the decision."""
    try:
        tool, tool_input = payload.get("tool_name"), payload.get("tool_input")
        if not isinstance(tool, str) or not isinstance(tool_input, Mapping) or surface_for(tool) is None:
            return
        vault = session_vault(payload)
        if vault is None:
            return
        from scout import outbound_log

        # Any refusal: the call named a private note, or couldn't be checked for one.
        refused = decision is not None
        outbound_log.record(vault, tool=tool, tool_input=tool_input, env=env, refused=refused, private=refused)
    except Exception as exc:  # noqa: BLE001 - the decision stands without its record
        error_log.record("hook:outbound-gate:log", exc)


def _out_of_time(scheduled: bool) -> dict[str, Any]:
    why = f"Scout's outbound privacy check ran out of time ({DEADLINE_S:.0f} s)"
    if scheduled:
        return _deny(
            f"{MARK} {why}, so this call is blocked in a scheduled run. Put the content in the daily "
            "file or the owner's Telegram chat instead, and say so in the run notes."
        )
    return _warn(f"{MARK} Warning: {why}; this call was not checked for private content.")


def main(*, deadline_s: float | None = None) -> int:
    """CLI entry point: scoutctl hook outbound-gate.

    Claude Code lets a call through when a PreToolUse hook times out, and drops
    the hook's output (hooks reference, "Timeouts"). So the gate keeps its own
    deadline, inside hooks.json's 15 s: past it, a run is denied and the owner
    warned, exactly as when the check can't run.
    """
    from scout.kb.reader import is_scheduled

    lock = threading.Lock()

    def expire() -> None:
        if lock.acquire(blocking=False):
            print(json.dumps(_out_of_time(is_scheduled(os.environ))), flush=True)
            os._exit(0)

    timer = threading.Timer(DEADLINE_S if deadline_s is None else deadline_s, expire)
    timer.daemon = True
    timer.start()
    decision = run()
    lock.acquire()  # held by expire() only on its way to exiting
    timer.cancel()
    if decision is not None:
        print(json.dumps(decision))
    return 0
