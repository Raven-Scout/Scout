"""Internal helpers of the schedule dispatcher: timezone resolution, the
last-fire index and its cache, the candidate/decision helpers, the network
probe and `main()`'s error handling.

`test_schedule_tick.py` covers the tick's decision matrix end-to-end.
This file drives the plumbing under it — the parts where a bug is silent
rather than loud:

* `_local_tz_name` decides what "08:30 local" means. A wrong answer shifts
  every slot by hours and the dispatcher still reports success, which is why
  each fallback logs to stderr instead of returning "UTC" quietly (#50).
* `_read_last_fire_index` / the `last-fire.json` cache decide whether a slot
  already ran. A stale-cache read means a double fire; a mis-parsed row means
  a missed one (#73).
* `_network_ready` gates every fire on a post-wake network being up.
"""

from __future__ import annotations

import dataclasses
import datetime as _dt
import json
import os
import socket
from pathlib import Path
from zoneinfo import ZoneInfo

import pytest

from scout import safe_write
from scout.health import OutcomeRow
from scout.schedule import OnMissPolicy, Schedule, SlotType, load_default_schedule
from scout.scripts import schedule_tick as st
from scout.scripts.schedule_tick import Decision, SlotCandidate

NOW = _dt.datetime(2026, 5, 28, 14, 0, tzinfo=_dt.UTC)  # a Thursday


@pytest.fixture(autouse=True)
def _clear_schedule_cache() -> None:
    """`_load_or_default` memoizes on mtime in a module global; reset it so
    tests can't leak a schedule into each other."""
    st._SCHEDULE_CACHE = None


def _slot(key: str, **overrides):
    import dataclasses

    template = next(iter(load_default_schedule().values()))
    return dataclasses.replace(template, key=key, **overrides)


def _candidate(key: str, *, target: _dt.datetime, last_fire: _dt.datetime | None = None, **slot_kwargs):
    return SlotCandidate(slot_key=key, slot=_slot(key, **slot_kwargs), target=target, last_fire=last_fire)


# ---------------------------------------------------------------------------
# _parse_iso_z / _weekday_name
# ---------------------------------------------------------------------------


def test_parse_iso_z_accepts_both_offset_forms() -> None:
    assert st._parse_iso_z("2026-05-28T14:00:00Z") == st._parse_iso_z("2026-05-28T14:00:00+00:00")


def test_parse_iso_z_rejects_a_non_date() -> None:
    with pytest.raises(ValueError):
        st._parse_iso_z("not-a-date")


@pytest.mark.parametrize(
    ("day", "name"),
    [(25, "Mon"), (26, "Tue"), (27, "Wed"), (28, "Thu"), (29, "Fri"), (30, "Sat"), (31, "Sun")],
)
def test_weekday_name_matches_the_schedule_vocabulary(day: int, name: str) -> None:
    """These strings are compared against `Slot.weekdays`; an off-by-one here
    silently moves every weekday-gated slot."""
    assert st._weekday_name(_dt.datetime(2026, 5, day, tzinfo=_dt.UTC)) == name


# ---------------------------------------------------------------------------
# _local_tz_name
# ---------------------------------------------------------------------------


