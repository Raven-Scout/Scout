"""Engine-canonical schedule dispatcher (`scoutctl schedule tick`).

Invoked every 5 minutes by ``com.scout.schedule-tick.plist``. Per the
design spec at
``~/scout-app/docs/superpowers/specs/2026-05-04-schedule-v2-design.md``
§4, this module owns the per-tick algorithm:

  0. While the owner has Scout paused (``scout.pause``), do nothing but say the tick ran.
  1. Load the vault ``schedule.yaml`` (or plugin defaults).
  2. Read ``usage-tracker.jsonl`` to build per-slot ``last_fire_ts`` index.
  3. Compute due slots: weekday match + target time passed + last fire older
     than the target + not within cooldown. The target is today's, or
     yesterday's while its missed window is open. A slot already fired for
     its target is due again when the run ledger says that run did not happen
     (``REOFFER_SKIPS``, ``REOFFER_FAILURES``) or a budget skip for a limit
     that has lifted (``REOFFER_BUDGET_REASONS``), or its run left no row because it was killed
     while it waited for the session lock (``_killed_before_session``, from the run's own step
     events), twice at most: every run spawned since the target counts.
  4. Apply per-slot ``on_miss`` policy (fire / skip / collapse-within-type).
     A ``skip`` slot whose time fell while the Mac was asleep or off is dropped
     for that target first (``_asleep_skips``): every tick stamps the time it
     ran, so a long gap between two stamps is time the Mac was not running.
  5. Pre-spawn TCP probe of ``api.anthropic.com:443`` to guard against
     wake-from-sleep races where Wi-Fi has not reconnected yet.
  6. Single-fire-per-tick (priority-ordered): briefing > consolidation >
     dreaming > research > manual. Non-winners stay eligible for the
     next tick (no ``slot.skipped`` event).
  7. Spawn the runner with ``SCOUT_FORCE_MODE=<slot_key>``; record fire
     timestamp; emit ``slot.fired``. The fire's second phase is the run
     ledger's row, written when the run ends: step 3 reads it.
  8. Drain the run queue (``_drain_queue``, ``scout.run_queue``): drop expired
     and superseded runs and, on a tick that started no slot and while no run
     is going or starting (``scout.run_state``), start one run that lost its
     wait for the session lock (#936).
  9. Emit ``schedule.tick.completed`` summarizing the tick. A skip is
     reported once per slot, target and reason (``_SkipsReported``).

``explain`` (``scoutctl schedule tick --explain``) runs steps 1-4 and 6
read-only and prints why each slot is or isn't due.

A tick with no slot to fire may also start the vault's weekly git upkeep
(``_maintain_vault``): a detached git job, never a session.

Concurrency is guarded by an ``fcntl.flock`` on
``.scout-state/.schedule-tick.lock``. A held lock causes the second
tick to emit ``schedule.tick.skipped`` and exit cleanly.
"""

from __future__ import annotations

import contextlib
import dataclasses
import datetime as _dt
import fcntl
import json
import os
import socket
import subprocess
import sys
import time as _time
import traceback
from collections.abc import Callable, Collection, Iterable, Iterator, Mapping
from dataclasses import dataclass, field
from pathlib import Path
from typing import TYPE_CHECKING, Any
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from scout import config as scout_config
from scout import events, jsonl_log, lost_runs, paths, pause, run_queue, run_state, run_steps, safe_write
from scout import run_id as run_ids
from scout.errors import ConfigError
from scout.events import Event, now_iso
from scout.ids import new_ulid
from scout.schedule import (
    OnMissPolicy,
    Schedule,
    Slot,
    SlotPriority,
    SlotRuntime,
    SlotType,
    load_default_schedule,
    load_schedule,
)
from scout.typed_config import int_default

if TYPE_CHECKING:
    from scout.health import OutcomeRow

# ----- module-level constants ---------------------------------------------

NETWORK_PROBE_HOST = "api.anthropic.com"
NETWORK_PROBE_PORT = 443
NETWORK_PROBE_TIMEOUT_SECONDS = 3
NETWORK_PROBE_RETRIES = 6
NETWORK_PROBE_SLEEP_SECONDS = 5

LOCK_FILENAME = ".schedule-tick.lock"
TRACKER_FILENAME = "usage-tracker.jsonl"
SESSION_TOKENS_FILENAME = "session-tokens.jsonl"
EVENT_LOG_PREFIX = "schedule-events-"

# Cache of the {slot_key: latest_ts} index, keyed by source-file mtimes.
# Avoids re-reading both JSONL trackers end-to-end on every 5-min tick once
# they've grown to thousands of rows. Invalidated by any mtime change on either
# source file; full JSONL scan rebuilds and rewrites the cache on miss.
LAST_FIRE_CACHE_FILENAME = "last-fire.json"
_LAST_FIRE_CACHE_SCHEMA_VERSION = 1

# A fire is recorded in two phases: the usage tracker's row when the run is spawned, and the run
# ledger's row (run-outcome.sh) when it ends. A slot is offered again, inside its missed window,
# when the ledger says that run did not happen for a reason that can clear by itself: it lost the
# wait for the session lock or the Repository Writer Lease, or it failed before a session started
# (the sign-in race, the organization's settings not loaded yet, no session inside the start
# timeout). Nothing was spent on such a run. A run the budget gate skipped (BUDGET_SKIP) is offered
# again only when the row says a limit that lifts by itself held it (REOFFER_BUDGET_REASONS), once
# it has: a usage limit at the reset the ledger names, a rate limit or a recent failure after the
# budget check's backoff (``_budget_backoff``), the owner's pause once it is over. A cap the owner
# set (cost_cap, token_cap) is never re-offered, nor is a budget skip from a runner that recorded no reason. A
# run that did start a session, or that only a person can unblock (an expired login, the gates, the sandbox),
# is not offered again. Nor is one the retry wrapper resumed from its commits (#937), whatever ended it: its
# first attempt had a session, and a new run would start from the top and redo those commits.
# A run whose runner died partway (a restart, a power cut; #1181) wrote no row: scout.lost_runs writes it, `failed` as
# `interrupted`, at the start of the tick. It is offered again once it died: one with no commits as a run that did not
# happen, one with commits only as a run that continues from them (``lost_runs.resume_target``), once.
REOFFER_SKIPS = frozenset({"skipped_lock", "skipped_lease"})
REOFFER_FAILURES = frozenset({"auth_race", "org_settings", "start_timeout"})
BUDGET_SKIP = "skipped_budget"
# budget_check's codes, and the runners' own for a check that crashed or never started (check_failed),
# offered again after the same backoff as a recent failure.
REOFFER_BUDGET_REASONS = frozenset({"usage_limit", "rate_limit", "recent_failure", "check_failed", "paused"})
REOFFER_MAX = 2  # times a slot is offered again for one target: three runs at most
REOFFER_GAP = _dt.timedelta(minutes=10)  # from the end of the run that did not happen
CLAUDE_RUNTIME = "claude-code"  # budget_check.DEFAULT_RUNTIME, a run that names no agent runtime
_DEFAULT_BUDGET_BACKOFF = _dt.timedelta(minutes=int_default("budget.failure_backoff_minutes"))

# A fire whose run left no ledger row at all (#919): the runner was killed, or the Mac went down, before
# run-outcome.sh could write one. Its own step events (run-events.jsonl, #941) say how far it got. It is offered
# again, as a run that did not happen is, only when it was killed while it waited, the one place a run spends long
# before its session (up to half an hour for the lock): every event its runner wrote is the start or end of one of
# the steps every runner takes first (WAITING_STEPS), the last a start it never ended, and no process that wrote
# one is still alive. A runner killed by a signal there (a logout, a launchd bootout) ends its `run` step from its
# EXIT trap: that end, with the signal's exit code (over 128), may follow the start. Any other step, of a runner
# that wrote no events (one rendered before #941) or that ended its `run` step otherwise, leaves the fire as it is:
# its session may have run, and a completed run whose later events were all lost (a full disk) must not look killed.
# The tick looks only while no run is going or starting. Every run spawned since the target counts toward
# REOFFER_MAX, the ledger's rows and the spawns that left none (`spawn` events, Run now's included), so a run
# killed again and again is offered twice at most, as any other.
WAITING_STEPS = frozenset({"run", "lock", "redundant_wait", "lease"})
SPAWN_STEP = "spawn"  # the tick's own event for a runner it started (_spawn)
_SIGNALLED = 128  # a shell killed by signal N exits 128 + N
_DAY = _dt.timedelta(days=1)

# A skip is reported once per slot, target and reason: a slot that went stale at noon used to log a
# `slot.skipped` event on every tick until midnight. This file keeps what was reported (#919).
SKIPS_REPORTED_FILENAME = "schedule-skips-reported.json"

# `on_miss: skip` drops a run the Mac slept through (or was off for). Every tick stamps TICK_SEEN_FILENAME when
# it starts and again when it ends. The tick runs every five minutes while the Mac is awake, whatever Scout is
# doing; launchd starts the next tick only once the last has ended, so a long tick delays the next one and never
# overlaps it. So a gap of more than ASLEEP_GAP between two stamps is time the Mac was asleep or off (or Scout's
# tick job was not loaded), and a `skip` slot whose time fell inside that gap is dropped for that target.
# ON_TIME is the lateness that still counts as on time: the tick is five minutes apart and the first one after a
# wake can land a few minutes past the slot's time (#193), so a slot reached within it runs.
# A slot busy work delayed (another run, the wait between runs, a usage pause) never sits in a gap, so it runs
# late inside its missed window exactly as before.
TICK_SEEN_FILENAME = "schedule-tick-seen.json"
ASLEEP_SKIPS_FILENAME = "schedule-asleep-skips.json"
ASLEEP_GAP = _dt.timedelta(minutes=15)
ON_TIME = _dt.timedelta(minutes=15)
ASLEEP_REASON = "mac-asleep"
PAUSED_REASON = "scout-paused"  # the owner had paused Scout (scout.pause) at a skip slot's time
FIRE_MATCH_SLACK = _dt.timedelta(seconds=120)  # health.FIRE_MATCH_SLACK: a fire and its run's row

# Mode-name rename map applied when reading legacy session-tokens.jsonl rows.
# Ships in Plan 5 to bridge pre-rename JSONL data through to post-rename slot
# keys. Once Task 7's tools/migrate-mode-names.py runs against the live vault,
# the rename will be persisted and this map becomes idempotent (old names
# already rewritten). Kept in code so the dispatcher works even if
# migrate-mode-names hasn't been run yet.
_LEGACY_MODE_RENAME: dict[str, str] = {
    "consolidation-11am": "morning-consolidation",
    "consolidation-1pm": "midday-consolidation",
    "consolidation-5pm": "afternoon-consolidation",
    "consolidation-7pm": "evening-consolidation",
    "dreaming-nightly-10pm": "dreaming-nightly",
    "dreaming-weekend-6am": "dreaming-weekend-morning",
    "dreaming-weekend-7am": "dreaming-weekend-morning",
    # morning-briefing, weekend-briefing, manual unchanged.
}


# ----- data structures ----------------------------------------------------


@dataclass(frozen=True)
class SlotCandidate:
    """A slot whose target time has passed (pre-policy classification)."""

    slot_key: str
    slot: Slot
    target: _dt.datetime  # tz-aware: today's target, or yesterday's while its missed window is open
    last_fire: _dt.datetime | None  # tz-aware; None if never fired
    attempt: int = 1  # 2 or 3 when the slot already fired for this target and is offered again
    resumes: str | None = None  # the run that died partway which this one continues from its commits (#1181)


@dataclass(frozen=True)
class Decision:
    """Policy outcome for one slot this tick."""

    action: str  # "fire" | "skip" | "wait" (a re-offer held while another run is going: _hold_reoffers)
    reason: str = ""  # populated on skip and wait
    # Extra fields for the skip's ``slot.skipped`` payload (the gap a ``mac-asleep`` skip fell in).
    detail: dict[str, str] = field(default_factory=dict, compare=False)


@dataclass(frozen=True)
class AsleepGap:
    """The time between the last tick stamp before this tick and this tick's start, when longer than
    ``ASLEEP_GAP``: the Mac was asleep or off for it. Both tz-aware."""

    since: _dt.datetime
    until: _dt.datetime


# ----- clock / locale seams -----------------------------------------------


def _now() -> _dt.datetime:
    """Return ``datetime.now()`` in the system's local timezone.

    Module-level seam so tests can ``patch("scout.scripts.schedule_tick._now", ...)``.
    """
    tz_name = _local_tz_name()
    tz: _dt.tzinfo
    try:
        tz = ZoneInfo(tz_name)
    except ZoneInfoNotFoundError:
        tz = _dt.UTC
    return _dt.datetime.now(tz=tz)


def _local_tz_name(localtime: Path | None = None) -> str:
    """Best-effort resolution of the system's local IANA zone.

    Priority: ``$TZ`` (if it names a loadable zone) → the ``/etc/localtime``
    symlink target → ``UTC``. A wrong timezone here silently shifts every
    ``fires_at_local``, so each fallback that can't produce a *validated* zone
    logs a warning to stderr (captured in the scheduled-run logs) rather than
    returning ``"UTC"`` silently. (#50)

    ``localtime`` defaults to ``Path("/etc/localtime")``; it's a parameter so
    tests can point it at a fixture symlink.
    """
    # 1. Explicit TZ wins when it names a zone ZoneInfo can load.
    env_tz = os.environ.get("TZ")
    if env_tz:
        try:
            ZoneInfo(env_tz)
            return env_tz
        except (ZoneInfoNotFoundError, ValueError):
            print(f"schedule_tick: $TZ={env_tz!r} is not a valid IANA zone; ignoring it", file=sys.stderr)

    # 2. /etc/localtime symlink target. resolve() handles relative targets
    #    (valid POSIX) and multi-hop links, which os.readlink alone would not.
    localtime = localtime or Path("/etc/localtime")
    if localtime.is_symlink():
        target = str(localtime.resolve())
        # Parsed the way the day-boundary resolver reads the host's zone, so the
        # scheduler and the dates it stamps agree on what "local" means.
        name = scout_config.zone_from_tzdb_path(target)
        if name:
            try:
                ZoneInfo(name)
                return name
            except (ZoneInfoNotFoundError, ValueError):
                print(
                    f"schedule_tick: zone {name!r} derived from /etc/localtime is not loadable; falling back to UTC",
                    file=sys.stderr,
                )
        else:
            print(
                "schedule_tick: /etc/localtime target has no zoneinfo directory component "
                f"({target!r}); falling back to UTC — set $TZ to your IANA zone",
                file=sys.stderr,
            )
    else:
        print(
            "schedule_tick: /etc/localtime is not a symlink; falling back to UTC — set $TZ to your IANA zone",
            file=sys.stderr,
        )
    return "UTC"


# ----- tracker (usage-tracker.jsonl) reading ------------------------------


def _parse_iso_z(ts: str) -> _dt.datetime:
    """Parse an ISO 8601 string with optional ``Z`` suffix into a tz-aware datetime."""
    if ts.endswith("Z"):
        ts = ts[:-1] + "+00:00"
    return _dt.datetime.fromisoformat(ts)


