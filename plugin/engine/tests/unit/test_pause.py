"""``scoutctl pause`` / ``resume``: while Scout is paused nothing starts a run, and nothing calls the quiet a fault.

Every test that could start a run uses a fake ``subprocess.Popen``; nothing real is ever started.
"""

from __future__ import annotations

import json
from datetime import datetime, timedelta
from pathlib import Path
from unittest.mock import patch
from zoneinfo import ZoneInfo

import pytest
from typer.testing import CliRunner

from scout import health, health_notify, pause, run_queue
from scout.cli import app
from scout.scripts import budget_check, heartbeat, schedule_tick

TZ = ZoneInfo("America/New_York")
NOW = datetime(2026, 5, 11, 8, 5, tzinfo=TZ)  # a Monday
# The fake runner's PID: above every system's limit, so never alive. A small one (99) can be a live process, and then
# the tick rightly holds the slot back as still starting.
DEAD_PID = 2**31 - 1
_SLOT = """  {key}:
    type: {type}
    runner: run-scout.sh
    fires_at_local: '08:00'
    weekdays: [Mon, Tue, Wed, Thu, Fri, Sat, Sun]
    missed_window_hours: 4
    on_miss: {on_miss}
    cooldown_minutes: 60
"""


def _schedule(vault: Path, on_miss: str) -> None:
    text = "schema_version: 1\nslots:\n" + _SLOT.format(key="morning", type="briefing", on_miss=on_miss)
    (vault / ".scout-state" / "schedule.yaml").write_text(text, encoding="utf-8")


