"""Run-health push channels and fan-out (desktop, Telegram, ``notify.command``).

Every push goes to every configured channel, in order, and one failing channel
never stops the others. Results never carry ``str(exception)``: HTTP errors
from the Telegram client can embed the bot token.
"""

from __future__ import annotations

import fcntl
import functools
import json
import os
import subprocess
import sys
import time
from collections.abc import Callable
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import IO, Any

import yaml

from scout import events, health, health_groups, notify_desktop, pause, safe_write
from scout.config_text import read_config_text
from scout.errors import ConfigError
from scout.health import RunHealth
from scout.scripts import notify_telegram
from scout.yaml_safe import load_yaml, load_yaml_key

AUTH_FINDING_ID = "auth.expired"
# Ids the grouping release renamed (old -> new): an old red still reported under a new id hasn't recovered.
_RENAMED = {"engine.push_refused": ("engine.push_credential", "engine.push_failed")}
COMMAND_TIMEOUT_S = 30
STATE_FILE = ".scout-state/health-notify.json"
LOCK_FILE = ".scout-state/health-notify.lock"
REMIND_AFTER = timedelta(hours=24)
# A sign-in failure blocks every run and only a person can fix it, so a missed
# first alert is reminded within hours, not a day, while scheduled runs keep
# failing on it. With no failed run since the last push (signed in again, waiting
# for the next slot) it falls back to REMIND_AFTER. The desktop channel defers to
# the wrapper's own (daily) banner only for this long, so the reminder reaches a
# desktop-only vault too.
AUTH_REMIND_AFTER = timedelta(hours=2)
AUTH_ALERT_WINDOW_S = AUTH_REMIND_AFTER.total_seconds()
# At wake, launchd fires the missed heartbeat and schedule tick together, and the
# tick's completion lands only at its end: a sweep that runs first sees a stalled
# scheduler that isn't. These findings push only once present for GRACE.
GRACE = timedelta(minutes=20)
GRACED_PREFIXES = ("scheduler.stalled", "slot.stale:")
TITLE_SUMMARY_MAX = 60
_PAUSED_TITLE = "Scout: runs paused (Claude usage limit)"
# How much later than the time already pushed a pause must end to be worth another push.
PAUSE_MOVED = timedelta(minutes=30)
LOCK_TIMEOUT_S = 10.0
LOCK_RETRY_S = 0.2

ChannelResult = dict[str, Any]


@dataclass(frozen=True)
class Push:
    finding_id: str  # the first listed notifier key, or "recovered"
    kind: str  # "new" | "reminder" | "recovered" | "info"
    severity: str  # "red" | "green" | "yellow"
    title: str
    body: str
    # Every notifier key this push lists. "recovered" lists none, or the pause when it is that pause's own push.
    finding_ids: tuple[str, ...] = ()


def _result(channel: str, ok: bool, detail: str) -> ChannelResult:
    return {"channel": channel, "ok": ok, "detail": detail}


# ----- desktop ----------------------------------------------------------


def _wrapper_alert_marker(vault: Path) -> Path:
    return vault / ".scout-logs" / ".auth-alert-sent"


def _wrapper_alert_age_s(vault: Path, now: datetime) -> float | None:
    """Seconds since the last desktop auth alert (the wrapper's or ours), if ever."""
    marker = _wrapper_alert_marker(vault)
    try:
        text = marker.read_text(encoding="utf-8").strip()
        stamp = float(text) if text.isdigit() else marker.stat().st_mtime
    except OSError:
        return None
    return now.timestamp() - stamp


def desktop_channel(
    push: Push, *, vault: Path, now: datetime, send: Callable[..., Any] | None = None
) -> ChannelResult | None:
    """Desktop notification; skipped when it is only about auth and a desktop auth
    alert went out in the last AUTH_ALERT_WINDOW_S. A sent auth push stamps the
    wrapper's marker, so the wrapper's daily banner doesn't double it."""
    ids = push.finding_ids or (push.finding_id,)
    if ids == (AUTH_FINDING_ID,):
        age = _wrapper_alert_age_s(vault, now)
        if age is not None and 0 <= age < AUTH_ALERT_WINDOW_S:
            return None
    send = send or notify_desktop.send
    if send(push.title, push.body):
        if AUTH_FINDING_ID in ids:
            try:
                safe_write.atomic_write_text(_wrapper_alert_marker(vault), str(int(now.timestamp())))
            except OSError:
                pass  # best-effort: the wrapper may alert again, as before
        return _result("desktop", True, "sent")
    return _result("desktop", False, "unavailable or failed")