def _read_last_fire_index(tracker_path: Path) -> dict[str, _dt.datetime]:
    """Build a ``{slot_key: latest_ts}`` index from the run-tracker JSONL files.

    Reads BOTH ``usage-tracker.jsonl`` (Plan 4-supplement-era; rows from
    write-session-cost.sh / heartbeat.sh / budget-check.sh that may lack
    ``scout_mode``) AND ``session-tokens.jsonl`` (Plan 4 hook; has
    ``scout_mode`` populated, but with the OLD mode names that we rename
    inline via ``_LEGACY_MODE_RENAME``).

    Robust to malformed rows: a JSON decode error or missing field skips
    that row silently. Rows that lack a usable slot key (legacy
    budget/heartbeat entries with no ``scout_mode``) are silently dropped
    — they don't carry slot identity.
    """
    out: dict[str, _dt.datetime] = {}
    log_dir = tracker_path.parent
    # Through scout.jsonl_log: usage-tracker.1.jsonl, where the tracker moves at its cap, is read too (#939).
    for path in (tracker_path, log_dir / SESSION_TOKENS_FILENAME):
        for row in jsonl_log.newest_first(path):
            raw_key = row.get("scout_mode") or row.get("slot_key")
            if not isinstance(raw_key, str) or not raw_key:
                continue
            slot_key = _LEGACY_MODE_RENAME.get(raw_key, raw_key)
            ts_str = row.get("ts")
            if not isinstance(ts_str, str) or not ts_str:
                continue
            try:
                ts = _parse_iso_z(ts_str)
            except ValueError:
                continue
            prev = out.get(slot_key)
            if prev is None or ts > prev:
                out[slot_key] = ts
    return out


def _file_mtime_ns(path: Path) -> int | None:
    """Return ``stat().st_mtime_ns`` for ``path``, or ``None`` if missing.

    Used as the cache key for the last-fire index: any change to either tracker
    file invalidates the cache.
    """
    try:
        return path.stat().st_mtime_ns
    except OSError:
        return None


def _load_last_fire_cache(
    state_dir: Path,
    tracker_path: Path,
    session_tokens_path: Path,
) -> dict[str, _dt.datetime] | None:
    """Return the cached ``{slot_key: latest_ts}`` index, or ``None`` on miss/stale.

    The cache file lives at ``<state_dir>/last-fire.json`` and records the
    source-file mtimes seen when the cache was built. Returns ``None`` (forcing
    a JSONL rebuild) when:
      - the cache file is missing or unreadable
      - the cache schema_version doesn't match (forward-compat upgrades)
      - either tracker file's mtime has changed since the cache was written
        (a new fire was recorded, or session_tokens enriched the JSONL)
    """
    cache_path = state_dir / LAST_FIRE_CACHE_FILENAME
    if not cache_path.exists():
        return None
    try:
        with cache_path.open("r", encoding="utf-8") as f:
            cache = json.load(f)
    except (OSError, json.JSONDecodeError):
        return None
    if not isinstance(cache, dict):
        return None
    if cache.get("schema_version") != _LAST_FIRE_CACHE_SCHEMA_VERSION:
        return None
    if cache.get("tracker_mtime_ns") != _file_mtime_ns(tracker_path):
        return None
    if cache.get("session_tokens_mtime_ns") != _file_mtime_ns(session_tokens_path):
        return None
    raw_index = cache.get("last_fire")
    if not isinstance(raw_index, dict):
        return None
    out: dict[str, _dt.datetime] = {}
    for key, ts_str in raw_index.items():
        if not isinstance(key, str) or not isinstance(ts_str, str):
            continue
        try:
            out[key] = _parse_iso_z(ts_str)
        except ValueError:
            continue
    return out


def _write_last_fire_cache(
    state_dir: Path,
    index: dict[str, _dt.datetime],
    tracker_path: Path,
    session_tokens_path: Path,
) -> None:
    """Atomically write the last-fire index cache. Best-effort — never raises."""
    state_dir.mkdir(parents=True, exist_ok=True)
    cache_path = state_dir / LAST_FIRE_CACHE_FILENAME
    payload = {
        "schema_version": _LAST_FIRE_CACHE_SCHEMA_VERSION,
        "tracker_mtime_ns": _file_mtime_ns(tracker_path),
        "session_tokens_mtime_ns": _file_mtime_ns(session_tokens_path),
        "last_fire": {key: ts.astimezone(_dt.UTC).isoformat().replace("+00:00", "Z") for key, ts in index.items()},
    }
    with contextlib.suppress(OSError):
        safe_write.atomic_write_text(cache_path, json.dumps(payload))


def _get_last_fire_index(state_dir: Path, tracker_path: Path) -> dict[str, _dt.datetime]:
    """Return the ``{slot_key: latest_ts}`` index, using the cache when valid.

    Cache layout: ``<state_dir>/last-fire.json``, mtime-keyed to both
    ``usage-tracker.jsonl`` and ``session-tokens.jsonl``. On miss or staleness,
    falls back to the full JSONL scan in :func:`_read_last_fire_index` and
    rewrites the cache. This avoids re-parsing thousands of rows on every
    5-min tick (see issue #73).
    """
    session_tokens_path = tracker_path.parent / SESSION_TOKENS_FILENAME
    cached = _load_last_fire_cache(state_dir, tracker_path, session_tokens_path)
    if cached is not None:
        return cached
    index = _read_last_fire_index(tracker_path)
    _write_last_fire_cache(state_dir, index, tracker_path, session_tokens_path)
    return index


def _record_fire(tracker_path: Path, slot_key: str, slot: Slot, now: _dt.datetime) -> None:
    """Append a JSONL row to the usage tracker recording this slot's fire.

    Schema is compatible with ``scout.hooks.session_tokens`` writes — both
    write ``ts`` (UTC ISO), ``type``, and ``scout_mode``. The dispatcher
    writes the bare minimum; later session_tokens entries enrich the same
    file with token usage.
    """
    tracker_path.parent.mkdir(parents=True, exist_ok=True)
    row = {
        "ts": now.astimezone(_dt.UTC).strftime("%Y-%m-%dT%H:%M:%S.")
        + f"{now.astimezone(_dt.UTC).microsecond // 1000:03d}Z",
        "type": slot.type.value,
        "scout_mode": slot_key,
        "source": "schedule.tick",
    }
    with safe_write.open_append(tracker_path, on_unsafe=_on_unsafe(tracker_path.parent)) as f:
        f.write(json.dumps(row) + "\n")


# ----- candidate computation ----------------------------------------------


def _weekday_name(dt: _dt.datetime) -> str:
    return ["Mon", "Tue", "Wed", "Thu", "Fri", "Sat", "Sun"][dt.weekday()]


def _due_target(slot: Slot, now: _dt.datetime) -> _dt.datetime | None:
    """The target to judge at ``now``: today's once it has passed, else yesterday's while its
    missed window is still open (a 22:00 slot with a six-hour window is due until 04:00).

    None when neither applies. Yesterday's target outside its window is not returned: it went
    stale, and was reported stale, yesterday.

    A window of a day or more does not reach back past midnight. Yesterday's target would stay
    due right up to today's, so a Mac that slept through yesterday would run the slot when it
    woke and again at today's target.
    """
    today = slot.target_today(now=now)
    if today is not None and today <= now:
        return today
    if _dt.timedelta(hours=slot.missed_window_hours) >= _DAY:
        return None
    yesterday = slot.target_on(now=now, days_ago=1)
    # Real hours, as everywhere a window is measured, so a night the clocks change shortens none.
    if yesterday is not None and now.astimezone(_dt.UTC) <= slot.closes(yesterday):
        return yesterday
    return None


@dataclass(frozen=True)
class Reoffer:
    """Whether a slot already fired for its target is offered again now, and why (``--explain``)."""

    attempt: int | None  # 2 or 3 to offer it now; None to leave it
    why: str
    resumes: str | None = None  # the run id this offer continues (SlotCandidate.resumes)


def _clears_at(
    row: OutcomeRow,
    before: list[OutcomeRow],
    *,
    budget_backoff: Callable[[], _dt.timedelta],
    runtime: Callable[[], str] = lambda: CLAUDE_RUNTIME,
) -> _dt.datetime | None:
    """When the run ``row`` ended may be tried again, or None when it may not: it started a session,
    or only a person can unblock it. ``before`` is the ledger's rows ahead of ``row``.

    A budget skip waits out what held it, as the budget check does: a usage limit until the reset
    the ledger names (``health.usage_pause``; twice the backoff when it names none), a rate limit
    with no reset for twice the backoff, a recent failure for the backoff. One the owner's pause held
    (``paused``) has nothing more to wait out: no tick offers anything until the pause ends. A cost cap, a token cap
    or no reason (an older runner) is final. The limit is the one on the slot's agent runtime:
    ``runtime`` names it when the row doesn't (the budget check runs before the runner resolves it).
    """
    if row.resumed:
        return None
    if row.outcome in REOFFER_SKIPS or (row.outcome == "failed" and row.failure_class in REOFFER_FAILURES):
        return row.finished_at + REOFFER_GAP
    if row.outcome == "failed" and row.failure_class == lost_runs.FAILURE_CLASS:
        # Commits that couldn't be counted may be there, and a run from the top would redo them.
        return None if row.lost_commits is None else row.finished_at + REOFFER_GAP
    if row.outcome != BUDGET_SKIP or row.skip_reason not in REOFFER_BUDGET_REASONS:
        return None
    if row.skip_reason == "paused":
        return row.finished_at + REOFFER_GAP
    # A check that crashed (check_failed) waits as a recent failure does.
    clears = row.finished_at + budget_backoff() * (1 if row.skip_reason in ("recent_failure", "check_failed") else 2)
    if row.skip_reason == "usage_limit":
        from scout.health import usage_pause

        pause = usage_pause(before, now=row.finished_at, runtime=row.agent_runtime or runtime())
        if pause is not None:
            clears = pause.lifts
    return max(clears, row.finished_at + REOFFER_GAP)


def _ended_as(row: OutcomeRow) -> str:
    """How ``row`` ended, in the ledger's words."""
    if row.outcome == "failed" and row.failure_class:
        resumed = ", after it was resumed from its commits" if row.resumed else ""
        if not resumed and row.failure_class == lost_runs.FAILURE_CLASS and row.lost_commits is None:
            resumed = ", with commits that couldn't be counted"
        return f"failed ({row.failure_class}{resumed})"
    return row.outcome


def _clock(dt: _dt.datetime, now: _dt.datetime) -> str:
    """``dt`` as a local time for ``--explain``: the time alone when it is ``now``'s day, else with the weekday."""
    local = dt.astimezone(now.tzinfo)
    return local.strftime("%H:%M") if local.date() == now.date() else local.strftime("%a %H:%M")


@dataclass(frozen=True)
class Killed:
    """The run of a slot's latest fire, which left no ledger row: it was killed inside its ``step`` step, started
    at ``at``, while it waited for its session, and no process of it is left."""

    step: str
    at: _dt.datetime


def _pid_alive(pid: int) -> bool:
    """Whether ``pid`` names a live process. One this user may not signal is alive; so is a pid reused since
    (after a restart): either way the run is left as it is."""
    if pid <= 1:
        return True
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    except OSError:
        return True
    return True


def _signalled_end(rows: list[dict[str, Any]]) -> bool:
    """Whether ``rows`` end with the `run` end a runner's EXIT trap writes when a signal kills it (a logout, a
    launchd bootout), right after the start of a waiting step it never ended: a run killed while it waited."""
    if len(rows) < 2:
        return False
    end, before = rows[-1], rows[-2]
    code = end.get("exit_code")
    return (
        end.get("step") == "run"
        and end.get("event") == run_steps.EVENT_END
        and end.get("status") == "failed"
        and isinstance(code, int)
        and not isinstance(code, bool)
        and code > _SIGNALLED
        and before.get("event") == run_steps.EVENT_START
        and before.get("step") in WAITING_STEPS - {"run"}
    )


def _stopped_before_session(
    rows: list[dict[str, Any]], alive: Callable[[int], bool]
) -> tuple[str, _dt.datetime] | None:
    """The step a run was killed inside, and when that step started, from the events its runner wrote (``rows``,
    in file order, the tick's ``spawn`` excluded); None unless it was killed while it waited and is gone."""
    if not rows:
        return None  # a runner that writes no events: nothing says how far it got
    pids: set[int] = set()
    for row in rows:
        if row.get("step") not in WAITING_STEPS or row.get("event") not in (
            run_steps.EVENT_START,
            run_steps.EVENT_END,
        ):
            return None
        pid = row.get("pid")
        if not isinstance(pid, int) or isinstance(pid, bool):
            return None
        pids.add(pid)
    last = rows[-2] if _signalled_end(rows) else rows[-1]
    at = jsonl_log.parse_ts(last.get("ts"))
    if last.get("event") != run_steps.EVENT_START or at is None:
        return None  # it ended a step, or the whole run, and wrote nothing after: not a run that was killed
    if any(alive(pid) for pid in pids):
        return None
    return str(last["step"]), at


def _slot_spawns(
    events: Iterable[dict[str, Any]], *, slot_key: str, target: _dt.datetime
) -> list[tuple[str, _dt.datetime]]:
    """The run id and time of each of ``slot_key``'s spawns since ``target`` in ``events`` (run-events.jsonl),
    oldest first: the ``spawn`` starts the tick writes, Run now's and the run queue's included."""
    floor = target - FIRE_MATCH_SLACK
    spawns: list[tuple[str, _dt.datetime]] = []
    for row in events:
        rid = row.get("run_id")
        if row.get("step") != SPAWN_STEP or not isinstance(rid, str) or not run_ids.valid(rid):
            continue
        at = jsonl_log.parse_ts(row.get("ts"))
        if row.get("event") == run_steps.EVENT_START and row.get("mode") == slot_key and at is not None and at >= floor:
            spawns.append((rid, at))
    return spawns


def _killed_before_session(
    events: list[dict[str, Any]],
    *,
    slot_key: str,
    target: _dt.datetime,
    fired: _dt.datetime | None,
    row_ids: Collection[str],
    alive: Callable[[int], bool] | None = None,
) -> Killed | None:
    """Whether the run of ``slot_key``'s latest fire, at ``fired``, was killed while it waited for its session.
    ``fired`` is None for a run the run queue started again, which records no fire: the latest spawn is asked about.

    ``events`` is run-events.jsonl, oldest first. The slot's spawns since ``target`` (``_slot_spawns``) are matched
    to their runs by run id, and ``row_ids`` (the ledger rows' run ids) says which of them ended with a row. The
    latest spawn must be the fire the index holds: one the index does not hold (its fire was never recorded) leaves
    the slot as it is. Every spawn with no row, not only the latest, must have been killed while it waited
    (``_stopped_before_session``): an earlier one that may still be going, or whose session may have run, leaves
    the slot as it is too.
    """
    spawns = _slot_spawns(events, slot_key=slot_key, target=target)
    if not spawns or (fired is not None and abs(fired - spawns[-1][1]) > FIRE_MATCH_SLACK):
        return None  # the fire the index holds is not the latest spawn the events have
    by_run: dict[str, list[dict[str, Any]]] = {}
    for row in events:
        rid = row.get("run_id")
        if isinstance(rid, str) and row.get("step") != SPAWN_STEP:
            by_run.setdefault(rid, []).append(row)
    check = _pid_alive if alive is None else alive
    stopped = [_stopped_before_session(by_run.get(rid, []), check) for rid, _ in spawns if rid not in row_ids]
    last = stopped[-1] if stopped and spawns[-1][0] not in row_ids else None
    if last is None or None in stopped:
        return None
    return Killed(step=last[0], at=last[1])


def _read_run_events(vault: Path) -> list[dict[str, Any]]:
    """run-events.jsonl, oldest first; empty when it can't be read, which leaves every fire with no row as it is."""
    try:
        return list(run_steps.read(vault))
    except Exception as exc:  # noqa: BLE001 - an event log the tick can't read must not stop the schedule
        print(f"scout: schedule tick: run events not read: {type(exc).__name__}", file=sys.stderr)
        return []


