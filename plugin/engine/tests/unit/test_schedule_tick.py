"""Unit tests for scout.scripts.schedule_tick — the dispatcher brain."""

from __future__ import annotations

import json
import os
from datetime import UTC, datetime, timedelta
from pathlib import Path
from unittest.mock import patch
from zoneinfo import ZoneInfo

import pytest

from scout import safe_write
from scout.errors import ConfigError
from scout.events import Event
from scout.schedule import (
    OnMissPolicy,
    Schedule,
    Slot,
    SlotRuntime,
    SlotType,
    load_default_schedule,
    load_schedule,
)
from scout.scripts.schedule_tick import (
    Decision,
    SlotCandidate,
    _apply_miss_rules,
    _compute_due_slots,
    _filter_winner_by_priority,
    _get_last_fire_index,
    _load_last_fire_cache,
    _network_ready,
    _read_last_fire_index,
    _spawn_runner,
    _stand_ins,
    _write_last_fire_cache,
    candidates_by_key,
)
from scout.scripts.schedule_tick import (
    main as tick_main,
)
from scout.scripts.schedule_tick import (
    run as tick_run,
)

# Frozen clock for tick_run() tests: Mon 08:05 ET — well past a 00:01 slot, so
# the slot is unambiguously due. Tests that exercise tick_run() against the real
# clock flake when CI runs near the 00:00 boundary (the missed-window math is
# time-of-day-dependent), so they patch schedule_tick._now to this value.
_FROZEN_NOW = datetime(2026, 5, 11, 8, 5, tzinfo=ZoneInfo("America/New_York"))


@pytest.fixture(autouse=True)
def _no_run_going(monkeypatch):
    """A slot offered again waits while another run is going (_run_busy). The fakes here spawn PID 42,
    which _starting_run would look up with ps on this machine: say no run is going unless a test says so."""
    monkeypatch.setattr("scout.scripts.schedule_tick._run_busy", lambda *_a: False)


# Helper for synthesizing slots in tests.
def _slot(
    key: str,
    *,
    type_: SlotType = SlotType.CONSOLIDATION,
    fires_at: str = "11:00",
    weekdays: tuple = ("Mon", "Tue", "Wed", "Thu", "Fri"),
    missed_window_hours: int = 2,
    on_miss: OnMissPolicy = OnMissPolicy.COLLAPSE,
    cooldown_minutes: int = 90,
) -> Slot:
    return Slot(
        key=key,
        type=type_,
        runner="run-scout.sh",
        fires_at_local=fires_at,
        weekdays=weekdays,
        missed_window_hours=missed_window_hours,
        on_miss=on_miss,
        cooldown_minutes=cooldown_minutes,
    )


# 0. candidates_by_key: indexer used by callers to look up candidate metadata.


def test_candidates_by_key_indexes_by_slot_key():
    sched = load_default_schedule()
    et = ZoneInfo("America/New_York")
    target = datetime(2026, 5, 11, 8, 0, tzinfo=et)
    cand = SlotCandidate(
        slot_key="morning-briefing",
        slot=sched["morning-briefing"],
        target=target,
        last_fire=None,
    )
    indexed = candidates_by_key([cand])
    assert indexed["morning-briefing"].target == target


# 1. compute_due_slots: only slots whose target time has passed and last fire is older than today's target.


def test_compute_due_slots_includes_slot_past_target_with_no_prior_fire():
    sched = load_default_schedule()
    et = ZoneInfo("America/New_York")
    now = datetime(2026, 5, 11, 11, 30, tzinfo=et)
    last_fire = {}
    candidates = _compute_due_slots(sched, last_fire, now)
    keys = {c.slot_key for c in candidates}
    assert "morning-briefing" in keys
    assert "morning-consolidation" in keys
    assert "midday-consolidation" not in keys


def test_compute_due_slots_skips_slot_within_cooldown():
    sched = load_default_schedule()
    et = ZoneInfo("America/New_York")
    now = datetime(2026, 5, 11, 11, 30, tzinfo=et)
    last_fire = {"morning-consolidation": now - timedelta(minutes=30)}
    candidates = _compute_due_slots(sched, last_fire, now)
    assert "morning-consolidation" not in {c.slot_key for c in candidates}


def test_compute_due_slots_excludes_slot_with_today_fire():
    sched = load_default_schedule()
    et = ZoneInfo("America/New_York")
    now = datetime(2026, 5, 11, 11, 30, tzinfo=et)
    last_fire = {"morning-consolidation": datetime(2026, 5, 11, 11, 5, tzinfo=et)}
    candidates = _compute_due_slots(sched, last_fire, now)
    assert "morning-consolidation" not in {c.slot_key for c in candidates}


# 2. apply_miss_rules: on_miss policy + missed_window + collapse-within-type semantics.


def test_apply_miss_rules_fire_within_window():
    sched = load_default_schedule()
    et = ZoneInfo("America/New_York")
    now = datetime(2026, 5, 11, 11, 30, tzinfo=et)
    candidate = SlotCandidate(
        slot_key="morning-briefing",
        slot=sched["morning-briefing"],
        target=datetime(2026, 5, 11, 8, 0, tzinfo=et),
        last_fire=None,
    )
    decisions = _apply_miss_rules([candidate], now=now)
    assert decisions["morning-briefing"].action == "fire"


def test_apply_miss_rules_fire_outside_window_skips():
    sched = load_default_schedule()
    et = ZoneInfo("America/New_York")
    now = datetime(2026, 5, 11, 14, 0, tzinfo=et)
    candidate = SlotCandidate(
        slot_key="morning-briefing",
        slot=sched["morning-briefing"],
        target=datetime(2026, 5, 11, 8, 0, tzinfo=et),
        last_fire=None,
    )
    decisions = _apply_miss_rules([candidate], now=now)
    assert decisions["morning-briefing"].action == "skip"
    assert "stale" in decisions["morning-briefing"].reason


def _skip_slot() -> Slot:
    """A research-shaped `on_miss: skip` slot, independent of the shipped defaults.

    The defaults no longer use `skip` (see #193), but the policy remains
    supported for vaults whose seeded schedule.yaml still sets it, so these
    tests synthesize the slot rather than reading it out of the defaults.
    """
    return _slot(
        "research",
        type_=SlotType.RESEARCH,
        fires_at="14:00",
        missed_window_hours=4,
        on_miss=OnMissPolicy.SKIP,
        cooldown_minutes=240,
    )


def test_apply_miss_rules_skip_policy_fires_when_exactly_on_time():
    """Regression for #193: `on_miss: skip` must mean "don't fire *late*", not "never fire".

    `_compute_due_slots` only ever yields candidates whose target has already
    passed, so a SKIP branch that skips unconditionally leaves no code path by
    which the slot can fire — every dreaming and research session was
    permanently inert. `now == target` is the tightest possible case.
    """
    et = ZoneInfo("America/New_York")
    target = datetime(2026, 5, 11, 14, 0, tzinfo=et)
    candidate = SlotCandidate(
        slot_key="research",
        slot=_skip_slot(),
        target=target,
        last_fire=None,
    )
    decisions = _apply_miss_rules([candidate], now=target)
    assert decisions["research"].action == "fire"


def test_apply_miss_rules_skip_policy_fires_within_window():
    """A skip-policy slot still fires while inside `missed_window_hours`.

    The 5-minute tick interval means a tick almost never lands exactly on the
    target, so "on time" has to tolerate at least one tick of latency; the
    per-slot window is what bounds it.
    """
    et = ZoneInfo("America/New_York")
    now = datetime(2026, 5, 11, 14, 30, tzinfo=et)
    candidate = SlotCandidate(
        slot_key="research",
        slot=_skip_slot(),
        target=datetime(2026, 5, 11, 14, 0, tzinfo=et),
        last_fire=None,
    )
    decisions = _apply_miss_rules([candidate], now=now)
    assert decisions["research"].action == "fire"


def test_apply_miss_rules_skip_policy_skips_after_window():
    """Beyond `missed_window_hours` a skip-policy slot goes stale, as before."""
    et = ZoneInfo("America/New_York")
    # missed_window_hours=4 → 18:00 is the edge; 18:01 is past it.
    now = datetime(2026, 5, 11, 18, 1, tzinfo=et)
    candidate = SlotCandidate(
        slot_key="research",
        slot=_skip_slot(),
        target=datetime(2026, 5, 11, 14, 0, tzinfo=et),
        last_fire=None,
    )
    decisions = _apply_miss_rules([candidate], now=now)
    assert decisions["research"].action == "skip"
    assert decisions["research"].reason == "stale-after-window"


def test_skip_policy_slot_can_fire_through_composed_pipeline():
    """Composed-path guard for #193.

    The original test hand-built a `SlotCandidate`, so it never exercised the
    interaction that caused the bug: `_compute_due_slots` guarantees
    `now >= target`, which made the unconditional SKIP branch unreachable-by-
    fire. Driving both functions together is what actually pins the fix.
    """
    et = ZoneInfo("America/New_York")
    sched = Schedule({"research": _skip_slot()})
    now = datetime(2026, 5, 11, 14, 2, tzinfo=et)  # one tick past target
    decisions = _apply_miss_rules(_compute_due_slots(sched, {}, now), now=now)
    assert decisions["research"].action == "fire"


def test_default_schedule_has_no_permanently_inert_slots():
    """Every shipped slot must be able to fire at some tick during a full week.

    Guards the class of bug in #193 at the schedule level: a policy/config
    combination that can never produce `action="fire"` is a silent total
    failure of that session type, which is exactly what went unnoticed for
    three months.
    """
    tz = ZoneInfo("America/New_York")
    sched = load_default_schedule()
    # Mon 2026-05-11 .. Sun 2026-05-17, sampled every 5 min (the real tick interval).
    start = datetime(2026, 5, 11, 0, 0, tzinfo=tz)
    ever_fired: set[str] = set()
    for step in range(7 * 24 * 12):
        now = start + timedelta(minutes=5 * step)
        for key, decision in _apply_miss_rules(_compute_due_slots(sched, {}, now), now=now).items():
            if decision.action == "fire":
                ever_fired.add(key)
    never_fires = set(sched.keys()) - ever_fired
    assert not never_fires, f"slots that can never fire: {sorted(never_fires)}"


def test_apply_miss_rules_collapse_within_type_fires_only_latest():
    sched = load_default_schedule()
    et = ZoneInfo("America/New_York")
    now = datetime(2026, 5, 11, 17, 30, tzinfo=et)
    morning = SlotCandidate(
        "morning-consolidation",
        sched["morning-consolidation"],
        target=datetime(2026, 5, 11, 11, 0, tzinfo=et),
        last_fire=None,
    )
    midday = SlotCandidate(
        "midday-consolidation",
        sched["midday-consolidation"],
        target=datetime(2026, 5, 11, 13, 0, tzinfo=et),
        last_fire=None,
    )
    afternoon = SlotCandidate(
        "afternoon-consolidation",
        sched["afternoon-consolidation"],
        target=datetime(2026, 5, 11, 17, 0, tzinfo=et),
        last_fire=None,
    )
    decisions = _apply_miss_rules([morning, midday, afternoon], now=now)
    assert decisions["afternoon-consolidation"].action == "fire"
    assert decisions["morning-consolidation"].action == "skip"
    assert "collapsed-into=afternoon-consolidation" in decisions["morning-consolidation"].reason
    assert decisions["midday-consolidation"].action == "skip"


