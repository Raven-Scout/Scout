"""Scout's own checks run before a briefing goes out, whatever the run's instructions say.

``scoutctl action-items precommit`` finds what a briefing got wrong, but only the instructions asked a run to use
it. This module runs it from code at the moments a briefing or consolidation can't avoid:

- **The Telegram wrap**: inside ``scoutctl notify telegram``, so on every agent runtime.
- **The Slack wrap**: before the send tool's call (the ``briefing-gate`` hook on Claude Code, the pre-tool hook on
  the other runtimes).
- **The end of the session**: Claude Code's Stop hook. Catches a run that sends no message, or edits the list later.
- **After the session**: the runner's ``scoutctl briefing-gate finish``, which sends a message that was held and
  never sent again.

**A failed check never costs the owner the briefing.** A message is held at most :data:`MAX_TRIES` times for the run
to fix what fails. After that it goes out and says so (:func:`owner_line`): Scout adds the line to a Telegram message
itself; a Slack message is another tool's, so it is held once more for the run to add the line, and then goes
whatever it says. Anything that stops the checks from running (a crash, a timeout, no state file) lets the message
go: this is a quality check, not a privacy gate, so unlike ``outbound-gate`` it fails open.

The state is one file per run in ``.scout-cache/briefing-gate/``. It holds the text of a held message, so it is
readable by the owner only, and ``finish`` deletes it.

Imported by the hooks: nothing here may import typer or ``scout.cli`` at any point
(``tests/unit/test_hooks_entry.py``), so the checks run in their own process, which also bounds their time.
"""

from __future__ import annotations

import contextlib
import fcntl
import hashlib
import json
import re
import subprocess
import time
from collections.abc import Callable, Iterator, Mapping
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from scout import error_log, paths, run_id, safe_write
from scout._spawn import python_module_argv

MAX_TRIES = 2
MARK = "[scout:briefing-gate]"
TELEGRAM, SLACK, END = "telegram", "slack", "end"
EXIT_HELD = 8  # `scoutctl notify telegram`: held for the run to fix today's list

HOOK_TIMEOUT_S = 9.0  # hooks.json gives the hook 15 s, the other runtimes' pre-tool watchdog 20 s
CLI_TIMEOUT_S = 30.0
_LOCK_WAIT_S = 2.0
_MAX_FINDINGS = 6000  # characters of findings in one hold: a hook's text is capped at 10,000
_STATE_DIR = "briefing-gate"
_STATE_KEEP_S = 7 * 86400

_MODE = re.compile(r"[a-z0-9-]*(briefing|consolidation)")
_SENDS = re.compile(r"(^|_)((send|post|schedule)(_|$)|add_message)")
# What a Slack message must hold to count as saying it: the fixed start of owner_line, in any apostrophe or markup.
_SAYS_SO = re.compile(r"own\W+checks\W+still\W+find", re.IGNORECASE)

# Each check in the owner's words. Never a task's title: the line goes to Slack too, a shared surface.
_PLAIN = {
    "file": "there is no list for today",
    "tags": "tasks without an id",
    "checked-rows": "finished tasks in the wrong place",
    "layout": "sections out of order",
    "parents": "grouped tasks that don't add up",
    "continuity": "tasks from the last list that are missing",
    "closures": "tasks marked finished without a reason",
    "carried-lines": "details lost from older tasks",
    "dismissed": "tasks you dismissed that came back",
    "review-requests": "review requests left out",
    "tier-ceiling": "tasks ranked too low for their date",
    "demotion": "overdue tasks in the wrong place",
    "titles": "unclear task titles",
    "linear-delta": "Linear changes left out",
    "red-polls": "urgent Slack channels not checked",
}


@dataclass(frozen=True)
class Checks:
    """One run of precommit: the names of the checks that failed, and its text for the run to act on."""

    failed: tuple[str, ...] = ()
    findings: str = ""
    could_not_run: str | None = None


@dataclass(frozen=True)
class Decision:
    """``hold``: why the message (or the end of the session) waits, for the run. ``line``: what the owner is told."""

    hold: str | None = None
    line: str | None = None


Runner = Callable[[Path, float], Checks]


def applies(env: Mapping[str, str]) -> bool:
    """A scheduled briefing or consolidation, by ``SCOUT_MODE``. Every other session, the owner's too, is left alone."""
    return _MODE.fullmatch(env.get("SCOUT_MODE", "")) is not None


