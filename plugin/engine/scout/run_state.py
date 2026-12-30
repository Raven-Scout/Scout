"""Is a Scout run live, and which? The one answer every part of the engine asks for (#936).

A run holds the vault's session lock, ``.scout-logs/.scout-session.lock``, for as long as it works: the lock holds
the runner's PID, and the run marker beside it (``.scout-session.lock.run``: ``<pid> <mode>``) names its mode
(scout/scripts/scout-lock.sh). scoutctl work that must not overlap a run (bootstrap, an upgrade, the inbox sync) takes
the same lock without a marker. Before a runner takes the lock there is a gap: the tick, Run now, run-once, a
trigger's run_skill action and the run queue have spawned it and named it in the schedule events
(``pid_spawned``), but the lock says nothing yet. That runner is *starting*.

:func:`run_state` answers both questions from those two sources and nothing else:

- ``held``: a live process holds the session lock. ``holder`` is its PID, ``mode`` the run's mode when the marker
  is the holder's own ("" when it can't be told: scoutctl work, or a marker a crashed run left behind).
- ``starting``: the mode of a spawned runner that is still alive and hasn't taken the lock (only when asked for:
  it reads the last two days' schedule events).
- ``busy``: either of them.

:func:`lock_held` is ``run_state(vault).held``, for the callers that only need to keep off a run's vault (the git
upkeep, the self-update, the Telegram source, run health). Nothing here is a mutex: a run can start right after a
caller looked, and every caller is written for that.

Out of scope, on purpose: ``scout.kb.live_run`` asks a different question (is *this process* part of a run? from
the process table, for the commit hook), and the heartbeat's ``scout_session_running`` looks for any Scout claude
process, a session outside the lock included.
"""

from __future__ import annotations

import datetime as _dt
import json
import os
import subprocess
from dataclasses import dataclass
from pathlib import Path

SESSION_LOCK = Path(".scout-logs") / ".scout-session.lock"
EVENT_LOG_PREFIX = "schedule-events-"  # schedule_tick.EVENT_LOG_PREFIX

# Every event that names a runner it spawned: the tick and Run now, run-once, a trigger's run_skill action, and a
# queued run the tick started again (scout.run_queue).
STARTED_KINDS = ("slot.fired", "oneoff.started", "trigger.fired", "queue.fired")
# A spawned runner is starting until it takes the lock, which can mean waiting the whole of scout-lock.sh's
# SCOUT_LOCK_WAIT_SECS for a busy one. The window is that wait plus a margin; it also bounds how far back a reused
# PID could be mistaken for a runner.
LOCK_WAIT_DEFAULT_S = 1800  # scout-lock.sh's LOCK_WAIT_SECS default
STARTING_MARGIN = _dt.timedelta(minutes=5)


@dataclass(frozen=True)
class RunState:
    """What :func:`run_state` found. ``holder`` and ``mode``: see the module docstring."""

    holder: int | None = None
    mode: str | None = None  # None when no live process holds the lock; "" when its mode can't be told
    starting: str | None = None  # the mode of a runner spawned but not holding the lock yet; None when none

    @property
    def held(self) -> bool:
        return self.holder is not None

    @property
    def busy(self) -> bool:
        return self.held or self.starting is not None

    def describe(self) -> str:
        """In words, for a log line or a refusal: "a briefing-oneoff run is going", or "" when idle."""
        if self.held:
            return f"a {self.mode} run is going" if self.mode else "another run is going"
        if self.starting is not None:
            return f"a {self.starting} run is starting" if self.starting else "another run is starting"
        return ""


def session_lock(vault: Path) -> Path:
    return vault / SESSION_LOCK


def _holder(vault: Path) -> int | None:
    """The PID in the session lock while its holder lives, or None (a PID another program was given since is no
    holder). Looked up through the module, so a test that patches ``bootstrap_lock._pid_alive`` or
    ``_read_lock_pid`` reaches it."""
    from scout.scripts import bootstrap_lock

    lock = session_lock(vault)
    pid = bootstrap_lock._read_lock_pid(lock)
    if pid is None or not bootstrap_lock._holds(lock, pid):
        return None
    return pid


def _marker_mode(vault: Path, holder: int) -> str:
    """The run marker's mode when the marker is the holder's own, else "": bootstrap and other scoutctl work take
    the lock without one, and a crashed run can leave its marker behind."""
    lock = session_lock(vault)
    try:
        parts = lock.with_name(lock.name + ".run").read_text(encoding="utf-8").split()
    except OSError:
        return ""
    if len(parts) != 2 or parts[0] != str(holder) or not parts[1].replace("-", "").isalnum():
        return ""
    return parts[1]