def test_apply_miss_rules_collapse_respects_window_for_oldest():
    sched = load_default_schedule()
    et = ZoneInfo("America/New_York")
    now = datetime(2026, 5, 11, 19, 30, tzinfo=et)
    morning = SlotCandidate(
        "morning-consolidation",
        sched["morning-consolidation"],
        target=datetime(2026, 5, 11, 11, 0, tzinfo=et),
        last_fire=None,
    )
    evening = SlotCandidate(
        "evening-consolidation",
        sched["evening-consolidation"],
        target=datetime(2026, 5, 11, 19, 0, tzinfo=et),
        last_fire=None,
    )
    decisions = _apply_miss_rules([morning, evening], now=now)
    assert decisions["evening-consolidation"].action == "fire"
    assert decisions["morning-consolidation"].action == "skip"


# 3. priority filter: at most one fire per tick.


def test_apply_miss_rules_never_collapses_into_a_slot_whose_window_has_closed():
    """The later slot's shorter window had closed, so it was skipped as stale, and the earlier one, still in its
    own window, was skipped as collapsed into it: neither ran."""
    et = ZoneInfo("America/New_York")
    early = _slot("early", fires_at="11:00", missed_window_hours=8)
    late = _slot("late", fires_at="13:00", missed_window_hours=1)
    earliest = _slot("earliest", fires_at="09:00", missed_window_hours=8)
    decisions = _apply_miss_rules(
        [
            SlotCandidate("late", late, datetime(2026, 5, 11, 13, 0, tzinfo=et), None),
            SlotCandidate("early", early, datetime(2026, 5, 11, 11, 0, tzinfo=et), None),
            SlotCandidate("earliest", earliest, datetime(2026, 5, 11, 9, 0, tzinfo=et), None),
        ],
        now=datetime(2026, 5, 11, 15, 5, tzinfo=et),
    )
    assert decisions["early"].action == "fire"
    assert (decisions["late"].action, decisions["late"].reason) == ("skip", "stale-after-window")
    assert (decisions["earliest"].action, decisions["earliest"].reason) == ("skip", "collapsed-into=early")


def test_filter_winner_by_priority_picks_briefing_over_consolidation():
    sched = load_default_schedule()
    decisions = {
        "morning-briefing": Decision(action="fire"),
        "afternoon-consolidation": Decision(action="fire"),
    }
    winner = _filter_winner_by_priority(sched, decisions)
    assert winner == "morning-briefing"


def test_filter_winner_by_priority_picks_consolidation_when_no_briefing():
    sched = load_default_schedule()
    decisions = {
        "afternoon-consolidation": Decision(action="fire"),
        "dreaming-evening": Decision(action="fire"),
    }
    winner = _filter_winner_by_priority(sched, decisions)
    assert winner == "afternoon-consolidation"


def test_filter_winner_returns_none_when_no_fire_decisions():
    sched = load_default_schedule()
    decisions = {
        "morning-briefing": Decision(action="skip", reason="stale"),
    }
    assert _filter_winner_by_priority(sched, decisions) is None


# 4. network probe.


def test_network_ready_returns_true_when_probe_succeeds():
    with patch("scout.scripts.schedule_tick.socket.create_connection") as mock_conn:
        mock_conn.return_value.__enter__ = lambda s: None
        mock_conn.return_value.__exit__ = lambda *args: None
        assert _network_ready(retries=1, sleep_seconds=0) is True


def test_network_ready_returns_false_after_exhausting_retries():
    with patch("scout.scripts.schedule_tick.socket.create_connection", side_effect=OSError("dns")):
        assert _network_ready(retries=2, sleep_seconds=0) is False


# 5. tracker reading.


def test_read_last_fire_index_extracts_per_slot_last_ts(tmp_path):
    log_dir = tmp_path / ".scout-logs"
    log_dir.mkdir()
    tracker = log_dir / "usage-tracker.jsonl"
    tracker.write_text(
        '{"ts":"2026-05-11T12:00:00Z","type":"briefing","scout_mode":"morning-briefing"}\n'
        '{"ts":"2026-05-11T15:00:00Z","type":"consolidation","scout_mode":"morning-consolidation"}\n'
        '{"ts":"2026-05-11T17:00:00Z","type":"consolidation","scout_mode":"afternoon-consolidation"}\n'
    )
    index = _read_last_fire_index(tracker)
    assert "morning-briefing" in index
    assert "afternoon-consolidation" in index
    assert index["morning-briefing"] < index["afternoon-consolidation"]


def test_read_last_fire_index_is_empty_when_tracker_missing(tmp_path):
    assert _read_last_fire_index(tmp_path / "no.jsonl") == {}


def test_read_last_fire_index_applies_legacy_mode_rename(tmp_path):
    """Legacy session-tokens.jsonl with old mode names → renamed to new slot keys."""
    log_dir = tmp_path / ".scout-logs"
    log_dir.mkdir()
    session_tokens = log_dir / "session-tokens.jsonl"
    session_tokens.write_text(
        '{"ts":"2026-05-11T15:00:00Z","scout_mode":"consolidation-11am"}\n'
        '{"ts":"2026-05-11T17:00:00Z","scout_mode":"consolidation-1pm"}\n'
        '{"ts":"2026-05-11T21:00:00Z","scout_mode":"morning-briefing"}\n'
    )
    tracker = log_dir / "usage-tracker.jsonl"
    tracker.write_text("")
    index = _read_last_fire_index(tracker)
    # Old names mapped to new keys.
    assert "morning-consolidation" in index
    assert "midday-consolidation" in index
    assert "morning-briefing" in index
    assert "consolidation-11am" not in index  # not present under old name


def test_read_last_fire_index_falls_through_legacy_usage_tracker_rows(tmp_path):
    """Legacy usage-tracker rows lacking scout_mode are silently skipped."""
    log_dir = tmp_path / ".scout-logs"
    log_dir.mkdir()
    tracker = log_dir / "usage-tracker.jsonl"
    tracker.write_text(
        # Pre-Plan-5 rows from write-session-cost.sh / heartbeat.sh (no scout_mode):
        '{"ts":"2026-05-01T12:00:00Z","type":"briefing","budget_cap":150}\n'
        '{"ts":"2026-05-01T13:00:00Z","type":"heartbeat","source":"heartbeat"}\n'
    )
    index = _read_last_fire_index(tracker)
    assert index == {}  # silently skipped; no error


# 5b. Cached last-fire index (perf fix for #73).
#
# The cache lives at .scout-state/last-fire.json and is keyed by the mtimes
# of both usage-tracker.jsonl and session-tokens.jsonl. The fast path returns
# the cached dict in O(slots); a miss/staleness falls through to the full
# JSONL scan via _read_last_fire_index and rewrites the cache.


def _make_tracker(tmp_path):
    log_dir = tmp_path / ".scout-logs"
    log_dir.mkdir(exist_ok=True)
    state_dir = tmp_path / ".scout-state"
    state_dir.mkdir(exist_ok=True)
    tracker = log_dir / "usage-tracker.jsonl"
    tracker.write_text(
        '{"ts":"2026-05-11T12:00:00Z","type":"briefing","scout_mode":"morning-briefing"}\n'
        '{"ts":"2026-05-11T17:00:00Z","type":"consolidation","scout_mode":"afternoon-consolidation"}\n'
    )
    return tracker, state_dir


def test_get_last_fire_index_writes_cache_on_first_call(tmp_path):
    tracker, state_dir = _make_tracker(tmp_path)
    assert not (state_dir / "last-fire.json").exists()

    index = _get_last_fire_index(state_dir, tracker)

    assert "morning-briefing" in index
    assert "afternoon-consolidation" in index
    # Cache was written so the next call doesn't scan again.
    assert (state_dir / "last-fire.json").exists()


def test_get_last_fire_index_uses_cache_when_mtimes_match(tmp_path):
    """Cache hit: source files unchanged since warm-up → cache is honoured."""
    tracker, state_dir = _make_tracker(tmp_path)

    # Warm the cache.
    _get_last_fire_index(state_dir, tracker)

    # If we corrupt the underlying JSONL but leave its mtime untouched,
    # the cache should still serve the previously-extracted index without
    # re-scanning — that's the whole point of the cache.
    original_mtime_ns = tracker.stat().st_mtime_ns
    tracker.write_bytes(b"not-json garbage that would raise on rescan\n")
    os.utime(tracker, ns=(original_mtime_ns, original_mtime_ns))

    session_tokens = tracker.parent / "session-tokens.jsonl"
    cached = _load_last_fire_cache(state_dir, tracker, session_tokens)
    assert cached is not None
    assert "morning-briefing" in cached
    assert "afternoon-consolidation" in cached


def test_get_last_fire_index_invalidates_cache_on_tracker_change(tmp_path):
    tracker, state_dir = _make_tracker(tmp_path)
    _get_last_fire_index(state_dir, tracker)  # warm

    # Append a new row → tracker mtime bumps → cache should be invalidated.
    with tracker.open("a", encoding="utf-8") as f:
        f.write('{"ts":"2026-05-12T08:00:00Z","type":"briefing","scout_mode":"morning-briefing"}\n')

    session_tokens = tracker.parent / "session-tokens.jsonl"
    assert _load_last_fire_cache(state_dir, tracker, session_tokens) is None

    # _get_last_fire_index detects the staleness and rebuilds.
    fresh = _get_last_fire_index(state_dir, tracker)
    # The newer 2026-05-12 row wins over the cached 2026-05-11 row.
    assert fresh["morning-briefing"].day == 12


def test_get_last_fire_index_invalidates_cache_on_session_tokens_change(tmp_path):
    tracker, state_dir = _make_tracker(tmp_path)
    _get_last_fire_index(state_dir, tracker)  # warm

    # Touching session-tokens.jsonl must also invalidate the cache, since
    # _read_last_fire_index reads both files.
    session_tokens = tracker.parent / "session-tokens.jsonl"
    session_tokens.write_text('{"ts":"2026-05-13T09:00:00Z","scout_mode":"morning-briefing"}\n')

    assert _load_last_fire_cache(state_dir, tracker, session_tokens) is None
    fresh = _get_last_fire_index(state_dir, tracker)
    assert fresh["morning-briefing"].day == 13


def test_load_last_fire_cache_rejects_wrong_schema_version(tmp_path):
    state_dir = tmp_path / ".scout-state"
    state_dir.mkdir()
    tracker = tmp_path / "usage-tracker.jsonl"
    tracker.write_text("")
    session_tokens = tracker.parent / "session-tokens.jsonl"

    # Hand-write a cache file with a bad schema version.
    (state_dir / "last-fire.json").write_text(
        json.dumps(
            {
                "schema_version": 999,
                "tracker_mtime_ns": tracker.stat().st_mtime_ns,
                "session_tokens_mtime_ns": None,
                "last_fire": {"morning-briefing": "2026-05-11T12:00:00Z"},
            }
        )
    )
    assert _load_last_fire_cache(state_dir, tracker, session_tokens) is None


def test_load_last_fire_cache_handles_corrupt_json(tmp_path):
    state_dir = tmp_path / ".scout-state"
    state_dir.mkdir()
    tracker = tmp_path / "usage-tracker.jsonl"
    tracker.write_text("")
    session_tokens = tracker.parent / "session-tokens.jsonl"

    (state_dir / "last-fire.json").write_text("{not valid json")
    # Corrupt cache must not raise — it returns None and the caller rebuilds.
    assert _load_last_fire_cache(state_dir, tracker, session_tokens) is None


def test_write_last_fire_cache_round_trip(tmp_path):
    state_dir = tmp_path / ".scout-state"
    state_dir.mkdir()
    tracker = tmp_path / "usage-tracker.jsonl"
    tracker.write_text("")
    session_tokens = tracker.parent / "session-tokens.jsonl"

    et = ZoneInfo("America/New_York")
    original = {
        "morning-briefing": datetime(2026, 5, 11, 8, 0, tzinfo=et),
        "afternoon-consolidation": datetime(2026, 5, 11, 17, 0, tzinfo=et),
    }
    _write_last_fire_cache(state_dir, original, tracker, session_tokens)

    round_tripped = _load_last_fire_cache(state_dir, tracker, session_tokens)
    assert round_tripped is not None
    # Timestamps are normalised to UTC on write — compare as moments.
    assert round_tripped["morning-briefing"] == original["morning-briefing"]
    assert round_tripped["afternoon-consolidation"] == original["afternoon-consolidation"]


