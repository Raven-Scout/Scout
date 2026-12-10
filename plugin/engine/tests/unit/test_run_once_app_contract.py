"""What the macOS app reads from ``scoutctl schedule run-once``: its kinds and the words of its refusals.

The app's Schedules page has one button per kind (``OneOffRunKind`` in
``apps/macos/Scout/Schedules/OneOffRuns.swift``) and words a refusal for its
reason by reading the ``failed: …`` line (``OneOffRuns.Refusal``). Rewording a
refusal here doesn't break the app, but it drops the refusal into "couldn't
start" and the person loses the reason. Change these together with
``OneOffRunsTests.swift``.

``run-once --json`` also prints each refusal's ``reason`` code, which the app can
switch on in place of the words: the codes are pinned here too, beside the words.
"""

from __future__ import annotations

import fcntl
import json
import os
from datetime import datetime, timedelta
from pathlib import Path
from unittest.mock import patch
from zoneinfo import ZoneInfo

import pytest

from scout.schedule import ONE_OFF_RUNS
from scout.scripts.schedule_tick import run_once

_NOW = datetime(2026, 5, 11, 8, 5, tzinfo=ZoneInfo("America/New_York"))
_SCHEDULE = (
    "schema_version: 1\nslots:\n  nightly-dreaming:\n"
    "    type: dreaming\n    runner: run-dreaming.sh\n    fires_at_local: '22:00'\n"
    "    weekdays: [Mon, Tue, Wed, Thu, Fri, Sat, Sun]\n"
    "    missed_window_hours: 4\n    on_miss: fire\n    cooldown_minutes: 600\n"
)


@pytest.fixture
def vault(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    monkeypatch.setenv("SCOUT_DATA_DIR", str(tmp_path))
    monkeypatch.delenv("SCOUT_TRIGGER", raising=False)
    (tmp_path / ".scout-state").mkdir()
    (tmp_path / ".scout-logs").mkdir()
    (tmp_path / ".scout-state" / "schedule.yaml").write_text(_SCHEDULE, encoding="utf-8")
    return tmp_path


def _refusal(kind: str, reason: str) -> str:
    with (
        patch("scout.scripts.schedule_tick._now", return_value=_NOW),
        patch("scout.scripts.schedule_tick.subprocess.Popen") as popen,
    ):
        popen.return_value.pid = 4242
        ev = run_once(kind)
    assert ev.kind == "oneoff.failed"
    assert ev.payload["reason"] == reason  # the code `run-once --json` prints
    popen.assert_not_called()
    return str(ev.payload["error"])


def test_the_kinds_are_the_app_s_buttons() -> None:
    # OneOffRunKind's raw values, in the app's order.
    assert list(ONE_OFF_RUNS) == ["briefing", "consolidation", "dreaming", "research"]
    assert [run.mode for run in ONE_OFF_RUNS.values()] == [
        "briefing-oneoff",
        "consolidation-oneoff",
        "dreaming-oneoff",
        "research-oneoff",
    ]


def test_a_live_run_says_one_at_a_time(vault: Path) -> None:
    lock = vault / ".scout-logs" / ".scout-session.lock"
    lock.write_text(f"{os.getpid()}\n", encoding="utf-8")
    lock.with_name(lock.name + ".run").write_text(f"{os.getpid()} nightly-dreaming\n", encoding="utf-8")
    # Refusal.busy
    assert _refusal("dreaming", "run_live") == "a nightly-dreaming run is going; Scout runs one at a time"


def test_the_tick_lock_says_the_scheduler_is_starting_a_run(vault: Path) -> None:
    lock_path = vault / ".scout-state" / ".schedule-tick.lock"
    lock_path.touch()
    with open(lock_path, "w") as held:
        fcntl.flock(held.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
        # Refusal.schedulerStarting
        assert _refusal("briefing", "lock_held") == "the scheduler is starting a run right now; try again in a minute"


def test_a_usage_limit_says_until_when(vault: Path) -> None:
    finished = _NOW - timedelta(minutes=30)
    row = {
        "slot": "nightly-dreaming",
        "mode": "nightly-dreaming",
        "started_at": int(finished.timestamp()) - 60,
        "finished_at": int(finished.timestamp()),
        "exit_code": 1,
        "outcome": "failed",
        "failure_class": "rate_limited",
        "resets_at": int((_NOW + timedelta(hours=2)).timestamp()),
        "trigger": "schedule",
    }
    (vault / ".scout-logs" / "run-outcomes.jsonl").write_text(json.dumps(row) + "\n", encoding="utf-8")
    # Refusal.usageLimit(until:): the app reads the time after the last "until ".
    assert _refusal("consolidation", "usage_limit") == "a Claude usage limit is holding Scout's runs until 10:05 EDT"
