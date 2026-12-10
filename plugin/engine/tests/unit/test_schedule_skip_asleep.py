"""`on_miss: skip` drops a run the Mac slept through, and only that.

Every tick stamps when it ran (``schedule-tick-seen.json``). A gap of more than ``ASLEEP_GAP`` between two
stamps is time the Mac was asleep or off. A Skip slot whose time fell in such a gap is dropped for that target,
unless the tick reaches it within ``ON_TIME`` of its time. A Skip slot that is late for any other reason (Scout
busy with another run, the five-minute tick, #193) runs late inside its window, as before.
"""

from __future__ import annotations

import json
from datetime import UTC, datetime, timedelta
from pathlib import Path
from unittest.mock import patch
from zoneinfo import ZoneInfo

import pytest

from scout.schedule import OnMissPolicy, Slot, SlotType
from scout.scripts import schedule_tick as st
from scout.scripts.schedule_tick import AsleepGap, SlotCandidate, _asleep_gap, _asleep_skips
from scout.scripts.schedule_tick import run as tick_run

TZ = ZoneInfo("Europe/Prague")
DAY = (2026, 12, 9)  # a Wednesday


def _at(hh: int, mm: int, tz: ZoneInfo = TZ) -> datetime:
    return datetime(*DAY, hh, mm, tzinfo=tz)


def _schedule(on_miss: str = "skip", extra: str = "") -> str:
    return (
        "schema_version: 1\nslots:\n"
        "  dreaming-evening:\n"
        "    type: dreaming\n    runner: run-dreaming.sh\n    fires_at_local: '18:30'\n"
        "    weekdays: [Mon, Tue, Wed, Thu, Fri, Sat, Sun]\n"
        f"    missed_window_hours: 4\n    on_miss: {on_miss}\n    cooldown_minutes: 120\n" + extra
    )


@pytest.fixture
def vault(tmp_path, monkeypatch):
    monkeypatch.setenv("SCOUT_DATA_DIR", str(tmp_path))
    (tmp_path / ".scout-state").mkdir()
    (tmp_path / ".scout-logs").mkdir()
    (tmp_path / ".scout-state" / "schedule.yaml").write_text(_schedule())
    # Each test writes its own schedule; the module caches the parsed one by mtime.
    monkeypatch.setattr(st, "_SCHEDULE_CACHE", None)
    return tmp_path


def _write_schedule(vault: Path, text: str) -> None:
    (vault / ".scout-state" / "schedule.yaml").write_text(text)
    st._SCHEDULE_CACHE = None


def _seen(vault: Path, at: datetime) -> None:
    """The stamp an earlier tick left."""
    (vault / ".scout-state" / st.TICK_SEEN_FILENAME).write_text(
        json.dumps({"seen": at.astimezone(UTC).strftime("%Y-%m-%dT%H:%M:%SZ")})
    )


def _events(vault: Path) -> list[dict]:
    return [
        json.loads(line)
        for log in sorted((vault / ".scout-logs").glob("schedule-events-*.jsonl"))
        for line in log.read_text().splitlines()
        if line.strip()
    ]


def _tick(vault: Path, now: datetime) -> tuple[list[str], list[dict]]:
    """One tick at ``now``: (slot keys it fired, slot.skipped payloads it wrote)."""
    before = len(_events(vault))
    with (
        patch.object(st, "_now", return_value=now),
        patch.object(st, "_network_ready", return_value=True),
        patch.object(st.subprocess, "Popen") as popen,
    ):
        popen.return_value.pid = 4242
        tick_run()
    new = _events(vault)[before:]
    fired = [e["payload"]["slot_key"] for e in new if e["kind"] == "slot.fired"]
    skipped = [e["payload"] for e in new if e["kind"] == "slot.skipped"]
    return fired, skipped


# ----- asleep at its time: dropped ---------------------------------------


def test_a_skip_slot_the_mac_slept_through_is_dropped_and_reported_once(vault):
    _seen(vault, _at(18, 0))  # last tick before the lid closed
    fired, skipped = _tick(vault, _at(20, 0))  # first tick after the wake
    assert fired == []
    assert len(skipped) == 1
    payload = skipped[0]
    assert payload["slot_key"] == "dreaming-evening"
    assert payload["reason"] == "mac-asleep"
    assert payload["target_local"] == _at(18, 30).isoformat()
    assert payload["asleep_since_utc"] == "2026-12-09T17:00:00Z"
    assert payload["asleep_until_utc"] == "2026-12-09T19:00:00Z"

    # The Mac is awake now and the slot is still inside its missed window: it does not run late that day,
    # and the drop is not reported again on every tick.
    for minutes in range(5, 4 * 60, 5):
        now = _at(20, 0) + timedelta(minutes=minutes)
        fired, skipped = _tick(vault, now)
        assert fired == [] and skipped == [], now