# Schedule.yaml mtime cache (#82). Reuses the parsed Schedule across ticks
# when the file hasn't changed — the dispatcher fires every 5 min and the
# schedule rarely moves, so the YAML parse was pure overhead.


def test_load_or_default_caches_parsed_schedule(tmp_path, monkeypatch):
    from scout.scripts import schedule_tick as st

    state = tmp_path / ".scout-state"
    state.mkdir()
    sched_path = state / "schedule.yaml"
    sched_path.write_text(
        "schema_version: 1\nslots:\n  smoke-slot:\n"
        "    type: manual\n    runner: run-scout.sh\n    fires_at_local: '00:01'\n"
        "    weekdays: [Mon, Tue, Wed, Thu, Fri, Sat, Sun]\n"
        "    missed_window_hours: 24\n    on_miss: skip\n    cooldown_minutes: 5\n"
    )
    # Clear cache from any prior test runs in this process.
    monkeypatch.setattr(st, "_SCHEDULE_CACHE", None)

    calls = {"n": 0}
    real_load = st.load_schedule

    def counting_load_schedule(path):
        calls["n"] += 1
        return real_load(path)

    monkeypatch.setattr(st, "load_schedule", counting_load_schedule)

    s1 = st._load_or_default(tmp_path)
    s2 = st._load_or_default(tmp_path)
    assert s1 is s2  # same parsed object, returned from cache
    assert calls["n"] == 1


def test_load_or_default_invalidates_cache_on_mtime_change(tmp_path, monkeypatch):
    from scout.scripts import schedule_tick as st

    state = tmp_path / ".scout-state"
    state.mkdir()
    sched_path = state / "schedule.yaml"
    sched_path.write_text(
        "schema_version: 1\nslots:\n  smoke-slot:\n"
        "    type: manual\n    runner: run-scout.sh\n    fires_at_local: '00:01'\n"
        "    weekdays: [Mon, Tue, Wed, Thu, Fri, Sat, Sun]\n"
        "    missed_window_hours: 24\n    on_miss: skip\n    cooldown_minutes: 5\n"
    )
    monkeypatch.setattr(st, "_SCHEDULE_CACHE", None)

    calls = {"n": 0}
    real_load = st.load_schedule

    def counting_load_schedule(path):
        calls["n"] += 1
        return real_load(path)

    monkeypatch.setattr(st, "load_schedule", counting_load_schedule)
    st._load_or_default(tmp_path)

    # Rewrite with a bumped mtime → cache miss → re-parse.
    import os

    new_ts = sched_path.stat().st_mtime_ns + 1_000_000_000
    sched_path.write_text(sched_path.read_text())  # touch contents
    os.utime(sched_path, ns=(new_ts, new_ts))

    st._load_or_default(tmp_path)
    assert calls["n"] == 2


# 6. End-to-end: run() emits Event and writes JSONL row.


def test_run_emits_schedule_tick_completed_event(tmp_path, monkeypatch):
    monkeypatch.setenv("SCOUT_DATA_DIR", str(tmp_path))
    (tmp_path / ".scout-state").mkdir()
    (tmp_path / ".scout-logs").mkdir()
    sched_path = tmp_path / ".scout-state" / "schedule.yaml"
    sched_path.write_text(
        "schema_version: 1\nslots:\n  smoke-slot:\n"
        "    type: manual\n    runner: run-scout.sh\n    fires_at_local: '00:01'\n"
        "    weekdays: [Mon, Tue, Wed, Thu, Fri, Sat, Sun]\n"
        "    missed_window_hours: 24\n    on_miss: skip\n    cooldown_minutes: 5\n"
    )
    with (
        patch("scout.scripts.schedule_tick._network_ready", return_value=True),
        patch("scout.scripts.schedule_tick.subprocess.Popen") as mock_popen,
    ):
        mock_popen.return_value.pid = 99999
        ev = tick_run()
    assert isinstance(ev, Event)
    assert ev.kind == "schedule.tick.completed"


def test_run_skips_when_network_offline(tmp_path, monkeypatch):
    monkeypatch.setenv("SCOUT_DATA_DIR", str(tmp_path))
    (tmp_path / ".scout-state").mkdir()
    (tmp_path / ".scout-logs").mkdir()
    sched_path = tmp_path / ".scout-state" / "schedule.yaml"
    sched_path.write_text(
        "schema_version: 1\nslots:\n  smoke-slot:\n"
        "    type: briefing\n    runner: run-scout.sh\n    fires_at_local: '00:01'\n"
        "    weekdays: [Mon, Tue, Wed, Thu, Fri, Sat, Sun]\n"
        "    missed_window_hours: 24\n    on_miss: fire\n    cooldown_minutes: 5\n"
    )
    with (
        patch("scout.scripts.schedule_tick._now", return_value=_FROZEN_NOW),
        patch("scout.scripts.schedule_tick._network_ready", return_value=False),
        patch("scout.scripts.schedule_tick.subprocess.Popen") as mock_popen,
    ):
        ev = tick_run()
    mock_popen.assert_not_called()
    assert ev.kind == "schedule.tick.completed"
    skipped_log = next((tmp_path / ".scout-logs").glob("schedule-events-*.jsonl"), None)
    assert skipped_log is not None
    events = [json.loads(line) for line in skipped_log.read_text().splitlines()]
    skip_kinds = [e for e in events if e["kind"] == "slot.skipped"]
    assert any("network-offline" in (e.get("payload") or {}).get("reason", "") for e in skip_kinds)