def _next_attempt(
    rows: list[OutcomeRow],
    slot_key: str,
    *,
    target: _dt.datetime,
    fired: _dt.datetime,
    now: _dt.datetime,
    budget_backoff: Callable[[], _dt.timedelta] = lambda: _DEFAULT_BUDGET_BACKOFF,
    runtime: Callable[[], str] = lambda: CLAUDE_RUNTIME,
    queued_slots: Callable[[], frozenset[str]] = frozenset,
    killed: Callable[[Collection[str]], Killed | None] = lambda _ids: None,
    killed_again: Callable[[Collection[str]], Killed | None] = lambda _ids: None,
    spawned: Callable[[], Iterable[str]] = tuple,
    can_resume: Callable[[], bool] = lambda: False,
) -> Reoffer:
    """The attempt to make now (2 or 3) for a slot already fired for ``target``, or None to leave it.

    The fire's first phase, the usage tracker's row, is written when the run is spawned and says
    nothing about whether the run happened. Its second, the run ledger's row, does: the slot is
    offered again when the run of its latest fire ended without a session, its reason has cleared
    (``_clears_at``), and it has not been offered again ``REOFFER_MAX`` times for this target. A
    fire whose run has no row yet is still running, or left none: it is not offered again.

    Every run since the target counts, Run now included: it records its fire and its row under
    the slot's key. One of them that happened, or that stopped for a reason that does not clear
    by itself, ends the offers for this target. So a slot that ran is not run again because a
    later Run now failed early.

    A latest fire with no row is asked about with ``killed`` (``_killed_before_session``, given the run ids of the
    slot's rows since ``target``): a run killed while it waited is offered again as one that did not happen.
    ``spawned`` gives the run ids of the slot's spawns since ``target``: those that left no row count toward
    ``REOFFER_MAX`` with the rows, so a killed run and the rows after it share the cap.
    ``killed_again`` is ``killed`` for a run the run queue started again.

    When one of the slot's runs since ``target`` died after its first commit, the offer continues that run
    (``Reoffer.resumes``) whatever ended the attempts since, and is made only while ``can_resume`` says the runner
    would: started from the top it would redo those commits.
    """
    mine = [(i, r) for i, r in enumerate(rows) if r.slot == slot_key and r.finished_at >= target]
    capped = Reoffer(None, f"offered again {REOFFER_MAX} times for this target already")
    named = frozenset(r.run_id for _, r in mine if r.run_id is not None)

    def runs(rowed: int) -> int:
        # The runs for this target: ``rowed`` the rows count, and the spawns that left none (killed before they
        # could write one). A row with no run id (an older run-outcome.sh) may be any spawn's.
        unnamed = sum(1 for _, r in mine if r.run_id is None)
        rowless = sum(1 for rid in spawned() if rid not in named)
        return rowed + max(0, rowless - unnamed)

    def offer(attempt: int, why: str) -> Reoffer:
        dead = lost_runs.resume_target(r for _, r in mine)
        if dead is None:
            return Reoffer(attempt, why)
        if not can_resume():
            return Reoffer(None, f"{why}; it made commits, and resuming is off or this vault's runner can't")
        return Reoffer(attempt, f"{why}; it continues from its commits", resumes=dead.run_id)

    def unended(why: str, earlier: int) -> Reoffer:
        # The latest fire has no row. ``earlier`` fires for this target ended with one, each of them cleared.
        dead = killed(named)
        if dead is None:
            return Reoffer(None, why)
        fires = max(runs(earlier), earlier + 1)
        if fires > REOFFER_MAX:
            return capped
        ended = f"its run stopped in its {dead.step} step at {_clock(dead.at, now)}, before a session, and left no row"
        clears = max(dead.at, fired) + REOFFER_GAP
        if now < clears:
            return Reoffer(None, f"{ended}; offered again from {_clock(clears, now)}")
        return offer(fires + 1, ended)

    # A `queued` row is not how a run ended: the run queue starts that run again, and its own row says (#936).
    # One that is the slot's newest row with no live queue entry behind it (the tick died between the queue's write
    # and the spawn, the entry was unreadable, its row was never written) is a lost wait: skipped_lock, as before.
    newest_at = max((r.finished_at for _, r in mine), default=None)
    attempts = []
    for i, r in mine:
        if r.outcome != run_queue.QUEUED:
            attempts.append((i, r))
        elif r.finished_at == newest_at and slot_key not in queued_slots():
            ids = list(spawned())
            again = ids[ids.index(r.run_id) + 1 :] if r.run_id in ids else []
            if any(rid not in named for rid in again):
                # The queue started it again, and that run has no row yet: a lost wait only if it was killed waiting.
                dead = killed_again(named)
                if dead is None:
                    return Reoffer(None, "the run queue started its run again; that run has not ended yet")
                r = dataclasses.replace(r, finished_at=dead.at)
            attempts.append((i, dataclasses.replace(r, outcome="skipped_lock")))
    if not attempts:
        if mine:
            return Reoffer(None, "its run lost its wait for the lock and is queued: the run queue starts it again")
        return unended(f"fired at {_clock(fired, now)}; its run has not ended yet", 0)
    clears = [_clears_at(r, rows[:i], budget_backoff=budget_backoff, runtime=runtime) for i, r in attempts]
    for (_, r), at in zip(attempts, clears, strict=True):
        if at is None:
            return Reoffer(None, f"a run for this target ended {_ended_as(r)} at {_clock(r.finished_at, now)}")
    if len(attempts) > REOFFER_MAX:
        return capped
    newest = max(range(len(attempts)), key=lambda n: attempts[n][1].finished_at)
    last, last_clears = attempts[newest][1], clears[newest]
    # The index holds the dispatch or the session's end, a moment before the row's finished_at
    # (health._schedule_findings matches them the same way).
    if last.finished_at < fired - FIRE_MATCH_SLACK:
        return unended(f"fired again at {_clock(fired, now)}; that run has not ended yet", len(attempts))
    fires = runs(len(attempts))
    if fires > REOFFER_MAX:
        return capped
    ended = f"its run ended {_ended_as(last)} at {_clock(last.finished_at, now)}"
    if last_clears is not None and now < last_clears:
        return Reoffer(None, f"{ended}; offered again from {_clock(last_clears, now)}")
    return offer(fires + 1, ended)


def _compute_due_slots(
    schedule: Schedule,
    last_fire: dict[str, _dt.datetime],
    now: _dt.datetime,
    *,
    outcomes: Callable[[], Iterable[OutcomeRow]] | None = None,
    budget_backoff: Callable[[], _dt.timedelta] | None = None,
    slot_runtime: Callable[[str], str] | None = None,
    notes: dict[str, str] | None = None,
    queued_slots: Callable[[], frozenset[str]] | None = None,
    run_events: Callable[[], list[dict[str, Any]]] | None = None,
    busy: Callable[[], bool] | None = None,
    can_resume: Callable[[], bool] = lambda: False,
) -> list[SlotCandidate]:
    """Return slots whose target has passed and that are not blocked by a cooldown.

    A slot's target is today's, or yesterday's while its missed window is open (``_due_target``).
    A slot already fired for that target is a candidate again only when ``outcomes`` (the run
    ledger's rows; read once, and only if such a slot exists) says its run did not happen
    (``_next_attempt``). Without ``outcomes`` a fired slot stays fired. ``budget_backoff`` is the
    budget check's failure backoff a budget skip waits out (read once, and only for such a skip).

    A fire whose run left no row is offered again when ``run_events`` (run-events.jsonl) says it was killed while
    it waited (``_killed_before_session``). That is asked only while ``busy`` says no run is going or starting.
    Without both, such a fire is still running, as before. The slot's spawns there that left no row count toward
    ``REOFFER_MAX`` with its rows (``_slot_spawns``). The events are read once, and only when a fired slot needs
    them.

    ``slot_runtime`` names the agent runtime a slot's run uses, whose usage limit a budget skip waits out; without
    it, Claude Code's.

    With ``notes``, each slot that is not a candidate gets the reason why, for ``--explain``.
    """
    candidates: list[SlotCandidate] = []
    rows: list[OutcomeRow] | None = None
    backoff: _dt.timedelta | None = None

    def read_backoff() -> _dt.timedelta:
        nonlocal backoff
        if backoff is None:
            backoff = budget_backoff() if budget_backoff is not None else _DEFAULT_BUDGET_BACKOFF
        return backoff

    def runtime_of(key: str) -> Callable[[], str]:
        return lambda: slot_runtime(key) if slot_runtime is not None else CLAUDE_RUNTIME

    def note(key: str, why: str) -> None:
        if notes is not None:
            notes[key] = why

    live: frozenset[str] | None = None

    def read_queued() -> frozenset[str]:
        nonlocal live
        if live is None:
            live = queued_slots() if queued_slots is not None else frozenset()
        return live

    events: list[dict[str, Any]] | None = None
    idle: bool | None = None

    def killed_for(
        key: str, target: _dt.datetime, fired: _dt.datetime | None
    ) -> Callable[[Collection[str]], Killed | None]:
        def killed(row_ids: Collection[str]) -> Killed | None:
            nonlocal idle
            if run_events is None or busy is None:
                return None
            if idle is None:
                idle = not busy()
            if not idle:
                return None  # a run is going: a killed one is judged once it has ended, as its re-offer would wait
            return _killed_before_session(read_events(), slot_key=key, target=target, fired=fired, row_ids=row_ids)

        return killed

    def read_events() -> list[dict[str, Any]]:
        nonlocal events
        if events is None:
            events = run_events() if run_events is not None else []
        return events

    def spawned_for(key: str, target: _dt.datetime) -> Callable[[], list[str]]:
        # Asked whether a run is going or not: a spawn still running counts, which only holds an offer back.
        return lambda: [rid for rid, _ in _slot_spawns(read_events(), slot_key=key, target=target)]

    for key, slot in schedule.items():
        target = _due_target(slot, now)
        if target is None:
            # Weekday excluded, target in the future, or yesterday's window closed.
            today = slot.target_today(now=now)
            note(key, f"next at {_clock(today, now)}" if today is not None else "not a day it runs")
            continue
        prev_fire = last_fire.get(key)
        if prev_fire is not None and prev_fire >= target:
            # Already fired for this target. Offered again only inside the missed window, so a
            # slot that fired never turns into a stale skip. The cooldown does not apply: it
            # spaces runs that happened.
            fired = f"fired at {_clock(prev_fire, now)} for its {_clock(target, now)} run"
            if now.astimezone(_dt.UTC) > slot.closes(target):
                note(key, f"{fired}; its missed window closed at {_clock(slot.closes(target), now)}")
                continue
            if outcomes is None:
                note(key, fired)
                continue
            if rows is None:
                rows = list(outcomes())
            reoffer = _next_attempt(
                rows,
                key,
                target=target,
                fired=prev_fire,
                now=now,
                budget_backoff=read_backoff,
                runtime=runtime_of(key),
                queued_slots=read_queued,
                killed=killed_for(key, target, prev_fire),
                killed_again=killed_for(key, target, None),
                spawned=spawned_for(key, target),
                can_resume=can_resume,
            )
            if reoffer.attempt is None:
                note(key, f"{fired}: {reoffer.why}")
                continue
            candidates.append(
                SlotCandidate(
                    slot_key=key,
                    slot=slot,
                    target=target,
                    last_fire=prev_fire,
                    attempt=reoffer.attempt,
                    resumes=reoffer.resumes,
                )
            )
            note(key, f"offered again: {reoffer.why}")
            continue
        # Cooldown: don't fire if last fire is within cooldown_minutes.
        if prev_fire is not None and slot.cooldown_minutes > 0:
            cooldown = _dt.timedelta(minutes=slot.cooldown_minutes)
            if now - prev_fire < cooldown:
                note(key, f"in its cooldown until {_clock(prev_fire + cooldown, now)}")
                continue
        candidates.append(SlotCandidate(slot_key=key, slot=slot, target=target, last_fire=prev_fire))
    return candidates


def _slot_runtime(vault: Path, slot: str) -> str:
    """The agent runtime the run of ``slot`` will use, as the budget check reads it (``budget_check.slot_runtime``):
    Claude Code when it can't be told."""
    try:
        from scout.scripts.budget_check import slot_runtime

        return slot_runtime(vault, slot)
    except Exception as exc:  # noqa: BLE001 - a setting the tick can't read must not stop the schedule
        print(f"scout: schedule tick: agent runtime not read: {type(exc).__name__}", file=sys.stderr)
        return CLAUDE_RUNTIME


def _budget_backoff(vault: Path) -> _dt.timedelta:
    """The budget check's failure backoff (``failure_backoff_min``), which a budget skip for a rate
    limit or a recent failure waits out before its slot is offered again. The default when the
    vault's config can't be read."""
    try:
        from scout.scripts.budget_check import load_config

        return _dt.timedelta(minutes=load_config(paths.config_path(vault)).failure_backoff_min)
    except Exception as exc:  # noqa: BLE001 - a config the tick can't read must not stop the schedule
        print(f"scout: schedule tick: budget config not read: {type(exc).__name__}", file=sys.stderr)
        return _DEFAULT_BUDGET_BACKOFF


def _run_outcomes(vault: Path) -> list[OutcomeRow]:
    """The run ledger's rows, in file order. Empty when it can't be read: every fired slot then
    stays fired, as it did before slots were offered again.

    Imported here: only a tick that finds a fired slot still inside its missed window reads it.
    """
    try:
        from scout.health import read_outcomes

        return read_outcomes(vault)
    except Exception as exc:  # noqa: BLE001 - a ledger the tick can't read must not stop the schedule
        print(f"scout: schedule tick: run ledger not read: {type(exc).__name__}", file=sys.stderr)
        return []


def candidates_by_key(
    candidates: Iterable[SlotCandidate],
) -> dict[str, SlotCandidate]:
    """Index a sequence of candidates by their slot_key."""
    return {c.slot_key: c for c in candidates}


# ----- asleep or off: `on_miss: skip` -------------------------------------


def _read_json_object(path: Path) -> dict[str, Any]:
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    return data if isinstance(data, dict) else {}


def _write_json_object(path: Path, data: dict[str, Any]) -> None:
    """Best-effort atomic write: a tick that can't record its state still dispatches."""
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        safe_write.atomic_write_text(path, json.dumps(data, sort_keys=True) + "\n", fsync=False)
    except OSError as exc:
        print(f"scout: schedule tick: {path.name} not written: {type(exc).__name__}", file=sys.stderr)


def _utc_iso(dt: _dt.datetime) -> str:
    return dt.astimezone(_dt.UTC).strftime("%Y-%m-%dT%H:%M:%SZ")


def _read_tick_seen(state_dir: Path) -> _dt.datetime | None:
    """When a tick last ran, or None when none has recorded it (a new install, or an engine before this file)."""
    raw = _read_json_object(state_dir / TICK_SEEN_FILENAME).get("seen")
    if not isinstance(raw, str):
        return None
    try:
        return _parse_iso_z(raw)
    except ValueError:
        return None


def _stamp_tick_seen(state_dir: Path, now: _dt.datetime) -> _dt.datetime | None:
    """Record that a tick ran at ``now`` and return the stamp it replaces.

    ``run`` calls it when a tick starts and again when it ends. launchd never runs two ticks of one job at
    once: it starts the next tick only after this one ends. So without the second stamp, a tick that ran
    longer than ``ASLEEP_GAP`` (a slow sync step) would leave a gap behind it, and the next tick would read
    that awake time as sleep. Wall-clock UTC: a change of time zone moves no stamp.
    """
    previous = _read_tick_seen(state_dir)
    _write_json_object(state_dir / TICK_SEEN_FILENAME, {"seen": _utc_iso(now)})
    return previous