def test_a_mac_that_was_off_overnight_drops_last_nights_skip_slot(vault):
    _write_schedule(
        vault, _schedule().replace("'18:30'", "'22:00'").replace("missed_window_hours: 4", "missed_window_hours: 6")
    )
    _seen(vault, _at(21, 0))
    fired, skipped = _tick(vault, datetime(2026, 12, 10, 1, 0, tzinfo=TZ))  # yesterday's 22:00, window open
    assert fired == []
    assert [s["reason"] for s in skipped] == ["mac-asleep"]
    assert skipped[0]["target_local"] == _at(22, 0).isoformat()


def test_the_dropped_slot_runs_again_at_its_next_time(vault):
    _seen(vault, _at(18, 0))
    _tick(vault, _at(20, 0))
    tomorrow = datetime(2026, 12, 10, 18, 30, tzinfo=TZ)
    _seen(vault, tomorrow - timedelta(minutes=5))
    fired, _ = _tick(vault, tomorrow)
    assert fired == ["dreaming-evening"]


# ----- busy at its time: still runs ----------------------------------------


def test_a_skip_slot_late_only_because_scout_was_busy_still_runs(vault):
    # An afternoon run overran past 18:30. The tick kept running every five minutes the whole time (the
    # runner it spawns is detached), so there is no gap before the target: the slot runs, late.
    _seen(vault, _at(19, 55))
    fired, skipped = _tick(vault, _at(20, 0))
    assert fired == ["dreaming-evening"]
    assert skipped == []


def test_a_skip_slot_deferred_by_a_higher_priority_run_still_runs(vault):
    _write_schedule(
        vault,
        _schedule(
            extra=(
                "  evening-consolidation:\n"
                "    type: consolidation\n    runner: run-scout.sh\n    fires_at_local: '18:30'\n"
                "    weekdays: [Mon, Tue, Wed, Thu, Fri, Sat, Sun]\n"
                "    missed_window_hours: 4\n    on_miss: fire\n    cooldown_minutes: 90\n"
            )
        ),
    )
    _seen(vault, _at(18, 25))
    fired, _ = _tick(vault, _at(18, 30))
    assert fired == ["evening-consolidation"]  # consolidation outranks dreaming; dreaming waits a tick
    fired, skipped = _tick(vault, _at(18, 35))
    assert fired == ["dreaming-evening"]
    assert skipped == []