def starting_window(env: dict[str, str] | None = None) -> _dt.timedelta:
    """How far back a spawned runner can still be starting: its wait for a busy lock plus a margin. The wait is
    ``SCOUT_LOCK_WAIT_SECS``, read as scout-lock.sh reads it (digits, else 1800); a runner inherits the
    environment of whatever started it, the same one this reads."""
    raw = (os.environ if env is None else env).get("SCOUT_LOCK_WAIT_SECS", "")
    wait = int(raw) if raw.isdigit() else LOCK_WAIT_DEFAULT_S
    return _dt.timedelta(seconds=wait) + STARTING_MARGIN


def _process_command(pid: int) -> str | None:
    """The command line of ``pid`` (``ps``), or None when it can't be read. A seam for tests."""
    try:
        out = subprocess.run(
            ["/bin/ps", "-o", "command=", "-p", str(pid)], capture_output=True, text=True, timeout=5, check=False
        )
    except Exception:  # noqa: BLE001 - can't tell: the caller counts an alive PID
        return None
    if out.returncode != 0 or not isinstance(out.stdout, str):
        return None
    return out.stdout.strip()


def _parse_ts(ts: str) -> _dt.datetime:
    """An ISO 8601 time with an optional ``Z`` (schedule_tick._parse_iso_z)."""
    return _dt.datetime.fromisoformat(ts[:-1] + "+00:00" if ts.endswith("Z") else ts)


def starting_run(log_dir: Path, now: _dt.datetime) -> str | None:
    """The mode of a runner spawned in the last :func:`starting_window` that is still running, or None.

    Asked once no live process holds the session lock, so such a runner has not taken it yet: it is starting.
    A PID that is alive but now runs something else (reused) is not one; when ``ps`` can't say, a PID still
    alive after it counts, since refusing a start is the safe side of a duplicate run.
    """
    from scout.scripts import bootstrap_lock

    since = now - starting_window()
    found: tuple[_dt.datetime, str] | None = None
    for log in sorted(log_dir.glob(f"{EVENT_LOG_PREFIX}*.jsonl"))[-2:]:  # UTC-dated: the window spans two at most
        try:
            lines = log.read_text(encoding="utf-8", errors="replace").splitlines()
        except OSError:
            continue
        for line in lines:
            try:
                row = json.loads(line)
                if row.get("kind") not in STARTED_KINDS:
                    continue
                ts = _parse_ts(row["ts"])
                payload = row["payload"]
                pid = int(payload["pid_spawned"])
                mode = str(payload.get("mode") or payload.get("slot_key") or "")
                runner = str(payload.get("runner") or "")
            except (ValueError, TypeError, KeyError, AttributeError):
                continue
            if ts < since or (found is not None and ts <= found[0]) or not bootstrap_lock._pid_alive(pid):
                continue
            command = _process_command(pid)
            if command is None and not bootstrap_lock._pid_alive(pid):
                continue  # it exited between the two looks: ps found nothing
            if command is not None and (not runner or runner not in command):
                continue  # the PID was reused
            found = (ts, mode)
    return found[1] if found is not None else None


def run_state(vault: Path, *, now: _dt.datetime | None = None, log_dir: Path | None = None) -> RunState:
    """Whether a run is live, and which (see the module docstring).

    With ``now`` (or ``log_dir``), a vault whose lock is free is also checked for a runner that is starting
    (:func:`starting_run`, over ``log_dir``, the vault's ``.scout-logs`` by default). Without either, only the lock
    is read: that is all :func:`lock_held` needs, and it costs no event scan.
    """
    holder = _holder(vault)
    if holder is not None:
        return RunState(holder=holder, mode=_marker_mode(vault, holder))
    if now is None and log_dir is None:
        return RunState()
    when = now if now is not None else _dt.datetime.now(_dt.UTC)
    return RunState(starting=starting_run(log_dir if log_dir is not None else vault / ".scout-logs", when))


def lock_held(vault: Path) -> bool:
    """Whether a live process holds the vault's session lock: a run, or scoutctl work such as an upgrade."""
    return _holder(vault) is not None


__all__ = [
    "SESSION_LOCK",
    "STARTED_KINDS",
    "RunState",
    "lock_held",
    "run_state",
    "starting_run",
    "starting_window",
]