def test_a_valid_tz_env_var_wins(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    monkeypatch.setenv("TZ", "Europe/Prague")
    assert st._local_tz_name(localtime=tmp_path / "localtime") == "Europe/Prague"


def test_an_invalid_tz_env_var_is_reported_and_ignored(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    monkeypatch.setenv("TZ", "Mars/Olympus_Mons")
    assert st._local_tz_name(localtime=tmp_path / "not-a-symlink") == "UTC"
    err = capsys.readouterr().err
    assert "$TZ='Mars/Olympus_Mons' is not a valid IANA zone" in err


def test_the_localtime_symlink_target_is_read(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    """macOS resolves /etc/localtime through several zoneinfo layouts, so the
    zone name is whatever follows the *deepest* zoneinfo* component."""
    monkeypatch.delenv("TZ", raising=False)
    zoneinfo_dir = tmp_path / "var" / "db" / "timezone" / "tz" / "2026a" / "zoneinfo" / "Europe"
    zoneinfo_dir.mkdir(parents=True)
    (zoneinfo_dir / "Prague").write_bytes(b"")

    link = tmp_path / "localtime"
    link.symlink_to(zoneinfo_dir / "Prague")
    assert st._local_tz_name(localtime=link) == "Europe/Prague"


def test_a_localtime_target_naming_an_unloadable_zone_is_reported(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    monkeypatch.delenv("TZ", raising=False)
    zoneinfo_dir = tmp_path / "usr" / "share" / "zoneinfo" / "Mars"
    zoneinfo_dir.mkdir(parents=True)
    (zoneinfo_dir / "Olympus_Mons").write_bytes(b"")

    link = tmp_path / "localtime"
    link.symlink_to(zoneinfo_dir / "Olympus_Mons")

    assert st._local_tz_name(localtime=link) == "UTC"
    assert "is not loadable; falling back to UTC" in capsys.readouterr().err


def test_a_localtime_target_with_no_zoneinfo_component_is_reported(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    monkeypatch.delenv("TZ", raising=False)
    target = tmp_path / "somewhere" / "else"
    target.parent.mkdir(parents=True)
    target.write_bytes(b"")
    link = tmp_path / "localtime"
    link.symlink_to(target)

    assert st._local_tz_name(localtime=link) == "UTC"
    err = capsys.readouterr().err
    assert "has no zoneinfo directory component" in err
    assert "set $TZ to your IANA zone" in err


def test_a_localtime_that_is_not_a_symlink_is_reported(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    monkeypatch.delenv("TZ", raising=False)
    plain = tmp_path / "localtime"
    plain.write_bytes(b"")
    assert st._local_tz_name(localtime=plain) == "UTC"
    assert "is not a symlink; falling back to UTC" in capsys.readouterr().err


def test_now_returns_a_tz_aware_datetime_in_the_resolved_zone(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("TZ", "Europe/Prague")
    now = st._now()
    assert now.tzinfo is not None
    assert str(now.tzinfo) == "Europe/Prague"


def test_now_falls_back_to_utc_for_an_unloadable_resolved_zone(monkeypatch: pytest.MonkeyPatch) -> None:
    """`_local_tz_name` validates before returning, but keep the belt-and-braces
    fallback honest — a bare `ZoneInfo(name)` raise must not crash the tick."""
    monkeypatch.setattr(st, "_local_tz_name", lambda: "Mars/Olympus_Mons")
    assert st._now().tzinfo is _dt.UTC


# ---------------------------------------------------------------------------
# _read_last_fire_index
# ---------------------------------------------------------------------------


@pytest.fixture
def logs(tmp_path: Path) -> Path:
    d = tmp_path / ".scout-logs"
    d.mkdir()
    return d


def _tracker(logs: Path, *rows: str) -> Path:
    p = logs / "usage-tracker.jsonl"
    p.write_text("\n".join(rows) + "\n", encoding="utf-8")
    return p


def test_the_index_takes_the_latest_timestamp_per_slot(logs: Path) -> None:
    tracker = _tracker(
        logs,
        json.dumps({"ts": "2026-05-28T08:30:00Z", "slot_key": "morning-briefing"}),
        json.dumps({"ts": "2026-05-28T12:30:00Z", "slot_key": "morning-briefing"}),
        json.dumps({"ts": "2026-05-28T09:00:00Z", "slot_key": "midday-consolidation"}),
    )
    index = st._read_last_fire_index(tracker)
    assert index["morning-briefing"] == st._parse_iso_z("2026-05-28T12:30:00Z")
    assert index["midday-consolidation"] == st._parse_iso_z("2026-05-28T09:00:00Z")


def test_the_index_keeps_the_newest_when_rows_arrive_out_of_order(logs: Path) -> None:
    """Several writers append to this log, so rows are not guaranteed to be in
    timestamp order — the index must keep the max, not the last seen."""
    tracker = _tracker(
        logs,
        json.dumps({"ts": "2026-05-28T12:30:00Z", "slot_key": "morning-briefing"}),
        json.dumps({"ts": "2026-05-28T08:30:00Z", "slot_key": "morning-briefing"}),
    )
    assert st._read_last_fire_index(tracker)["morning-briefing"] == st._parse_iso_z("2026-05-28T12:30:00Z")


def test_the_index_merges_the_session_tokens_log(logs: Path) -> None:
    """`session-tokens.jsonl` (the Stop hook) carries slot identity as
    `scout_mode`; both files must feed one index."""
    tracker = _tracker(logs, json.dumps({"ts": "2026-05-28T08:30:00Z", "slot_key": "morning-briefing"}))
    (logs / st.SESSION_TOKENS_FILENAME).write_text(
        json.dumps({"ts": "2026-05-28T13:00:00Z", "scout_mode": "morning-briefing"}) + "\n",
        encoding="utf-8",
    )
    assert st._read_last_fire_index(tracker)["morning-briefing"] == st._parse_iso_z("2026-05-28T13:00:00Z")


def test_the_index_renames_legacy_mode_names(logs: Path) -> None:
    legacy, canonical = next(iter(st._LEGACY_MODE_RENAME.items()))
    tracker = _tracker(logs, json.dumps({"ts": "2026-05-28T08:30:00Z", "scout_mode": legacy}))
    index = st._read_last_fire_index(tracker)
    assert canonical in index
    assert legacy not in index


def test_the_index_skips_unusable_rows(logs: Path) -> None:
    """The tracker is appended by several writers (a shell script among them);
    a torn or slot-less row must be dropped, not abort the scan."""
    tracker = _tracker(
        logs,
        "",
        "   ",
        "{torn",
        '"a bare string"',
        "[1, 2]",
        json.dumps({"ts": "2026-05-28T08:00:00Z"}),  # no slot identity (legacy budget row)
        json.dumps({"ts": "2026-05-28T08:00:00Z", "slot_key": ""}),
        json.dumps({"ts": "2026-05-28T08:00:00Z", "slot_key": 42}),
        json.dumps({"slot_key": "morning-briefing"}),  # no ts
        json.dumps({"ts": "", "slot_key": "morning-briefing"}),
        json.dumps({"ts": 1700000000, "slot_key": "morning-briefing"}),
        json.dumps({"ts": "not-a-date", "slot_key": "morning-briefing"}),
        json.dumps({"ts": "2026-05-28T12:30:00Z", "slot_key": "morning-briefing"}),
    )
    assert st._read_last_fire_index(tracker) == {"morning-briefing": st._parse_iso_z("2026-05-28T12:30:00Z")}


def test_the_index_is_empty_when_no_log_exists(logs: Path) -> None:
    assert st._read_last_fire_index(logs / "usage-tracker.jsonl") == {}


def test_the_index_skips_an_unreadable_log(logs: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    tracker = _tracker(logs, json.dumps({"ts": "2026-05-28T08:30:00Z", "slot_key": "morning-briefing"}))

    real = os.open

    def boom(path: object, *a: object, **k: object) -> int:
        if Path(str(path)).name.startswith(tracker.stem):
            raise PermissionError("permission denied")
        return real(path, *a, **k)  # type: ignore[arg-type]

    monkeypatch.setattr(os, "open", boom)
    assert st._read_last_fire_index(tracker) == {}


# ---------------------------------------------------------------------------
# last-fire cache
# ---------------------------------------------------------------------------


def test_the_cache_round_trips_and_is_reused(logs: Path, tmp_path: Path) -> None:
    state = tmp_path / ".scout-state"
    tracker = _tracker(logs, json.dumps({"ts": "2026-05-28T08:30:00Z", "slot_key": "morning-briefing"}))

    first = st._get_last_fire_index(state, tracker)
    assert (state / st.LAST_FIRE_CACHE_FILENAME).is_file()
    assert st._get_last_fire_index(state, tracker) == first


def test_a_tracker_write_invalidates_the_cache(logs: Path, tmp_path: Path) -> None:
    """The cache is mtime-keyed; a new fire must be picked up on the next tick
    or the dispatcher double-fires."""
    state = tmp_path / ".scout-state"
    tracker = _tracker(logs, json.dumps({"ts": "2026-05-28T08:30:00Z", "slot_key": "morning-briefing"}))
    st._get_last_fire_index(state, tracker)

    tracker.write_text(
        json.dumps({"ts": "2026-05-28T13:00:00Z", "slot_key": "morning-briefing"}) + "\n", encoding="utf-8"
    )
    bumped = tracker.stat().st_mtime_ns + 1_000_000_000
    os.utime(tracker, ns=(bumped, bumped))

    assert st._get_last_fire_index(state, tracker)["morning-briefing"] == st._parse_iso_z("2026-05-28T13:00:00Z")


def test_a_session_tokens_write_invalidates_the_cache(logs: Path, tmp_path: Path) -> None:
    state = tmp_path / ".scout-state"
    tracker = _tracker(logs, json.dumps({"ts": "2026-05-28T08:30:00Z", "slot_key": "morning-briefing"}))
    st._get_last_fire_index(state, tracker)

    (logs / st.SESSION_TOKENS_FILENAME).write_text(
        json.dumps({"ts": "2026-05-28T13:00:00Z", "scout_mode": "morning-briefing"}) + "\n",
        encoding="utf-8",
    )
    assert st._get_last_fire_index(state, tracker)["morning-briefing"] == st._parse_iso_z("2026-05-28T13:00:00Z")


def test_a_missing_cache_file_is_a_miss(tmp_path: Path, logs: Path) -> None:
    tracker = _tracker(logs, json.dumps({"ts": "2026-05-28T08:30:00Z", "slot_key": "b"}))
    assert st._load_last_fire_cache(tmp_path, tracker, logs / st.SESSION_TOKENS_FILENAME) is None


@pytest.mark.parametrize("body", ["{torn", '["a", "list"]', "null", "42"])
def test_a_corrupt_cache_file_is_a_miss(tmp_path: Path, logs: Path, body: str) -> None:
    (tmp_path / st.LAST_FIRE_CACHE_FILENAME).write_text(body, encoding="utf-8")
    tracker = _tracker(logs, json.dumps({"ts": "2026-05-28T08:30:00Z", "slot_key": "b"}))
    assert st._load_last_fire_cache(tmp_path, tracker, logs / st.SESSION_TOKENS_FILENAME) is None


def test_a_cache_from_a_different_schema_version_is_a_miss(tmp_path: Path, logs: Path) -> None:
    tracker = _tracker(logs, json.dumps({"ts": "2026-05-28T08:30:00Z", "slot_key": "b"}))
    (tmp_path / st.LAST_FIRE_CACHE_FILENAME).write_text(
        json.dumps({"schema_version": 999, "last_fire": {}}), encoding="utf-8"
    )
    assert st._load_last_fire_cache(tmp_path, tracker, logs / st.SESSION_TOKENS_FILENAME) is None


def test_a_cache_with_a_non_mapping_index_is_a_miss(tmp_path: Path, logs: Path) -> None:
    tracker = _tracker(logs, json.dumps({"ts": "2026-05-28T08:30:00Z", "slot_key": "b"}))
    tokens = logs / st.SESSION_TOKENS_FILENAME
    (tmp_path / st.LAST_FIRE_CACHE_FILENAME).write_text(
        json.dumps(
            {
                "schema_version": st._LAST_FIRE_CACHE_SCHEMA_VERSION,
                "tracker_mtime_ns": st._file_mtime_ns(tracker),
                "session_tokens_mtime_ns": st._file_mtime_ns(tokens),
                "last_fire": ["not", "a", "mapping"],
            }
        ),
        encoding="utf-8",
    )
    assert st._load_last_fire_cache(tmp_path, tracker, tokens) is None


def test_individual_bad_cache_rows_are_skipped(tmp_path: Path, logs: Path) -> None:
    tracker = _tracker(logs, json.dumps({"ts": "2026-05-28T08:30:00Z", "slot_key": "b"}))
    tokens = logs / st.SESSION_TOKENS_FILENAME
    (tmp_path / st.LAST_FIRE_CACHE_FILENAME).write_text(
        json.dumps(
            {
                "schema_version": st._LAST_FIRE_CACHE_SCHEMA_VERSION,
                "tracker_mtime_ns": st._file_mtime_ns(tracker),
                "session_tokens_mtime_ns": st._file_mtime_ns(tokens),
                "last_fire": {
                    "morning-briefing": "2026-05-28T08:30:00Z",
                    "bad-ts": "not-a-date",
                    "bad-value": 42,
                },
            }
        ),
        encoding="utf-8",
    )
    loaded = st._load_last_fire_cache(tmp_path, tracker, tokens)
    assert loaded is not None
    assert set(loaded) == {"morning-briefing"}


def test_file_mtime_ns_is_none_for_a_missing_file(tmp_path: Path) -> None:
    assert st._file_mtime_ns(tmp_path / "nope") is None


def test_a_failed_cache_write_leaves_no_tempfile(tmp_path: Path, logs: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    state = tmp_path / ".scout-state"
    state.mkdir()
    tracker = _tracker(logs, json.dumps({"ts": "2026-05-28T08:30:00Z", "slot_key": "b"}))

    def boom(*a: object, **k: object) -> None:
        raise OSError("read-only filesystem")

    monkeypatch.setattr(safe_write.os, "replace", boom)  # fails once the temp file is written
    st._write_last_fire_cache(state, {"b": NOW}, tracker, logs / st.SESSION_TOKENS_FILENAME)

    assert not (state / st.LAST_FIRE_CACHE_FILENAME).exists()
    assert list(state.glob("*.tmp")) == []


# ---------------------------------------------------------------------------
# _compute_due_slots
# ---------------------------------------------------------------------------


def test_a_slot_already_fired_after_todays_target_is_not_a_candidate() -> None:
    sched = Schedule({"b": _slot("b", fires_at_local="08:30", cooldown_minutes=0)})
    target = sched["b"].target_today(now=NOW)
    assert target is not None
    fired = {"b": target + _dt.timedelta(minutes=1)}
    assert st._compute_due_slots(sched, fired, NOW) == []


def test_a_slot_inside_its_cooldown_is_not_a_candidate() -> None:
    sched = Schedule({"b": _slot("b", fires_at_local="08:30", cooldown_minutes=600)})
    target = sched["b"].target_today(now=NOW)
    assert target is not None
    # Fired before today's target (so not "already fired") but recently enough
    # to still be inside the 10h cooldown.
    fired = {"b": target - _dt.timedelta(minutes=30)}
    assert st._compute_due_slots(sched, fired, NOW) == []


def test_a_slot_whose_cooldown_has_elapsed_is_a_candidate() -> None:
    """Cooldown suppresses a re-fire right after a run; once it lapses the slot
    becomes eligible again."""
    sched = Schedule({"b": _slot("b", fires_at_local="08:30", cooldown_minutes=30)})
    target = sched["b"].target_today(now=NOW)
    assert target is not None
    fired = {"b": target - _dt.timedelta(hours=6)}
    candidates = st._compute_due_slots(sched, fired, NOW)
    assert [c.slot_key for c in candidates] == ["b"]
    assert candidates[0].last_fire == fired["b"]


def test_a_never_fired_due_slot_is_a_candidate() -> None:
    sched = Schedule({"b": _slot("b", fires_at_local="08:30", cooldown_minutes=0)})
    candidates = st._compute_due_slots(sched, {}, NOW)
    assert [c.slot_key for c in candidates] == ["b"]
    assert candidates[0].last_fire is None


def test_a_future_target_is_not_a_candidate() -> None:
    sched = Schedule({"b": _slot("b", fires_at_local="23:59", cooldown_minutes=0)})
    assert st._compute_due_slots(sched, {}, NOW) == []


def test_a_weekday_excluded_slot_is_not_a_candidate() -> None:
    # NOW is a Thursday.
    sched = Schedule({"b": _slot("b", fires_at_local="08:30", weekdays=("Sat", "Sun"))})
    assert st._compute_due_slots(sched, {}, NOW) == []


# ---------------------------------------------------------------------------
# _compute_due_slots: a window that crosses midnight
# ---------------------------------------------------------------------------

LATE = {"fires_at_local": "22:00", "missed_window_hours": 6, "cooldown_minutes": 0}
AFTER_MIDNIGHT = _dt.datetime(2026, 5, 29, 0, 30, tzinfo=_dt.UTC)  # Friday; NOW's Thursday was yesterday
LAST_NIGHT = _dt.datetime(2026, 5, 28, 22, 0, tzinfo=_dt.UTC)


def test_target_on_is_the_same_wall_time_on_an_earlier_day() -> None:
    slot = _slot("b", fires_at_local="22:00", tz="Europe/Prague")
    now = _dt.datetime(2026, 5, 29, 0, 30, tzinfo=ZoneInfo("Europe/Prague"))
    assert slot.target_on(now=now) == slot.target_today(now=now)
    assert slot.target_on(now=now, days_ago=1) == _dt.datetime(2026, 5, 28, 22, 0, tzinfo=ZoneInfo("Europe/Prague"))
    # The weekday judged is that day's, not today's.
    assert _slot("b", weekdays=("Fri",)).target_on(now=now, days_ago=1) is None
    assert _slot("b", weekdays=("Thu",)).target_on(now=now, days_ago=1) is not None
    with pytest.raises(ValueError):
        slot.target_on(now=_dt.datetime(2026, 5, 29, 0, 30), days_ago=1)


def test_last_nights_slot_is_still_due_after_midnight_inside_its_window() -> None:
    """A 22:00 slot with a six-hour window used to stop being due at 00:00:
    only today's target was judged, and today's is still ahead (#919)."""
    sched = Schedule({"b": _slot("b", **LATE)})
    candidates = st._compute_due_slots(sched, {}, AFTER_MIDNIGHT)
    assert [(c.slot_key, c.target) for c in candidates] == [("b", LAST_NIGHT)]
    assert st._apply_miss_rules(candidates, now=AFTER_MIDNIGHT)["b"] == Decision(action="fire")


def test_last_nights_slot_that_fired_is_not_due_again() -> None:
    sched = Schedule({"b": _slot("b", **LATE)})
    fired = {"b": LAST_NIGHT + _dt.timedelta(minutes=5)}
    assert st._compute_due_slots(sched, fired, AFTER_MIDNIGHT) == []


def test_last_nights_slot_past_its_window_is_dropped_without_a_stale_skip() -> None:
    """Yesterday's target outside its window was reported stale yesterday. It
    is not a candidate today, so no tick reports it again."""
    sched = Schedule({"b": _slot("b", **LATE)})
    assert st._compute_due_slots(sched, {}, LAST_NIGHT + _dt.timedelta(hours=6, minutes=5)) == []


def test_yesterdays_target_counts_only_on_a_day_the_slot_runs() -> None:
    weekdays_only = Schedule({"b": _slot("b", **LATE, weekdays=("Mon", "Tue", "Wed", "Thu", "Fri"))})
    saturday = _dt.datetime(2026, 5, 30, 0, 30, tzinfo=_dt.UTC)  # yesterday was Friday: it runs
    monday = _dt.datetime(2026, 6, 1, 0, 30, tzinfo=_dt.UTC)  # yesterday was Sunday: it doesn't
    assert [c.target.day for c in st._compute_due_slots(weekdays_only, {}, saturday)] == [29]
    assert st._compute_due_slots(weekdays_only, {}, monday) == []


def test_a_window_of_a_day_or_more_does_not_reach_back_past_midnight() -> None:
    """With a window of 24 hours or more yesterday's target would stay due right
    up to today's. A Mac asleep all of yesterday would then run the slot when it
    woke and again at today's target. Today's target takes over at midnight, as
    it always did for such a window."""
    before_todays_target = _dt.datetime(2026, 5, 29, 7, 0, tzinfo=_dt.UTC)
    for hours, due in ((23, [28]), (24, []), (30, [])):
        sched = Schedule({"b": _slot("b", fires_at_local="08:30", missed_window_hours=hours, cooldown_minutes=0)})
        assert [c.target.day for c in st._compute_due_slots(sched, {}, before_todays_target)] == due, hours


def test_todays_target_wins_once_it_has_passed() -> None:
    sched = Schedule({"b": _slot("b", fires_at_local="00:10", missed_window_hours=30, cooldown_minutes=0)})
    candidates = st._compute_due_slots(sched, {}, AFTER_MIDNIGHT)
    assert [c.target for c in candidates] == [_dt.datetime(2026, 5, 29, 0, 10, tzinfo=_dt.UTC)]


# ---------------------------------------------------------------------------
# _compute_due_slots: a fired slot whose run did not happen is offered again
# ---------------------------------------------------------------------------

TARGET = _dt.datetime(2026, 5, 28, 8, 30, tzinfo=_dt.UTC)
FIRED = TARGET + _dt.timedelta(minutes=2)
MORNING = {"fires_at_local": "08:30", "missed_window_hours": 6, "cooldown_minutes": 600}


def _ended(at: _dt.datetime, outcome: str = "failed", failure_class: str = "auth_race", slot: str = "b") -> OutcomeRow:
    return OutcomeRow(
        slot=slot,
        mode=slot,
        started_at=at - _dt.timedelta(minutes=1),
        finished_at=at,
        exit_code=0 if outcome.startswith("skipped") or outcome == "ok" else 1,
        failure_class=failure_class,
        outcome=outcome,
        log=None,
        commits_in_window=None,
        newest_commit=None,
    )


def _due(rows: list[OutcomeRow], *, now: _dt.datetime, fired: _dt.datetime = FIRED, budget_backoff=None, **slot_kwargs):
    sched = Schedule({"b": _slot("b", **{**MORNING, **slot_kwargs})})
    return st._compute_due_slots(sched, {"b": fired}, now, outcomes=lambda: rows, budget_backoff=budget_backoff)


@pytest.mark.parametrize(
    ("outcome", "failure_class"),
    [
        ("skipped_lock", ""),
        ("skipped_lease", "lease_held"),
        ("skipped_lease", "lease_unavailable"),
        ("failed", "auth_race"),
        ("failed", "org_settings"),
        ("failed", "start_timeout"),
    ],
)
def test_a_run_that_did_not_happen_is_offered_again(outcome: str, failure_class: str) -> None:
    """The fire is recorded when the run is spawned. A run that then lost the
    wait for the lock or the lease, or failed before a session started, used
    to leave the slot spent for the day (#919)."""
    ended = FIRED + _dt.timedelta(minutes=3)
    candidates = _due([_ended(ended, outcome, failure_class)], now=ended + st.REOFFER_GAP)
    assert [(c.slot_key, c.target, c.attempt) for c in candidates] == [("b", TARGET, 2)]
    # Inside the slot's cooldown (600 min): the cooldown spaces runs that happened.
    assert st._apply_miss_rules(candidates, now=ended + st.REOFFER_GAP)["b"] == Decision(action="fire")


@pytest.mark.parametrize(
    ("outcome", "failure_class"),
    [
        ("ok", "ok"),
        ("failed", "budget"),
        ("failed", "rate_limited"),
        ("failed", "oauth_expired"),
        ("failed", "network"),
        ("failed", "timeout"),
        ("failed", "unknown"),
        ("failed", ""),
        ("skipped_budget", ""),
        ("skipped_redundant", ""),
        ("skipped_gates", ""),
        ("skipped_sandbox", ""),
        ("skipped_runtime", ""),
    ],
)
def test_a_run_that_happened_or_cannot_clear_by_itself_is_not_offered_again(outcome: str, failure_class: str) -> None:
    ended = FIRED + _dt.timedelta(minutes=3)
    assert _due([_ended(ended, outcome, failure_class)], now=ended + _dt.timedelta(hours=1)) == []


@pytest.mark.parametrize("failure_class", sorted(st.REOFFER_FAILURES))
def test_a_run_resumed_from_its_commits_is_not_offered_again(failure_class: str) -> None:
    """Its first attempt had a session and made commits (#937); only the resumed one failed before a session. A new
    run would start from the top and redo them."""
    ended = FIRED + _dt.timedelta(minutes=3)
    row = dataclasses.replace(_ended(ended, "failed", failure_class), resumed=True, resume_commits=2)
    now = ended + _dt.timedelta(hours=1)
    notes: dict[str, str] = {}
    sched = Schedule({"b": _slot("b", **MORNING)})
    assert st._compute_due_slots(sched, {"b": FIRED}, now, outcomes=lambda: [row], notes=notes) == []
    assert f"failed ({failure_class}, after it was resumed from its commits)" in notes["b"]


def test_a_slot_is_not_offered_again_before_the_gap_has_passed() -> None:
    ended = FIRED + _dt.timedelta(minutes=3)
    assert _due([_ended(ended)], now=ended + st.REOFFER_GAP - _dt.timedelta(seconds=1)) == []


def test_a_fired_slot_with_no_outcome_yet_is_still_running() -> None:
    # Yesterday's failure of the same slot says nothing about today's fire.
    old = _ended(TARGET - _dt.timedelta(hours=23))
    assert _due([], now=FIRED + _dt.timedelta(hours=1)) == []
    assert _due([old], now=FIRED + _dt.timedelta(hours=1)) == []
    assert _due([_ended(FIRED + _dt.timedelta(minutes=3), slot="other")], now=FIRED + _dt.timedelta(hours=1)) == []


def test_a_slot_offered_again_waits_for_that_run_to_end() -> None:
    """After the second fire the newest outcome is still the first run's: the
    second run is in flight, not failed."""
    first = _ended(FIRED + _dt.timedelta(minutes=3))
    refired = FIRED + _dt.timedelta(minutes=20)
    assert _due([first], now=refired + _dt.timedelta(minutes=30), fired=refired) == []
    # The index often holds the session's end, a second or two before the row's finished_at.
    second = _ended(refired + _dt.timedelta(minutes=5))
    late = _due(
        [first, second], now=refired + _dt.timedelta(minutes=30), fired=second.finished_at + st.FIRE_MATCH_SLACK
    )
    assert [c.attempt for c in late] == [3]


def test_a_slot_is_offered_again_at_most_twice() -> None:
    ends = [FIRED + _dt.timedelta(minutes=m) for m in (3, 23, 43)]
    rows = [_ended(at) for at in ends]
    assert [c.attempt for c in _due(rows[:2], now=ends[1] + st.REOFFER_GAP, fired=ends[1])] == [3]
    assert st.REOFFER_MAX == 2
    assert _due(rows, now=ends[2] + _dt.timedelta(hours=1), fired=ends[2]) == []


def test_a_slot_that_ran_is_not_offered_again_when_a_later_run_now_fails() -> None:
    """The scheduled run finished. A person then pressed Run now, which records a
    fire under the same slot, and that run failed before a session started. The
    slot ran for this target: the failed extra run is not a reason to run it a
    third time."""
    ran = _ended(FIRED + _dt.timedelta(minutes=10), "ok", "ok")
    run_now = FIRED + _dt.timedelta(minutes=30)
    failed = _ended(run_now + _dt.timedelta(minutes=1))
    assert _due([ran, failed], now=failed.finished_at + _dt.timedelta(minutes=11), fired=run_now) == []


@pytest.mark.parametrize(
    ("outcome", "failure_class"),
    [("failed", "budget"), ("failed", "rate_limited"), ("failed", "timeout"), ("skipped_gates", "")],
)
def test_one_run_that_cannot_clear_by_itself_ends_the_offers_for_that_target(outcome: str, failure_class: str) -> None:
    """Whatever stopped the first run still holds, or the run did start a session.
    A later Run now that fails early does not reopen the slot."""
    first = _ended(FIRED + _dt.timedelta(minutes=3), outcome, failure_class)
    run_now = FIRED + _dt.timedelta(minutes=30)
    second = _ended(run_now + _dt.timedelta(minutes=1), "skipped_lock", "")
    assert _due([first, second], now=second.finished_at + _dt.timedelta(minutes=11), fired=run_now) == []


def test_a_slot_is_not_offered_again_past_its_missed_window() -> None:
    """Past the window a late run is worse than none, and a slot that did fire
    must not turn into a stale skip on every later tick."""
    ended = FIRED + _dt.timedelta(minutes=3)
    assert _due([_ended(ended)], now=TARGET + _dt.timedelta(hours=6, minutes=1)) == []


def test_the_ledger_is_read_only_for_a_slot_that_fired_inside_its_window() -> None:
    def unread() -> list[OutcomeRow]:
        raise AssertionError("the run ledger was read")

    never = Schedule({"b": _slot("b", **MORNING)})
    assert [c.attempt for c in st._compute_due_slots(never, {}, NOW, outcomes=unread)] == [1]
    stale = Schedule({"b": _slot("b", **{**MORNING, "missed_window_hours": 1})})
    assert st._compute_due_slots(stale, {"b": FIRED}, NOW, outcomes=unread) == []
    # Without a ledger reader a fired slot stays fired, as before.
    assert st._compute_due_slots(never, {"b": FIRED}, NOW) == []


def test_the_ledger_is_read_once_for_all_the_slots_of_a_tick() -> None:
    reads: list[int] = []
    ended = FIRED + _dt.timedelta(minutes=3)
    rows = [_ended(ended, slot="a"), _ended(ended, "skipped_lock", "", slot="b")]

    def outcomes() -> list[OutcomeRow]:
        reads.append(1)
        return rows

    sched = Schedule({key: _slot(key, **MORNING) for key in ("a", "b")})
    candidates = st._compute_due_slots(sched, {"a": FIRED, "b": FIRED}, ended + st.REOFFER_GAP, outcomes=outcomes)
    assert [(c.slot_key, c.attempt) for c in candidates] == [("a", 2), ("b", 2)] and reads == [1]


def test_a_fire_and_its_row_are_matched_as_run_health_matches_them() -> None:
    from scout import health

    assert st.FIRE_MATCH_SLACK == health.FIRE_MATCH_SLACK
    # Every outcome the tick acts on is one the ledger can hold.
    assert st.REOFFER_SKIPS <= health.SKIP_OUTCOMES


def test_run_outcomes_reads_the_vaults_ledger(tmp_path: Path) -> None:
    logs = tmp_path / ".scout-logs"
    logs.mkdir()
    row = {"slot": "b", "started_at": 1780000000, "finished_at": 1780000060, "exit_code": 1}
    (logs / "run-outcomes.jsonl").write_text(json.dumps({**row, "failure_class": "auth_race"}) + "\n")
    assert [(r.slot, r.outcome, r.failure_class) for r in st._run_outcomes(tmp_path)] == [("b", "failed", "auth_race")]
    assert st._run_outcomes(tmp_path / "no-such-vault") == []


def test_a_ledger_that_cannot_be_read_leaves_fired_slots_fired(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    """The tick runs every scheduled session: a broken ledger reader must cost
    the second chance, never the tick."""
    from scout import health

    def boom(_vault: Path) -> list[OutcomeRow]:
        raise RuntimeError(f"cannot parse {tmp_path}")

    monkeypatch.setattr(health, "read_outcomes", boom)
    assert st._run_outcomes(tmp_path) == []
    err = capsys.readouterr().err
    assert "run ledger not read: RuntimeError" in err and str(tmp_path) not in err


def _rate_limited(at: _dt.datetime, lifts: _dt.datetime, slot: str = "a") -> OutcomeRow:
    import dataclasses

    return dataclasses.replace(_ended(at, "failed", "rate_limited", slot=slot), resets_at=lifts)


def _budget(at: _dt.datetime, reason: str | None, slot: str = "b") -> OutcomeRow:
    import dataclasses

    return dataclasses.replace(_ended(at, "skipped_budget", "", slot=slot), skip_reason=reason)


HOUR = _dt.timedelta(hours=1)


@pytest.mark.parametrize("reason", ["cost_cap", "token_cap", None])
def test_a_budget_skip_for_a_cap_or_no_reason_is_never_offered_again(reason: str | None) -> None:
    """The owner chose the cap (#919 review): a slot it skipped stays skipped. A row from a runner
    that recorded no reason can't be told from one, so it is final too."""
    ended = FIRED + _dt.timedelta(minutes=1)
    for later in (st.REOFFER_GAP, 3 * HOUR, 5 * HOUR + _dt.timedelta(minutes=50)):
        assert _due([_budget(ended, reason)], now=ended + later) == []


def test_a_usage_limit_skip_is_offered_again_when_the_limit_lifts() -> None:
    """The ledger says when the usage limit holding the runs lifts: the skipped slot runs then."""
    lifts = FIRED + HOUR
    limit = _rate_limited(TARGET - _dt.timedelta(minutes=30), lifts)
    skipped = _budget(FIRED + _dt.timedelta(minutes=1), "usage_limit")
    assert _due([limit, skipped], now=lifts - _dt.timedelta(seconds=1)) == []
    assert [c.attempt for c in _due([limit, skipped], now=lifts)] == [2]
    # A limit that lifts a minute after the skip still leaves the usual gap.
    soon = _rate_limited(TARGET - _dt.timedelta(minutes=30), skipped.finished_at + _dt.timedelta(minutes=1))
    assert _due([soon, skipped], now=skipped.finished_at + _dt.timedelta(minutes=5)) == []
    assert [c.attempt for c in _due([soon, skipped], now=skipped.finished_at + st.REOFFER_GAP)] == [2]


@pytest.mark.parametrize("outcome", ["ok", "failed"])
def test_a_run_on_another_runtime_does_not_hide_the_usage_limit(outcome: str) -> None:
    """A local-model run between Claude's limit and the skip: the skipped slot still waits for the named reset."""
    import dataclasses

    lifts = FIRED + 5 * HOUR
    limit = _rate_limited(TARGET - _dt.timedelta(minutes=30), lifts)
    other = _ended(TARGET - _dt.timedelta(minutes=10), outcome, "network" if outcome == "failed" else "", slot="c")
    local = dataclasses.replace(other, agent_runtime="claude-code-local")
    skipped = _budget(FIRED + _dt.timedelta(minutes=1), "usage_limit")
    rows = [limit, local, skipped]
    assert _due(rows, now=lifts - _dt.timedelta(seconds=1)) == []
    assert [c.attempt for c in _due(rows, now=lifts)] == [2]


def test_a_usage_limit_skip_the_ledger_names_no_reset_for_waits_like_a_rate_limit() -> None:
    skipped = _budget(FIRED + _dt.timedelta(minutes=1), "usage_limit")
    assert _due([skipped], now=skipped.finished_at + 2 * HOUR - _dt.timedelta(seconds=1)) == []
    assert [c.attempt for c in _due([skipped], now=skipped.finished_at + 2 * HOUR)] == [2]


@pytest.mark.parametrize(("reason", "waits"), [("rate_limit", 2), ("recent_failure", 1)])
def test_a_backoff_skip_is_offered_again_after_the_budget_checks_backoff(reason: str, waits: int) -> None:
    """The check backs off for twice its failure backoff after a rate limit, and for the backoff
    after a failed run: the skipped slot is offered again once that has passed."""
    skipped = _budget(FIRED + _dt.timedelta(minutes=1), reason)
    backoff = _dt.timedelta(minutes=30)
    after = skipped.finished_at + waits * backoff
    assert _due([skipped], now=after - _dt.timedelta(seconds=1), budget_backoff=lambda: backoff) == []
    assert [c.attempt for c in _due([skipped], now=after, budget_backoff=lambda: backoff)] == [2]
    # Without a backoff given, the budget check's default.
    assert [c.attempt for c in _due([skipped], now=skipped.finished_at + waits * HOUR)] == [2]


def test_the_budget_backoff_is_read_once_and_only_for_a_backoff_skip() -> None:
    reads: list[int] = []

    def backoff() -> _dt.timedelta:
        reads.append(1)
        return HOUR

    ended = FIRED + _dt.timedelta(minutes=3)
    sched = Schedule({key: _slot(key, **MORNING) for key in ("a", "b", "c")})
    lock = [_ended(ended, "skipped_lock", "", slot="a"), _budget(ended, "cost_cap", slot="c")]
    st._compute_due_slots(
        sched, {"a": FIRED, "c": FIRED}, ended + st.REOFFER_GAP, outcomes=lambda: lock, budget_backoff=backoff
    )
    assert reads == []
    budget = [_budget(ended, "recent_failure", slot=k) for k in ("b", "c")]
    candidates = st._compute_due_slots(
        sched, {"b": FIRED, "c": FIRED}, ended + HOUR, outcomes=lambda: budget, budget_backoff=backoff
    )
    assert [(c.slot_key, c.attempt) for c in candidates] == [("a", 1), ("b", 2), ("c", 2)] and reads == [1]


def test_budget_skips_count_toward_the_limit_of_two() -> None:
    ends = [FIRED + _dt.timedelta(minutes=m) for m in (1, 61, 121)]
    rows = [_budget(at, "recent_failure") for at in ends]
    assert [c.attempt for c in _due(rows[:2], now=ends[1] + HOUR, fired=ends[1])] == [3]
    assert _due(rows, now=ends[2] + HOUR, fired=ends[2]) == []


def test_a_cap_skip_ends_the_offers_for_that_target() -> None:
    """A cost-capped run, then a Run now that lost the lock wait: the cap still holds."""
    first = _budget(FIRED + _dt.timedelta(minutes=1), "cost_cap")
    second = _ended(FIRED + _dt.timedelta(minutes=31), "skipped_lock", "")
    assert _due([first, second], now=second.finished_at + HOUR, fired=second.finished_at) == []


def test_the_reasons_offered_again_are_ones_the_ledger_can_hold() -> None:
    from scout import health
    from scout.scripts import budget_check

    assert st.REOFFER_BUDGET_REASONS < health.BUDGET_SKIP_REASONS
    lifts = {budget_check.USAGE_LIMIT, budget_check.RATE_LIMIT, budget_check.RECENT_FAILURE}
    assert lifts | {health.BUDGET_CHECK_FAILED, budget_check.PAUSED} == st.REOFFER_BUDGET_REASONS
    assert budget_check.COST_CAP in health.BUDGET_SKIP_REASONS - st.REOFFER_BUDGET_REASONS
    assert _dt.timedelta(minutes=budget_check.DEFAULT_FAILURE_BACKOFF_MIN) == st._DEFAULT_BUDGET_BACKOFF


def test_budget_backoff_reads_the_vaults_failure_backoff(tmp_path: Path) -> None:
    assert st._budget_backoff(tmp_path) == st._DEFAULT_BUDGET_BACKOFF
    (tmp_path / "scout-config.yaml").write_text("budget:\n  failure_backoff_minutes: 20\n", encoding="utf-8")
    assert st._budget_backoff(tmp_path) == _dt.timedelta(minutes=20)


def test_a_budget_config_that_cannot_be_read_falls_back_to_the_default(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    from scout.scripts import budget_check

    def boom(_path: Path) -> object:
        raise ValueError(f"bad {tmp_path}")

    monkeypatch.setattr(budget_check, "load_config", boom)
    assert st._budget_backoff(tmp_path) == st._DEFAULT_BUDGET_BACKOFF
    err = capsys.readouterr().err
    assert "budget config not read: ValueError" in err and str(tmp_path) not in err


# ---------------------------------------------------------------------------
# _hold_reoffers: a slot offered again waits while another run is going
# ---------------------------------------------------------------------------


def _fire(keys_attempts: dict[str, int]) -> tuple[dict[str, Decision], dict[str, SlotCandidate]]:
    import dataclasses

    cands = {k: dataclasses.replace(_candidate(k, target=TARGET), attempt=a) for k, a in keys_attempts.items()}
    return {k: Decision(action="fire") for k in cands}, cands


def test_a_reoffer_waits_while_another_run_is_going() -> None:
    """When a usage limit lifts, every slot it held is due at once: the second must not start under
    the first, where it would lose the lock wait and spend an offer."""
    decisions, cands = _fire({"a": 1, "b": 2, "c": 3})
    assert st._hold_reoffers(decisions, cands, lambda: True) == ["b", "c"]
    assert decisions == {
        "a": Decision(action="fire"),
        "b": Decision(action="wait", reason=st.REOFFER_WAIT),
        "c": Decision(action="wait", reason=st.REOFFER_WAIT),
    }
    assert st._filter_winner_by_priority(Schedule({k: c.slot for k, c in cands.items()}), decisions) == "a"


def test_a_reoffer_fires_when_no_run_is_going_and_busy_is_asked_only_for_one() -> None:
    def unasked() -> bool:
        raise AssertionError("asked whether a run is going")

    first, cands = _fire({"a": 1})
    assert st._hold_reoffers(first, cands, unasked) == [] and first == {"a": Decision(action="fire")}
    again, cands = _fire({"b": 2})
    assert st._hold_reoffers(again, cands, lambda: False) == [] and again == {"b": Decision(action="fire")}


def test_run_busy_is_a_live_lock_or_a_runner_starting(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    # _run_busy asks scout.run_state (#936), which reads the lock holder and the recent start events.
    from scout import run_state

    monkeypatch.setattr(run_state, "_holder", lambda _v: None)
    monkeypatch.setattr(run_state, "starting_run", lambda _l, _n: None)
    assert st._run_busy(tmp_path, tmp_path, NOW) is False
    monkeypatch.setattr(run_state, "starting_run", lambda _l, _n: "b")
    assert st._run_busy(tmp_path, tmp_path, NOW) is True
    monkeypatch.setattr(run_state, "starting_run", lambda _l, _n: None)
    monkeypatch.setattr(run_state, "_holder", lambda _v: 4242)
    assert st._run_busy(tmp_path, tmp_path, NOW) is True


def test_usage_hold_until_names_its_caller_in_the_log(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    from scout import health

    def boom(_vault: Path) -> list[OutcomeRow]:
        raise RuntimeError("x")

    monkeypatch.setattr(health, "read_outcomes", boom)
    assert st._usage_hold_until(tmp_path, NOW, caller="schedule tick --explain") is None
    assert "scout: schedule tick --explain: run ledger not read: RuntimeError" in capsys.readouterr().err
    assert st._usage_hold_until(tmp_path, NOW) is None
    assert "scout: run-once: run ledger not read" in capsys.readouterr().err


# ---------------------------------------------------------------------------
# _compute_due_slots(notes=...): why a slot is not a candidate (--explain)
# ---------------------------------------------------------------------------


def _notes(sched: Schedule, last_fire: dict[str, _dt.datetime], now: _dt.datetime, rows=None) -> dict[str, str]:
    notes: dict[str, str] = {}
    st._compute_due_slots(
        sched, last_fire, now, outcomes=(lambda: rows or []) if rows is not None else None, notes=notes
    )
    return notes


def test_notes_say_why_a_slot_is_not_due() -> None:
    weekend = _slot("w", fires_at_local="08:30", weekdays=("Sat", "Sun"), missed_window_hours=2)
    later = _slot("l", fires_at_local="20:00", missed_window_hours=2)
    sched = Schedule({"w": weekend, "l": later})
    assert _notes(sched, {}, NOW) == {"w": "not a day it runs", "l": "next at 20:00"}


def test_notes_say_how_a_fired_slot_stands() -> None:
    sched = Schedule({"b": _slot("b", **MORNING)})
    ended = FIRED + _dt.timedelta(minutes=3)
    fired = "fired at 08:32 for its 08:30 run"
    assert _notes(sched, {"b": FIRED}, ended) == {"b": fired}
    assert _notes(sched, {"b": FIRED}, ended, rows=[]) == {"b": f"{fired}: fired at 08:32; its run has not ended yet"}
    ok = [_ended(ended, "ok", "ok")]
    assert _notes(sched, {"b": FIRED}, ended, rows=ok) == {"b": f"{fired}: a run for this target ended ok at 08:35"}
    lock = [_ended(ended, "skipped_lock", "")]
    assert _notes(sched, {"b": FIRED}, ended, rows=lock) == {
        "b": f"{fired}: its run ended skipped_lock at 08:35; offered again from 08:45"
    }
    assert _notes(sched, {"b": FIRED}, ended + st.REOFFER_GAP, rows=lock) == {
        "b": "offered again: its run ended skipped_lock at 08:35"
    }
    race = [_ended(ended)]
    late = TARGET + _dt.timedelta(hours=7)
    assert _notes(sched, {"b": FIRED}, late, rows=race) == {"b": f"{fired}; its missed window closed at 14:30"}
    refired = FIRED + _dt.timedelta(minutes=20)
    assert _notes(sched, {"b": refired}, refired + _dt.timedelta(minutes=30), rows=race) == {
        "b": "fired at 08:52 for its 08:30 run: fired again at 08:52; that run has not ended yet"
    }
    three = [_ended(FIRED + _dt.timedelta(minutes=m)) for m in (3, 23, 43)]
    last = three[-1].finished_at
    assert _notes(sched, {"b": last}, last + _dt.timedelta(hours=1), rows=three) == {
        "b": "fired at 09:15 for its 08:30 run: offered again 2 times for this target already"
    }


def test_notes_name_a_cooldown_and_another_days_times() -> None:
    sched = Schedule({"b": _slot("b", **MORNING)})  # a 600-minute cooldown
    early = TARGET - _dt.timedelta(hours=1, minutes=30)
    assert _notes(sched, {"b": early}, NOW) == {"b": "in its cooldown until 17:00"}
    assert st._clock(TARGET - _dt.timedelta(days=1), NOW) == "Wed 08:30"


# ---------------------------------------------------------------------------
# _SkipsReported: a skip is reported once per slot, target and reason
# ---------------------------------------------------------------------------


def test_a_skip_is_reported_once_per_slot_target_and_reason(tmp_path: Path) -> None:
    log = st._SkipsReported.read(tmp_path)
    assert log.first("b", TARGET, "stale-after-window") is True
    assert log.first("b", TARGET, "stale-after-window") is False
    assert log.seen("b", TARGET, "stale-after-window") is True
    # Another reason for the same target, and the same reason for the next target, are new.
    assert log.first("b", TARGET, "network-offline") is True
    tomorrow = TARGET + _dt.timedelta(days=1)
    assert log.first("b", tomorrow, "stale-after-window") is True
    assert log.seen("b", TARGET, "network-offline") is False
    # A skip with no target is always reported, and never recorded.
    assert log.first("c", None, "x") is True and log.first("c", None, "x") is True
    assert log.seen("c", None, "x") is False and "c" not in log.reported


def test_the_skip_record_round_trips_and_keeps_only_the_schedules_slots(tmp_path: Path) -> None:
    sched = Schedule({"b": _slot("b", **MORNING)})
    log = st._SkipsReported.read(tmp_path)
    log.first("b", TARGET, "stale-after-window")
    log.first("gone", TARGET, "stale-after-window")
    log.save(sched)
    again = st._SkipsReported.read(tmp_path)
    assert again.reported == {"b": {"target": "2026-05-28T08:30:00Z", "reasons": ["stale-after-window"]}}
    assert again.first("b", TARGET, "stale-after-window") is False


def test_an_unchanged_skip_record_is_not_written(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    sched = Schedule({"b": _slot("b", **MORNING)})
    st._SkipsReported.read(tmp_path).save(sched)
    assert not (tmp_path / st.SKIPS_REPORTED_FILENAME).exists()


@pytest.mark.parametrize(
    "body",
    [
        "not json",
        '{"reported": []}',
        '{"reported": {"b": "x"}}',
        '{"reported": {"b": {"target": 1, "reasons": []}}}',
        '{"reported": {"b": {"target": "t", "reasons": "x"}}}',
    ],
)
def test_a_malformed_skip_record_reads_as_empty(tmp_path: Path, body: str) -> None:
    (tmp_path / st.SKIPS_REPORTED_FILENAME).write_text(body, encoding="utf-8")
    assert st._SkipsReported.read(tmp_path).reported == {}


def test_bad_reasons_in_the_skip_record_are_dropped(tmp_path: Path) -> None:
    (tmp_path / st.SKIPS_REPORTED_FILENAME).write_text(
        '{"reported": {"b": {"target": "t", "reasons": ["a", 3]}}}', encoding="utf-8"
    )
    assert st._SkipsReported.read(tmp_path).reported == {"b": {"target": "t", "reasons": ["a"]}}


def test_a_held_reoffer_round_trips_and_is_released(tmp_path: Path) -> None:
    sched = Schedule({"b": _slot("b", **MORNING)})
    log = st._SkipsReported.read(tmp_path)
    log.hold(_candidate("b", target=TARGET, **MORNING))
    log.save(sched)
    held = st._SkipsReported.read(tmp_path).held
    assert held == {
        "b": {
            "target": "2026-05-28T08:30:00Z",
            "target_local": TARGET.isoformat(),
            "slot_type": "briefing",
            "closes": "2026-05-28T14:30:00Z",
        }
    }
    again = st._SkipsReported.read(tmp_path)
    again.hold(_candidate("b", target=TARGET, **MORNING))
    assert again.changed is False  # held again on the next tick: nothing to write
    assert again.release("b") == held["b"] and again.release("b") is None
    again.save(sched)
    assert st._SkipsReported.read(tmp_path).held == {}


@pytest.mark.parametrize(
    "held",
    ['{"held": []}', '{"held": {"b": "x"}}', '{"held": {"b": {"target": "t", "closes": 3}}}'],
)
def test_a_malformed_held_record_reads_as_empty(tmp_path: Path, held: str) -> None:
    (tmp_path / st.SKIPS_REPORTED_FILENAME).write_text(held, encoding="utf-8")
    assert st._SkipsReported.read(tmp_path).held == {}


def _closed_holds(log: st._SkipsReported, cands: list[SlotCandidate], now: _dt.datetime, tmp_path: Path):
    result = st._TickResult()
    from unittest.mock import patch

    with patch("scout.scripts.schedule_tick._emit_event") as emit:
        st._report_closed_holds(tmp_path, log, st.candidates_by_key(cands), now, result)
    return [c.kwargs["payload"] for c in emit.call_args_list], result.skipped


def test_a_held_reoffer_is_kept_while_offered_and_forgotten_when_settled(tmp_path: Path) -> None:
    log = st._SkipsReported.read(tmp_path)
    cand = _candidate("b", target=TARGET, **MORNING)
    log.hold(cand)
    # Still offered for the same target: kept, even past the window's end.
    assert _closed_holds(log, [cand], TARGET + _dt.timedelta(hours=7), tmp_path) == ([], [])
    assert "b" in log.held
    # No longer offered before the window closed (it fired, or its run ended): forgotten, no event.
    assert _closed_holds(log, [], TARGET + _dt.timedelta(hours=1), tmp_path) == ([], [])
    assert log.held == {}


def test_a_held_reoffer_past_its_window_is_reported_once(tmp_path: Path) -> None:
    log = st._SkipsReported.read(tmp_path)
    log.hold(_candidate("b", target=TARGET, **MORNING))
    events, skipped = _closed_holds(log, [], TARGET + _dt.timedelta(hours=6), tmp_path)
    assert events == [
        {
            "slot_key": "b",
            "reason": "window-closed-while-held",
            "slot_type": "briefing",
            "target_local": TARGET.isoformat(),
        }
    ]
    assert skipped == [{"slot_key": "b", "reason": "window-closed-while-held"}]
    assert _closed_holds(log, [], TARGET + _dt.timedelta(hours=7), tmp_path) == ([], [])
    # Tomorrow's target is not the one held: the held one is settled all the same.
    log.hold(_candidate("b", target=TARGET, **MORNING))
    tomorrow = _candidate("b", target=TARGET + _dt.timedelta(days=1), **MORNING)
    assert len(_closed_holds(log, [tomorrow], TARGET + _dt.timedelta(days=1), tmp_path)[0]) == 1


def test_candidates_by_key_indexes_by_slot_key() -> None:
    a = _candidate("a", target=NOW - _dt.timedelta(hours=1))
    b = _candidate("b", target=NOW - _dt.timedelta(hours=2))
    assert st.candidates_by_key([a, b]) == {"a": a, "b": b}


# ---------------------------------------------------------------------------
# _apply_miss_rules
# ---------------------------------------------------------------------------


def test_no_candidates_yields_no_decisions() -> None:
    assert st._apply_miss_rules([], now=NOW) == {}


def test_on_miss_skip_fires_inside_the_window() -> None:
    """#193: `skip` means "don't fire *late*", not "never fire". Every candidate
    reaching the policy check is already past its target (`_compute_due_slots`
    drops `target > now`), so skipping unconditionally left no path by which a
    skip-policy slot could ever fire — silently disabling all dreaming and
    research sessions."""
    c = _candidate("b", target=NOW - _dt.timedelta(minutes=5), on_miss=OnMissPolicy.SKIP, missed_window_hours=4)
    assert st._apply_miss_rules([c], now=NOW)["b"] == Decision(action="fire")


def test_on_miss_skip_goes_stale_past_its_window() -> None:
    """`missed_window_hours` is what bounds "late" — beyond it a skip-policy
    slot goes stale exactly as it does under `fire`."""
    c = _candidate("b", target=NOW - _dt.timedelta(hours=9), on_miss=OnMissPolicy.SKIP, missed_window_hours=4)
    assert st._apply_miss_rules([c], now=NOW)["b"] == Decision(action="skip", reason="stale-after-window")


def test_on_miss_fire_inside_the_window_fires() -> None:
    c = _candidate("b", target=NOW - _dt.timedelta(hours=1), on_miss=OnMissPolicy.FIRE, missed_window_hours=4)
    assert st._apply_miss_rules([c], now=NOW)["b"] == Decision(action="fire")


def test_on_miss_fire_past_the_window_is_stale() -> None:
    """A briefing that missed its whole window is worse than no briefing — it
    would report yesterday's world as today's."""
    c = _candidate("b", target=NOW - _dt.timedelta(hours=9), on_miss=OnMissPolicy.FIRE, missed_window_hours=4)
    assert st._apply_miss_rules([c], now=NOW)["b"] == Decision(action="skip", reason="stale-after-window")


def test_collapse_keeps_the_latest_target_within_a_type() -> None:
    early = _candidate(
        "early",
        target=NOW - _dt.timedelta(hours=3),
        on_miss=OnMissPolicy.COLLAPSE,
        type=SlotType.CONSOLIDATION,
        missed_window_hours=8,
    )
    late = _candidate(
        "late",
        target=NOW - _dt.timedelta(hours=1),
        on_miss=OnMissPolicy.COLLAPSE,
        type=SlotType.CONSOLIDATION,
        missed_window_hours=8,
    )
    decisions = st._apply_miss_rules([early, late], now=NOW)
    assert decisions["late"] == Decision(action="fire")
    assert decisions["early"] == Decision(action="skip", reason="collapsed-into=late")


def test_a_collapse_winner_past_its_window_is_still_stale() -> None:
    late = _candidate(
        "late",
        target=NOW - _dt.timedelta(hours=9),
        on_miss=OnMissPolicy.COLLAPSE,
        type=SlotType.CONSOLIDATION,
        missed_window_hours=4,
    )
    assert st._apply_miss_rules([late], now=NOW)["late"] == Decision(action="skip", reason="stale-after-window")


def test_collapse_groups_are_per_slot_type() -> None:
    """Two different types both collapsing must each keep their own winner —
    a consolidation must not swallow a dreaming slot."""
    cons = _candidate(
        "cons",
        target=NOW - _dt.timedelta(hours=1),
        on_miss=OnMissPolicy.COLLAPSE,
        type=SlotType.CONSOLIDATION,
        missed_window_hours=8,
    )
    dream = _candidate(
        "dream",
        target=NOW - _dt.timedelta(hours=2),
        on_miss=OnMissPolicy.COLLAPSE,
        type=SlotType.DREAMING,
        missed_window_hours=8,
    )
    decisions = st._apply_miss_rules([cons, dream], now=NOW)
    assert decisions["cons"] == Decision(action="fire")
    assert decisions["dream"] == Decision(action="fire")


# ---------------------------------------------------------------------------
# _filter_winner_by_priority
# ---------------------------------------------------------------------------


def test_no_fire_decisions_yields_no_winner() -> None:
    sched = Schedule({"b": _slot("b")})
    assert st._filter_winner_by_priority(sched, {"b": Decision(action="skip", reason="x")}) is None
    assert st._filter_winner_by_priority(sched, {}) is None


def test_the_highest_priority_slot_type_wins() -> None:
    sched = Schedule(
        {
            "b": _slot("b", type=SlotType.BRIEFING),
            "d": _slot("d", type=SlotType.DREAMING),
        }
    )
    decisions = {"b": Decision(action="fire"), "d": Decision(action="fire")}
    assert st._filter_winner_by_priority(sched, decisions) == "b"


def test_a_priority_tie_breaks_deterministically_by_slot_key() -> None:
    sched = Schedule(
        {
            "zebra": _slot("zebra", type=SlotType.BRIEFING),
            "alpha": _slot("alpha", type=SlotType.BRIEFING),
        }
    )
    decisions = {"zebra": Decision(action="fire"), "alpha": Decision(action="fire")}
    assert st._filter_winner_by_priority(sched, decisions) == "alpha"


# ---------------------------------------------------------------------------
# _network_ready
# ---------------------------------------------------------------------------


def test_the_network_probe_can_be_short_circuited(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("SCOUT_SCHEDULE_TICK_SKIP_NETWORK_PROBE", "1")

    def fail(*_a: object, **_k: object):
        raise AssertionError("the probe must not open a socket when short-circuited")

    monkeypatch.setattr(socket, "create_connection", fail)
    assert st._network_ready() is True


def test_the_probe_succeeds_on_the_first_connection(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("SCOUT_SCHEDULE_TICK_SKIP_NETWORK_PROBE", raising=False)

    class FakeSocket:
        def __enter__(self):
            return self

        def __exit__(self, *_exc: object) -> None:
            return None

    calls: list[tuple] = []
    monkeypatch.setattr(socket, "create_connection", lambda addr, timeout=None: calls.append(addr) or FakeSocket())
    assert st._network_ready() is True
    assert calls == [(st.NETWORK_PROBE_HOST, st.NETWORK_PROBE_PORT)]


def test_the_probe_retries_then_gives_up(monkeypatch: pytest.MonkeyPatch) -> None:
    """The dispatcher fires right after a scheduled wake; DNS is often not up
    for a second or two, which is why there are retries at all."""
    monkeypatch.delenv("SCOUT_SCHEDULE_TICK_SKIP_NETWORK_PROBE", raising=False)
    attempts: list[int] = []
    slept: list[float] = []

    def boom(*_a: object, **_k: object):
        attempts.append(1)
        raise OSError("network is unreachable")

    monkeypatch.setattr(socket, "create_connection", boom)
    monkeypatch.setattr(st._time, "sleep", lambda s: slept.append(s))

    assert st._network_ready(retries=3, sleep_seconds=0.5) is False
    assert len(attempts) == 3
    # Sleeps between attempts only — not after the last one.
    assert slept == [0.5, 0.5]


def test_the_probe_recovers_on_a_later_attempt(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("SCOUT_SCHEDULE_TICK_SKIP_NETWORK_PROBE", raising=False)

    class FakeSocket:
        def __enter__(self):
            return self

        def __exit__(self, *_exc: object) -> None:
            return None

    calls = {"n": 0}

    def flaky(*_a: object, **_k: object):
        calls["n"] += 1
        if calls["n"] < 2:
            raise OSError("network is unreachable")
        return FakeSocket()

    monkeypatch.setattr(socket, "create_connection", flaky)
    monkeypatch.setattr(st._time, "sleep", lambda _s: None)
    assert st._network_ready(retries=3, sleep_seconds=0.1) is True
    assert calls["n"] == 2


def test_a_retries_value_below_one_still_makes_one_attempt(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("SCOUT_SCHEDULE_TICK_SKIP_NETWORK_PROBE", raising=False)
    attempts: list[int] = []

    def boom(*_a: object, **_k: object):
        attempts.append(1)
        raise OSError("network is unreachable")

    monkeypatch.setattr(socket, "create_connection", boom)
    assert st._network_ready(retries=0, sleep_seconds=0) is False
    assert len(attempts) == 1


def test_the_probe_skips_sleeping_when_the_interval_is_zero(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("SCOUT_SCHEDULE_TICK_SKIP_NETWORK_PROBE", raising=False)

    def boom(*_a: object, **_k: object):
        raise OSError("network is unreachable")

    def fail_sleep(_s: float) -> None:
        raise AssertionError("must not sleep when sleep_seconds is 0")

    monkeypatch.setattr(socket, "create_connection", boom)
    monkeypatch.setattr(st._time, "sleep", fail_sleep)
    assert st._network_ready(retries=2, sleep_seconds=0) is False


# ---------------------------------------------------------------------------
# _load_or_default
# ---------------------------------------------------------------------------


def test_load_or_default_falls_back_to_the_plugin_defaults(tmp_path: Path) -> None:
    assert st._load_or_default(tmp_path).keys() == load_default_schedule().keys()


def test_load_or_default_reads_the_vault_schedule_and_caches_it(tmp_path: Path) -> None:
    state = tmp_path / ".scout-state"
    state.mkdir()
    import shutil

    from scout import cli

    shutil.copy2(Path(cli.__file__).parent / "defaults" / "schedule.yaml", state / "schedule.yaml")

    first = st._load_or_default(tmp_path)
    assert st._SCHEDULE_CACHE is not None
    # Second call with an unchanged mtime returns the SAME object (cache hit).
    assert st._load_or_default(tmp_path) is first


def test_load_or_default_bypasses_the_cache_when_the_mtime_cannot_be_read(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    state = tmp_path / ".scout-state"
    state.mkdir()
    import shutil

    from scout import cli

    sched_path = state / "schedule.yaml"
    shutil.copy2(Path(cli.__file__).parent / "defaults" / "schedule.yaml", sched_path)

    real_stat = Path.stat
    seen: list[int] = []

    def maybe_boom(self: Path, *a: object, **k: object):
        # `exists()` stats first; fail only the explicit mtime read after it.
        if self == sched_path:
            seen.append(1)
            if len(seen) > 1:
                raise OSError("stat failed")
        return real_stat(self, *a, **k)  # type: ignore[arg-type]

    monkeypatch.setattr(Path, "stat", maybe_boom)
    assert st._load_or_default(tmp_path).keys()
    # The mtime is the cache key; without it the schedule is re-parsed every
    # tick rather than cached under a bogus key.
    assert st._SCHEDULE_CACHE is None


# ---------------------------------------------------------------------------
# payload helpers
# ---------------------------------------------------------------------------


def test_candidate_target_iso_finds_the_named_candidate() -> None:
    target = NOW - _dt.timedelta(hours=1)
    candidates = [_candidate("a", target=target)]
    assert st._candidate_target_iso(candidates, "a") == target.isoformat()
    assert st._candidate_target_iso(candidates, "missing") is None
    assert st._candidate_target_iso([], "a") is None


def test_target_utc_iso_normalizes_to_a_z_suffix() -> None:
    from zoneinfo import ZoneInfo

    local = _dt.datetime(2026, 5, 28, 8, 30, tzinfo=ZoneInfo("America/New_York"))
    assert st._target_utc_iso(local) == "2026-05-28T12:30:00Z"


def test_the_skipped_payload_enriches_from_the_candidate_index() -> None:
    target = NOW - _dt.timedelta(hours=1)
    index = st.candidates_by_key([_candidate("a", target=target, type=SlotType.BRIEFING)])

    enriched = st._skipped_payload(index, "a", "on_miss=skip")
    assert enriched == {
        "slot_key": "a",
        "reason": "on_miss=skip",
        "slot_type": "briefing",
        "target_local": target.isoformat(),
    }


def test_the_skipped_payload_degrades_for_an_unknown_slot() -> None:
    """A slot can be skipped before it ever became a candidate (e.g. the lock
    was held), so the enrichment must be optional."""
    assert st._skipped_payload({}, "a", "lock-held") == {"slot_key": "a", "reason": "lock-held"}


# ---------------------------------------------------------------------------
# main()
# ---------------------------------------------------------------------------


def test_main_returns_zero_on_a_successful_tick(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(st, "run", lambda: None)
    assert st.main() == 0


def test_main_prints_the_traceback_and_returns_one_on_an_unhandled_error(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    """A silent exit-1 leaves no signal for why the tick stopped firing, so the
    traceback goes to stderr where launchd/cron captures it."""

    def boom() -> None:
        raise RuntimeError("unreachable state")

    monkeypatch.setattr(st, "run", boom)
    assert st.main() == 1
    err = capsys.readouterr().err
    assert "RuntimeError: unreachable state" in err
    assert "Traceback" in err