@pytest.fixture
def vault(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    vault = tmp_path / "Scout"
    monkeypatch.setenv("SCOUT_DATA_DIR", str(vault))
    (vault / ".scout-state").mkdir(parents=True)
    (vault / ".scout-logs").mkdir()
    (vault / "scout-config.yaml").write_text("timezone: America/New_York\n", encoding="utf-8")
    _schedule(vault, "fire")
    return vault


def _tick(now: datetime):
    with (
        patch.object(schedule_tick, "_now", return_value=now),
        patch.object(schedule_tick, "_network_ready", return_value=True),
        patch.object(schedule_tick.subprocess, "Popen") as popen,
    ):
        popen.return_value.pid = DEAD_PID
        return schedule_tick.run().payload, popen


def _scoutctl(*args: str, now: datetime = NOW):
    with patch.object(schedule_tick, "_now", return_value=now):
        return CliRunner().invoke(app, list(args))


# ----- the file ------------------------------------------------------------


def test_a_pause_ends_at_its_time_or_when_resumed(vault: Path) -> None:
    assert pause.active(vault, NOW) is None
    pause.start(vault, now=NOW, until=NOW + timedelta(days=2))
    assert pause.active(vault, NOW + timedelta(days=1)) is not None
    assert pause.active(vault, NOW + timedelta(days=2)) is None
    pause.start(vault, now=NOW, until=None)
    assert pause.active(vault, NOW + timedelta(days=900)) is not None
    assert pause.resume(vault, now=NOW + timedelta(days=1)) is not None
    assert pause.active(vault, NOW + timedelta(days=1)) is None
    assert pause.resume(vault, now=NOW + timedelta(days=1)) is None


def test_pausing_again_moves_the_end_and_keeps_the_start(vault: Path) -> None:
    pause.start(vault, now=NOW, until=None)
    later = NOW + timedelta(hours=3)
    pause.start(vault, now=later, until=later + timedelta(days=1))
    (only,) = pause.read(vault)
    assert (only.since, only.until) == (NOW, later + timedelta(days=1))


def test_only_the_newest_pauses_are_kept(vault: Path) -> None:
    for i in range(pause.KEEP + 5):
        at = NOW + timedelta(days=i)
        pause.start(vault, now=at, until=at + timedelta(hours=1))
    kept = pause.read(vault)
    assert len(kept) == pause.KEEP
    assert kept[-1].since == NOW + timedelta(days=pause.KEEP + 4)


@pytest.mark.parametrize(
    "text",
    [
        "",
        "{",
        "[]",
        '{"schema_version": 2, "pauses": []}',
        '{"schema_version": 1, "pauses": [{}]}',
        '{"schema_version": 1, "pauses": [1]}',
        '{"schema_version": 1, "pauses": [{"since": "2026-05-11T08:00:00"}]}',
    ],
)
def test_a_file_that_cannot_be_read_holds_every_run_until_resumed(vault: Path, text: str) -> None:
    pause.path(vault).write_text(text, encoding="utf-8")
    paused = pause.active(vault, NOW)
    assert paused is not None and not paused.readable
    assert _tick(NOW)[0]["fired"] == []
    assert _scoutctl("resume").exit_code == 0
    assert pause.active(vault, NOW) is None


def test_paused_time_counts_only_the_overlap() -> None:
    hour = timedelta(hours=1)
    pauses = [pause.Pause(NOW, until=NOW + 4 * hour, ended=NOW + 2 * hour), pause.Pause(NOW + 5 * hour)]
    assert pause.paused_time(pauses, NOW + hour, NOW + 6 * hour) == 2 * hour
    assert pause.paused_time(pauses, NOW - 9 * hour, NOW - hour) == timedelta(0)


@pytest.mark.parametrize(
    ("text", "expected"),
    [
        ("2026-05-12", datetime(2026, 5, 12, tzinfo=TZ)),
        ("2026-05-12 09:30", datetime(2026, 5, 12, 9, 30, tzinfo=TZ)),
        ("2026-05-12T09:30+00:00", datetime(2026, 5, 12, 5, 30, tzinfo=TZ)),
        ("12h", NOW + timedelta(hours=12)),
        (" 3D ", NOW + timedelta(days=3)),
        ("2w", NOW + timedelta(weeks=2)),
    ],
)
def test_until_reads_dates_and_amounts(text: str, expected: datetime) -> None:
    assert pause.parse_until(text, now=NOW) == expected


@pytest.mark.parametrize("text", ["", "tomorrow", "0d", "2026-05-11", "2026-05-01 10:00", "-3d", "3"])
def test_until_refuses_what_it_cannot_read_and_what_has_passed(text: str) -> None:
    with pytest.raises(ValueError, match="can't read|already passed"):
        pause.parse_until(text, now=NOW)


# ----- nothing starts ------------------------------------------------------


def test_a_tick_starts_nothing_and_still_says_it_ran(vault: Path) -> None:
    pause.start(vault, now=NOW - timedelta(minutes=1), until=None)
    with (
        patch.object(schedule_tick, "_evaluate_triggers") as triggers,
        patch.object(schedule_tick, "_sync_delegates") as copies,
        patch.object(run_queue, "read", side_effect=AssertionError("the queue is not looked at")),
    ):
        payload, popen = _tick(NOW)
    assert payload["paused"] is True and payload["fired"] == []
    popen.assert_not_called()
    triggers.assert_not_called()
    copies.assert_not_called()


def test_without_a_pause_the_same_tick_starts_the_slot(vault: Path) -> None:
    payload, _ = _tick(NOW)
    assert payload["fired"] == ["morning"] and "paused" not in payload


def test_run_now_and_one_off_runs_are_refused_in_words(vault: Path) -> None:
    pause.start(vault, now=NOW, until=NOW + timedelta(days=1))
    with (
        patch.object(schedule_tick, "_now", return_value=NOW),
        patch.object(schedule_tick.subprocess, "Popen") as popen,
    ):
        fired = schedule_tick.fire_now("morning")
        once = schedule_tick.run_once("briefing")
    popen.assert_not_called()
    assert fired.kind == "slot.fire_failed" and "paused until Tue 2026-05-12 08:05" in fired.payload["error"]
    assert once.kind == "oneoff.failed" and once.payload["reason"] == "paused"


def test_the_budget_check_every_runner_makes_says_no(vault: Path, capsys: pytest.CaptureFixture[str]) -> None:
    assert budget_check.run(data_dir=vault) == budget_check.EXIT_PROCEED
    pause.start(vault, now=datetime.now(TZ), until=None)
    assert budget_check.run(verbose=True, data_dir=vault) == budget_check.EXIT_BACKOFF
    assert "Scout is paused until you run `scoutctl resume`" in capsys.readouterr().out
    pause.resume(vault, now=datetime.now(TZ))
    assert budget_check.run(data_dir=vault) == budget_check.EXIT_PROCEED


def test_the_heartbeat_launches_nothing(vault: Path) -> None:
    pause.start(vault, now=NOW, until=None)
    with patch.object(heartbeat, "launch_runner") as launch:
        assert heartbeat.run(data_dir=vault, now=NOW) == heartbeat.EXIT_SKIPPED
    launch.assert_not_called()
    assert "skipped: paused" in "".join(p.read_text() for p in (vault / ".scout-logs").rglob("*heartbeat*"))


# ----- after a pause -------------------------------------------------------


def test_a_missed_run_catches_up_inside_its_window(vault: Path) -> None:
    pause.start(vault, now=NOW - timedelta(hours=1), until=NOW + timedelta(hours=1))
    assert _tick(NOW)[0]["fired"] == []
    assert _tick(NOW + timedelta(hours=1))[0]["fired"] == ["morning"]


def test_a_run_the_pause_stopped_at_its_budget_check_is_offered_again(vault: Path) -> None:
    assert _tick(NOW)[0]["fired"] == ["morning"]
    at = int(NOW.timestamp())
    row = {"slot": "morning", "mode": "morning", "started_at": at + 60, "finished_at": at + 120, "exit_code": 0}
    row |= {"outcome": "skipped_budget", "failure_class": "ok", "skip_reason": "paused", "trigger": "schedule"}
    (vault / ".scout-logs" / "run-outcomes.jsonl").write_text(json.dumps(row) + "\n", encoding="utf-8")
    pause.start(vault, now=NOW + timedelta(minutes=1), until=NOW + timedelta(hours=1))
    assert _tick(NOW + timedelta(minutes=30))[0]["fired"] == []
    assert _tick(NOW + timedelta(hours=1))[0]["fired"] == ["morning"]


def test_a_skip_slot_missed_in_a_pause_is_dropped(vault: Path) -> None:
    _schedule(vault, "skip")
    pause.start(vault, now=NOW - timedelta(hours=1), until=None)
    pause.resume(vault, now=NOW + timedelta(hours=1))
    for minutes in (60, 65):  # every later tick drops it again
        payload, popen = _tick(NOW + timedelta(minutes=minutes))
        assert payload["fired"] == []
        popen.assert_not_called()
    # The next day's is its own.
    assert _tick(NOW + timedelta(days=1))[0]["fired"] == ["morning"]


# ----- health --------------------------------------------------------------


def _fired(vault: Path, at: datetime) -> None:
    with patch.object(schedule_tick, "_now", return_value=at):
        payload, _ = _tick(at)
    assert payload["fired"] == ["morning"]


def _ids(vault: Path, now: datetime) -> dict[str, health.Finding]:
    return {f.id: f for f in health.evaluate(vault, now=now).findings}


def test_health_says_it_is_paused_and_calls_nothing_missed(vault: Path) -> None:
    _fired(vault, NOW)
    pause.start(vault, now=NOW + timedelta(hours=1), until=None)
    later = NOW + timedelta(days=10)
    found = _ids(vault, later)
    assert found[health.OWNER_PAUSED_FINDING_ID].severity == "note"
    assert not [i for i in found if i.startswith(("slot.", "schedule.missed", "lane."))], sorted(found)
    # The same ten days without the pause are a fault: the pause is what explains them.
    pause.path(vault).unlink()
    assert set(_ids(vault, later)) - set(found)


def test_a_damaged_pause_file_is_a_warning_with_its_fix(vault: Path) -> None:
    pause.path(vault).write_text("{", encoding="utf-8")
    finding = _ids(vault, NOW)["runs.pause_unreadable"]
    assert finding.severity == "red" and "scoutctl resume" in finding.fix


def test_no_health_alert_is_sent_while_paused(vault: Path) -> None:
    red = health.Finding(id="a", severity="red", since=NOW, summary="a is broken", fix="fix a", source="ledger")
    report = health.build_report([red], now=NOW, last_ok_at=None)
    pause.start(vault, now=NOW, until=None)
    with patch.object(health_notify, "plan", side_effect=AssertionError("nothing is planned")):
        assert health_notify.notify(vault, now=NOW, report=report) == []


def test_a_damaged_pause_file_is_pushed(vault: Path) -> None:
    pause.path(vault).write_text("{", encoding="utf-8")
    with patch.object(health_notify, "plan", return_value=([], {})) as plan:
        health_notify.notify(vault, now=NOW)
    assert "runs.pause_unreadable" in {f.id for f in plan.call_args.args[0].findings if f.severity == "red"}


# ----- the commands --------------------------------------------------------


def test_pause_status_and_resume(vault: Path) -> None:
    assert "not paused" in _scoutctl("pause", "--status").output
    out = _scoutctl("pause", "--until", "2026-05-12")
    assert out.exit_code == 0 and "Scout is paused until Tue 2026-05-12 00:00 EDT" in out.output
    doc = json.loads(_scoutctl("pause", "--status", "--json").output)
    assert doc == {"paused": True, "readable": True, "since": "2026-05-11T12:05:00Z", "until": "2026-05-12T04:00:00Z"}
    assert "runs again" in _scoutctl("resume").output
    assert "not paused" in _scoutctl("resume").output


def test_pausing_says_a_run_in_progress_will_finish(vault: Path) -> None:
    from scout import run_state

    with patch.object(run_state, "run_state", return_value=run_state.RunState(holder=1, mode="dreaming")):
        assert "It will finish" in _scoutctl("pause").output
    assert _scoutctl("pause", "--status", "--until", "3d").exit_code == 2


def test_a_bad_end_changes_nothing(vault: Path) -> None:
    out = _scoutctl("pause", "--until", "whenever")
    assert out.exit_code == 2 and not pause.path(vault).exists()


@pytest.mark.parametrize("command", [["pause"], ["resume"], ["uninstall", "--yes"]])
@pytest.mark.parametrize(("name", "value"), [("SCOUT_MODE", "dreaming"), ("SCOUT_READER", "autonomous")])
def test_a_run_may_not_use_them(
    vault: Path, monkeypatch: pytest.MonkeyPatch, command: list[str], name: str, value: str
) -> None:
    monkeypatch.setenv(name, value)
    out = _scoutctl(*command)
    assert out.exit_code == 2 and "refused" in out.output
    assert not pause.path(vault).exists()


def test_a_run_may_not_write_the_file(vault: Path) -> None:
    from scout.kb import hook_paths

    assert pause.PAUSE_FILENAME in {Path(f).name for f in hook_paths.SCHEDULE_FILES}