def _asleep_gap(previous: _dt.datetime | None, tick_start: _dt.datetime) -> AsleepGap | None:
    """The gap before this tick, if it is long enough to mean the Mac was asleep or off.

    None with no earlier stamp (the first tick after an install drops nothing) and when the clock went
    backwards (the earlier stamp is in the future): neither proves the Mac was asleep.
    """
    if previous is None or tick_start - previous <= ASLEEP_GAP:
        return None
    return AsleepGap(since=previous, until=tick_start)


def _read_asleep_skips(state_dir: Path) -> dict[str, str]:
    """{slot key: the target already dropped for it}, as ``_asleep_skips`` keys them."""
    data = _read_json_object(state_dir / ASLEEP_SKIPS_FILENAME).get("skipped")
    if not isinstance(data, dict):
        return {}
    return {str(k): v for k, v in data.items() if isinstance(v, str)}


def _target_key(target: _dt.datetime) -> str:
    return _utc_iso(target)


def _asleep_skips(
    candidates: list[SlotCandidate],
    *,
    gap: AsleepGap | None,
    now: _dt.datetime,
    already: dict[str, str],
) -> tuple[list[SlotCandidate], dict[str, Decision]]:
    """Drop the ``on_miss: skip`` candidates whose time the Mac slept through.

    Returns the candidates left for ``_apply_miss_rules`` and a ``skip`` decision (reason ``ASLEEP_REASON``)
    for each slot dropped on this tick. A candidate is dropped when its slot is set to ``skip``, it was not
    run for this target yet, its target falls inside ``gap``, and ``now`` is more than ``ON_TIME`` past it.
    A candidate whose target was dropped on an earlier tick (``already``) is left out silently: it is
    reported once, and never runs late that day.

    Nothing else is dropped: a slot made late by Scout being busy has no gap before its target, a slot
    reached within ``ON_TIME`` runs, and ``fire`` and ``collapse`` slots are not looked at.
    """
    kept: list[SlotCandidate] = []
    dropped: dict[str, Decision] = {}
    for c in candidates:
        if c.slot.on_miss is not OnMissPolicy.SKIP or c.attempt > 1:
            kept.append(c)
            continue
        if already.get(c.slot_key) == _target_key(c.target):
            continue
        if gap is not None and gap.since < c.target <= gap.until and now.astimezone(_dt.UTC) - c.target > ON_TIME:
            dropped[c.slot_key] = Decision(
                action="skip",
                reason=ASLEEP_REASON,
                detail={"asleep_since_utc": _utc_iso(gap.since), "asleep_until_utc": _utc_iso(gap.until)},
            )
            continue
        kept.append(c)
    return kept, dropped


def _paused_skips(
    candidates: list[SlotCandidate], *, pauses: list[pause.Pause], now: _dt.datetime
) -> tuple[list[SlotCandidate], dict[str, Decision]]:
    """Drop the ``on_miss: skip`` candidates whose time fell in a pause of the owner's (``scout.pause``).

    The same rule as ``_asleep_skips``, judged from the pauses on file, which outlive the pause: so every later
    tick drops the same target again, and ``_SkipsReported`` keeps it to one event. ``fire`` and ``collapse``
    slots catch up inside their missed window, as they do when the Mac wakes.
    """
    kept: list[SlotCandidate] = []
    dropped: dict[str, Decision] = {}
    for c in candidates:
        if (
            c.slot.on_miss is OnMissPolicy.SKIP
            and c.attempt == 1
            and now.astimezone(_dt.UTC) - c.target > ON_TIME
            and pause.covering(pauses, c.target) is not None
        ):
            dropped[c.slot_key] = Decision(action="skip", reason=PAUSED_REASON)
        else:
            kept.append(c)
    return kept, dropped


def _record_asleep_skips(
    state_dir: Path, already: dict[str, str], dropped: dict[str, Decision], cand_index: dict[str, SlotCandidate]
) -> None:
    if not dropped:
        return
    skipped = dict(already)
    for key in dropped:
        skipped[key] = _target_key(cand_index[key].target)
    _write_json_object(state_dir / ASLEEP_SKIPS_FILENAME, {"skipped": skipped})


# ----- a skip is reported once --------------------------------------------


@dataclass
class _SkipsReported:
    """The skips already reported, as ``{slot key: {"target": UTC target, "reasons": [reason, ...]}}``.

    A ``slot.skipped`` event is emitted once per slot, target and reason. A slot past its missed
    window used to be reported stale on every tick until its target moved on (1,384 skip events
    against 284 fires in a month). A new target, or a new reason for the same target, is reported.

    ``held`` keeps the re-offers held back while another run was going (:func:`_hold_reoffers`), as
    ``{slot key: {"target", "target_local", "slot_type", "closes"}}`` (``target`` and ``closes`` in
    UTC), until the slot fires, stops being offered, or its missed window closes: then the slot is
    reported skipped, once, as ``window-closed-while-held`` (:func:`_report_closed_holds`).
    """

    path: Path
    reported: dict[str, dict[str, Any]] = field(default_factory=dict)
    held: dict[str, dict[str, str]] = field(default_factory=dict)
    changed: bool = False

    @classmethod
    def read(cls, state_dir: Path) -> _SkipsReported:
        path = state_dir / SKIPS_REPORTED_FILENAME
        raw = _read_json_object(path).get("reported")
        reported: dict[str, dict[str, Any]] = {}
        if isinstance(raw, dict):
            for key, entry in raw.items():
                if (
                    isinstance(entry, dict)
                    and isinstance(entry.get("target"), str)
                    and isinstance(entry.get("reasons"), list)
                ):
                    reasons = [r for r in entry["reasons"] if isinstance(r, str)]
                    reported[str(key)] = {"target": entry["target"], "reasons": reasons}
        raw_held = _read_json_object(path).get("held")
        held: dict[str, dict[str, str]] = {}
        if isinstance(raw_held, dict):
            for key, entry in raw_held.items():
                if isinstance(entry, dict) and all(isinstance(entry.get(f), str) for f in _HELD_FIELDS):
                    held[str(key)] = {f: entry[f] for f in _HELD_FIELDS}
        return cls(path=path, reported=reported, held=held)

    def seen(self, slot_key: str, target: _dt.datetime | None, reason: str) -> bool:
        """Whether this skip was reported already."""
        entry = self.reported.get(slot_key)
        if entry is None or target is None:
            return False
        return bool(entry["target"] == _target_key(target) and reason in entry["reasons"])

    def first(self, slot_key: str, target: _dt.datetime | None, reason: str) -> bool:
        """Whether this skip is new, and so is to be reported; it is recorded as reported. A skip with
        no target (a slot that is not a candidate) is always new: nothing says when it would repeat."""
        if self.seen(slot_key, target, reason):
            return False
        if target is None:
            return True
        entry = self.reported.get(slot_key)
        if entry is None or entry["target"] != _target_key(target):
            entry = {"target": _target_key(target), "reasons": []}
            self.reported[slot_key] = entry
        entry["reasons"].append(reason)
        self.changed = True
        return True

    def hold(self, cand: SlotCandidate) -> None:
        """Record that this re-offer was held back on this tick."""
        entry = {
            "target": _target_key(cand.target),
            "target_local": cand.target.isoformat(),
            "slot_type": cand.slot.type.value,
            "closes": _utc_iso(cand.slot.closes(cand.target)),
        }
        if self.held.get(cand.slot_key) != entry:
            self.held[cand.slot_key] = entry
            self.changed = True

    def release(self, slot_key: str) -> dict[str, str] | None:
        """Forget a held re-offer; returns its record, or None when it was not held."""
        entry = self.held.pop(slot_key, None)
        if entry is not None:
            self.changed = True
        return entry

    def save(self, schedule: Schedule) -> None:
        """Write the record when it changed, keeping only the schedule's slots."""
        kept = {k: v for k, v in self.reported.items() if k in schedule}
        held = {k: v for k, v in self.held.items() if k in schedule}
        if self.changed or kept != self.reported or held != self.held:
            _write_json_object(self.path, {"reported": kept, "held": held})
            self.reported, self.held, self.changed = kept, held, False


_HELD_FIELDS = ("target", "target_local", "slot_type", "closes")
WINDOW_CLOSED_WHILE_HELD = "window-closed-while-held"  # slot.skipped reason of a held re-offer that never ran


# ----- on_miss / collapse policy ------------------------------------------

COLLAPSED_INTO = "collapsed-into="  # Decision.reason of a slot a later one of its type stands in for, and its key


@dataclass(frozen=True)
class StandIn:
    """A collapse slot that has fired for ``target``, so the ones of its type due before then are not run."""

    slot_key: str
    type: SlotType
    target: _dt.datetime  # UTC


def _stand_ins(
    schedule: Schedule, last_fire: Mapping[str, _dt.datetime], now: _dt.datetime, *, without: Collection[str] = ()
) -> list[StandIn]:
    """The collapse slots that fired for today's or yesterday's target. Once it has fired, a slot is no longer a
    candidate, and the older ones it stood in for would each run on the next ticks. ``without`` leaves out the
    slots whose start failed on this very tick. Any other fire counts, also one whose run then did not happen or
    failed: a slot has its own further tries (REOFFER_MAX), and those are enough for one kind of run."""
    found: list[StandIn] = []
    for key, slot in schedule.items():
        fired = last_fire.get(key)
        if fired is None or slot.on_miss is not OnMissPolicy.COLLAPSE or key in without:
            continue
        for days_ago in (0, 1):
            target = slot.target_on(now=now, days_ago=days_ago)
            if target is not None and target.astimezone(_dt.UTC) <= fired:
                found.append(StandIn(slot_key=key, type=slot.type, target=target.astimezone(_dt.UTC)))
                break
    return found


def _apply_miss_rules(
    candidates: list[SlotCandidate], *, now: _dt.datetime, stand_ins: Iterable[StandIn] = ()
) -> dict[str, Decision]:
    """Apply per-slot ``on_miss`` policy and collapse-within-type semantics.

    A collapse candidate due no later than one of ``stand_ins`` of its type is collapsed into it: that slot has
    fired already, on an earlier tick.

    Returns a dict ``slot_key -> Decision``. Decisions are either ``fire``
    (the slot will be considered for the priority filter) or ``skip``
    (carries a reason; the dispatcher will emit ``slot.skipped``).
    """
    if not candidates:
        return {}

    def in_window(c: SlotCandidate) -> bool:
        return now.astimezone(_dt.UTC) <= c.slot.closes(c.target)

    collapsed: dict[str, StandIn] = {}
    stand_ins = list(stand_ins)
    for c in candidates:
        later = [
            s
            for s in stand_ins
            if s.type is c.slot.type and s.slot_key != c.slot_key and s.target >= c.target.astimezone(_dt.UTC)
        ]
        if later and c.slot.on_miss is OnMissPolicy.COLLAPSE:
            collapsed[c.slot_key] = max(later, key=lambda s: s.target)

    # Group collapse candidates by slot type so we can pick the latest target
    # within each group.
    by_type: dict[SlotType, list[SlotCandidate]] = {}
    for c in candidates:
        if c.slot.on_miss is OnMissPolicy.COLLAPSE and c.slot_key not in collapsed:
            by_type.setdefault(c.slot.type, []).append(c)

    # The latest that may still run: a later slot whose own (shorter) window has closed can't stand in for an
    # earlier one that is still due, or neither would run.
    collapse_winner: dict[SlotType, SlotCandidate] = {}
    for slot_type, group in by_type.items():
        collapse_winner[slot_type] = max([c for c in group if in_window(c)] or group, key=lambda c: c.target)

    decisions: dict[str, Decision] = {}
    for c in candidates:
        policy = c.slot.on_miss
        within_window = in_window(c)

        if policy is OnMissPolicy.SKIP:
            # `skip` means "don't fire *late*", not "never fire". Every candidate
            # reaching this point is already past its target — _compute_due_slots
            # filters out `target > now` — so skipping unconditionally left no
            # code path by which a skip-policy slot could ever fire, silently
            # disabling all dreaming and research sessions (#193). The per-slot
            # missed_window_hours is what bounds "late"; beyond it the slot goes
            # stale exactly as it does under `fire`. A run the Mac slept through
            # never gets here: `_asleep_skips` dropped it first. What reaches
            # this branch was late only because Scout was busy, so it runs.
            if within_window:
                decisions[c.slot_key] = Decision(action="fire")
            else:
                decisions[c.slot_key] = Decision(action="skip", reason="stale-after-window")
            continue

        if policy is OnMissPolicy.FIRE:
            if within_window:
                decisions[c.slot_key] = Decision(action="fire")
            else:
                decisions[c.slot_key] = Decision(action="skip", reason="stale-after-window")
            continue

        if c.slot_key in collapsed:
            decisions[c.slot_key] = Decision(action="skip", reason=f"{COLLAPSED_INTO}{collapsed[c.slot_key].slot_key}")
            continue

        if policy is OnMissPolicy.COLLAPSE:
            winner = collapse_winner[c.slot.type]
            if c.slot_key == winner.slot_key:
                if within_window:
                    decisions[c.slot_key] = Decision(action="fire")
                else:
                    decisions[c.slot_key] = Decision(action="skip", reason="stale-after-window")
            elif c.target > winner.target:  # passed over because its window closed, not collapsed
                decisions[c.slot_key] = Decision(action="skip", reason="stale-after-window")
            else:
                decisions[c.slot_key] = Decision(
                    action="skip",
                    reason=f"{COLLAPSED_INTO}{winner.slot_key}",
                )
            continue

        # Unreachable — exhaustive over OnMissPolicy.
        decisions[c.slot_key] = Decision(action="skip", reason=f"unknown-policy={policy.value}")
    return decisions


# ----- a slot offered again waits for the run before it -------------------

REOFFER_WAIT = "run-going"  # Decision.reason of a re-offer held back while another run is going or starting


def _hold_reoffers(
    decisions: dict[str, Decision], cand_index: dict[str, SlotCandidate], busy: Callable[[], bool]
) -> list[str]:
    """Hold back the slots offered again (attempt 2 or 3) while another run is going or starting.

    When a usage limit lifts, every slot it held becomes due on the same tick. The tick fires one
    slot a tick anyway; this keeps the next from starting under the first, where it would only lose
    the lock wait and spend one of its offers. A first attempt is not held: its runner waits for the
    lock, as before. ``busy`` is asked only when a slot is offered again. Returns the held keys, whose
    decision becomes ``wait``: neither fired nor reported, and judged again on the next tick.
    """
    reoffers = [k for k, d in decisions.items() if d.action == "fire" and cand_index[k].attempt > 1]
    if not reoffers or not busy():
        return []
    for k in reoffers:
        decisions[k] = Decision(action="wait", reason=REOFFER_WAIT)
    return reoffers


def _report_closed_holds(
    log_dir: Path,
    reported: _SkipsReported,
    cand_index: dict[str, SlotCandidate],
    now: _dt.datetime,
    result: _TickResult,
) -> None:
    """Settle the re-offers held on earlier ticks (``reported.held``).

    One still offered for the same target stays held: this tick fires, defers or holds it again. One
    no longer offered before its missed window closed was settled some other way (it fired, or its
    run ended) and is forgotten. One whose window closed while it waited is reported skipped, once,
    as ``window-closed-while-held``: without that its run would vanish with no event at all.
    """
    for key, entry in list(reported.held.items()):
        cand = cand_index.get(key)
        if cand is not None and _target_key(cand.target) == entry["target"]:
            continue
        reported.release(key)
        if _utc_iso(now) < entry["closes"]:
            continue
        _emit_event(
            log_dir,
            kind="slot.skipped",
            source="cli:schedule_tick",
            payload={
                "slot_key": key,
                "reason": WINDOW_CLOSED_WHILE_HELD,
                "slot_type": entry["slot_type"],
                "target_local": entry["target_local"],
            },
        )
        result.skipped.append({"slot_key": key, "reason": WINDOW_CLOSED_WHILE_HELD})