def test_run_lock_held_returns_quickly(tmp_path, monkeypatch):
    """Concurrency guard: a held flock causes the second tick to early-exit."""
    import fcntl

    monkeypatch.setenv("SCOUT_DATA_DIR", str(tmp_path))
    (tmp_path / ".scout-state").mkdir()
    (tmp_path / ".scout-logs").mkdir()
    lock_path = tmp_path / ".scout-state" / ".schedule-tick.lock"
    lock_path.touch()
    with open(lock_path, "w") as held:
        fcntl.flock(held.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
        ev = tick_run()
    assert ev.kind == "schedule.tick.skipped"
    assert ev.payload.get("reason") == "lock_held"


# 7. v0.5+ event-taxonomy compliance: payload fields per spec §9.


def test_slot_fired_event_has_full_payload_per_v0_5_spec(tmp_path, monkeypatch):
    """slot.fired payload must contain every v0.5+ spec field."""
    monkeypatch.setenv("SCOUT_DATA_DIR", str(tmp_path))
    (tmp_path / ".scout-state").mkdir()
    (tmp_path / ".scout-logs").mkdir()
    sched_path = tmp_path / ".scout-state" / "schedule.yaml"
    sched_path.write_text(
        "schema_version: 1\nslots:\n  smoke-slot:\n"
        "    type: briefing\n    runner: run-scout.sh\n    fires_at_local: '00:01'\n"
        "    weekdays: [Mon, Tue, Wed, Thu, Fri, Sat, Sun]\n"
        "    missed_window_hours: 24\n    on_miss: fire\n    cooldown_minutes: 5\n"
    )
    with (
        patch("scout.scripts.schedule_tick._now", return_value=_FROZEN_NOW),
        patch("scout.scripts.schedule_tick._network_ready", return_value=True),
        patch("scout.scripts.schedule_tick.subprocess.Popen") as mock_popen,
    ):
        mock_popen.return_value.pid = 42
        tick_run()
    log = next((tmp_path / ".scout-logs").glob("schedule-events-*.jsonl"))
    rows = [json.loads(line) for line in log.read_text().splitlines() if line.strip()]
    fired_events = [r for r in rows if r["kind"] == "slot.fired"]
    assert len(fired_events) == 1
    payload = fired_events[0]["payload"]
    # All v0.5+ spec fields present.
    for f in ("slot_key", "slot_type", "target_local", "target_utc", "runner", "pid_spawned"):
        assert f in payload, f"{f} missing from slot.fired payload: {payload}"
    assert fired_events[0]["source"] == "cli:schedule_tick"


def _tick_at(tmp_path: Path, now: datetime) -> list[dict]:
    """Run one tick at ``now`` and return the ``slot.fired`` payloads logged so far."""
    with (
        patch("scout.scripts.schedule_tick._now", return_value=now),
        patch("scout.scripts.schedule_tick._network_ready", return_value=True),
        patch("scout.scripts.schedule_tick.subprocess.Popen") as mock_popen,
    ):
        mock_popen.return_value.pid = 42
        tick_run()
    rows = [
        json.loads(line)
        for log in sorted((tmp_path / ".scout-logs").glob("schedule-events-*.jsonl"))
        for line in log.read_text().splitlines()
        if line.strip()
    ]
    return [r["payload"] for r in rows if r["kind"] == "slot.fired"]


def _record_outcome(
    tmp_path: Path, finished: datetime, outcome: str, failure_class: str, trigger: str = "schedule", **extra: object
) -> None:
    """A run-outcomes.jsonl row as run-outcome.sh writes it."""
    row = {
        "slot": "smoke-slot",
        "mode": "smoke-slot",
        "started_at": int(finished.timestamp()) - 60,
        "finished_at": int(finished.timestamp()),
        "exit_code": 1 if outcome == "failed" else 0,
        "outcome": outcome,
        "failure_class": failure_class,
        "trigger": trigger,
        **extra,
    }
    with (tmp_path / ".scout-logs" / "run-outcomes.jsonl").open("a", encoding="utf-8") as f:
        f.write(json.dumps(row) + "\n")


def test_a_fired_slot_whose_run_did_not_happen_fires_again(tmp_path, monkeypatch):
    """#919: the fire is recorded at spawn, so a run that failed before its
    session started, or lost the wait for the lock, used to spend the slot."""
    monkeypatch.setenv("SCOUT_DATA_DIR", str(tmp_path))
    (tmp_path / ".scout-state").mkdir()
    (tmp_path / ".scout-logs").mkdir()
    (tmp_path / ".scout-state" / "schedule.yaml").write_text(
        "schema_version: 1\nslots:\n  smoke-slot:\n"
        "    type: briefing\n    runner: run-scout.sh\n    fires_at_local: '08:00'\n"
        "    weekdays: [Mon, Tue, Wed, Thu, Fri, Sat, Sun]\n"
        "    missed_window_hours: 4\n    on_miss: fire\n    cooldown_minutes: 60\n"
    )
    t0 = _FROZEN_NOW  # 08:05
    assert [p.get("attempt") for p in _tick_at(tmp_path, t0)] == [None]
    # Still running: nothing to judge yet.
    assert len(_tick_at(tmp_path, t0 + timedelta(minutes=5))) == 1
    # It failed in the sign-in race a minute after it started. Ten minutes later the slot fires again.
    _record_outcome(tmp_path, t0 + timedelta(minutes=1), "failed", "auth_race")
    assert len(_tick_at(tmp_path, t0 + timedelta(minutes=10))) == 1
    fired = _tick_at(tmp_path, t0 + timedelta(minutes=15))
    assert [p.get("attempt") for p in fired] == [None, 2]
    assert fired[1]["target_local"] == fired[0]["target_local"]
    # The second run lost the wait for the lock; the third ran.
    _record_outcome(tmp_path, t0 + timedelta(minutes=50), "skipped_lock", "")
    assert [p.get("attempt") for p in _tick_at(tmp_path, t0 + timedelta(minutes=65))] == [None, 2, 3]
    _record_outcome(tmp_path, t0 + timedelta(minutes=90), "ok", "ok")
    assert len(_tick_at(tmp_path, t0 + timedelta(minutes=120))) == 3


def test_a_fired_slot_is_offered_again_twice_at_most(tmp_path, monkeypatch):
    monkeypatch.setenv("SCOUT_DATA_DIR", str(tmp_path))
    (tmp_path / ".scout-state").mkdir()
    (tmp_path / ".scout-logs").mkdir()
    (tmp_path / ".scout-state" / "schedule.yaml").write_text(
        "schema_version: 1\nslots:\n  smoke-slot:\n"
        "    type: briefing\n    runner: run-scout.sh\n    fires_at_local: '08:00'\n"
        "    weekdays: [Mon, Tue, Wed, Thu, Fri, Sat, Sun]\n"
        "    missed_window_hours: 4\n    on_miss: fire\n    cooldown_minutes: 60\n"
    )
    t0 = _FROZEN_NOW
    for n, minutes in enumerate((0, 15, 30), start=1):
        assert len(_tick_at(tmp_path, t0 + timedelta(minutes=minutes))) == n
        _record_outcome(tmp_path, t0 + timedelta(minutes=minutes + 1), "failed", "auth_race")
    for minutes in (45, 60, 120):
        assert len(_tick_at(tmp_path, t0 + timedelta(minutes=minutes))) == 3


def test_run_now_failing_after_the_slot_ran_does_not_fire_it_again(tmp_path, monkeypatch):
    """The scheduled run ended ok. Run now then failed before its session started.
    The next ticks must not start a third run of the slot."""
    from scout.scripts.schedule_tick import fire_now

    monkeypatch.setenv("SCOUT_DATA_DIR", str(tmp_path))
    (tmp_path / ".scout-state").mkdir()
    (tmp_path / ".scout-logs").mkdir()
    (tmp_path / ".scout-state" / "schedule.yaml").write_text(
        "schema_version: 1\nslots:\n  smoke-slot:\n"
        "    type: briefing\n    runner: run-scout.sh\n    fires_at_local: '08:00'\n"
        "    weekdays: [Mon, Tue, Wed, Thu, Fri, Sat, Sun]\n"
        "    missed_window_hours: 4\n    on_miss: fire\n    cooldown_minutes: 60\n"
    )
    t0 = _FROZEN_NOW  # 08:05
    assert len(_tick_at(tmp_path, t0)) == 1
    _record_outcome(tmp_path, t0 + timedelta(minutes=35), "ok", "ok")
    with (
        patch("scout.scripts.schedule_tick._now", return_value=t0 + timedelta(minutes=55)),
        patch("scout.scripts.schedule_tick.subprocess.Popen") as mock_popen,
    ):
        mock_popen.return_value.pid = 43
        assert fire_now("smoke-slot").kind == "slot.fired"
    _record_outcome(tmp_path, t0 + timedelta(minutes=56), "failed", "auth_race", trigger="manual")
    for minutes in (67, 72, 120):
        fired = _tick_at(tmp_path, t0 + timedelta(minutes=minutes))
        assert [p.get("attempt") for p in fired if not p.get("manual")] == [None], minutes


def _tick_with_events_at(tmp_path: Path, now: datetime) -> list[dict]:
    """``_tick_at``, with the tick's ``spawn`` event stamped at ``now`` too (run_steps reads the real clock)."""
    with patch("scout.run_steps.now_ms", return_value=int(now.timestamp() * 1000)):
        return _tick_at(tmp_path, now)


def _killed_in_lock_wait(tmp_path: Path, run_id: str, at: datetime) -> None:
    """The events a runner writes before it is killed while it waits for the session lock (no ledger row)."""
    ts = at.astimezone(UTC).strftime("%Y-%m-%dT%H:%M:%S.000Z")
    with (tmp_path / ".scout-logs" / "run-events.jsonl").open("a", encoding="utf-8") as f:
        for step in ("run", "lock"):
            f.write(json.dumps({"ts": ts, "event": "start", "step": step, "run_id": run_id, "pid": 4242}) + "\n")


def test_a_fire_whose_runner_was_killed_before_its_session_fires_again(tmp_path, monkeypatch):
    """#919: a runner killed while it waited for the lock leaves no ledger row. Its events show it never reached
    its session, so the slot fires again; a run killed every time is started three times at most."""
    from scout.scripts.schedule_tick import explain

    _vault(tmp_path, monkeypatch, _slot_yaml("smoke-slot", "briefing", "08:00", 4, cooldown=60))
    monkeypatch.setattr("scout.scripts.schedule_tick._pid_alive", lambda _pid: False)
    t0 = _FROZEN_NOW  # 08:05
    fired = _tick_with_events_at(tmp_path, t0)
    assert [p.get("attempt") for p in fired] == [None]
    _killed_in_lock_wait(tmp_path, fired[0]["run_id"], t0 + timedelta(seconds=5))
    with patch("scout.scripts.schedule_tick._now", return_value=t0 + timedelta(minutes=5)):
        waiting = explain()
    assert (
        "its run stopped in its lock step at 08:05, before a session, and left no row; offered again from 08:15"
        in waiting
    )
    assert len(_tick_with_events_at(tmp_path, t0 + timedelta(minutes=5))) == 1
    fired = _tick_with_events_at(tmp_path, t0 + timedelta(minutes=20))
    assert [p.get("attempt") for p in fired] == [None, 2]
    _killed_in_lock_wait(tmp_path, fired[-1]["run_id"], t0 + timedelta(minutes=20, seconds=5))
    fired = _tick_with_events_at(tmp_path, t0 + timedelta(minutes=35))
    assert [p.get("attempt") for p in fired] == [None, 2, 3]
    _killed_in_lock_wait(tmp_path, fired[-1]["run_id"], t0 + timedelta(minutes=35, seconds=5))
    for minutes in (50, 65, 120):
        assert len(_tick_with_events_at(tmp_path, t0 + timedelta(minutes=minutes))) == 3


def test_a_fire_whose_runner_reached_its_session_never_fires_again(tmp_path, monkeypatch):
    _vault(tmp_path, monkeypatch, _slot_yaml("smoke-slot", "briefing", "08:00", 4, cooldown=60))
    monkeypatch.setattr("scout.scripts.schedule_tick._pid_alive", lambda _pid: False)
    t0 = _FROZEN_NOW
    fired = _tick_with_events_at(tmp_path, t0)
    _killed_in_lock_wait(tmp_path, fired[0]["run_id"], t0 + timedelta(seconds=5))
    ts = (t0 + timedelta(minutes=1)).astimezone(UTC).strftime("%Y-%m-%dT%H:%M:%S.000Z")
    session = {"ts": ts, "event": "start", "step": "session", "run_id": fired[0]["run_id"], "pid": 4242}
    with (tmp_path / ".scout-logs" / "run-events.jsonl").open("a", encoding="utf-8") as f:
        f.write(json.dumps(session) + "\n")
    for minutes in (20, 60, 180):
        assert len(_tick_with_events_at(tmp_path, t0 + timedelta(minutes=minutes))) == 1


def test_a_killed_run_and_the_runs_after_it_share_the_cap(tmp_path, monkeypatch):
    """Review of #1075: killed, then skipped_lock twice. The rows alone counted two runs and started a fourth."""
    _vault(tmp_path, monkeypatch, _slot_yaml("smoke-slot", "briefing", "08:00", 4, cooldown=60))
    monkeypatch.setattr("scout.scripts.schedule_tick._pid_alive", lambda _pid: False)
    t0 = _FROZEN_NOW
    fired = _tick_with_events_at(tmp_path, t0)
    _killed_in_lock_wait(tmp_path, fired[0]["run_id"], t0 + timedelta(seconds=5))
    fired = _tick_with_events_at(tmp_path, t0 + timedelta(minutes=20))
    assert [p.get("attempt") for p in fired] == [None, 2]
    _record_outcome(tmp_path, t0 + timedelta(minutes=21), "skipped_lock", "", run_id=fired[-1]["run_id"])
    fired = _tick_with_events_at(tmp_path, t0 + timedelta(minutes=35))
    assert [p.get("attempt") for p in fired] == [None, 2, 3]
    _record_outcome(tmp_path, t0 + timedelta(minutes=36), "skipped_lock", "", run_id=fired[-1]["run_id"])
    for minutes in (50, 65, 120):
        assert len(_tick_with_events_at(tmp_path, t0 + timedelta(minutes=minutes))) == 3


def test_a_start_the_tick_could_not_record_ends_no_tick_and_is_counted(tmp_path, monkeypatch, capsys):
    """The runner started, then the disk filled up and recording its fire failed: the tick still ends, says it
    started, and the slot is not started again on the next ticks."""
    _vault(tmp_path, monkeypatch, _slot_yaml("smoke-slot", "briefing", "08:00", 4, cooldown=0))
    t0 = _FROZEN_NOW
    with patch("scout.scripts.schedule_tick._record_fire", side_effect=OSError("disk full")):
        fired = _tick_with_events_at(tmp_path, t0)
    assert [p["slot_key"] for p in fired] == ["smoke-slot"]
    assert "smoke-slot started, but usage-tracker.jsonl could not be written: disk full" in capsys.readouterr().err
    for minutes in (5, 60):
        assert len(_tick_with_events_at(tmp_path, t0 + timedelta(minutes=minutes))) == 1


@pytest.mark.parametrize("how", ["tick", "run now"])
def test_no_run_starts_while_its_fire_cannot_be_recorded(tmp_path, monkeypatch, how):
    """A usage tracker that belongs to root (after a sudo) or was restored read-only: a fire recorded nowhere was
    started again by every tick of its window, and the budget check never saw the cost."""
    from scout.scripts.schedule_tick import fire_now

    _vault(tmp_path, monkeypatch, _slot_yaml("smoke-slot", "briefing", "08:00", 4, cooldown=0))
    tracker = tmp_path / ".scout-logs" / "usage-tracker.jsonl"
    real = safe_write.open_append

    def refused(path, **kw):
        if Path(path) == tracker:
            raise PermissionError(13, "Permission denied", str(path))
        return real(path, **kw)

    with (
        patch("scout.scripts.schedule_tick._now", return_value=_FROZEN_NOW),
        patch("scout.scripts.schedule_tick._network_ready", return_value=True),
        patch("scout.scripts.schedule_tick.subprocess.Popen") as popen,
        patch("scout.safe_write.open_append", refused),
    ):
        if how == "tick":
            assert tick_run().kind == "schedule.tick.completed"
        else:
            assert fire_now("smoke-slot").kind == "slot.fire_failed"
        popen.assert_not_called()
    (failed,) = _events(tmp_path, "slot.fire_failed")
    assert failed["error"].startswith("UnrecordedSpawn: slot smoke-slot: usage-tracker.jsonl can't be written")
    # The file can be written again: the slot starts, once.
    assert len(_tick_with_events_at(tmp_path, _FROZEN_NOW + timedelta(minutes=5))) == 1
    assert len(_tick_with_events_at(tmp_path, _FROZEN_NOW + timedelta(minutes=10))) == 1


def test_a_reoffer_whose_spawn_cannot_be_written_is_not_started(tmp_path, monkeypatch):
    """Review of #1075: on a full disk the spawn event and the fire's record are both lost, so nothing would say
    the re-offer ran and it would start on every tick. It starts only once its spawn is written."""
    _vault(tmp_path, monkeypatch, _slot_yaml("smoke-slot", "briefing", "08:00", 4, cooldown=60))
    monkeypatch.setattr("scout.scripts.schedule_tick._pid_alive", lambda _pid: False)
    t0 = _FROZEN_NOW
    fired = _tick_with_events_at(tmp_path, t0)
    _killed_in_lock_wait(tmp_path, fired[0]["run_id"], t0 + timedelta(seconds=5))
    for minutes in (20, 25, 30):
        with (
            patch("scout.scripts.schedule_tick._now", return_value=t0 + timedelta(minutes=minutes)),
            patch("scout.scripts.schedule_tick._network_ready", return_value=True),
            patch("scout.scripts.schedule_tick.subprocess.Popen") as popen,
            patch("scout.run_steps.record", return_value=False),
        ):
            tick_run()
        popen.assert_not_called()
    failed = _events(tmp_path, "slot.fire_failed")
    assert len(failed) == 3 and all("UnrecordedSpawn" in p["error"] for p in failed)
    # The log can be written again: the re-offer starts, once.
    assert [p.get("attempt") for p in _tick_with_events_at(tmp_path, t0 + timedelta(minutes=35))] == [None, 2]


_EVERY_DAY = "    weekdays: [Mon, Tue, Wed, Thu, Fri, Sat, Sun]\n"


def _slot_yaml(key: str, kind: str, at: str, window: int, on_miss: str = "fire", cooldown: int = 5) -> str:
    runner = {"research": "run-research.sh", "dreaming": "run-dreaming.sh"}.get(kind, "run-scout.sh")
    return (
        f"  {key}:\n    type: {kind}\n    runner: {runner}\n    fires_at_local: '{at}'\n{_EVERY_DAY}"
        f"    missed_window_hours: {window}\n    on_miss: {on_miss}\n    cooldown_minutes: {cooldown}\n"
    )


def _vault(tmp_path: Path, monkeypatch, *slots: str) -> None:
    monkeypatch.setenv("SCOUT_DATA_DIR", str(tmp_path))
    monkeypatch.setattr("scout.scripts.schedule_tick._SCHEDULE_CACHE", None)
    (tmp_path / ".scout-state").mkdir()
    (tmp_path / ".scout-logs").mkdir()
    (tmp_path / ".scout-state" / "schedule.yaml").write_text("schema_version: 1\nslots:\n" + "".join(slots))


def _events(tmp_path: Path, kind: str) -> list[dict]:
    rows = [
        json.loads(line)
        for log in sorted((tmp_path / ".scout-logs").glob("schedule-events-*.jsonl"))
        for line in log.read_text().splitlines()
        if line.strip()
    ]
    return [r["payload"] for r in rows if r["kind"] == kind]


@pytest.mark.parametrize(
    ("at", "day", "fired_for"),
    [
        ("01:30", datetime(2026, 11, 1), "2026-11-01T01:30:00-04:00"),
        ("02:30", datetime(2027, 3, 14), "2027-03-14T03:30:00-04:00"),
    ],
)
def test_a_slot_fires_once_on_a_day_the_clocks_change(tmp_path, monkeypatch, at, day, fired_for):
    """A slot in the hour that comes twice fired in both, and one in the hour that never comes fired on every
    tick after its cooldown until 03:30: seven paid runs with a five-minute one."""
    _vault(tmp_path, monkeypatch, _slot_yaml("nightly", "dreaming", at, 4))
    start = day.replace(tzinfo=ZoneInfo("America/New_York")).astimezone(UTC)
    for minutes in range(0, 8 * 60, 5):
        fired = _tick_at(tmp_path, (start + timedelta(minutes=minutes)).astimezone(ZoneInfo("America/New_York")))
    assert [f["target_local"] for f in fired] == [fired_for]


@pytest.mark.parametrize(
    ("at", "window", "due", "tick", "fires"),
    [
        ("01:55", 1, datetime(2027, 3, 14, 6, 55, tzinfo=UTC), 15, True),  # 03:10 by the clock, 15 minutes later
        ("22:00", 6, datetime(2027, 3, 14, 3, 0, tzinfo=UTC), 330, True),  # past midnight: 04:30, five and a half hours
        ("22:00", 6, datetime(2027, 3, 14, 3, 0, tzinfo=UTC), 365, False),
        ("22:00", 6, datetime(2026, 11, 1, 2, 0, tzinfo=UTC), 355, True),
        ("22:00", 6, datetime(2026, 11, 1, 2, 0, tzinfo=UTC), 365, False),  # 03:05 by the clock, six hours later
    ],
)
def test_a_missed_window_is_real_hours_on_a_night_the_clocks_change(
    tmp_path, monkeypatch, at, window, due, tick, fires
):
    """The window was measured on the clock face: when the clocks went forward a slot 15 minutes late counted as an
    hour and a quarter late, and was dropped as stale."""
    _vault(tmp_path, monkeypatch, _slot_yaml("nightly", "briefing", at, window))
    now = (due + timedelta(minutes=tick)).astimezone(ZoneInfo("America/New_York"))
    assert bool(_tick_at(tmp_path, now)) is fires


def test_a_stale_slot_is_reported_once_not_on_every_tick(tmp_path, monkeypatch):
    """#919: a slot past its window logged a slot.skipped event on every tick until
    its target moved on: 1,384 skip events against 284 fires in a month."""
    _vault(tmp_path, monkeypatch, _slot_yaml("research-slot", "research", "00:01", 1))
    for minutes in (0, 5, 10, 60):
        _tick_at(tmp_path, _FROZEN_NOW + timedelta(minutes=minutes))
    skipped = _events(tmp_path, "slot.skipped")
    assert [(p["slot_key"], p["reason"]) for p in skipped] == [("research-slot", "stale-after-window")]
    completed = _events(tmp_path, "schedule.tick.completed")
    assert [len(p["skipped"]) for p in completed] == [1, 0, 0, 0]
    # The next day's run is a new target: reported again when it too goes stale.
    _tick_at(tmp_path, _FROZEN_NOW + timedelta(days=1))
    assert len(_events(tmp_path, "slot.skipped")) == 2


def test_network_offline_is_reported_once_per_target(tmp_path, monkeypatch):
    _vault(tmp_path, monkeypatch, _slot_yaml("smoke-slot", "briefing", "08:00", 4))
    for minutes in (0, 5, 10):
        with (
            patch("scout.scripts.schedule_tick._now", return_value=_FROZEN_NOW + timedelta(minutes=minutes)),
            patch("scout.scripts.schedule_tick._network_ready", return_value=False),
            patch("scout.scripts.schedule_tick.subprocess.Popen") as mock_popen,
        ):
            tick_run()
        mock_popen.assert_not_called()
    assert [p["reason"] for p in _events(tmp_path, "slot.skipped")] == ["network-offline"]
    # Back online: the slot fires, as before.
    assert len(_tick_at(tmp_path, _FROZEN_NOW + timedelta(minutes=15))) == 1


def test_a_new_reason_for_the_same_target_is_reported(tmp_path, monkeypatch):
    _vault(tmp_path, monkeypatch, _slot_yaml("smoke-slot", "briefing", "08:00", 4))
    with (
        patch("scout.scripts.schedule_tick._now", return_value=_FROZEN_NOW),
        patch("scout.scripts.schedule_tick._network_ready", return_value=False),
    ):
        tick_run()
    # Still unfired once the window closes: stale is a new reason.
    _tick_at(tmp_path, _FROZEN_NOW + timedelta(hours=5))
    _tick_at(tmp_path, _FROZEN_NOW + timedelta(hours=5, minutes=5))
    assert [p["reason"] for p in _events(tmp_path, "slot.skipped")] == ["network-offline", "stale-after-window"]


def test_a_budget_skip_fires_again_after_the_usage_limit_lifts(tmp_path, monkeypatch):
    """A run the budget gate held back for a Claude usage limit runs once the limit lifts,
    inside its missed window. A run it held back for the owner's cost cap never does."""
    _vault(tmp_path, monkeypatch, _slot_yaml("smoke-slot", "briefing", "08:00", 4, cooldown=60))
    lifts = _FROZEN_NOW + timedelta(hours=1)
    limit = {
        "slot": "other",
        "started_at": int(_FROZEN_NOW.timestamp()) - 3600,
        "finished_at": int(_FROZEN_NOW.timestamp()) - 3500,
        "exit_code": 1,
        "failure_class": "rate_limited",
        "resets_at": int(lifts.timestamp()),
    }
    (tmp_path / ".scout-logs" / "run-outcomes.jsonl").write_text(json.dumps(limit) + "\n")
    assert len(_tick_at(tmp_path, _FROZEN_NOW)) == 1
    _record_outcome(tmp_path, _FROZEN_NOW + timedelta(minutes=1), "skipped_budget", "", skip_reason="usage_limit")
    assert len(_tick_at(tmp_path, lifts - timedelta(minutes=5))) == 1
    assert [p.get("attempt") for p in _tick_at(tmp_path, lifts)] == [None, 2]


@pytest.mark.parametrize("extra", [{"skip_reason": "cost_cap"}, {"skip_reason": "token_cap"}, {}])
def test_a_cost_capped_or_unexplained_budget_skip_never_fires_again(tmp_path, monkeypatch, extra):
    """The owner chose the cap (the USD window or the token ceiling); a row from an older runner names
    no reason and counts as a cap."""
    _vault(tmp_path, monkeypatch, _slot_yaml("smoke-slot", "briefing", "08:00", 4, cooldown=60))
    assert len(_tick_at(tmp_path, _FROZEN_NOW)) == 1
    _record_outcome(tmp_path, _FROZEN_NOW + timedelta(minutes=1), "skipped_budget", "", **extra)
    for minutes in (15, 60, 125, 230):
        assert len(_tick_at(tmp_path, _FROZEN_NOW + timedelta(minutes=minutes))) == 1


def test_a_slot_whose_budget_check_crashed_is_offered_again_after_the_backoff(tmp_path, monkeypatch):
    """The check decided nothing, so the slot isn't settled as it is by a cap."""
    _vault(tmp_path, monkeypatch, _slot_yaml("smoke-slot", "briefing", "08:00", 6, cooldown=60))
    assert len(_tick_at(tmp_path, _FROZEN_NOW)) == 1
    _record_outcome(tmp_path, _FROZEN_NOW + timedelta(minutes=1), "skipped_budget", "", skip_reason="check_failed")
    assert len(_tick_at(tmp_path, _FROZEN_NOW + timedelta(minutes=55))) == 1
    assert [p.get("attempt") for p in _tick_at(tmp_path, _FROZEN_NOW + timedelta(minutes=65))] == [None, 2]


def test_a_reoffer_waits_while_another_run_holds_the_lock(tmp_path, monkeypatch):
    """When a limit lifts, the slots it held run one after another, not under each other."""
    _vault(tmp_path, monkeypatch, _slot_yaml("smoke-slot", "briefing", "08:00", 4, cooldown=60))
    assert len(_tick_at(tmp_path, _FROZEN_NOW)) == 1
    _record_outcome(tmp_path, _FROZEN_NOW + timedelta(minutes=1), "skipped_lock", "")
    busy = {"now": True}
    monkeypatch.setattr("scout.scripts.schedule_tick._run_busy", lambda *_a: busy["now"])
    assert len(_tick_at(tmp_path, _FROZEN_NOW + timedelta(minutes=15))) == 1
    completed = _events(tmp_path, "schedule.tick.completed")[-1]
    assert completed["deferred"] == ["smoke-slot"] and completed["skipped"] == []
    busy["now"] = False
    assert [p.get("attempt") for p in _tick_at(tmp_path, _FROZEN_NOW + timedelta(minutes=20))] == [None, 2]


def test_a_held_reoffer_whose_window_closes_is_reported_once(tmp_path, monkeypatch):
    """A re-offer held behind another run until its missed window closed: the run never happened, so
    the slot is reported skipped, once, rather than vanishing with no event."""
    _vault(tmp_path, monkeypatch, _slot_yaml("smoke-slot", "briefing", "08:00", 1, cooldown=60))
    assert len(_tick_at(tmp_path, _FROZEN_NOW)) == 1  # 08:05
    _record_outcome(tmp_path, _FROZEN_NOW + timedelta(minutes=1), "skipped_lock", "")
    monkeypatch.setattr("scout.scripts.schedule_tick._run_busy", lambda *_a: True)
    for minutes in (20, 30, 40, 50):  # held: the window closes at 09:00
        assert len(_tick_at(tmp_path, _FROZEN_NOW + timedelta(minutes=minutes))) == 1
    assert _events(tmp_path, "slot.skipped") == []
    for minutes in (60, 65, 120):
        assert len(_tick_at(tmp_path, _FROZEN_NOW + timedelta(minutes=minutes))) == 1
    skipped = _events(tmp_path, "slot.skipped")
    assert [(p["slot_key"], p["reason"]) for p in skipped] == [("smoke-slot", "window-closed-while-held")]
    assert skipped[0]["slot_type"] == "briefing" and skipped[0]["target_local"].startswith("2026-05-11T08:00")
    assert [len(p["skipped"]) for p in _events(tmp_path, "schedule.tick.completed")][-3:] == [1, 0, 0]


def test_a_held_reoffer_that_then_fires_is_not_reported(tmp_path, monkeypatch):
    _vault(tmp_path, monkeypatch, _slot_yaml("smoke-slot", "briefing", "08:00", 1, cooldown=60))
    assert len(_tick_at(tmp_path, _FROZEN_NOW)) == 1
    _record_outcome(tmp_path, _FROZEN_NOW + timedelta(minutes=1), "skipped_lock", "")
    busy = {"now": True}
    monkeypatch.setattr("scout.scripts.schedule_tick._run_busy", lambda *_a: busy["now"])
    assert len(_tick_at(tmp_path, _FROZEN_NOW + timedelta(minutes=50))) == 1
    busy["now"] = False
    assert [p.get("attempt") for p in _tick_at(tmp_path, _FROZEN_NOW + timedelta(minutes=53))] == [None, 2]
    for minutes in (60, 65):
        assert len(_tick_at(tmp_path, _FROZEN_NOW + timedelta(minutes=minutes))) == 2
    assert _events(tmp_path, "slot.skipped") == []
    record = json.loads((tmp_path / ".scout-state" / "schedule-skips-reported.json").read_text())
    assert record["held"] == {}


def _files(root: Path) -> dict[str, int]:
    return {str(p.relative_to(root)): p.stat().st_mtime_ns for p in root.rglob("*") if p.is_file()}


def test_explain_says_why_each_slot_is_or_isnt_due_and_records_nothing(tmp_path, monkeypatch):
    from scout.scripts.schedule_tick import explain

    _vault(
        tmp_path,
        monkeypatch,
        _slot_yaml("brief", "briefing", "08:00", 4),
        _slot_yaml("consol", "consolidation", "08:00", 4),
        _slot_yaml("stale", "research", "00:01", 1),
        _slot_yaml("later", "dreaming", "22:00", 2),
        _slot_yaml("slept", "dreaming", "07:00", 4, on_miss="skip"),
    )
    (tmp_path / ".scout-state" / "schedule-asleep-skips.json").write_text(
        json.dumps({"skipped": {"slept": "2026-05-11T11:00:00Z"}})
    )
    lifts = _FROZEN_NOW + timedelta(hours=2)
    limit = {"slot": "other", "started_at": 1778490000, "finished_at": 1778490060, "exit_code": 1}
    limit |= {"failure_class": "rate_limited", "resets_at": int(lifts.timestamp())}
    (tmp_path / ".scout-logs" / "run-outcomes.jsonl").write_text(json.dumps(limit) + "\n")
    before = _files(tmp_path)
    with (
        patch("scout.scripts.schedule_tick._now", return_value=_FROZEN_NOW),
        patch("scout.scripts.schedule_tick._network_ready", side_effect=AssertionError("probed")),
        patch("scout.scripts.schedule_tick.subprocess.Popen", side_effect=AssertionError("spawned")),
    ):
        text = explain()
    assert _files(tmp_path) == before
    lines = text.splitlines()
    assert lines[0].startswith("Schedule at Mon 2026-05-11 08:05 EDT")
    by_slot = {line.split(" [")[0].strip(): line.split("]: ", 1)[1] for line in lines[1:] if " [" in line}
    assert by_slot == {
        "brief": "due: fires now, its 08:00 run",
        "consol": "due: waits for brief (one run per tick), its 08:00 run",
        "stale": "skip: stale-after-window",
        "later": "not due: next at 22:00",
        "slept": "not due: its 07:00 run was dropped earlier (the Mac was asleep or off)",
    }
    assert "brief [08:00 Mon,Tue,Wed,Thu,Fri,Sat,Sun, on_miss fire, window 4h]" in text
    assert lines[-1] == (
        "A Claude usage limit holds runs until 10:05: a run started before then is skipped "
        "(skipped_budget) and its slot offered again after it."
    )


def test_explain_names_a_reported_skip_and_a_second_attempt(tmp_path, monkeypatch):
    from scout.scripts.schedule_tick import explain

    _vault(
        tmp_path,
        monkeypatch,
        _slot_yaml("smoke-slot", "briefing", "08:00", 4, cooldown=60),
        _slot_yaml("stale", "research", "00:01", 1),
    )
    assert len(_tick_at(tmp_path, _FROZEN_NOW)) == 1
    _record_outcome(tmp_path, _FROZEN_NOW + timedelta(minutes=1), "skipped_lock", "")
    with patch("scout.scripts.schedule_tick._now", return_value=_FROZEN_NOW + timedelta(minutes=5)):
        waiting = explain()
    assert "smoke-slot [" in waiting
    assert (
        "]: not due: fired at 08:05 for its 08:00 run: its run ended skipped_lock at 08:06; offered again from 08:16"
        in waiting
    )
    assert (
        "stale [00:01 Mon,Tue,Wed,Thu,Fri,Sat,Sun, on_miss fire, window 1h]: "
        "skip: stale-after-window (reported already: no new event)" in waiting
    )
    with patch("scout.scripts.schedule_tick._now", return_value=_FROZEN_NOW + timedelta(minutes=20)):
        due = explain()
    assert "]: due: fires now, its 08:00 run, attempt 2 (its run ended skipped_lock at 08:06)" in due
    monkeypatch.setattr("scout.scripts.schedule_tick._run_busy", lambda *_a: True)
    with patch("scout.scripts.schedule_tick._now", return_value=_FROZEN_NOW + timedelta(minutes=20)):
        held = explain()
    assert "]: due: waits while another run is going or starting, its 08:00 run, attempt 2 (" in held
    assert "usage limit" not in due


def test_schedule_tick_explain_prints_and_starts_nothing(tmp_path, monkeypatch):
    from typer.testing import CliRunner

    from scout.cli import app

    _vault(tmp_path, monkeypatch, _slot_yaml("smoke-slot", "briefing", "08:00", 4))
    with (
        patch("scout.scripts.schedule_tick._now", return_value=_FROZEN_NOW),
        patch("scout.scripts.schedule_tick.subprocess.Popen", side_effect=AssertionError("spawned")),
    ):
        result = CliRunner().invoke(app, ["schedule", "tick", "--explain"])
    assert result.exit_code == 0, result.output
    assert "smoke-slot [08:00" in result.output and "due: fires now" in result.output
    assert not list((tmp_path / ".scout-logs").glob("schedule-events-*.jsonl"))


def test_slot_skipped_event_has_slot_type_and_target_local(tmp_path, monkeypatch):
    """slot.skipped payload must contain slot_type and target_local per v0.5+ spec.

    The skip is provoked by staleness: target 00:01 against a frozen 08:05 now is
    ~8h overdue, well past `missed_window_hours: 1`. (This test previously used
    `on_miss: skip` with a 24h window, which only skipped because of the #193
    bug — a slot inside its window now correctly fires.)
    """
    monkeypatch.setenv("SCOUT_DATA_DIR", str(tmp_path))
    (tmp_path / ".scout-state").mkdir()
    (tmp_path / ".scout-logs").mkdir()
    sched_path = tmp_path / ".scout-state" / "schedule.yaml"
    sched_path.write_text(
        "schema_version: 1\nslots:\n  research-slot:\n"
        "    type: research\n    runner: run-research.sh\n    fires_at_local: '00:01'\n"
        "    weekdays: [Mon, Tue, Wed, Thu, Fri, Sat, Sun]\n"
        "    missed_window_hours: 1\n    on_miss: fire\n    cooldown_minutes: 5\n"
    )
    with (
        patch("scout.scripts.schedule_tick._now", return_value=_FROZEN_NOW),
        patch("scout.scripts.schedule_tick._network_ready", return_value=True),
    ):
        tick_run()
    log = next((tmp_path / ".scout-logs").glob("schedule-events-*.jsonl"))
    rows = [json.loads(line) for line in log.read_text().splitlines() if line.strip()]
    skipped = [r for r in rows if r["kind"] == "slot.skipped"]
    assert len(skipped) >= 1
    payload = skipped[0]["payload"]
    for f in ("slot_key", "slot_type", "target_local", "reason"):
        assert f in payload


# 8. fire_now() coverage.


def test_fire_now_unknown_slot_emits_fire_failed(tmp_path, monkeypatch):
    monkeypatch.setenv("SCOUT_DATA_DIR", str(tmp_path))
    (tmp_path / ".scout-state").mkdir()
    (tmp_path / ".scout-logs").mkdir()
    sched = tmp_path / ".scout-state" / "schedule.yaml"
    sched.write_text(
        "schema_version: 1\nslots:\n  any-slot:\n"
        "    type: briefing\n    runner: run-scout.sh\n    fires_at_local: '08:00'\n"
        "    weekdays: [Mon]\n    missed_window_hours: 4\n    on_miss: fire\n    cooldown_minutes: 60\n"
    )
    from scout.scripts.schedule_tick import fire_now

    ev = fire_now("no-such-slot")
    assert ev.kind == "slot.fire_failed"
    assert "unknown" in (ev.payload.get("error") or "").lower()


def test_fire_now_lock_held_emits_fire_failed(tmp_path, monkeypatch):
    import fcntl

    monkeypatch.setenv("SCOUT_DATA_DIR", str(tmp_path))
    (tmp_path / ".scout-state").mkdir()
    (tmp_path / ".scout-logs").mkdir()
    sched = tmp_path / ".scout-state" / "schedule.yaml"
    sched.write_text(
        "schema_version: 1\nslots:\n  any-slot:\n"
        "    type: briefing\n    runner: run-scout.sh\n    fires_at_local: '08:00'\n"
        "    weekdays: [Mon]\n    missed_window_hours: 4\n    on_miss: fire\n    cooldown_minutes: 60\n"
    )
    lock_path = tmp_path / ".scout-state" / ".schedule-tick.lock"
    lock_path.touch()
    from scout.scripts.schedule_tick import fire_now

    with open(lock_path, "w") as held:
        fcntl.flock(held.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
        ev = fire_now("any-slot")
    assert ev.kind == "slot.fire_failed"
    assert "lock" in (ev.payload.get("error") or "").lower()


def test_fire_now_happy_path_emits_slot_fired(tmp_path, monkeypatch):
    monkeypatch.setenv("SCOUT_DATA_DIR", str(tmp_path))
    (tmp_path / ".scout-state").mkdir()
    (tmp_path / ".scout-logs").mkdir()
    sched = tmp_path / ".scout-state" / "schedule.yaml"
    sched.write_text(
        "schema_version: 1\nslots:\n  any-slot:\n"
        "    type: briefing\n    runner: run-scout.sh\n    fires_at_local: '08:00'\n"
        "    weekdays: [Mon]\n    missed_window_hours: 4\n    on_miss: fire\n    cooldown_minutes: 60\n"
    )
    from scout.scripts.schedule_tick import fire_now

    with patch("scout.scripts.schedule_tick.subprocess.Popen") as mock_popen:
        mock_popen.return_value.pid = 7777
        ev = fire_now("any-slot")
    assert ev.kind == "slot.fired"
    assert ev.payload.get("manual") is True
    assert ev.payload.get("pid_spawned") == 7777


def _one_slot_vault(tmp_path: Path, monkeypatch, slot: str = "evening-slot") -> None:
    monkeypatch.setenv("SCOUT_DATA_DIR", str(tmp_path))
    (tmp_path / ".scout-state").mkdir()
    (tmp_path / ".scout-logs").mkdir()
    (tmp_path / ".scout-state" / "schedule.yaml").write_text(
        f"schema_version: 1\nslots:\n  {slot}:\n"
        "    type: consolidation\n    runner: run-scout.sh\n    fires_at_local: '00:01'\n"
        "    weekdays: [Mon, Tue, Wed, Thu, Fri, Sat, Sun]\n"
        "    missed_window_hours: 24\n    on_miss: fire\n    cooldown_minutes: 5\n"
    )


def test_fire_now_tells_the_run_a_person_started_it(tmp_path, monkeypatch):
    """Run now records `trigger: manual` with the schedule's own slot, so the app can mark the
    run "Started by you" while still naming it after its schedule."""
    _one_slot_vault(tmp_path, monkeypatch)
    monkeypatch.delenv("SCOUT_TRIGGER", raising=False)
    from scout.scripts.schedule_tick import fire_now

    with patch("scout.scripts.schedule_tick.subprocess.Popen") as mock_popen:
        mock_popen.return_value.pid = 4242
        ev = fire_now("evening-slot")
    assert ev.kind == "slot.fired"
    env = mock_popen.call_args.kwargs["env"]
    assert env["SCOUT_TRIGGER"] == "manual"
    assert env["SCOUT_FORCE_MODE"] == "evening-slot"


def test_the_tick_leaves_the_trigger_to_the_runner(tmp_path, monkeypatch):
    """A scheduled fire sets no SCOUT_TRIGGER, so run-outcome.sh records `schedule` from SCOUT_FORCE_MODE."""
    _one_slot_vault(tmp_path, monkeypatch)
    monkeypatch.delenv("SCOUT_TRIGGER", raising=False)
    with (
        patch("scout.scripts.schedule_tick._now", return_value=_FROZEN_NOW),
        patch("scout.scripts.schedule_tick._network_ready", return_value=True),
        patch("scout.scripts.schedule_tick.subprocess.Popen") as mock_popen,
    ):
        mock_popen.return_value.pid = 4343
        tick_run()
    mock_popen.assert_called_once()
    env = mock_popen.call_args.kwargs["env"]
    assert "SCOUT_TRIGGER" not in env
    assert env["SCOUT_FORCE_MODE"] == "evening-slot"


def test_fire_now_runner_missing_emits_fire_failed(tmp_path, monkeypatch):
    monkeypatch.setenv("SCOUT_DATA_DIR", str(tmp_path))
    (tmp_path / ".scout-state").mkdir()
    (tmp_path / ".scout-logs").mkdir()
    sched = tmp_path / ".scout-state" / "schedule.yaml"
    sched.write_text(
        "schema_version: 1\nslots:\n  any-slot:\n"
        "    type: briefing\n    runner: run-dreaming.sh\n    fires_at_local: '08:00'\n"
        "    weekdays: [Mon]\n    missed_window_hours: 4\n    on_miss: fire\n    cooldown_minutes: 60\n"
    )
    from scout.scripts.schedule_tick import fire_now

    with patch("scout.scripts.schedule_tick.subprocess.Popen", side_effect=FileNotFoundError("nope")):
        ev = fire_now("any-slot")
    assert ev.kind == "slot.fire_failed"


# 9. runtime guard: dispatcher rejects remote slots until the routines API ships.


def test_spawn_runner_rejects_remote_runtime(tmp_path):
    """Forward-compat: dispatcher refuses to spawn `runtime: remote` slots
    until the routines API integration ships. Until then, save attempts in the
    Schedules tab UI render Remote as disabled, so this guard catches manual
    YAML edits that set runtime: remote."""
    slot = Slot(
        key="research",
        type=SlotType.RESEARCH,
        runner="run-research.sh",
        fires_at_local="14:00",
        weekdays=("Mon",),
        missed_window_hours=4,
        on_miss=OnMissPolicy.SKIP,
        cooldown_minutes=240,
        runtime=SlotRuntime.REMOTE,
    )
    with pytest.raises(ConfigError, match="runtime: remote.*not yet implemented"):
        _spawn_runner(vault=tmp_path, slot_key="research", slot=slot)


# main(): unhandled exceptions must surface, not be silently swallowed.
# Regression test for issue #35 — cron/launchd had no way to diagnose failures.


def test_remote_runtime_slot_emits_fire_failed_in_do_tick(tmp_path, monkeypatch):
    """#61: ConfigError from _spawn_runner (runtime: remote) must be caught and
    emit slot.fire_failed, not escape past the except clause as an uncaught crash."""
    monkeypatch.setenv("SCOUT_DATA_DIR", str(tmp_path))
    (tmp_path / ".scout-state").mkdir()
    (tmp_path / ".scout-logs").mkdir()
    sched_path = tmp_path / ".scout-state" / "schedule.yaml"
    sched_path.write_text(
        "schema_version: 1\nslots:\n  remote-slot:\n"
        "    type: briefing\n    runner: run-scout.sh\n    fires_at_local: '00:01'\n"
        "    weekdays: [Mon, Tue, Wed, Thu, Fri, Sat, Sun]\n"
        "    missed_window_hours: 24\n    on_miss: fire\n    cooldown_minutes: 5\n"
        "    runtime: remote\n"
    )
    with (
        patch("scout.scripts.schedule_tick._now", return_value=_FROZEN_NOW),
        patch("scout.scripts.schedule_tick._network_ready", return_value=True),
    ):
        ev = tick_run()

    # Must complete without raising and emit tick.completed (not crash)
    assert ev.kind == "schedule.tick.completed"

    # Must have emitted a slot.fire_failed event for the remote slot
    log = next((tmp_path / ".scout-logs").glob("schedule-events-*.jsonl"), None)
    assert log is not None
    rows = [json.loads(line) for line in log.read_text().splitlines() if line.strip()]
    fire_failed = [r for r in rows if r["kind"] == "slot.fire_failed"]
    assert len(fire_failed) >= 1, f"Expected slot.fire_failed event; got: {[r['kind'] for r in rows]}"


def test_remote_runtime_slot_emits_fire_failed_in_fire_now(tmp_path, monkeypatch):
    """#61: ConfigError from _spawn_runner must be caught in fire_now too."""
    monkeypatch.setenv("SCOUT_DATA_DIR", str(tmp_path))
    (tmp_path / ".scout-state").mkdir()
    (tmp_path / ".scout-logs").mkdir()
    sched = tmp_path / ".scout-state" / "schedule.yaml"
    sched.write_text(
        "schema_version: 1\nslots:\n  remote-slot:\n"
        "    type: briefing\n    runner: run-scout.sh\n    fires_at_local: '08:00'\n"
        "    weekdays: [Mon]\n    missed_window_hours: 4\n    on_miss: fire\n    cooldown_minutes: 60\n"
        "    runtime: remote\n"
    )
    from scout.scripts.schedule_tick import fire_now

    ev = fire_now("remote-slot")
    assert ev.kind == "slot.fire_failed"


def test_network_probe_called_with_reduced_retry_budget_in_do_tick(tmp_path, monkeypatch):
    """#60: the in-lock network probe must use a reduced retry budget (< 6) so
    worst-case lock hold is ~10s, not ~48s."""
    monkeypatch.setenv("SCOUT_DATA_DIR", str(tmp_path))
    (tmp_path / ".scout-state").mkdir()
    (tmp_path / ".scout-logs").mkdir()
    sched_path = tmp_path / ".scout-state" / "schedule.yaml"
    sched_path.write_text(
        "schema_version: 1\nslots:\n  smoke-slot:\n"
        "    type: briefing\n    runner: run-scout.sh\n    fires_at_local: '00:01'\n"
        "    weekdays: [Mon, Tue, Wed, Thu, Fri, Sat, Sun]\n"
        "    missed_window_hours: 24\n    on_miss: fire\n    cooldown_minutes: 5\n"
    )

    probe_kwargs: list[dict] = []

    def spy_network_ready(**kwargs):
        probe_kwargs.append(kwargs)
        return True  # succeed immediately

    with (
        patch("scout.scripts.schedule_tick._now", return_value=_FROZEN_NOW),
        patch("scout.scripts.schedule_tick._network_ready", side_effect=spy_network_ready),
        patch("scout.scripts.schedule_tick.subprocess.Popen") as mock_popen,
    ):
        mock_popen.return_value.pid = 12345
        tick_run()

    assert len(probe_kwargs) == 1, "network probe should be called exactly once"
    retries_used = probe_kwargs[0].get("retries", 6)  # default 6 if not passed
    assert retries_used < 6, (
        f"In-lock network probe must use fewer than 6 retries to bound lock hold; got {retries_used}"
    )


def test_main_prints_traceback_to_stderr_when_run_raises(capsys):
    """Unhandled exceptions from run() must produce a traceback on stderr so
    cron/launchd logs capture the failure. Exit code stays 1."""
    boom = RuntimeError("synthetic failure for visibility test")
    with patch("scout.scripts.schedule_tick.run", side_effect=boom):
        rc = tick_main([])
    assert rc == 1
    captured = capsys.readouterr()
    assert "synthetic failure for visibility test" in captured.err
    assert "Traceback" in captured.err


# Event-log filename / ts agreement (#37). The UTC date in the file name must
# come from the same instant as the event ts — a second clock read could land
# on the far side of UTC midnight and file the event into the wrong day's log.


def test_emit_event_filename_matches_ts_date_across_midnight(tmp_path, monkeypatch):
    from scout.scripts import schedule_tick as st

    # ts is stamped at 23:59 on day N; a second (stale) clock read would be
    # day N+1. The filename must follow ts (day N), not the second read.
    monkeypatch.setattr(st, "now_iso", lambda: "2026-03-14T23:59:59.999Z")
    monkeypatch.setattr(st, "_now", lambda: datetime(2026, 3, 15, 0, 0, 1, tzinfo=ZoneInfo("UTC")))

    ev = st._emit_event(tmp_path, kind="slot.fired", source="test", payload={})

    logs = list(tmp_path.glob("schedule-events-*.jsonl"))
    assert len(logs) == 1
    assert logs[0].name == "schedule-events-2026-03-14.jsonl"
    assert ev.ts[:10] == "2026-03-14"


# Timezone resolution (#50): $TZ > /etc/localtime symlink > UTC, with a stderr
# warning on every fallback that can't produce a validated zone (a wrong tz
# silently shifts every fires_at_local).


def test_local_tz_name_env_tz_valid_wins(monkeypatch):
    from scout.scripts import schedule_tick as st

    monkeypatch.setenv("TZ", "America/New_York")
    assert st._local_tz_name() == "America/New_York"


def test_local_tz_name_env_tz_invalid_is_ignored_and_warns(monkeypatch, tmp_path, capsys):
    from scout.scripts import schedule_tick as st

    monkeypatch.setenv("TZ", "Totally/Bogus")
    not_a_link = tmp_path / "localtime"  # regular file → forces UTC
    not_a_link.write_text("x")
    assert st._local_tz_name(localtime=not_a_link) == "UTC"
    assert "not a valid IANA zone" in capsys.readouterr().err


def test_local_tz_name_resolves_symlink_zone(monkeypatch, tmp_path):
    # Absolute symlink target. Hermetic fixture tree instead of the real
    # /usr/share/zoneinfo: on macOS that chain resolves through host-specific
    # layouts (/var/db/timezone/tz/<ver>/zoneinfo/ vs /usr/share/zoneinfo.default/),
    # which made this test flaky across runner images.
    from scout.scripts import schedule_tick as st

    monkeypatch.delenv("TZ", raising=False)
    zone_file = tmp_path / "zoneinfo" / "America" / "New_York"
    zone_file.parent.mkdir(parents=True)
    zone_file.write_bytes(b"TZif")
    link = tmp_path / "localtime"
    link.symlink_to(zone_file)
    assert st._local_tz_name(localtime=link) == "America/New_York"


def test_local_tz_name_resolves_macos_zoneinfo_default_dir(monkeypatch, tmp_path):
    # macOS layout where /usr/share/zoneinfo -> zoneinfo.default (pristine
    # systems where tzd hasn't populated /var/db/timezone): the resolved
    # target has a 'zoneinfo.default' component, not 'zoneinfo/'.
    from scout.scripts import schedule_tick as st

    monkeypatch.delenv("TZ", raising=False)
    zone_file = tmp_path / "zoneinfo.default" / "America" / "New_York"
    zone_file.parent.mkdir(parents=True)
    zone_file.write_bytes(b"TZif")
    (tmp_path / "zoneinfo").symlink_to("zoneinfo.default")  # dir-level indirection
    link = tmp_path / "localtime"
    link.symlink_to(tmp_path / "zoneinfo" / "America" / "New_York")
    assert st._local_tz_name(localtime=link) == "America/New_York"


def test_local_tz_name_resolves_relative_symlink(monkeypatch, tmp_path):
    from scout.scripts import schedule_tick as st

    monkeypatch.delenv("TZ", raising=False)
    link = tmp_path / "localtime"
    link.symlink_to("zoneinfo/Europe/Paris")  # relative target — resolve() handles it
    assert st._local_tz_name(localtime=link) == "Europe/Paris"


def test_local_tz_name_not_symlink_warns_and_falls_back_to_utc(monkeypatch, tmp_path, capsys):
    from scout.scripts import schedule_tick as st

    monkeypatch.delenv("TZ", raising=False)
    regular = tmp_path / "localtime"
    regular.write_text("not a symlink")
    assert st._local_tz_name(localtime=regular) == "UTC"
    assert "not a symlink" in capsys.readouterr().err


def test_a_slot_that_cannot_start_gives_its_turn_to_the_next(tmp_path, monkeypatch):
    """A briefing set to runtime: remote, or whose runner is gone, failed on every tick until its window closed, and
    each slot below it waited all that time."""
    remote = _slot_yaml("remote-briefing", "briefing", "08:00", 4) + "    runtime: remote\n"
    _vault(
        tmp_path,
        monkeypatch,
        remote,
        _slot_yaml("due", "consolidation", "08:00", 1),
        _slot_yaml("later", "research", "08:00", 1),
    )
    assert [f["slot_key"] for f in _tick_at(tmp_path, _FROZEN_NOW)] == ["due"]
    assert [p["slot_key"] for p in _events(tmp_path, "slot.fire_failed")] == ["remote-briefing"]
    [tick] = _events(tmp_path, "schedule.tick.completed")
    assert tick["deferred"] == ["later"]  # still one start per tick
    assert [f["slot_key"] for f in _tick_at(tmp_path, _FROZEN_NOW + timedelta(minutes=5))] == ["due", "later"]


def test_a_missing_runner_starts_the_next_slot(tmp_path, monkeypatch):
    _vault(tmp_path, monkeypatch, _slot_yaml("gone", "briefing", "08:00", 4), _slot_yaml("due", "research", "08:00", 4))
    runner = tmp_path / "run-research.sh"
    runner.write_text("#!/bin/sh\nexit 0\n")
    runner.chmod(0o755)
    with (
        patch("scout.scripts.schedule_tick._now", return_value=_FROZEN_NOW),
        patch("scout.scripts.schedule_tick._network_ready", return_value=True),
    ):
        tick_run()
    assert [f["slot_key"] for f in _events(tmp_path, "slot.fired")] == ["due"]
    [failed] = _events(tmp_path, "slot.fire_failed")
    assert failed["slot_key"] == "gone" and failed["error"].startswith("FileNotFoundError")


def _collapse_vault(tmp_path: Path, slots: dict[str, tuple[str, str]]) -> None:
    """Four-hour collapse slots of one type: key -> (time, runtime)."""
    (tmp_path / ".scout-state").mkdir()
    (tmp_path / ".scout-logs").mkdir()
    body = "".join(
        f"  {key}:\n    type: research\n    runner: run-research.sh\n    fires_at_local: '{at}'\n"
        "    weekdays: [Mon, Tue, Wed, Thu, Fri, Sat, Sun]\n"
        f"    missed_window_hours: 4\n    on_miss: collapse\n    cooldown_minutes: 5\n    runtime: {runtime}\n"
        for key, (at, runtime) in slots.items()
    )
    (tmp_path / ".scout-state" / "schedule.yaml").write_text(f"schema_version: 1\nslots:\n{body}")


@pytest.mark.parametrize(
    ("slots", "fired", "failed", "collapsed"),
    [
        ({"early": ("10:00", "local"), "late": ("11:00", "remote")}, ["early"], ["late"], []),
        (
            {"first": ("09:00", "local"), "early": ("10:00", "local"), "late": ("11:00", "remote")},
            ["early"],
            ["late"],
            [("first", "collapsed-into=early")],
        ),
        (
            {"first": ("09:00", "local"), "early": ("10:00", "remote"), "late": ("11:00", "remote")},
            ["first"],
            ["late", "early"],
            [],
        ),
        (
            {"early": ("10:00", "local"), "late": ("11:00", "local")},
            ["late"],
            [],
            [("early", "collapsed-into=late")],
        ),
    ],
)
def test_a_slot_is_not_collapsed_into_one_that_cant_start(tmp_path, monkeypatch, slots, fired, failed, collapsed):
    """The later slot stands in for the earlier ones only when it runs. One that can't start did so on every
    tick until its window closed, so none of them ran."""
    monkeypatch.setenv("SCOUT_DATA_DIR", str(tmp_path))
    _collapse_vault(tmp_path, slots)
    now = datetime(2026, 5, 4, 11, 30).astimezone()
    with (
        patch("scout.scripts.schedule_tick._now", return_value=now),
        patch("scout.scripts.schedule_tick._network_ready", return_value=True),
        patch("scout.scripts.schedule_tick._spawn", return_value=4242),
    ):
        ev = tick_run()

    assert ev.payload["fired"] == fired
    log = next((tmp_path / ".scout-logs").glob("schedule-events-*.jsonl"))
    rows = [json.loads(line) for line in log.read_text().splitlines() if line.strip()]
    assert [r["payload"]["slot_key"] for r in rows if r["kind"] == "slot.fire_failed"] == failed
    skipped = [(r["payload"]["slot_key"], r["payload"]["reason"]) for r in rows if r["kind"] == "slot.skipped"]
    assert skipped == collapsed


def _shipped_vault(tmp_path: Path) -> None:
    import scout

    (tmp_path / ".scout-state").mkdir()
    (tmp_path / ".scout-logs").mkdir()
    shipped = Path(scout.__file__).parent / "defaults" / "schedule.yaml"
    (tmp_path / ".scout-state" / "schedule.yaml").write_text(shipped.read_text())


def _ticks(tmp_path: Path, first: datetime, count: int) -> list[str]:
    for i in range(count):
        fired = _tick_at(tmp_path, first + timedelta(minutes=5 * i))
    return [f["slot_key"] for f in fired]


@pytest.mark.parametrize(
    ("first", "fired"),
    [
        (datetime(2026, 5, 6, 22, 5), ["evening-consolidation", "dreaming-nightly"]),
        (datetime(2026, 5, 6, 19, 5), ["evening-consolidation", "dreaming-evening"]),
        (datetime(2026, 5, 7, 0, 5), ["dreaming-nightly"]),  # past midnight: the targets are yesterday's
    ],
)
def test_a_late_wake_runs_one_of_each_type_over_several_ticks(tmp_path, monkeypatch, first, fired):
    """The winner fired and was no candidate on the next tick, so the slot collapsed into it ran as well."""
    monkeypatch.setenv("SCOUT_DATA_DIR", str(tmp_path))
    _shipped_vault(tmp_path)

    first = first.replace(tzinfo=ZoneInfo("America/New_York"))
    assert _ticks(tmp_path, first, 6) == fired
    skipped = [(s["slot_key"], s["reason"]) for s in _events(tmp_path, "slot.skipped")]
    assert len(skipped) == len(set(skipped))  # each reported once, not on every tick


def test_a_dropped_slot_runs_again_at_its_next_time(tmp_path, monkeypatch):
    monkeypatch.setenv("SCOUT_DATA_DIR", str(tmp_path))
    _shipped_vault(tmp_path)
    zone = ZoneInfo("America/New_York")
    assert "dreaming-evening" not in _ticks(tmp_path, datetime(2026, 5, 6, 22, 5, tzinfo=zone), 4)
    assert "dreaming-evening" in _ticks(tmp_path, datetime(2026, 5, 7, 18, 30, tzinfo=zone), 2)


@pytest.mark.parametrize("late", ["remote", "local"])
def test_a_slot_stays_free_only_while_the_later_one_cant_start(tmp_path, monkeypatch, late):
    monkeypatch.setenv("SCOUT_DATA_DIR", str(tmp_path))
    _collapse_vault(tmp_path, {"first": ("09:00", "local"), "early": ("10:00", "local"), "late": ("11:00", late)})
    first = datetime(2026, 5, 4, 11, 30, tzinfo=ZoneInfo("America/New_York"))
    assert _ticks(tmp_path, first, 5) == (["early"] if late == "remote" else ["late"])


def test_stand_ins_leave_out_what_could_not_start_and_a_target_not_reached(tmp_path):
    _collapse_vault(tmp_path, {"early": ("10:00", "local"), "late": ("11:00", "local")})
    schedule = load_schedule(tmp_path / ".scout-state" / "schedule.yaml")
    now = datetime(2026, 5, 4, 11, 30, tzinfo=ZoneInfo("America/New_York"))

    def today(**kw) -> list[str]:
        return [s.slot_key for s in _stand_ins(schedule, fires, now, **kw) if s.target.day == now.day]

    fires = {"early": now - timedelta(hours=1), "late": now - timedelta(minutes=40)}  # late: by hand, before its time
    assert today() == ["early"]
    fires["late"] = now - timedelta(minutes=5)
    assert today() == ["early", "late"]
    assert today(without={"late"}) == ["early"]


def test_a_slot_waiting_to_be_offered_again_is_dropped_once_a_later_one_fires(tmp_path, monkeypatch):
    """And the later one's own further tries don't free it: they are enough for one kind of run."""
    monkeypatch.setenv("SCOUT_DATA_DIR", str(tmp_path))
    _collapse_vault(tmp_path, {"early": ("10:50", "local"), "late": ("11:00", "local")})
    start = datetime(2026, 5, 4, 10, 55, tzinfo=ZoneInfo("America/New_York"))

    def lost_the_lock(slot: str, minutes: int) -> None:
        _record_outcome(tmp_path, start + timedelta(minutes=minutes), "skipped_lock", "", slot=slot, mode=slot)

    assert _ticks(tmp_path, start, 1) == ["early"]
    lost_the_lock("early", 1)  # offered again from 11:06
    assert _ticks(tmp_path, start + timedelta(minutes=5), 4) == ["early", "late"]
    lost_the_lock("late", 21)
    assert _ticks(tmp_path, start + timedelta(minutes=35), 1) == ["early", "late", "late"]
    lost_the_lock("late", 36)
    assert _ticks(tmp_path, start + timedelta(minutes=50), 1) == ["early", "late", "late", "late"]
    lost_the_lock("late", 51)
    assert _ticks(tmp_path, start + timedelta(minutes=65), 4) == ["early", "late", "late", "late"]
