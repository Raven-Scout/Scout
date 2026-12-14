"""``scout.run_state``: the one answer to "is a run live, and which?" (#936)."""

from __future__ import annotations

import datetime as dt
import json
import os
import subprocess
from pathlib import Path
from unittest.mock import patch

import pytest

from scout import run_state

NOW = dt.datetime(2026, 12, 9, 15, 0, tzinfo=dt.UTC)


@pytest.fixture
def vault(tmp_path: Path) -> Path:
    v = tmp_path / "Scout"
    (v / ".scout-logs").mkdir(parents=True)
    return v


@pytest.fixture
def live_pid():
    proc = subprocess.Popen(["sleep", "60"])
    yield proc.pid
    proc.kill()
    proc.wait()


def _lock(vault: Path, pid: int, marker: str | None = None) -> None:
    lock = vault / ".scout-logs" / ".scout-session.lock"
    lock.write_text(f"{pid}\n", encoding="utf-8")
    if marker is not None:
        lock.with_name(lock.name + ".run").write_text(marker + "\n", encoding="utf-8")


def _spawned(vault: Path, pid: int, *, kind: str = "slot.fired", runner: str = "run-scout.sh", ago_s: int = 60) -> None:
    ts = (NOW - dt.timedelta(seconds=ago_s)).strftime("%Y-%m-%dT%H:%M:%S.000Z")
    row = {"kind": kind, "ts": ts, "payload": {"pid_spawned": pid, "runner": runner, "slot_key": "morning-briefing"}}
    with (vault / ".scout-logs" / f"schedule-events-{ts[:10]}.jsonl").open("a", encoding="utf-8") as f:
        f.write(json.dumps(row) + "\n")


def test_an_idle_vault(vault):
    state = run_state.run_state(vault, now=NOW)
    assert (state.held, state.busy, state.holder, state.mode, state.starting) == (False, False, None, None, None)
    assert state.describe() == ""
    assert not run_state.lock_held(vault)


def test_a_run_holding_the_lock_names_its_mode(vault, live_pid):
    _lock(vault, live_pid, f"{live_pid} evening-consolidation")

    state = run_state.run_state(vault)

    assert (state.holder, state.mode, state.held, state.busy) == (live_pid, "evening-consolidation", True, True)
    assert state.describe() == "a evening-consolidation run is going"
    assert run_state.lock_held(vault)


@pytest.mark.parametrize("marker", [None, "1 morning-briefing", "garbage", "{pid} ../x"])
def test_a_holder_without_its_own_marker_is_some_run(vault, live_pid, marker):
    _lock(vault, live_pid, marker.format(pid=live_pid) if marker else None)

    state = run_state.run_state(vault)

    assert (state.holder, state.mode) == (live_pid, "")
    assert state.describe() == "another run is going"


def test_a_dead_holder_holds_nothing(vault):
    proc = subprocess.Popen(["true"])
    proc.wait()
    _lock(vault, proc.pid, f"{proc.pid} morning-briefing")

    assert not run_state.run_state(vault, now=NOW).busy
    assert not run_state.lock_held(vault)


def test_a_spawned_runner_that_has_not_taken_the_lock_is_starting(vault, live_pid):
    _spawned(vault, live_pid, kind="queue.fired")

    with patch("scout.run_state._process_command", return_value="/bin/bash /v/run-scout.sh"):
        state = run_state.run_state(vault, now=NOW)

    assert (state.held, state.starting, state.busy) == (False, "morning-briefing", True)
    assert not run_state.lock_held(vault)  # the lock alone says nothing yet


def test_the_lock_only_question_reads_no_events(vault, live_pid):
    _spawned(vault, live_pid)
    with patch("scout.run_state.starting_run") as starting:
        assert not run_state.run_state(vault).busy
    starting.assert_not_called()


def test_a_reused_pid_is_not_starting(vault, live_pid):
    _spawned(vault, live_pid)
    with patch("scout.run_state._process_command", return_value="/usr/bin/vim notes.md"):
        assert run_state.run_state(vault, now=NOW).starting is None


def test_a_spawn_older_than_the_window_is_not_starting(vault, live_pid):
    _spawned(vault, live_pid, ago_s=int(run_state.starting_window().total_seconds()) + 60)
    with patch("scout.run_state._process_command", return_value="/bin/bash run-scout.sh"):
        assert run_state.run_state(vault, now=NOW).starting is None


def test_the_starting_window_follows_the_lock_wait():
    assert run_state.starting_window({"SCOUT_LOCK_WAIT_SECS": "60"}) == dt.timedelta(minutes=6)
    assert run_state.starting_window({"SCOUT_LOCK_WAIT_SECS": "soon"}) == dt.timedelta(minutes=35)


def test_every_spawner_that_names_a_runner_is_read():
    assert set(run_state.STARTED_KINDS) == {"slot.fired", "oneoff.started", "trigger.fired", "queue.fired"}


def test_every_caller_asks_run_state():
    """The engine's other "is a run live?" checks route through run_state, not the lock file directly."""
    root = Path(run_state.__file__).parent
    for rel in (
        "health.py",
        "vault_maintenance.py",
        "scripts/self_update_run.py",
        "triggers/sources/telegram.py",
        "scripts/schedule_tick.py",
    ):
        text = (root / rel).read_text(encoding="utf-8")
        assert "is_lock_held_by_live_pid" not in text, rel
        assert "run_state" in text, rel
    assert os.path.exists(root / "run_state.py")


def test_a_starting_run_in_words():
    assert run_state.RunState(starting="morning-briefing").describe() == "a morning-briefing run is starting"
    assert run_state.RunState(starting="").describe() == "another run is starting"


def test_the_process_table_names_a_live_pid_and_nothing_for_a_gone_one():
    assert "python" in (run_state._process_command(os.getpid()) or "").lower()
    proc = subprocess.Popen(["true"])
    proc.wait()
    assert run_state._process_command(proc.pid) is None
    with patch("scout.run_state.subprocess.run", side_effect=OSError("no ps")):
        assert run_state._process_command(os.getpid()) is None


def test_unreadable_logs_and_rows_are_passed_over(vault, live_pid):
    (vault / ".scout-logs" / "schedule-events-2026-12-08.jsonl").mkdir()  # can't be read as a file
    _spawned(vault, live_pid)
    with (vault / ".scout-logs" / "schedule-events-2026-12-09.jsonl").open("a", encoding="utf-8") as f:
        f.write("not json\n")
        f.write(json.dumps({"kind": "slot.fired", "ts": "2026-12-09T14:59:00Z", "payload": {}}) + "\n")
    with patch("scout.run_state._process_command", return_value="/bin/bash run-scout.sh"):
        assert run_state.run_state(vault, now=NOW).starting == "morning-briefing"


def test_other_events_say_nothing_about_a_start(vault, live_pid):
    _spawned(vault, live_pid, kind="slot.skipped")
    assert run_state.run_state(vault, now=NOW).starting is None


def test_a_runner_that_exits_while_ps_looks_is_not_starting(vault, live_pid):
    _spawned(vault, live_pid)
    with (
        patch("scout.run_state._process_command", return_value=None),
        patch("scout.scripts.bootstrap_lock._pid_alive", side_effect=[True, False]),
    ):
        assert run_state.starting_run(vault / ".scout-logs", NOW) is None
    with patch("scout.run_state._process_command", return_value=None):  # ps can't say, the PID is alive: counted
        assert run_state.starting_run(vault / ".scout-logs", NOW) == "morning-briefing"