def _once(ask: Callable[[], bool]) -> Callable[[], bool]:
    """``ask``, asked once: a tick reads the run state at most once however many steps need it."""
    answer: list[bool] = []

    def once() -> bool:
        if not answer:
            answer.append(ask())
        return answer[0]

    return once


def _run_busy(vault: Path, log_dir: Path, now: _dt.datetime) -> bool:
    """Whether a run holds the vault's session lock, or a runner spawned for one has not taken it yet."""
    return run_state.run_state(vault, now=now, log_dir=log_dir).busy


# ----- priority filter ----------------------------------------------------


def _filter_winner_by_priority(schedule: Schedule, decisions: dict[str, Decision]) -> str | None:
    """Pick the single highest-priority slot among the fire decisions.

    Priority order is hardcoded by slot type: briefing > consolidation >
    dreaming > research > manual. Within a type tier, a stable tie-break
    by slot_key keeps the choice deterministic. Returns ``None`` when no
    slot has ``action == "fire"``.
    """
    fire_keys = [k for k, d in decisions.items() if d.action == "fire"]
    if not fire_keys:
        return None
    fire_keys.sort(key=lambda k: (-int(schedule[k].priority), k))
    return fire_keys[0]


# ----- network readiness probe --------------------------------------------


def _network_ready(
    *,
    host: str = NETWORK_PROBE_HOST,
    port: int = NETWORK_PROBE_PORT,
    timeout_seconds: float = NETWORK_PROBE_TIMEOUT_SECONDS,
    retries: int = NETWORK_PROBE_RETRIES,
    sleep_seconds: float = NETWORK_PROBE_SLEEP_SECONDS,
) -> bool:
    """TCP-probe the Anthropic API endpoint with retries.

    Set ``SCOUT_SCHEDULE_TICK_SKIP_NETWORK_PROBE=1`` to short-circuit
    (used by the bats parity test so it doesn't depend on real network).
    """
    if os.environ.get("SCOUT_SCHEDULE_TICK_SKIP_NETWORK_PROBE") == "1":
        return True
    attempts = max(1, int(retries))
    for i in range(attempts):
        try:
            with socket.create_connection((host, port), timeout=timeout_seconds):
                return True
        except OSError:
            pass
        if i < attempts - 1 and sleep_seconds > 0:
            _time.sleep(sleep_seconds)
    return False


# ----- runner spawn -------------------------------------------------------


class UnrecordedSpawn(OSError):
    """A runner that must not start unless its ``spawn`` event is written (``_spawn``'s ``recorded_spawn``)
    whose event could not be: it was not started."""


def _spawn_runner(
    vault: Path,
    slot_key: str,
    slot: Slot,
    *,
    trigger: str | None = None,
    run_id: str | None = None,
    recorded_spawn: bool = False,
    resumes: str | None = None,
) -> int:
    """Spawn the runner for ``slot_key``. Returns the child PID.

    ``trigger`` goes to the run as ``SCOUT_TRIGGER``, which the run ledger's
    ``trigger`` records (``run_trigger`` in run-outcome.sh). ``fire_now``
    passes ``manual``: a person pressed Run now. The tick passes nothing, so
    the runner records ``schedule`` from ``SCOUT_FORCE_MODE``.

    Raises ``FileNotFoundError`` if the runner script is missing — that
    propagates from ``subprocess.Popen`` when the file does not exist on
    disk. We deliberately do NOT pre-check existence so that mocked
    Popen calls in tests still see the call.

    ``run_id`` is the run's id (``SCOUT_RUN_ID``, #941), which the caller puts in its event too; one
    is minted when it passes none.

    Raises ``ConfigError`` if ``slot.runtime == SlotRuntime.REMOTE`` — remote
    routine integration is reserved for a future plan and cannot be
    dispatched until that work lands.

    Raises ``UnrecordedSpawn``, starting nothing, when the usage tracker can't be written.
    """
    if slot.runtime == SlotRuntime.REMOTE:
        raise ConfigError(
            f"slot {slot_key!r} has runtime: remote, which is not yet implemented. "
            f"Remote routine integration is reserved for a future plan. "
            f"Edit ~/Scout/.scout-state/schedule.yaml and set runtime: local, "
            f"or delete the slot."
        )
    _check_fire_can_be_recorded(vault, slot_key)
    return _spawn(
        vault,
        slot.runner,
        slot_key,
        where=f"slot {slot_key}",
        trigger=trigger,
        run_id=run_id,
        recorded_spawn=recorded_spawn,
        resumes=resumes,
    )


def _check_fire_can_be_recorded(vault: Path, slot_key: str) -> None:
    """Raise ``UnrecordedSpawn`` when the usage tracker can't be opened to append (it belongs to another user after a
    ``sudo``, it was restored read-only). The slot's fire would be recorded nowhere, so every tick of its missed window
    would start it again, and the budget check could not see what any of those runs cost."""
    log_dir = paths.logs_dir(vault)
    tracker = log_dir / TRACKER_FILENAME
    try:
        log_dir.mkdir(parents=True, exist_ok=True)
        safe_write.open_append(tracker, on_unsafe=_on_unsafe(log_dir)).close()
    except OSError as exc:
        raise UnrecordedSpawn(
            f"slot {slot_key}: {TRACKER_FILENAME} can't be written ({type(exc).__name__}); not started"
        ) from exc


def _record_started(
    state_dir: Path, tracker_path: Path, index: dict[str, _dt.datetime], slot_key: str, slot: Slot, now: _dt.datetime
) -> None:
    """Record the fire of a slot whose runner was just started, in the usage tracker and the last-fire cache.

    The runner is already going, so a tracker that can't take the row (the disk filled up since
    ``_check_fire_can_be_recorded``) must not end the tick: the cache, which stays valid while the tracker doesn't
    change, and the ``slot.fired`` event still say that it started."""
    try:
        _record_fire(tracker_path, slot_key, slot, now)
    except OSError as exc:
        print(
            f"schedule_tick: {slot_key} started, but {tracker_path.name} could not be written: {exc}", file=sys.stderr
        )
    # Keep the cache consistent with the row just appended; otherwise the next tick would see a tracker-mtime
    # mismatch and pay for a full JSONL rescan.
    index[slot_key] = now
    _write_last_fire_cache(state_dir, index, tracker_path, tracker_path.parent / SESSION_TOKENS_FILENAME)


def _spawn(
    vault: Path,
    runner: str,
    mode: str,
    *,
    where: str,
    trigger: str | None = None,
    run_id: str | None = None,
    base_env: Mapping[str, str] | None = None,
    recorded_spawn: bool = False,
    resumes: str | None = None,
) -> int:
    """Start ``runner`` detached with ``SCOUT_FORCE_MODE=<mode>``. Returns the child PID.

    The run gets its id in ``SCOUT_RUN_ID`` (``run_id``, else a new one) with ``SCOUT_RUN_ID_FRESH=1``, which
    tells the runner it is its own (:mod:`scout.run_id`), and the start is the run's ``spawn`` step in
    ``run-events.jsonl``. ``base_env`` is the environment to start from instead of the tick's own (a queued
    run's, ``run_queue.spawn_env``).

    With ``recorded_spawn`` the runner is started only once that ``spawn`` start is written, and
    ``UnrecordedSpawn`` is raised instead. A slot offered again is (#919): the next tick counts it, and
    knows it is not the killed run before it, only from that event. On a full disk the fire's own record in
    the usage tracker is lost too, and the slot would otherwise be started on every tick.

    ``resumes`` is the run that died partway which this one continues (``lost_runs.RESUME_ENV``; #1181).
    """
    from scout.schedule import check_runner

    runner_path = vault / check_runner(runner, where)  # again: a Slot can be built in code
    env = dict(os.environ if base_env is None else base_env)
    env["SCOUT_FORCE_MODE"] = mode
    env["SCOUT_DATA_DIR"] = str(vault)
    # The run reads the vault as the owner's unattended reader (#453, spec §6.2),
    # whatever runner the slot names (a vault-local one may not export it).
    env["SCOUT_READER"] = "autonomous"
    if trigger is not None:
        env["SCOUT_TRIGGER"] = trigger
    rid = run_id if run_id is not None and run_ids.valid(run_id) else run_ids.mint()
    env[run_ids.ENV] = rid
    env[run_ids.FRESH_ENV] = "1"
    env.pop(lost_runs.RESUME_ENV, None)  # never one the tick itself was started with
    if resumes is not None:
        env[lost_runs.RESUME_ENV] = resumes
    with run_steps.step(vault, "spawn", run_id=rid, mode=mode) as recorded:
        if recorded_spawn and not recorded:
            raise UnrecordedSpawn(f"{where}: its spawn could not be written to {run_steps.FILENAME}; not started")
        proc = subprocess.Popen(
            [str(runner_path)],
            cwd=str(vault),
            env=env,
            start_new_session=True,
            stdin=subprocess.DEVNULL,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
        )
    return proc.pid


# ----- event emission -----------------------------------------------------


def _emit_event(
    log_dir: Path,
    *,
    kind: str,
    source: str,
    payload: dict[str, Any],
) -> Event:
    """Append an event JSONL row and return the matching Event object.

    The file name is ``schedule-events-<UTC-date>.jsonl`` — UTC-dated
    intentionally (event timestamps are UTC; the file name follows).

    The UTC date is sliced from ``ev.ts`` (the already-formatted event
    timestamp) rather than read from a second clock. ``ts`` and the file
    name must agree: a separate ``_now()`` read could land on the far side
    of UTC midnight from ``now_iso()``, filing a day-N event into the
    day-(N+1) log and breaking replays/filters keyed on the file name (#37).
    """
    log_dir.mkdir(parents=True, exist_ok=True)
    ev = Event(
        id=new_ulid(),
        ts=now_iso(),
        kind=kind,
        source=source,
        payload=payload,
    )
    # now_iso() is "YYYY-MM-DDTHH:MM:SS.mmmZ" in UTC, so the first 10 chars
    # are the UTC date — the same instant the ts records, by construction.
    utc_date = ev.ts[:10]
    log_path = log_dir / f"{EVENT_LOG_PREFIX}{utc_date}.jsonl"
    row = {
        "id": ev.id,
        "ts": ev.ts,
        "kind": ev.kind,
        "source": ev.source,
        "payload": ev.payload,
    }
    with safe_write.open_append(log_path, on_unsafe=_on_unsafe(log_dir)) as f:
        f.write(json.dumps(row) + "\n")
    return ev


def _on_unsafe(log_dir: Path) -> safe_write.OnUnsafe:
    """A link, hard link or non-file a run put at the tick's lock or logs is removed and made again, never
    followed, and recorded: a refusal there would stop every tick (and every scheduled run) until someone looked."""
    return events.unsafe_file_recorder(log_dir, kind="schedule.tick.unsafe_file_replaced", source="cli:schedule_tick")


# ----- concurrency lock ---------------------------------------------------


@contextlib.contextmanager
def _try_lock(lock_path: Path, *, log_dir: Path | None = None) -> Iterator[bool]:
    """Acquire an exclusive non-blocking flock on ``lock_path``.

    Yields ``True`` if the lock was acquired (and releases it on exit),
    ``False`` if another process is holding it. Never through a link a run put
    there; with ``log_dir``, such a link is replaced and recorded rather than refused.
    """
    lock_path.parent.mkdir(parents=True, exist_ok=True)
    on_unsafe = _on_unsafe(log_dir) if log_dir is not None else None
    with safe_write.open_lock(lock_path, mode=0o644, on_unsafe=on_unsafe) as fh:
        fd = fh.fileno()
        try:
            fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except OSError:
            yield False
            return
        try:
            yield True
        finally:
            with contextlib.suppress(OSError):
                fcntl.flock(fd, fcntl.LOCK_UN)


# ----- main entry points --------------------------------------------------


# Process-level mtime cache for schedule.yaml. The dispatcher fires every
# 5 min and the schedule rarely changes; re-parsing the YAML every tick is
# pure overhead (#82). When the dispatcher runs as a long-lived process
# (e.g. inside a daemon) this saves real work; when it runs as a one-shot
# CLI invocation the cache is just dead weight, harmless.
_SCHEDULE_CACHE: tuple[int, Schedule] | None = None


def _load_or_default(vault: Path) -> Schedule:
    global _SCHEDULE_CACHE
    sched_path = vault / ".scout-state" / "schedule.yaml"
    if not sched_path.exists():
        return load_default_schedule()
    try:
        mtime_ns = sched_path.stat().st_mtime_ns
    except OSError:
        return load_schedule(sched_path)
    if _SCHEDULE_CACHE is not None and _SCHEDULE_CACHE[0] == mtime_ns:
        return _SCHEDULE_CACHE[1]
    schedule = load_schedule(sched_path)
    _SCHEDULE_CACHE = (mtime_ns, schedule)
    return schedule


@dataclass
class _TickResult:
    fired: list[str] = field(default_factory=list)
    skipped: list[dict[str, str]] = field(default_factory=list)
    deferred: list[str] = field(default_factory=list)


def run() -> Event:
    """Run a single dispatch tick. Always returns an Event.

    Possible return ``kind`` values:
      - ``schedule.tick.completed`` — normal exit (regardless of whether a
        slot fired).
      - ``schedule.tick.skipped`` — concurrency lock was held by another
        process; this tick exited without doing work.
    """
    started_at = _time.monotonic()
    vault = paths.data_dir()
    state = paths.state_dir(vault)
    log_dir = paths.logs_dir(vault)
    lock_path = state / LOCK_FILENAME
    tracker_path = log_dir / TRACKER_FILENAME
    # Before the lock: a tick that finds it held (a `fire-now`, or a cron install) still proves the Mac was awake.
    tick_start = _now()
    previous_seen = _stamp_tick_seen(state, tick_start)

    try:
        with _try_lock(lock_path, log_dir=log_dir) as acquired:
            if not acquired:
                return _emit_event(
                    log_dir,
                    kind="schedule.tick.skipped",
                    source="cli:schedule_tick",
                    payload={"reason": "lock_held"},
                )
            return _do_tick(
                vault=vault,
                state_dir=state,
                log_dir=log_dir,
                tracker_path=tracker_path,
                started_at=started_at,
                gap=_asleep_gap(previous_seen, tick_start),
            )
    finally:
        # The Mac was awake for all of this tick, however long it ran.
        _stamp_tick_seen(state, _now())


# Delegate mirrors (#550 V2c): only a vault with this file imports scout.delegate_mirror on a tick.
_DELEGATE_STATE = ".scout-state/delegate-mirrors.json"
_DELEGATE_LOG = "delegate-sync.log"