def is_slack_send(tool_name: str) -> bool:
    """An MCP tool that puts a message in Slack now or later. A draft, a reaction or a canvas is not one."""
    parts = tool_name.split("__")
    tool = re.sub(r"([a-z0-9])([A-Z])", r"\1_\2", parts[-1]).lower().replace("-", "_")
    return (
        len(parts) >= 3
        and parts[0] == "mcp"
        and "slack" in tool_name.lower()
        and re.search(r"draft|reaction|canvas", tool) is None
        and _SENDS.search(tool) is not None
    )


def owner_line(failed: tuple[str, ...]) -> str:
    """The one line the owner reads when the list goes out with failing checks. No titles, no names, no counts."""
    what = "; ".join(_PLAIN.get(name, name) for name in failed)
    return f"Scout's own checks still find problems in today's list: {what}."


# ----- the checks -------------------------------------------------------------


def run_checks(vault: Path, timeout: float) -> Checks:
    """``action-items precommit`` on today's list, in its own process. Never raises."""
    argv = python_module_argv("scout.cli", "action-items", "precommit", "--json", "--data-dir", str(vault))
    try:
        done = subprocess.run(argv, capture_output=True, text=True, timeout=timeout, check=False)
        checks = json.loads(done.stdout)["checks"]
        failing = [c for c in checks if c["status"] == "fail"]
        if any("no action-items file for" in c["output"] for c in checks):
            text = "There is no action-items file for today. Write it, commit it, then go on."
            return Checks(failed=("file",), findings=text)
        findings = "\n".join(str(c["output"]).rstrip() for c in failing)
        return Checks(failed=tuple(str(c["name"]) for c in failing), findings=findings[:_MAX_FINDINGS])
    except subprocess.TimeoutExpired:
        return Checks(could_not_run=f"they took over {timeout:.0f} seconds")
    except Exception as exc:  # noqa: BLE001 - checks that can't run never hold a message
        error_log.record("briefing-gate:checks", exc, vault=vault)
        return Checks(could_not_run=type(exc).__name__)


def _fingerprint(vault: Path) -> str:
    """Today's list and the backlog as they are now, so a run that changed nothing is told apart from one that did."""
    digest = hashlib.sha256()
    folder = paths.action_items_dir(vault)
    daily = sorted(folder.glob("action-items-????-??-??.md"))[-1:]
    for path in (*daily, folder / "backlog.md"):
        with contextlib.suppress(OSError):
            digest.update(path.name.encode() + b"\0" + path.read_bytes())
    return digest.hexdigest()


# ----- the run's state --------------------------------------------------------


def _state_path(vault: Path, env: Mapping[str, str]) -> Path:
    key = run_id.current(env) or f"no-id-{time.strftime('%Y-%m-%d')}-{env.get('SCOUT_MODE', '')}"
    return paths.cache_dir(vault) / _STATE_DIR / f"{key}.json"


def _load(path: Path) -> dict[str, Any]:
    empty: dict[str, Any] = {"tries": [], "asked": [], "held": {}, "sent": [], "told": False}
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return empty
    if not isinstance(data, dict) or any(not isinstance(data.get(k), type(v)) for k, v in empty.items()):
        return empty
    return data


@contextlib.contextmanager
def _state(path: Path) -> Iterator[dict[str, Any]]:
    """The run's state, locked while it is read and changed: a run may send to Slack and Telegram at once."""
    path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
    with safe_write.open_lock(path.with_suffix(".lock")) as lock:
        give_up = time.monotonic() + _LOCK_WAIT_S
        while True:
            try:
                fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
                break
            except BlockingIOError:
                if time.monotonic() > give_up:
                    raise
                time.sleep(0.05)
        state = _load(path)
        yield state
        safe_write.atomic_write_text(path, json.dumps(state, ensure_ascii=False), mode=0o600)


# ----- the decision -----------------------------------------------------------