# ----- telegram ---------------------------------------------------------


def telegram_channel(push: Push, *, send: Callable[..., Any] | None = None) -> ChannelResult | None:
    """Telegram push; None when Telegram is not configured."""
    send = send or notify_telegram.send
    tier = "action_required" if push.severity == "red" and push.kind in ("new", "reminder") else "info"
    try:
        send(tier, push.body)  # the body already says it all; the title is for desktop
    except ConfigError:
        return None
    except notify_telegram.DuplicateSendError:
        # The identical push already reached the chat: a recorded no-op.
        return _result("telegram", True, "duplicate")
    except Exception as e:  # noqa: BLE001 - class name only; str(e) may embed the bot token
        return _result("telegram", False, type(e).__name__)
    return _result("telegram", True, "sent")


# ----- notify.command ---------------------------------------------------


def _configured_command(vault: Path) -> str | None:
    try:
        text = read_config_text(vault / "scout-config.yaml")
    except OSError:
        return None
    try:
        data = load_yaml(text)
        notify = data.get("notify") if isinstance(data, dict) else None
    except yaml.YAMLError:
        # A bad value elsewhere must not silence the channel that reports it (config.unreadable).
        try:
            notify = load_yaml_key(text, "notify")
        except yaml.YAMLError:
            return None
    command = notify.get("command") if isinstance(notify, dict) else None
    if isinstance(command, str) and command.strip() and "\ufffd" not in command:  # never run a damaged command
        return command
    return None


def command_channel(push: Push, *, vault: Path, run: Callable[..., Any] | None = None) -> ChannelResult | None:
    """Run the user's ``notify.command`` with the push in SCOUT_NOTIFY_* env vars."""
    command = _configured_command(vault)
    if command is None:
        return None
    run = run or subprocess.run
    env = {
        **os.environ,
        "SCOUT_NOTIFY_TITLE": push.title,
        "SCOUT_NOTIFY_BODY": push.body,
        "SCOUT_NOTIFY_SEVERITY": push.severity,
        "SCOUT_NOTIFY_FINDING": push.finding_id,
    }
    try:
        proc = run(
            ["/bin/sh", "-c", command],
            env=env,
            timeout=COMMAND_TIMEOUT_S,
            stdin=subprocess.DEVNULL,
            capture_output=True,
        )
    except subprocess.TimeoutExpired:
        return _result("command", False, "timeout")
    except OSError:
        return _result("command", False, "oserror")
    return _result("command", proc.returncode == 0, f"exit {proc.returncode}")


# ----- fan-out ----------------------------------------------------------


def fan_out(
    push: Push,
    *,
    vault: Path,
    now: datetime,
    channels: list[Callable[[Push], ChannelResult | None]] | None = None,
) -> list[ChannelResult]:
    """Send ``push`` to every channel in order; skipped channels are dropped."""
    if channels is None:
        channels = [
            functools.partial(desktop_channel, vault=vault, now=now),
            functools.partial(telegram_channel),
            functools.partial(command_channel, vault=vault),
        ]
        names = ["desktop", "telegram", "command"]
    else:
        names = [getattr(c, "__name__", "unknown").removesuffix("_channel") for c in channels]
    results: list[ChannelResult] = []
    for name, channel in zip(names, channels, strict=True):
        try:
            res = channel(push)
        except Exception:  # noqa: BLE001 - one channel must never stop the others
            res = _result(name, False, "error")
        if res is not None:
            results.append(res)
    return results


# ----- state machine ----------------------------------------------------