def _spawn_delegate_sync(vault: Path, log_dir: Path) -> int:
    """Start ``scoutctl delegate sync --all --if-moved`` detached, so its pushes never hold the tick lock."""
    env = os.environ.copy()
    env["SCOUT_DATA_DIR"] = str(vault)
    env.pop("SCOUT_MODE", None)
    log_dir.mkdir(parents=True, exist_ok=True)
    from scout._spawn import python_module_argv

    with safe_write.open_append(log_dir / _DELEGATE_LOG, on_unsafe=_on_unsafe(log_dir)) as log:
        proc = subprocess.Popen(
            python_module_argv("scout", "delegate", "sync", "--all", "--if-moved"),
            cwd=str(Path.home()),  # never the vault, on top of -P: the vault reaches it as SCOUT_DATA_DIR
            env=env,
            start_new_session=True,
            stdin=subprocess.DEVNULL,
            stdout=log,
            stderr=subprocess.STDOUT,
        )
    return proc.pid


def _sync_delegates(*, vault: Path, log_dir: Path, spawn: Callable[[Path, Path], int] | None = None) -> None:
    """Start a delegate-mirror sync when some mirror may be behind and none started for 15 minutes. Never raises.

    So hand edits (Obsidian) reach the owner's agents between scheduled runs,
    which sync at their own end. A vault with no delegate links costs one stat.
    """
    if not (vault / _DELEGATE_STATE).exists() or _in_a_run():
        return
    try:
        from scout import delegate_mirror

        if not delegate_mirror.due(vault):
            return
        delegate_mirror.mark_started(vault)
        pid = (spawn or _spawn_delegate_sync)(vault, log_dir)
        _emit_event(log_dir, kind="delegate_mirror.sync_started", source="cli:schedule_tick", payload={"pid": pid})
    except Exception as exc:
        _emit_event(
            log_dir,
            kind="delegate_mirror.spawn_failed",
            source="cli:schedule_tick",
            payload={"error": f"{type(exc).__name__}: {exc}"},
        )


# The delegates' inboxes (#550 V4b1): pulled and applied between runs, as the owner, never inside a run.
_INBOX_STATE = ".scout-state/delegate-inbox/state.json"
_INBOX_LOG = "delegate-inbox-sync.log"


def _in_a_run() -> bool:
    """Whether this tick runs inside a scheduled run (#517's rule): it then starts no step that acts as the owner
    (the mirror sync, the inbox sync), since those drop SCOUT_MODE and SCOUT_READER for their child."""
    from scout.kb.reader import is_scheduled

    return is_scheduled(os.environ)


def _check_cut_off_run(*, vault: Path, log_dir: Path) -> None:
    """Give a run that was cut off the integrity check it never got (:mod:`scout.sandbox.run_check`), before anything
    is started. Outside a run only, as the other owner steps. Never raises."""
    if _in_a_run():
        return
    try:
        from scout.sandbox import run_check

        found = run_check.settle(vault)
        if found is not None:
            _emit_event(log_dir, kind="run.integrity_checked", source="cli:schedule_tick", payload=found)
    except Exception as exc:
        _emit_event(
            log_dir,
            kind="run.integrity_check_failed",
            source="cli:schedule_tick",
            payload={"error": f"{type(exc).__name__}: {exc}"},
        )


def _spawn_inbox_sync(vault: Path, log_dir: Path) -> int:
    """Start ``scoutctl inbox sync`` detached. ``SCOUT_MODE`` and ``SCOUT_READER`` are both removed: the sync is
    the owner's (apply refuses a run's reader by design), and it holds the session lock only briefly."""
    env = os.environ.copy()
    env["SCOUT_DATA_DIR"] = str(vault)
    env.pop("SCOUT_MODE", None)
    env.pop("SCOUT_READER", None)
    log_dir.mkdir(parents=True, exist_ok=True)
    from scout._spawn import python_module_argv

    with safe_write.open_append(log_dir / _INBOX_LOG, on_unsafe=_on_unsafe(log_dir)) as log:
        proc = subprocess.Popen(
            python_module_argv("scout", "inbox", "sync"),
            cwd=str(Path.home()),  # never the vault: the vault reaches it as SCOUT_DATA_DIR
            env=env,
            start_new_session=True,
            stdin=subprocess.DEVNULL,
            stdout=log,
            stderr=subprocess.STDOUT,
        )
    return proc.pid


def _sync_inboxes(
    *, vault: Path, log_dir: Path, now: _dt.datetime, spawn: Callable[[Path, Path], int] | None = None
) -> None:
    """Start an inbox sync when an inbox is linked, none started for 15 minutes, and no slot fires within the next
    5 minutes (a sync never stands in a run's way). Never raises; a vault with no inbox costs one stat."""
    if not (vault / _INBOX_STATE).exists() or _in_a_run():
        return
    try:
        from scout import delegate_inbox_sync

        schedule = _load_or_default(vault)
        soon = now + delegate_inbox_sync.SLOT_GUARD  # tomorrow's first slot counts too, across midnight
        targets = [
            t for slot in schedule.values() for t in (slot.target_today(now=now), slot.target_today(now=soon)) if t
        ]
        if not delegate_inbox_sync.due(vault, now=now, slot_times=targets):
            return
        delegate_inbox_sync.mark_started(vault)
        pid = (spawn or _spawn_inbox_sync)(vault, log_dir)
        _emit_event(log_dir, kind="delegate_inbox.sync_started", source="cli:schedule_tick", payload={"pid": pid})
    except Exception as exc:
        _emit_event(
            log_dir,
            kind="delegate_inbox.spawn_failed",
            source="cli:schedule_tick",
            payload={"error": f"{type(exc).__name__}: {exc}"},
        )


# The linked vault's copy on Agnes (repo_autocopy): sent between runs, as the owner, once the owner turned it on.
_COPY_STATE = ".scout-state/auto-copy.json"


def _spawn_auto_copy(vault: Path, log_dir: Path) -> int:
    from scout.repo_autocopy import LOG_NAME

    return _spawn_repo_step(vault, log_dir, LOG_NAME, "auto-copy")


def _auto_copy(
    *, vault: Path, log_dir: Path, now: _dt.datetime, spawn: Callable[[Path, Path], int] | None = None
) -> None:
    """Start a copy to Agnes when the owner turned it on, none started for 15 minutes, no slot fires within the next 5
    and no run is going. Never raises; a vault that never turned it on costs one stat. Before :func:`_pull_research`,
    since a copy pulls research itself."""
    if not (vault / _COPY_STATE).exists() or _in_a_run():
        return
    try:
        from scout import delegate_inbox_sync, repo_autocopy

        schedule = _load_or_default(vault)
        soon = now + delegate_inbox_sync.SLOT_GUARD
        targets = [
            t for slot in schedule.values() for t in (slot.target_today(now=now), slot.target_today(now=soon)) if t
        ]
        if not repo_autocopy.due(vault, now=now, slot_times=targets) or _run_busy(vault, log_dir, now):
            return
        repo_autocopy.mark_started(vault, now=now)
        pid = (spawn or _spawn_auto_copy)(vault, log_dir)
        _emit_event(log_dir, kind="auto_copy.started", source="cli:schedule_tick", payload={"pid": pid})
    except Exception as exc:
        _emit_event(
            log_dir,
            kind="auto_copy.spawn_failed",
            source="cli:schedule_tick",
            payload={"error": f"{type(exc).__name__}: {exc}"},
        )
        try:
            from scout import repo_autocopy

            repo_autocopy.record(vault, last_error=f"spawn_failed: {type(exc).__name__}")
        except Exception:
            pass


# Research notes from Agnes (repo_research): git hides them on every tick; the owner's pull runs between runs.
_RESEARCH_STATE = ".scout-state/research-pull.json"
_RESEARCH_LOG = "research-pull.log"


def _spawn_repo_step(vault: Path, log_dir: Path, log_name: str, command: str) -> int:
    """Start ``scoutctl repo <command>`` detached, as the owner: ``SCOUT_MODE`` and ``SCOUT_READER`` are removed,
    since these steps refuse a run's reader."""
    env = os.environ.copy()
    env["SCOUT_DATA_DIR"] = str(vault)
    env.pop("SCOUT_MODE", None)
    env.pop("SCOUT_READER", None)
    log_dir.mkdir(parents=True, exist_ok=True)
    from scout._spawn import python_module_argv

    with safe_write.open_append(log_dir / log_name, on_unsafe=_on_unsafe(log_dir)) as log:
        proc = subprocess.Popen(
            python_module_argv("scout", "repo", command),
            cwd=str(Path.home()),  # never the vault: the vault reaches it as SCOUT_DATA_DIR
            env=env,
            start_new_session=True,
            stdin=subprocess.DEVNULL,
            stdout=log,
            stderr=subprocess.STDOUT,
        )
    return proc.pid


def _spawn_research_pull(vault: Path, log_dir: Path) -> int:
    """The research pull: it holds the session lock only for its commits."""
    return _spawn_repo_step(vault, log_dir, _RESEARCH_LOG, "pull-research")


def _pull_research(
    *, vault: Path, log_dir: Path, now: _dt.datetime, spawn: Callable[[Path, Path], int] | None = None
) -> None:
    """Have git hide agents' notes when the vault's history holds one, pulling on or off, then start a research pull
    when the owner turned it on, none started for 15 minutes, no slot fires within the next 5 and no run is going.
    Never raises; a failure is an event. Outside a run only, as the other owner steps."""
    if _in_a_run():
        return
    try:
        from scout import repo_research

        repo_research.keep_hidden(vault)
    except Exception as exc:
        _emit_event(
            log_dir,
            kind="research_pull.hide_failed",
            source="cli:schedule_tick",
            payload={"error": f"{type(exc).__name__}: {exc}"},
        )
    if not (vault / _RESEARCH_STATE).exists():
        return
    try:
        from scout import delegate_inbox_sync, repo_research

        schedule = _load_or_default(vault)
        soon = now + delegate_inbox_sync.SLOT_GUARD
        targets = [
            t for slot in schedule.values() for t in (slot.target_today(now=now), slot.target_today(now=soon)) if t
        ]
        if not repo_research.due(vault, now=now, slot_times=targets) or _run_busy(vault, log_dir, now):
            return
        repo_research.mark_started(vault, now=now)
        pid = (spawn or _spawn_research_pull)(vault, log_dir)
        _emit_event(log_dir, kind="research_pull.started", source="cli:schedule_tick", payload={"pid": pid})
    except Exception as exc:
        _emit_event(
            log_dir,
            kind="research_pull.spawn_failed",
            source="cli:schedule_tick",
            payload={"error": f"{type(exc).__name__}: {exc}"},
        )
        try:
            from scout import repo_research

            repo_research.record(vault, last_error=f"spawn_failed: {type(exc).__name__}")
        except Exception:
            pass


# The run brokers' queue (Phase 1d, scout.sandbox.broker): what a run asked for while its broker didn't answer.
_BROKER_QUEUE = ".scout-state/broker-queue"
_BROKER_LOG = "broker-drain.log"


def _spawn_broker_drain(vault: Path, log_dir: Path) -> int:
    """Start ``scoutctl broker drain`` detached, outside any sandbox, so a slow commit never holds the tick lock."""
    env = os.environ.copy()
    env["SCOUT_DATA_DIR"] = str(vault)
    env.pop("SCOUT_RUN_BROKER", None)
    log_dir.mkdir(parents=True, exist_ok=True)
    from scout._spawn import python_module_argv

    with safe_write.open_append(log_dir / _BROKER_LOG, on_unsafe=_on_unsafe(log_dir)) as log:
        proc = subprocess.Popen(
            python_module_argv("scout", "broker", "drain", "--vault", str(vault)),
            cwd=str(Path.home()),
            env=env,
            start_new_session=True,
            stdin=subprocess.DEVNULL,
            stdout=log,
            stderr=subprocess.STDOUT,
        )
    return proc.pid


def _drain_brokers(*, vault: Path, log_dir: Path, spawn: Callable[[Path, Path], int] | None = None) -> None:
    """Start a broker drain when a run left something queued. Never raises; an empty queue costs a few stats."""
    if not (vault / _BROKER_QUEUE).is_dir():
        return
    try:
        from scout.sandbox import broker

        if broker.pending(vault) == 0:  # reads the queue without following a link
            return
        pid = (spawn or _spawn_broker_drain)(vault, log_dir)
        _emit_event(log_dir, kind="broker.drain_started", source="cli:schedule_tick", payload={"pid": pid})
    except Exception as exc:
        _emit_event(
            log_dir,
            kind="broker.drain_spawn_failed",
            source="cli:schedule_tick",
            payload={"error": f"{type(exc).__name__}: {exc}"},
        )


# The vault's own git store (#923, scout.vault_maintenance): packed about once a week. A git job, never a session.
_MAINTENANCE_LOG = "vault-maintenance.log"


def _spawn_vault_maintenance(vault: Path, log_dir: Path) -> int:
    """Start ``scoutctl vault maintenance --scheduled`` detached: a first pack of a large store takes minutes,
    and the tick, which holds the tick lock, comes again in five."""
    env = os.environ.copy()
    env["SCOUT_DATA_DIR"] = str(vault)
    log_dir.mkdir(parents=True, exist_ok=True)
    from scout._spawn import python_module_argv

    with safe_write.open_append(log_dir / _MAINTENANCE_LOG, on_unsafe=_on_unsafe(log_dir)) as log:
        proc = subprocess.Popen(
            python_module_argv("scout", "vault", "maintenance", "--scheduled", "--vault", str(vault)),
            cwd=str(Path.home()),  # never the vault, on top of -P
            env=env,
            start_new_session=True,
            stdin=subprocess.DEVNULL,
            stdout=log,
            stderr=subprocess.STDOUT,
        )
    return proc.pid


def _maintain_vault(
    *,
    vault: Path,
    log_dir: Path,
    now: _dt.datetime,
    schedule: Schedule,
    spawn: Callable[[Path, Path], int] | None = None,
) -> None:
    """Start the vault's weekly git upkeep when it is due (``vault_maintenance.due``). Never raises.

    The caller asks only on a tick with no slot to fire. ``due`` also holds it back before a slot's time and
    while a run holds the vault's lock; held back is not failed, and the next tick asks again. A tick inside a
    run starts none (#517's rule). The start is stamped before the spawn, so one that can't be started is
    retried a day later, not every tick.
    """
    try:
        from scout import vault_maintenance

        soon = now + _dt.timedelta(seconds=vault_maintenance.SLOT_GUARD_S)  # tomorrow's first slot counts too
        targets = [
            t.timestamp()
            for slot in schedule.values()
            for t in (slot.target_today(now=now), slot.target_today(now=soon))
            if t
        ]
        if not vault_maintenance.due(vault, now=now.timestamp(), slot_times=targets) or _in_a_run():
            return
        vault_maintenance.mark_started(vault, now=now.timestamp())
        pid = (spawn or _spawn_vault_maintenance)(vault, log_dir)
        _emit_event(log_dir, kind="vault_maintenance.started", source="cli:schedule_tick", payload={"pid": pid})
    except Exception as exc:
        _emit_event(
            log_dir,
            kind="vault_maintenance.spawn_failed",
            source="cli:schedule_tick",
            payload={"error": f"{type(exc).__name__}: {exc}"},
        )


def _evaluate_triggers(*, vault: Path, log_dir: Path) -> None:
    """Run trigger evaluation before schedule evaluation. Never raises.

    evaluate() isolates its own per-source/per-trigger failures; this guard
    exists for the layers above it (import errors, config-path crashes) so
    the trigger subsystem can never take down slot dispatch.
    """
    try:
        from scout.triggers import engine as triggers_engine

        triggers_engine.evaluate(
            vault=vault,
            emit_event=lambda **kw: _emit_event(log_dir, **kw),
        )
    except Exception as exc:
        _emit_event(
            log_dir,
            kind="triggers.evaluate.failed",
            source="cli:schedule_tick",
            payload={"error": f"{type(exc).__name__}: {exc}"},
        )