def _hold_text(channel: str, checks: Checks, tries: int) -> str:
    what = "This session can't end yet" if channel == END else "This message is held, not lost"
    then = "finish" if channel == END else "send it again"
    left = MAX_TRIES - tries
    after = (
        "Scout will run the checks again."
        if left
        else "This was the last try: next time it goes through even if a check still fails."
    )
    line = f' If you can\'t fix them all, put this line in the message: "{owner_line(checks.failed)}"'
    return (
        f"{MARK} {what}: Scout's own checks fail on today's list (try {tries} of {MAX_TRIES}).\n{checks.findings}\n"
        f"Fix what they name, commit, then {then}. {after}{line if channel == SLACK and not left else ''}"
    )


def decide(
    vault: Path,
    channel: str,
    env: Mapping[str, str],
    *,
    text: str = "",
    message: Mapping[str, Any] | None = None,
    timeout: float = HOOK_TIMEOUT_S,
    checker: Runner | None = None,
) -> Decision:
    """Whether ``channel`` may go on. ``message`` is what ``finish`` needs to send a held one. Never raises."""
    try:
        checks = (checker or run_checks)(vault, timeout)
        with _state(_state_path(vault, env)) as state:
            decision = _judge(state, channel, checks, text, _fingerprint(vault))
            if channel == END:
                return decision
            if decision.hold is not None:
                state["held"][channel] = dict(message or {"text": text})
            else:
                state["held"].pop(channel, None)
                state["sent"].append(channel)
            return decision
    except Exception as exc:  # noqa: BLE001 - fail open: see the module's docstring
        error_log.record("briefing-gate", exc, vault=vault)
        return Decision()


def _judge(state: dict[str, Any], channel: str, checks: Checks, text: str, fingerprint: str) -> Decision:
    if checks.failed:
        tries = state["tries"]
        already_out = channel == END and state["sent"] and len(tries) == MAX_TRIES
        if tries and tries[-1]["list"] == fingerprint and channel not in tries[-1]["channels"] and not already_out:
            # The same list, held a moment ago for another channel: one try, not two. Not for the end of a run whose
            # message went out with the last try spent: nothing is left to wait for.
            tries[-1]["channels"].append(channel)
            return Decision(hold=_hold_text(channel, checks, len(tries)))
        if len(tries) < MAX_TRIES:
            tries.append({"list": fingerprint, "channels": [channel]})
            return Decision(hold=_hold_text(channel, checks, len(tries)))
    line = owner_line(checks.failed) if checks.failed else None
    if channel == END:
        unsent = sorted(state["held"])
        if unsent and END not in state["asked"]:
            state["asked"].append(END)
            names = " and ".join(name.capitalize() for name in unsent)
            extra = f' Put this line in it: "{line}"' if line else ""
            return Decision(hold=f"{MARK} Your {names} message was held and never sent. Send it now.{extra}")
        return Decision(line=line)
    if line is None:
        return Decision()
    if channel == SLACK and not _SAYS_SO.search(text):
        if SLACK not in state["asked"]:
            state["asked"].append(SLACK)
            return Decision(hold=f'{MARK} Add this line to the message, then send it again: "{line}"')
        return Decision(line=line)
    state["told"] = True
    return Decision(line=line)


# ----- where it is asked ------------------------------------------------------


def _strings(value: Any) -> Iterator[str]:
    if isinstance(value, str):
        yield value
    elif isinstance(value, Mapping):
        for inner in value.values():
            yield from _strings(inner)
    elif isinstance(value, list):
        for inner in value:
            yield from _strings(inner)


def _message_text(tool_input: Mapping[str, Any]) -> str:
    """The message in a Slack tool's input: its text field, else its longest string (a channel id is short)."""
    for key in ("message", "text", "markdown_text", "payload"):
        if isinstance(tool_input.get(key), str):
            return str(tool_input[key])
    return max(_strings(tool_input), key=len, default="")


def slack_hold(payload: Mapping[str, Any], env: Mapping[str, str], *, checker: Runner | None = None) -> str | None:
    """The reason to hold one MCP call, in Claude Code's payload shape, or None. Never raises."""
    try:
        tool, tool_input = payload.get("tool_name"), payload.get("tool_input")
        if not applies(env) or not isinstance(tool, str) or not is_slack_send(tool):
            return None
        fields = tool_input if isinstance(tool_input, Mapping) else {}
        text = "\n".join(_strings(fields))
        message = {"text": _message_text(fields)}
        return decide(_vault(payload), SLACK, env, text=text, message=message, checker=checker).hold
    except Exception as exc:  # noqa: BLE001 - fail open
        error_log.record("briefing-gate:slack", exc)
        return None