def test_a_tick_that_ran_long_does_not_make_a_gap_for_the_next(vault):
    # A tick that holds the lock for twenty minutes (a slow sync) blocks the ticks behind it, but each of
    # those still stamps the time it ran before it gives up on the lock.
    lock = vault / ".scout-state" / st.LOCK_FILENAME
    lock.touch()
    import fcntl

    _seen(vault, _at(18, 20))
    with open(lock, "w") as held:
        fcntl.flock(held.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
        for hh, mm in ((18, 25), (18, 30), (18, 35), (18, 40)):
            with patch.object(st, "_now", return_value=_at(hh, mm)):
                assert tick_run().kind == "schedule.tick.skipped"
    fired, skipped = _tick(vault, _at(18, 50))
    assert fired == ["dreaming-evening"]
    assert skipped == []


# ----- first tick after an install -----------------------------------------


def test_the_first_tick_after_an_install_drops_nothing(vault):
    assert not (vault / ".scout-state" / st.TICK_SEEN_FILENAME).exists()
    fired, skipped = _tick(vault, _at(20, 0))
    assert fired == ["dreaming-evening"]
    assert skipped == []
    # ...and it leaves the stamp the next tick measures from.
    assert json.loads((vault / ".scout-state" / st.TICK_SEEN_FILENAME).read_text()) == {"seen": "2026-12-09T19:00:00Z"}


def test_an_unreadable_stamp_counts_as_no_stamp(vault):
    (vault / ".scout-state" / st.TICK_SEEN_FILENAME).write_text("{not json")
    fired, _ = _tick(vault, _at(20, 0))
    assert fired == ["dreaming-evening"]


# ----- the five-minute tick (#193) -----------------------------------------


def test_the_normal_five_minute_tick_lateness_still_runs(vault):
    # The 193 shape: the tick lands a few minutes past the target. Every candidate is past its target by
    # construction, so lateness alone must never drop a Skip slot.
    _seen(vault, _at(18, 28))
    fired, skipped = _tick(vault, _at(18, 33))
    assert fired == ["dreaming-evening"]
    assert skipped == []


def test_a_wake_just_after_the_time_counts_as_on_time(vault):
    _seen(vault, _at(17, 0))  # asleep 17:00-18:40, across the 18:30 target
    fired, skipped = _tick(vault, _at(18, 40))
    assert fired == ["dreaming-evening"]
    assert skipped == []


# ----- clock and time zone changes -----------------------------------------


def test_a_time_zone_change_is_not_a_gap(vault):
    # 17:58 in Prague (16:58Z), then the Mac moves to Helsinki: five minutes later it is 19:03 there. The
    # 18:30 Helsinki target (16:30Z) was before the last stamp: the Mac was awake at it, so it runs late.
    _seen(vault, _at(17, 58))
    helsinki = ZoneInfo("Europe/Helsinki")
    fired, skipped = _tick(vault, datetime(*DAY, 19, 3, tzinfo=helsinki))
    assert fired == ["dreaming-evening"]
    assert skipped == []


def test_a_clock_set_back_is_not_a_gap(vault):
    _seen(vault, _at(21, 0))  # the clock then went back two hours
    fired, skipped = _tick(vault, _at(19, 0))
    assert fired == ["dreaming-evening"]
    assert skipped == []


def test_the_stamp_is_utc_so_a_dst_night_measures_real_time():
    # 2026-10-25, Prague leaves summer time at 03:00 -> 02:00. 02:55 CEST (00:55Z) to 02:05 CET (01:05Z) is
    # ten real minutes, not a gap, though the wall clock went backwards.
    stamp = datetime(2026, 10, 25, 0, 55, tzinfo=UTC)
    assert _asleep_gap(stamp, datetime(2026, 10, 25, 2, 5, tzinfo=TZ).replace(fold=1)) is None


# ----- Run late and Latest only are untouched ------------------------------


@pytest.mark.parametrize("policy", ["fire", "collapse"])
def test_run_late_and_latest_only_still_run_after_a_sleep(vault, policy):
    _write_schedule(vault, _schedule(on_miss=policy))
    _seen(vault, _at(18, 0))
    fired, skipped = _tick(vault, _at(20, 0))
    assert fired == ["dreaming-evening"]
    assert skipped == []
    assert not (vault / ".scout-state" / st.ASLEEP_SKIPS_FILENAME).exists()


# ----- the rule itself -----------------------------------------------------


def _cand(on_miss: OnMissPolicy, target: datetime, attempt: int = 1) -> SlotCandidate:
    slot = Slot(
        key="s",
        type=SlotType.DREAMING,
        runner="run-dreaming.sh",
        fires_at_local="18:30",
        weekdays=("Wed",),
        missed_window_hours=4,
        on_miss=on_miss,
        cooldown_minutes=0,
    )
    return SlotCandidate(slot_key="s", slot=slot, target=target, last_fire=None, attempt=attempt)


def test_asleep_gap_threshold():
    t = _at(20, 0)
    assert _asleep_gap(None, t) is None
    assert _asleep_gap(t - st.ASLEEP_GAP, t) is None
    gap = _asleep_gap(t - st.ASLEEP_GAP - timedelta(seconds=1), t)
    assert gap == AsleepGap(since=t - st.ASLEEP_GAP - timedelta(seconds=1), until=t)


def test_asleep_skips_only_drops_skip_targets_inside_the_gap():
    gap = AsleepGap(since=_at(18, 0), until=_at(20, 0))
    now = _at(20, 0)
    inside = _cand(OnMissPolicy.SKIP, _at(18, 30))
    kept, dropped = _asleep_skips([inside], gap=gap, now=now, already={})
    assert kept == [] and dropped["s"].reason == "mac-asleep"
    # Before the gap: the Mac was awake at it.
    kept, dropped = _asleep_skips([_cand(OnMissPolicy.SKIP, _at(17, 30))], gap=gap, now=now, already={})
    assert len(kept) == 1 and dropped == {}
    # Offered again after a run that did not happen: it already had its on-time chance.
    kept, dropped = _asleep_skips([_cand(OnMissPolicy.SKIP, _at(18, 30), attempt=2)], gap=gap, now=now, already={})
    assert len(kept) == 1 and dropped == {}
    # No gap at all.
    kept, dropped = _asleep_skips([inside], gap=None, now=now, already={})
    assert len(kept) == 1 and dropped == {}
    # Dropped on an earlier tick: left out silently.
    kept, dropped = _asleep_skips([inside], gap=None, now=now, already={"s": "2026-12-09T17:30:00Z"})
    assert kept == [] and dropped == {}