def _settle_lost_runs(*, vault: Path, log_dir: Path) -> None:
    """Write the ledger rows of runs that died partway (:mod:`scout.lost_runs`), so this tick can offer their slots
    again. Outside a run only, as the other owner steps. Never raises; a failure is an event."""
    if _in_a_run():
        return
    try:
        for run_id in lost_runs.settle(vault):
            _emit_event(log_dir, kind="run.interrupted", source="cli:schedule_tick", payload={"run_id": run_id})
    except Exception as exc:  # noqa: BLE001 - a run that can't be settled must not stop the schedule
        _emit_event(
            log_dir,
            kind="run.settle_failed",
            source="cli:schedule_tick",
            payload={"error": f"{type(exc).__name__}: {exc}"},
        )


def _do_tick(
    *,
    vault: Path,
    state_dir: Path,
    log_dir: Path,
    tracker_path: Path,
    started_at: float,
    gap: AsleepGap | None = None,
) -> Event:
    # A run that died partway first: before anything can start a runner, which would take its lock over, before the
    # check below commits, which could count as that run's own work, and while paused too, since its evidence can go.
    _settle_lost_runs(vault=vault, log_dir=log_dir)
    # Before anything that may commit or start a run: what a cut-off run left in git.
    _check_cut_off_run(vault=vault, log_dir=log_dir)
    paused = pause.active(vault, _now())
    if paused is not None:
        # Nothing at all starts: no run, no trigger, no copy. The tick still says it ran, so health sees a live
        # scheduler, and a slot's missed run is judged by the first tick after the pause.
        return _finalize_tick(log_dir, _TickResult(), started_at=started_at, paused=paused)
    # Event triggers evaluate first (spec: docs/specs/event-triggers.md §Event flow).
    _evaluate_triggers(vault=vault, log_dir=log_dir)
    _sync_delegates(vault=vault, log_dir=log_dir)
    _sync_inboxes(vault=vault, log_dir=log_dir, now=_now())
    _auto_copy(vault=vault, log_dir=log_dir, now=_now())
    _pull_research(vault=vault, log_dir=log_dir, now=_now())
    _drain_brokers(vault=vault, log_dir=log_dir)

    schedule = _load_or_default(vault)
    last_fire = _get_last_fire_index(state_dir, tracker_path)
    now = _now()
    busy = _once(lambda: _run_busy(vault, log_dir, now))

    candidates = _compute_due_slots(
        schedule,
        last_fire,
        now,
        outcomes=lambda: _run_outcomes(vault),
        budget_backoff=lambda: _budget_backoff(vault),
        slot_runtime=lambda key: _slot_runtime(vault, key),
        queued_slots=lambda: _queued_slots(vault, now),
        run_events=lambda: _read_run_events(vault),
        busy=busy,
        can_resume=lambda: lost_runs.can_resume(vault),
    )
    cand_index = candidates_by_key(candidates)
    asleep_already = _read_asleep_skips(state_dir)
    candidates, asleep = _asleep_skips(candidates, gap=gap, now=now, already=asleep_already)
    _record_asleep_skips(state_dir, asleep_already, asleep, cand_index)
    candidates, while_paused = _paused_skips(candidates, pauses=pause.read(vault), now=now)
    decisions = _apply_miss_rules(candidates, now=now, stand_ins=_stand_ins(schedule, last_fire, now))
    decisions.update(asleep)
    decisions.update(while_paused)

    result = _TickResult()
    reported = _SkipsReported.read(state_dir)
    held = _hold_reoffers(decisions, cand_index, busy)
    result.deferred.extend(held)
    _report_closed_holds(log_dir, reported, cand_index, now, result)
    for k in held:
        reported.hold(cand_index[k])

    # Pre-spawn network check — only when at least one slot would fire.
    # Use a reduced retry budget (2) so worst-case lock hold is ~10s, not ~48s
    # (6 retries × 5s sleep). Two attempts: 1 sleep gap + 2 timeouts ≈ 11s max.
    fire_keys_pre = [k for k, d in decisions.items() if d.action == "fire"]
    if not fire_keys_pre:  # the weekly git upkeep never starts on a tick that has a slot to fire
        _maintain_vault(vault=vault, log_dir=log_dir, now=now, schedule=schedule)
    if fire_keys_pre and not _network_ready(retries=2):
        # Per the spec: do NOT mark them fired in the tracker; the next tick
        # will re-evaluate. Report each once, with the other "skip" decisions, then exit.
        offline = {k: Decision(action="skip", reason="network-offline") for k in fire_keys_pre}
        _emit_skip_decisions(log_dir, {**decisions, **offline}, cand_index, result, reported=reported)
        reported.save(schedule)
        return _finalize_tick(log_dir, result, started_at=started_at)

    # Emit non-fire skip decisions (skip / stale). A slot collapsed into another waits for that one to start.
    collapsed = {k: decisions.pop(k) for k, d in list(decisions.items()) if d.reason.startswith(COLLAPSED_INTO)}
    _emit_skip_decisions(log_dir, decisions, cand_index, result, reported=reported)
    reported.save(schedule)

    # Start one slot, the highest priority of the fire decisions. One that can't start (its runner is gone, or it is
    # set to runtime: remote) gives its turn to the next: it is tried again on every tick until its window closes,
    # and would otherwise hold every other slot back for as long. The slots collapsed into it are judged again
    # without it, or neither it nor they would run.
    started_key: str | None = None
    cant_start: set[str] = set()
    to_fire = {k: d for k, d in decisions.items() if d.action == "fire"}
    while started_key is None and (key := _filter_winner_by_priority(schedule, to_fire)) is not None:
        del to_fire[key]
        slot = schedule[key]
        target = cand_index[key].target
        attempt = cand_index[key].attempt
        resumes = cand_index[key].resumes
        run_id = run_ids.mint()
        try:
            # A slot offered again starts only with its spawn written: _spawn's recorded_spawn.
            pid = _spawn_runner(vault, key, slot, run_id=run_id, recorded_spawn=attempt > 1, resumes=resumes)
        except (FileNotFoundError, OSError, ConfigError) as exc:
            _emit_event(
                log_dir,
                kind="slot.fire_failed",
                source="cli:schedule_tick",
                payload={
                    "slot_key": key,
                    "slot_type": slot.type.value,
                    "target_local": target.isoformat(),
                    "error": f"{type(exc).__name__}: {exc}",
                    "run_id": run_id,
                },
            )
            result.skipped.append({"slot_key": key, "reason": "fire_failed"})
            cant_start.add(key)
            again = _apply_miss_rules(
                [c for c in candidates if c.slot_key not in cant_start],
                now=now,
                stand_ins=_stand_ins(schedule, last_fire, now, without=cant_start),
            )
            collapsed = {k: again[k] for k in collapsed}
            for k in _hold_reoffers(collapsed, cand_index, busy):
                result.deferred.append(k)
                reported.hold(cand_index[k])
            to_fire.update({k: d for k, d in collapsed.items() if d.action == "fire"})
            collapsed = {k: d for k, d in collapsed.items() if d.action == "skip"}
            continue
        started_key = key
        _record_started(state_dir, tracker_path, last_fire, key, slot, now)
        _emit_event(
            log_dir,
            kind="slot.fired",
            source="cli:schedule_tick",
            payload={
                "slot_key": key,
                "slot_type": slot.type.value,
                "target_local": target.isoformat(),
                "target_utc": _target_utc_iso(target),
                "runner": slot.runner,
                "pid_spawned": pid,
                "run_id": run_id,
                # Only when the slot is offered again: its earlier run for this target did not happen.
                **({"attempt": attempt} if attempt > 1 else {}),
                # Only when it continues a run that died after its first commit.
                **({"resumes": resumes} if resumes is not None else {}),
            },
        )
        result.fired.append(key)
        reported.release(key)  # a held re-offer that fired is settled
    result.deferred.extend(to_fire)
    _emit_skip_decisions(log_dir, collapsed, cand_index, result, reported=reported)

    reported.save(schedule)
    # A run that lost its wait for the lock (scout.run_queue) starts again on a tick that started nothing else.
    _drain_queue(vault=vault, log_dir=log_dir, now=now, schedule=schedule, may_start=started_key is None)
    return _finalize_tick(log_dir, result, started_at=started_at)


# ----- the run queue (#936) -----------------------------------------------

_QUEUE_SOURCE = "cli:schedule_tick"


def _spawn_queued(vault: Path, entry: run_queue.Entry, run_id: str) -> int:
    """Start a queued run's runner again, detached, with what made it that run (``run_queue.spawn_env``) and
    ``run_id`` as its own id: as the tick starts a slot's runner (``_spawn``)."""
    return _spawn(
        vault,
        run_queue.RUNNER_SCRIPTS[entry.runner],
        entry.slot or entry.mode,
        where=f"queued {entry.kind} run",
        trigger=entry.trigger,
        run_id=run_id,
        base_env=run_queue.spawn_env(vault, entry),
    )


def _queue_payload(entry: run_queue.Entry) -> dict[str, Any]:
    payload = {
        "kind": entry.kind,
        "mode": entry.mode,
        "slot_key": entry.slot or entry.mode,
        "runner": run_queue.RUNNER_SCRIPTS[entry.runner],
        "trigger": entry.trigger,
        "requested_utc": _utc_iso(_dt.datetime.fromtimestamp(entry.requested_at, _dt.UTC)),
    }
    if entry.run_id:  # the run that was queued; a queued run started again gets its own id (`run_id`)
        payload["queued_run_id"] = entry.run_id
    return payload


def _queued_slots(vault: Path, now: _dt.datetime) -> frozenset[str]:
    """The slots with a live (unexpired) run queue entry: their `queued` rows are still waiting (``_next_attempt``)."""
    stamp = int(now.timestamp())
    try:
        entries = run_queue.read(vault).values()
    except Exception:  # noqa: BLE001 - a queue that can't be read holds nothing
        return frozenset()
    return frozenset(e.slot for e in entries if e.slot and not e.trigger_id and e.expires_at > stamp)


def _queue_wanted(vault: Path, schedule: Schedule) -> Callable[[run_queue.Entry], bool]:
    """Whether a queued run is still set up: an event trigger's run while its trigger is in triggers.yaml, a run the
    tick fired for a slot while that slot is in the schedule. A person's run, a one-off, or triggers.yaml that can't
    be read keeps it: only a run known to be gone is dropped."""
    trigger_ids: list[set[str] | None] = []

    def wanted(entry: run_queue.Entry) -> bool:
        if entry.trigger_id:
            if not trigger_ids:
                trigger_ids.append(_trigger_ids(vault))
            known = trigger_ids[0]
            return known is None or entry.trigger_id in known
        if entry.trigger not in ("schedule", "heartbeat") or not entry.slot:
            return True
        return entry.slot in schedule

    return wanted


def _trigger_ids(vault: Path) -> set[str] | None:
    """The ids in the vault's triggers.yaml (none when there is no file), or None when it can't be read."""
    from scout.triggers.config import load_triggers, triggers_path

    path = triggers_path(vault)
    if not path.exists():
        return set()
    try:
        return {t.id for t in load_triggers(path)}
    except Exception:  # noqa: BLE001 - a file that can't be read can't say a trigger is gone
        return None


def _drain_queue(*, vault: Path, log_dir: Path, now: _dt.datetime, schedule: Schedule, may_start: bool) -> None:
    """Settle the run queue and, when ``may_start`` and no run is going or starting, start one queued run
    (``run_queue.drain``). Each start, expiry and supersession is an event; the last two also get the ledger row
    the run's lost wait would have had. Never raises: the queue must not stop the schedule."""
    run_id = run_ids.mint()  # a drain starts one run at most
    try:
        drained = run_queue.drain(
            vault,
            now=now,
            busy=lambda: not may_start or _run_busy(vault, log_dir, now),
            ready=lambda: _network_ready(retries=2),
            spawn=lambda entry: _spawn_queued(vault, entry, run_id),
            outcomes=lambda: _run_outcomes(vault),
            schedule=schedule,
            wanted=_queue_wanted(vault, schedule),
        )
    except Exception as exc:  # noqa: BLE001 - a queue the tick can't read must not stop the schedule
        print(f"scout: schedule tick: run queue not drained: {type(exc).__name__}", file=sys.stderr)
        return
    for entry in drained.expired:
        # It ended at its expiry, not at the tick that noticed (a Friday expiry the Monday tick sees).
        ended = min(int(now.timestamp()), entry.expires_at)
        run_queue.record_row(vault, entry, "skipped_lock", "it expired before the lock was free", finished=ended)
        _emit_event(log_dir, kind="queue.expired", source=_QUEUE_SOURCE, payload=_queue_payload(entry))
    for entry in drained.unwanted:
        what = f"trigger {entry.trigger_id}" if entry.trigger_id else f"slot {entry.slot}"
        run_queue.record_row(vault, entry, "skipped_lock", f"its {what} is no longer set up")
        _emit_event(log_dir, kind="queue.dropped", source=_QUEUE_SOURCE, payload=_queue_payload(entry))
    for entry in drained.superseded:
        run_queue.record_row(vault, entry, "skipped_redundant", f"a {entry.kind} run finished ok while it was queued")
        _emit_event(log_dir, kind="queue.superseded", source=_QUEUE_SOURCE, payload=_queue_payload(entry))
    for entry, error in drained.failed:
        run_queue.record_row(vault, entry, "skipped_lock", f"its runner couldn't be started ({error})")
        _emit_event(
            log_dir,
            kind="queue.fire_failed",
            source=_QUEUE_SOURCE,
            payload={**_queue_payload(entry), "error": error, "run_id": run_id},
        )
    if drained.started is not None and drained.pid is not None:
        # `pid_spawned` and `runner` make it a starting run until it takes the lock (run_state.starting_run).
        _emit_event(
            log_dir,
            kind="queue.fired",
            source=_QUEUE_SOURCE,
            payload={**_queue_payload(drained.started), "pid_spawned": drained.pid, "run_id": run_id},
        )


def _candidate_target_iso(candidates: list[SlotCandidate], slot_key: str) -> str | None:
    for c in candidates:
        if c.slot_key == slot_key:
            return c.target.isoformat()
    return None


def _target_utc_iso(target: _dt.datetime) -> str:
    """Render a tz-aware target datetime as a UTC ISO string with ``Z`` suffix."""
    utc = target.astimezone(_dt.UTC)
    return utc.strftime("%Y-%m-%dT%H:%M:%SZ")


def _skipped_payload(
    cand_index: dict[str, SlotCandidate],
    slot_key: str,
    reason: str,
) -> dict[str, Any]:
    """Build a v0.5+ spec-compliant ``slot.skipped`` payload."""
    payload: dict[str, Any] = {"slot_key": slot_key, "reason": reason}
    cand = cand_index.get(slot_key)
    if cand is not None:
        payload["slot_type"] = cand.slot.type.value
        payload["target_local"] = cand.target.isoformat()
    return payload


def _emit_skip_decisions(
    log_dir: Path,
    decisions: dict[str, Decision],
    cand_index: dict[str, SlotCandidate],
    result: _TickResult,
    *,
    reported: _SkipsReported | None = None,
) -> None:
    """Emit ``slot.skipped`` events for every Decision with action='skip' not ``reported`` already.

    A skip reported on an earlier tick for the same target and reason gets no event and is left out
    of the tick's ``skipped`` list: it is the same skip, and nothing about it changed.
    """
    for k, d in decisions.items():
        if d.action != "skip":
            continue
        cand = cand_index.get(k)
        if reported is not None and not reported.first(k, cand.target if cand else None, d.reason):
            continue
        _emit_event(
            log_dir,
            kind="slot.skipped",
            source="cli:schedule_tick",
            payload={**_skipped_payload(cand_index, k, d.reason), **d.detail},
        )
        result.skipped.append({"slot_key": k, "reason": d.reason})