def load_state(vault: Path) -> dict[str, Any]:
    """The saved notifier state; ``{}`` when missing, corrupt, or not a mapping."""
    try:
        data = json.loads((vault / STATE_FILE).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    return data if isinstance(data, dict) else {}


def save_state(vault: Path, state: dict[str, Any]) -> None:
    """Atomically write the state; a write failure must never break a run."""
    path = vault / STATE_FILE
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        safe_write.atomic_write_text(path, json.dumps(state, indent=2))
    except OSError:
        return


def _parse_stamp(value: object) -> datetime | None:
    if not isinstance(value, str):
        return None
    try:
        stamp = datetime.fromisoformat(value.replace("Z", "+00:00"))
    except ValueError:
        return None
    # Scout writes UTC. A stamp with no zone (a hand-edited state file) can't be compared with one that has it, and
    # that error would silence every push.
    return stamp if stamp.tzinfo else stamp.replace(tzinfo=UTC)


def _elapsed_words(delta: timedelta) -> str:
    days = int(delta.total_seconds() // 86400)
    if days >= 1:
        return f"{days} day{'s' if days != 1 else ''}"
    hours = max(1, int(delta.total_seconds() // 3600))
    return f"{hours} hour{'s' if hours != 1 else ''}"


def _notify_key(finding_id: str) -> str:
    """The state key for a finding: one per lane, so silent<->dark is one outage."""
    for prefix in ("lane.silent:", "lane.dark:"):
        if finding_id.startswith(prefix):
            return "lane:" + finding_id.removeprefix(prefix)
    return finding_id


def _claude_run_failed_since(report: RunHealth, since: datetime) -> bool:
    """A scheduled run on Claude failed after ``since``: fresh evidence, not just a standing finding."""
    return any(
        (last := s.last_outcome) is not None
        and last.outcome == "failed"
        and last.finished_at > since
        and health.signs_in_to_claude(last)
        for s in report.slots
    )


def _remind_after(key: str, report: RunHealth, last_pushed: datetime) -> timedelta:
    if key == AUTH_FINDING_ID and _claude_run_failed_since(report, last_pushed):
        return AUTH_REMIND_AFTER
    return REMIND_AFTER


def _graced(finding_id: str) -> bool:
    return finding_id.startswith(GRACED_PREFIXES)


def _short(summary: str) -> str:
    """``summary`` in at most TITLE_SUMMARY_MAX chars, cut at a word boundary with an ellipsis."""
    if len(summary) <= TITLE_SUMMARY_MAX:
        return summary
    cut = summary[: TITLE_SUMMARY_MAX - 1]
    head, sep, _ = cut.rpartition(" ")
    return (head if sep and head else cut).rstrip(" ,;:") + "…"


def _red_push(listed: list[tuple[str, health.Finding, str | None]], kind: str) -> Push:
    """One push for every listed red: (key, finding, elapsed words when it is a reminder)."""
    if len(listed) == 1:
        _, f, elapsed = listed[0]
        lead = f"Still failing after {elapsed}: " if elapsed else ""
        title = f"Scout: {_short(f.summary)}"
        body = f"{lead}{f.summary}\nFix: {f.fix}"
    else:
        title = f"Scout: {len(listed)} problems need attention"
        body = "\n".join(
            f"• {f'Still failing after {elapsed}: ' if elapsed else ''}{f.summary} — Fix: {f.fix}"
            for _, f, elapsed in listed
        )
    keys = tuple(key for key, _, _ in listed)
    return Push(finding_id=keys[0], kind=kind, severity="red", title=title, body=body, finding_ids=keys)


def plan(report: RunHealth, state: dict[str, Any], *, now: datetime) -> tuple[list[Push], dict[str, Any]]:
    """Decide which pushes the report earns, and the state that remembers them.

    At most one red push per call (every red that is new, being retried, or due a
    reminder, listed together), at most one "recovered", and one "info" for a usage-limit
    pause not pushed yet (:func:`_pause_due`), unless "recovered" already says it. State is
    per notifier key. A graced red (see GRACE) that has not yet been present for GRACE is only
    recorded, and does not count as red for the "recovered" bookkeeping.
    """
    prior = state.get("findings")
    prior = prior if isinstance(prior, dict) else {}
    stamp = health.iso_z(now)
    findings: dict[str, dict[str, Any]] = {}
    listed: list[tuple[str, health.Finding, str | None]] = []
    any_new = False
    announced = "green"
    for f in report.findings:
        key = _notify_key(f.id)
        if key in findings:
            continue
        old = prior.get(key)
        old = old if isinstance(old, dict) else {}
        first_seen = _parse_stamp(old.get("first_seen")) or now
        entry: dict[str, Any] = {"first_seen": health.iso_z(first_seen), "last_pushed": None, "pushes": 0}
        findings[key] = entry
        if f.severity == "yellow" and announced == "green":
            announced = "yellow"
        if key == health.PAUSED_FINDING_ID:
            # Pushed once per pause (below): remember that it was, and which end it named.
            entry["last_pushed"] = old.get("last_pushed") if _parse_stamp(old.get("last_pushed")) else None
            entry["pushes"] = old["pushes"] if isinstance(old.get("pushes"), int) else 0
            entry["until"] = old.get("until") if _parse_stamp(old.get("until")) else None
        if f.severity != "red":
            continue
        last_pushed = _parse_stamp(old.get("last_pushed"))
        count = old.get("pushes") if isinstance(old.get("pushes"), int) else 0
        entry["last_pushed"] = old.get("last_pushed") if last_pushed else None
        entry["pushes"] = count
        if _graced(f.id) and now - first_seen < GRACE:
            continue
        announced = "red"
        if last_pushed is None:
            any_new = True
            listed.append((key, f, None))
        elif now - last_pushed >= _remind_after(key, report, last_pushed):
            listed.append((key, f, _elapsed_words(now - (f.since or first_seen))))
    pushes: list[Push] = []
    if listed:
        listed.sort(key=lambda item: item[0] != AUTH_FINDING_ID)  # stable: report order otherwise
        pushes.append(_red_push(listed, "new" if any_new else "reminder"))
        for key, _, _ in listed:
            findings[key]["last_pushed"] = stamp
            findings[key]["pushes"] += 1
    new_state: dict[str, Any] = {
        "findings": findings,
        "last_overall": announced,
        "groups_version": health_groups.GROUPS_VERSION,
    }
    if "last_recovered" in state:
        new_state["last_recovered"] = state["last_recovered"]
    # The first sweep after a release that moved findings between groups (spec 2026-12-12 §5): a red that is still
    # reported, only no longer red, hasn't recovered, so there is nothing to announce. Only then: after it, a red
    # that drops to yellow is a real partial recovery and says so.
    # A pause is pushed too, but never as a red.
    prior_red = {
        k for k, v in prior.items() if k != health.PAUSED_FINDING_ID and isinstance(v, dict) and v.get("last_pushed")
    }
    present = set(findings) | {old for old, new in _RENAMED.items() if any(n in findings for n in new)}
    regrouped = state.get("groups_version") != health_groups.GROUPS_VERSION
    downgraded = regrouped and bool(prior_red) and prior_red <= present
    pause = next((f for f in report.findings if f.id == health.PAUSED_FINDING_ID), None)
    pause_entry = findings.get(health.PAUSED_FINDING_ID) if pause is not None else None
    pause_due = pause is not None and pause_entry is not None and _pause_due(pause, pause_entry, now=now)
    pause_ids = (health.PAUSED_FINDING_ID,) if pause_due else ()
    if state.get("last_overall") == "red" and announced != "red" and not downgraded:
        warnings = sum(1 for f in report.findings if f.severity == "yellow")
        title, body = "Scout: runs recovered", "Scout runs are healthy again."
        if pause is not None and pause_due:
            # Out of red because the usage limit's reset is now known (#424): not
            # healthy, just waiting. This push is the pause's own.
            title, body = _paused_title(pause), _paused_body(pause)
        elif pause is not None:
            # The pause had its push, and something else was red: neither "healthy again" nor a new pause. A red
            # still in its grace (GRACE) counts as remaining here, so this never says all is well over one.
            others = sum(1 for f in report.findings if f is not pause and f.severity in ("red", "yellow"))
            rest = f"Remaining warnings: {others}" if others else "Nothing else needs attention."
            title, body = "Scout: runs still paused", f"{pause.summary}\n{rest}"
        elif warnings:
            body = f"Scout runs are healthy again; remaining warnings: {warnings}"
        pushes.append(
            Push(
                finding_id="recovered",
                kind="recovered",
                severity=announced,
                title=title,
                body=body,
                finding_ids=pause_ids,
            )
        )
    elif pause is not None and pause_due:
        # A failure that named its reset is a pause from its first sweep, never red, so the push above never
        # comes: say once that runs stopped and when they start again.
        pushes.append(
            Push(
                finding_id=health.PAUSED_FINDING_ID,
                kind="info",
                severity="yellow",  # runs are stopped: the app's "Runs paused" is a warning too
                title=_paused_title(pause),
                body=_paused_body(pause),
                finding_ids=pause_ids,
            )
        )
    if pause is not None and pause_entry is not None and pause_due:
        # A push no channel delivered gives these back (notify), so the next call tries again.
        pause_entry["last_pushed"] = stamp
        pause_entry["until"] = health.iso_z(pause.until) if pause.until else None
        pause_entry["pushes"] += 1
    return pushes, new_state


def _pause_due(pause: health.Finding, entry: dict[str, Any], *, now: datetime) -> bool:
    """Whether this pause still needs its push: it had none, or the end it named has passed (a new limit was hit
    before any sweep saw runs resume) or moved later. An end that moved earlier is not worth a push."""
    if entry["last_pushed"] is None:
        return True
    told = _parse_stamp(entry["until"])
    if told is None or pause.until is None:
        return False
    return told <= now or pause.until - told >= PAUSE_MOVED


def _paused_title(pause: health.Finding) -> str:
    """Names Claude only for Claude's own limit: another runtime's is a pause too, and its summary says whose."""
    return _PAUSED_TITLE if pause.summary.startswith("Claude usage limit") else "Scout: runs paused (usage limit)"


def _paused_body(pause: health.Finding) -> str:
    return f"{pause.summary}\nFix: {pause.fix}"


def _acquire_lock(vault: Path, *, timeout: float, sleep: Callable[[float], None]) -> IO[bytes] | None:
    """Take the exclusive advisory lock, retrying up to ``timeout`` s; None if it stays held."""
    path = vault / LOCK_FILE
    path.parent.mkdir(exist_ok=True)  # the state dir only, never the vault itself
    record = events.unsafe_file_recorder(
        vault / ".scout-logs", kind="health_notify.unsafe_file_replaced", source="health_notify"
    )
    handle = safe_write.open_lock(path, on_unsafe=record)  # a planted link must not silence every alert
    deadline = time.monotonic() + timeout
    while True:
        try:
            fcntl.flock(handle, fcntl.LOCK_EX | fcntl.LOCK_NB)
            return handle
        except OSError:
            if time.monotonic() >= deadline:
                handle.close()
                return None
            sleep(LOCK_RETRY_S)


def notify(
    vault: Path,
    *,
    now: datetime | None = None,
    channels: list[Callable[[Push], ChannelResult | None]] | None = None,
    report: RunHealth | None = None,
    lock_timeout: float = LOCK_TIMEOUT_S,
    sleep: Callable[[float], None] = time.sleep,
) -> list[tuple[Push, list[ChannelResult]]]:
    """Evaluate run health, push what is newly red / overdue / recovered, remember it.

    Serialised by an advisory lock so a run-end call and a heartbeat sweep cannot
    both announce the same failure. Never raises: pushes are best-effort.
    """
    try:
        if not vault.is_dir():
            return []  # nothing to evaluate, and nowhere to keep state: create nothing
        lock = _acquire_lock(vault, timeout=lock_timeout, sleep=sleep)
        if lock is None:
            return []
        with lock:
            now = now or datetime.now(UTC)
            paused = pause.active(vault, now)
            if paused is not None and paused.readable:
                # The owner paused Scout: nothing new can break, and what was red is said again after. A pause file
                # that can't be read also stops every run, but nobody asked for that one: it is said.
                return []
            report = report or health.evaluate(vault, now=now)
            prior = load_state(vault)
            pushes, state = plan(report, prior, now=now)
            sent: list[tuple[Push, list[ChannelResult]]] = []
            for push in pushes:
                results = fan_out(push, vault=vault, now=now, channels=channels)
                sent.append((push, results))
                if push.kind == "recovered":
                    state["last_recovered"] = results
                delivered = any(r.get("ok") for r in results)
                prior_findings = prior.get("findings")
                prior_findings = prior_findings if isinstance(prior_findings, dict) else {}
                for key in push.finding_ids:
                    entry = state["findings"][key]
                    entry["last_results"] = results
                    if not delivered:
                        # Nothing was delivered: restore the prior stamp so the next call retries.
                        old = prior_findings.get(key)
                        old = old if isinstance(old, dict) else {}
                        entry["last_pushed"] = old.get("last_pushed")
                        entry["pushes"] = old["pushes"] if isinstance(old.get("pushes"), int) else 0
                        if "until" in entry:
                            entry["until"] = old.get("until")
            save_state(vault, state)
            return sent
    except Exception as e:  # noqa: BLE001 - a notifier fault must never fail the run that called it
        # Only the evaluate / plan / state path raises here: channels are caught in
        # fan_out and record class names only, so no channel text (a token) lands here.
        print(f"health notify: internal error {type(e).__name__}: {str(e)[:200]}", file=sys.stderr)
        return []