def _vault(payload: Mapping[str, Any]) -> Path:
    cwd = payload.get("cwd")
    return paths.data_dir(cwd=Path(cwd) if isinstance(cwd, str) and cwd else None)


def end_hold(payload: Mapping[str, Any], env: Mapping[str, str], *, checker: Runner | None = None) -> str | None:
    """The reason a run's session may not end yet, or None. Never raises."""
    try:
        return decide(_vault(payload), END, env, checker=checker).hold if applies(env) else None
    except Exception as exc:  # noqa: BLE001 - fail open
        error_log.record("briefing-gate:end", exc)
        return None


def telegram(text: str, *, tier: str, parse_mode: str, env: Mapping[str, str], vault: Path | None = None) -> Decision:
    """The Telegram wrap: held, or sent with ``line`` added (:func:`with_line`)."""
    message = {"text": text, "tier": tier, "parse_mode": parse_mode}
    where = vault if vault is not None else paths.data_dir()
    return decide(where, TELEGRAM, env, text=text, message=message, timeout=CLI_TIMEOUT_S)


def with_line(text: str, line: str | None) -> str:
    """``text`` with the owner's line under it, unless it already says so. Safe in Telegram's HTML as it stands."""
    if line is None or _SAYS_SO.search(text):
        return text
    return f"{text.rstrip()}\n\n{line}"


# ----- after the session ------------------------------------------------------


def finish(
    vault: Path,
    env: Mapping[str, str],
    *,
    send_telegram: Callable[[str, str, str], bool],
    notify: Callable[[str, str], bool],
    checker: Runner | None = None,
) -> list[str]:
    """Send what was held and never sent again, and tell the owner what no message told them. Returns log lines.

    A run can end while a message waits: out of budget, over its time, cut off. A held Telegram message goes to
    Telegram. A held Slack message can't go to Slack (only the session has that connector), so it goes to the owner's
    own Telegram chat, or, without one, a desktop notification points to the list.
    """
    if not applies(env):
        return []
    path = _state_path(vault, env)
    _prune(path.parent, keep=path)
    if not path.is_file():
        return []
    state = _load(path)
    path.unlink(missing_ok=True)
    path.with_suffix(".lock").unlink(missing_ok=True)
    checks = (checker or run_checks)(vault, CLI_TIMEOUT_S)
    line = owner_line(checks.failed) if checks.failed else None
    said = [f"briefing checks: {len(state['tries'])} of {MAX_TRIES} tries used, " + _result(checks)]
    held: dict[str, dict[str, Any]] = state["held"]
    told = bool(state["told"])
    if TELEGRAM in held or (SLACK in held and TELEGRAM not in state["sent"]):
        message = held.get(TELEGRAM) or held[SLACK]
        text = with_line(str(message.get("text") or "Scout's briefing is ready."), line)
        if send_telegram(text, str(message.get("tier") or "info"), str(message.get("parse_mode") or "none")):
            said.append("briefing checks: sent the held message to Telegram")
            told = True
        else:
            body = with_line("Its message was not sent. Open today's list in Scout.", line).replace("\n\n", " ")
            told = notify("Scout's briefing is ready", body)
            said.append(f"briefing checks: the held message was NOT sent; desktop notification {_shown(told)}")
            line = None  # said, or there was nowhere to say it
    elif SLACK in held:
        said.append("briefing checks: the held Slack message was not sent; the Telegram one was")
    if line is not None and not told:
        said.append(f"briefing checks: no message said so; desktop notification {_shown(notify('Scout', line))}")
    return said


def _result(checks: Checks) -> str:
    if checks.could_not_run:
        return f"could not run at the end ({checks.could_not_run})"
    return "still failing: " + ", ".join(checks.failed) if checks.failed else "all pass"


def _shown(shown: bool) -> str:
    return "shown" if shown else "not available"


def _prune(folder: Path, *, keep: Path) -> None:
    """Drop the state of runs that never reached ``finish`` (a restart): it holds message text."""
    with contextlib.suppress(OSError):
        for path in folder.iterdir():
            if path.stem != keep.stem and time.time() - path.stat().st_mtime > _STATE_KEEP_S:
                path.unlink(missing_ok=True)