def _finalize_tick(
    log_dir: Path, result: _TickResult, *, started_at: float, paused: pause.Pause | None = None
) -> Event:
    duration_ms = int((_time.monotonic() - started_at) * 1000)
    return _emit_event(
        log_dir,
        kind="schedule.tick.completed",
        source="cli:schedule_tick",
        payload={
            "fired": list(result.fired),
            "skipped": list(result.skipped),
            "deferred": list(result.deferred),
            "duration_ms": duration_ms,
            # Only while the owner has Scout paused: the tick looked at nothing.
            **({"paused": True} if paused is not None else {}),
        },
    )


def fire_now(slot_key: str) -> Event:
    """Manually fire a slot, bypassing the dispatcher's policy logic.

    Acquires the same lock as ``run()`` so a manual fire and a tick can't
    race. Used by Scout.app's "Run now" buttons via
    ``scoutctl schedule fire-now <slot-key>``.
    """
    vault = paths.data_dir()
    state = paths.state_dir(vault)
    log_dir = paths.logs_dir(vault)
    lock_path = state / LOCK_FILENAME
    tracker_path = log_dir / TRACKER_FILENAME

    with _try_lock(lock_path, log_dir=log_dir) as acquired:
        if not acquired:
            return _emit_event(
                log_dir,
                kind="slot.fire_failed",
                source="cli:schedule_fire_now",
                payload={
                    "slot_key": slot_key,
                    "error": "lock_held",
                },
            )
        paused = pause.active(vault, _now())
        if paused is not None:
            return _emit_event(
                log_dir,
                kind="slot.fire_failed",
                source="cli:schedule_fire_now",
                payload={"slot_key": slot_key, "error": pause.describe(paused, now=_now())},
            )
        schedule = _load_or_default(vault)
        if slot_key not in schedule:
            return _emit_event(
                log_dir,
                kind="slot.fire_failed",
                source="cli:schedule_fire_now",
                payload={
                    "slot_key": slot_key,
                    "error": f"unknown slot: {slot_key}",
                },
            )
        slot = schedule[slot_key]
        now = _now()
        # Manual fire-now uses "now" as the effective target for payload
        # purposes — the spec's target_local/target_utc fields describe
        # when the fire happened, and a manual fire has no scheduled target.
        target_local = now.isoformat()
        target_utc = _target_utc_iso(now)
        run_id = run_ids.mint()
        try:
            # A person started it: the ledger says `trigger: manual` while the
            # slot names the schedule, so the app can mark it "Started by you".
            pid = _spawn_runner(vault, slot_key, slot, trigger="manual", run_id=run_id)
        except (FileNotFoundError, OSError, ConfigError) as exc:
            return _emit_event(
                log_dir,
                kind="slot.fire_failed",
                source="cli:schedule_fire_now",
                payload={
                    "slot_key": slot_key,
                    "slot_type": slot.type.value,
                    "target_local": target_local,
                    "error": f"{type(exc).__name__}: {exc}",
                    "run_id": run_id,
                },
            )
        # Snapshot the index BEFORE _record_started so we don't lose entries:
        # its _record_fire bumps the tracker mtime, which would otherwise force
        # _load_last_fire_cache to return None on the next call.
        existing = _get_last_fire_index(state, tracker_path)
        _record_started(state, tracker_path, existing, slot_key, slot, now)
        return _emit_event(
            log_dir,
            kind="slot.fired",
            source="cli:schedule_fire_now",
            payload={
                "slot_key": slot_key,
                "slot_type": slot.type.value,
                "target_local": target_local,
                "target_utc": target_utc,
                "runner": slot.runner,
                "pid_spawned": pid,
                "run_id": run_id,
                "manual": True,
            },
        )


_RUN_ONCE_SOURCE = "cli:schedule_run_once"


def _run_once_refused(log_dir: Path, kind: str, reason: str, error: str) -> Event:
    return _emit_event(
        log_dir, kind="oneoff.failed", source=_RUN_ONCE_SOURCE, payload={"kind": kind, "reason": reason, "error": error}
    )


def _live_run_mode(vault: Path) -> str | None:
    """The mode of the run holding the vault's session lock, "" when that can't be told, or None when no live
    process holds the lock (:func:`scout.run_state.run_state`)."""
    return run_state.run_state(vault).mode


def _starting_run(log_dir: Path, now: _dt.datetime) -> str | None:
    """The mode of a runner spawned recently that has not taken the session lock yet, or None
    (:func:`scout.run_state.starting_run`). A spawned runner's lock says nothing until it takes it, so a second
    start in that gap would spawn a second runner that waits for the first and then runs again."""
    return run_state.starting_run(log_dir, now)


def _limit_words(runtime: str) -> str:
    """ "Claude usage limit", or "usage limit on Codex CLI" for another agent runtime's."""
    from scout.health import limit_owner

    owner = limit_owner(runtime)
    return "Claude usage limit" if runtime == CLAUDE_RUNTIME else f"usage limit on {owner}"


def _usage_hold_until(
    vault: Path, now: _dt.datetime, *, caller: str = "run-once", runtime: str = CLAUDE_RUNTIME
) -> _dt.datetime | None:
    """When the usage limit holding the runs on ``runtime`` lifts, or None when none does (or the ledger can't be read).
    ``caller`` names the command in the line logged when the ledger can't be read."""
    try:
        from scout.health import read_outcomes, usage_pause

        pause = usage_pause(read_outcomes(vault), now=now, runtime=runtime)
    except Exception as exc:  # noqa: BLE001 - a ledger that can't be read holds nothing; the runner checks again
        print(f"scout: {caller}: run ledger not read: {type(exc).__name__}", file=sys.stderr)
        return None
    return pause.lifts if pause is not None else None


def run_once(kind: str) -> Event:
    """Start one run of ``kind`` (briefing, consolidation, dreaming or research) that belongs to no schedule.

    Scout.app's one-off buttons call it through ``scoutctl schedule run-once <kind>``. Unlike ``fire_now`` it
    names no slot and records no fire: no slot's cooldown, next start or last run moves, because neither the
    usage tracker nor the last-fire cache the tick reads gets a row. The run starts its kind's runner under the
    kind's reserved mode (``schedule.ONE_OFF_RUNS``: ``briefing-oneoff`` and so on, names no slot may take) with
    trigger ``manual``, so the run ledger shows a hand-started run of that kind, and the mode, not the clock,
    makes a briefing or a consolidation of it.

    It takes the tick lock, as ``fire_now`` does, and is refused, never queued, when the run couldn't start now:
    the owner has Scout paused, the tick lock is held, a live process holds the session lock (a run, or scoutctl
    work such as an upgrade), a runner spawned by a tick, Run now or an earlier run-once has not taken that lock yet
    (``_starting_run``), or a usage limit holds the runs on the agent runtime it would use. Returns
    ``oneoff.started``, or ``oneoff.failed`` whose ``reason`` is
    ``unknown_kind``, ``lock_held``, ``paused``, ``run_live``, ``run_starting``, ``usage_limit`` or ``spawn_failed`` and
    whose ``error`` says it in words. Neither is a ``slot.*`` event: health reads those as the schedule's.
    """
    from scout.schedule import ONE_OFF_RUNS

    vault = paths.data_dir()
    state = paths.state_dir(vault)
    log_dir = paths.logs_dir(vault)
    run = ONE_OFF_RUNS.get(kind)
    if run is None:
        return _run_once_refused(
            log_dir, kind, "unknown_kind", f"unknown kind of run {kind!r}: use one of {', '.join(ONE_OFF_RUNS)}"
        )

    with _try_lock(state / LOCK_FILENAME, log_dir=log_dir) as acquired:
        if not acquired:
            return _run_once_refused(
                log_dir, kind, "lock_held", "the scheduler is starting a run right now; try again in a minute"
            )
        paused = pause.active(vault, _now())
        if paused is not None:
            return _run_once_refused(log_dir, kind, "paused", pause.describe(paused, now=_now()))
        live = _live_run_mode(vault)
        if live is not None:
            what = f"a {live} run is" if live else "another run is"
            return _run_once_refused(log_dir, kind, "run_live", f"{what} going; Scout runs one at a time")
        now = _now()
        starting = _starting_run(log_dir, now)
        if starting is not None:
            what = f"a {starting} run is" if starting else "another run is"
            return _run_once_refused(log_dir, kind, "run_starting", f"{what} starting; Scout runs one at a time")
        runtime = _slot_runtime(vault, run.mode)
        lifts = _usage_hold_until(vault, now, runtime=runtime)
        if lifts is not None:
            until = lifts.astimezone(now.tzinfo).strftime("%H:%M %Z").strip()
            what = f"a {_limit_words(runtime)} is holding Scout's runs"
            return _run_once_refused(log_dir, kind, "usage_limit", f"{what} until {until}")
        run_id = run_ids.mint()
        try:
            pid = _spawn(vault, run.runner, run.mode, where=f"one-off {kind}", trigger="manual", run_id=run_id)
        except (FileNotFoundError, OSError, ConfigError) as exc:
            return _run_once_refused(
                log_dir, kind, "spawn_failed", f"couldn't start {run.runner}: {type(exc).__name__}: {exc}"
            )
        # No _record_fire and no _write_last_fire_cache here, on purpose: either would make this run a slot's.
        return _emit_event(
            log_dir,
            kind="oneoff.started",
            source=_RUN_ONCE_SOURCE,
            payload={
                "kind": kind,
                "mode": run.mode,
                "runner": run.runner,
                "started_local": now.isoformat(),
                "pid_spawned": pid,
                "run_id": run_id,
                "manual": True,
            },
        )


def explain() -> str:
    """Why each slot is or isn't due now, as ``scoutctl schedule tick --explain`` prints it.

    The tick's own steps judge each slot, in the tick's order: the due target and the re-offer
    rules (``_compute_due_slots``), the Mac-asleep drop, ``on_miss`` and collapse, and the priority
    pick, and a re-offer's wait for a run going. Nothing is started or written: no lock, no event, no
    fire, no tick stamp, no cache. The
    network probe is not run (a tick runs it only before a fire), and the run's own gates (budget,
    lock, lease) are the runner's, so a slot shown as firing may still be skipped by them.
    """
    vault = paths.data_dir()
    state = paths.state_dir(vault)
    log_dir = paths.logs_dir(vault)
    tracker_path = log_dir / TRACKER_FILENAME
    schedule = _load_or_default(vault)
    last_fire = _load_last_fire_cache(state, tracker_path, log_dir / SESSION_TOKENS_FILENAME) or _read_last_fire_index(
        tracker_path
    )
    now = _now()
    busy = _once(lambda: _run_busy(vault, log_dir, now))

    notes: dict[str, str] = {}
    candidates = _compute_due_slots(
        schedule,
        last_fire,
        now,
        outcomes=lambda: _run_outcomes(vault),
        budget_backoff=lambda: _budget_backoff(vault),
        slot_runtime=lambda key: _slot_runtime(vault, key),
        notes=notes,
        queued_slots=lambda: _queued_slots(vault, now),
        run_events=lambda: _read_run_events(vault),
        busy=busy,
        can_resume=lambda: lost_runs.can_resume(vault),
    )
    cand_index = candidates_by_key(candidates)
    kept, asleep = _asleep_skips(
        candidates, gap=_asleep_gap(_read_tick_seen(state), now), now=now, already=_read_asleep_skips(state)
    )
    kept, while_paused = _paused_skips(kept, pauses=pause.read(vault), now=now)
    decisions = _apply_miss_rules(kept, now=now, stand_ins=_stand_ins(schedule, last_fire, now))
    decisions.update(asleep)
    decisions.update(while_paused)
    _hold_reoffers(decisions, cand_index, busy)
    winner = _filter_winner_by_priority(schedule, decisions)
    reported = _SkipsReported.read(state)

    lines = [f"Schedule at {now.strftime('%a %Y-%m-%d %H:%M %Z').strip()} (nothing is started or recorded):"]
    if (paused := pause.active(vault, now)) is not None:
        lines.append(f"{pause.describe(paused, now=now)}. No slot below starts before then.")
    for key, slot in schedule.items():
        cand = cand_index.get(key)
        decision = decisions.get(key)
        if cand is None:
            verdict = f"not due: {notes.get(key, 'not a candidate')}"
        elif decision is None:
            verdict = f"not due: its {_clock(cand.target, now)} run was dropped earlier (the Mac was asleep or off)"
        elif decision.action == "skip":
            again = " (reported already: no new event)" if reported.seen(key, cand.target, decision.reason) else ""
            verdict = f"skip: {decision.reason}{again}"
        else:
            run = f"its {_clock(cand.target, now)} run"
            if cand.attempt > 1:
                run += f", attempt {cand.attempt} ({notes[key].removeprefix('offered again: ')})"
            if decision.action == "wait":
                verdict = f"due: waits while another run is going or starting, {run}"
            elif key == winner:
                verdict = f"due: fires now, {run}"
            else:
                verdict = f"due: waits for {winner} (one run per tick), {run}"
        lines.append(
            f"  {key} [{slot.fires_at_local} {','.join(slot.weekdays)}, on_miss {slot.on_miss.value}, "
            f"window {slot.missed_window_hours}h]: {verdict}"
        )
    for entry in sorted(run_queue.read(vault).values(), key=lambda e: run_queue.KINDS.index(e.kind)):
        asked = _dt.datetime.fromtimestamp(entry.requested_at, _dt.UTC)
        until = _dt.datetime.fromtimestamp(entry.expires_at, _dt.UTC)
        lines.append(
            f"Queued: a {entry.kind} run ({entry.mode}) that lost its wait for the lock, asked for at "
            f"{_clock(asked, now)}; it starts on a tick once no run is going, until {_clock(until, now)}."
        )
    # Each runtime the schedule uses has limits of its own; with only one, its limit holds every run.
    runtimes = sorted({_slot_runtime(vault, key) for key in schedule}, key=lambda r: (r != CLAUDE_RUNTIME, r))
    for runtime in runtimes:
        lifts = _usage_hold_until(vault, now, caller="schedule tick --explain", runtime=runtime)
        if lifts is None:
            continue
        on = f" of {', '.join(k for k in schedule if _slot_runtime(vault, k) == runtime)}" if runtimes[1:] else ""
        lines.append(
            f"A {_limit_words(runtime)} holds runs{on} until {_clock(lifts, now)}: a run started before then is "
            "skipped (skipped_budget) and its slot offered again after it."
        )
    return "\n".join(lines)


def main(argv: list[str] | None = None) -> int:
    """CLI entry point. Returns 0 on success, 1 on unhandled error.

    On unhandled exceptions, the traceback is printed to stderr so that
    cron/launchd logs capture the failure — silent exit-1 leaves no signal
    for diagnosing why the tick stopped firing.
    """
    try:
        run()
    except Exception:
        traceback.print_exc(file=sys.stderr)
        return 1
    return 0


__all__ = [
    "AsleepGap",
    "Decision",
    "SlotCandidate",
    "SlotPriority",
    "_apply_miss_rules",
    "_asleep_gap",
    "_asleep_skips",
    "_compute_due_slots",
    "_filter_winner_by_priority",
    "_get_last_fire_index",
    "_load_last_fire_cache",
    "_network_ready",
    "_read_last_fire_index",
    "_write_last_fire_cache",
    "candidates_by_key",
    "explain",
    "fire_now",
    "main",
    "run",
    "run_once",
]
