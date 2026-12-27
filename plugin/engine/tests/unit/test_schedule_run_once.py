"""``scoutctl schedule run-once <kind>``: a run that belongs to no schedule.

The point of the command is what it does NOT do: no slot's cooldown, next start or last run moves.
Every test that starts a run uses a fake ``subprocess.Popen``; nothing real is ever started.
"""

from __future__ import annotations

import fcntl
import json
import os
import re
from datetime import datetime, timedelta
from pathlib import Path
from unittest.mock import patch
from zoneinfo import ZoneInfo

import pytest
from typer.testing import CliRunner

from scout.cli import app
from scout.errors import ConfigError
from scout.schedule import ONE_OFF_RUNS, RESERVED_SLOT_KEYS, load_schedule
from scout.scripts.schedule_tick import _get_last_fire_index, run_once
from scout.scripts.schedule_tick import run as tick_run

_NOW = datetime(2026, 5, 11, 8, 5, tzinfo=ZoneInfo("America/New_York"))  # a Monday, 08:05
_TEMPLATES = Path(__file__).resolve().parents[3] / "templates"

# A briefing slot due at 08:00 with a long cooldown: a fire recorded by the one-off would hold it.
_SCHEDULE = (
    "schema_version: 1\nslots:\n  morning-slot:\n"
    "    type: briefing\n    runner: run-scout.sh\n    fires_at_local: '08:00'\n"
    "    weekdays: [Mon, Tue, Wed, Thu, Fri, Sat, Sun]\n"
    "    missed_window_hours: 4\n    on_miss: fire\n    cooldown_minutes: 600\n"
    "  nightly-dreaming:\n"
    "    type: dreaming\n    runner: run-dreaming.sh\n    fires_at_local: '22:00'\n"
    "    weekdays: [Mon, Tue, Wed, Thu, Fri, Sat, Sun]\n"
    "    missed_window_hours: 4\n    on_miss: fire\n    cooldown_minutes: 600\n"
)


@pytest.fixture
def vault(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    monkeypatch.setenv("SCOUT_DATA_DIR", str(tmp_path))
    monkeypatch.delenv("SCOUT_TRIGGER", raising=False)
    monkeypatch.delenv("SCOUT_MODEL", raising=False)
    monkeypatch.delenv("SCOUT_AGENT_RUNTIME", raising=False)
    (tmp_path / ".scout-state").mkdir()
    (tmp_path / ".scout-logs").mkdir()
    (tmp_path / ".scout-state" / "schedule.yaml").write_text(_SCHEDULE, encoding="utf-8")
    return tmp_path


def _events(vault: Path) -> list[dict]:
    return [
        json.loads(line)
        for log in sorted((vault / ".scout-logs").glob("schedule-events-*.jsonl"))
        for line in log.read_text(encoding="utf-8").splitlines()
        if line.strip()
    ]


def _start(kind: str, *, now: datetime = _NOW, pid: int = 4242):
    with (
        patch("scout.scripts.schedule_tick._now", return_value=now),
        patch("scout.scripts.schedule_tick.subprocess.Popen") as popen,
    ):
        popen.return_value.pid = pid
        ev = run_once(kind)
    return ev, popen


def _tick(now: datetime) -> list[str]:
    """One tick at ``now``; the slots it fired."""
    with (
        patch("scout.scripts.schedule_tick._now", return_value=now),
        patch("scout.scripts.schedule_tick._network_ready", return_value=True),
        patch("scout.scripts.schedule_tick.subprocess.Popen") as popen,
    ):
        popen.return_value.pid = 99
        ev = tick_run()
    return list(ev.payload["fired"])


# --- what it starts ------------------------------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("kind", "mode", "runner"),
    [
        ("briefing", "briefing-oneoff", "run-scout.sh"),
        ("consolidation", "consolidation-oneoff", "run-scout.sh"),
        ("dreaming", "dreaming-oneoff", "run-dreaming.sh"),
        ("research", "research-oneoff", "run-research.sh"),
    ],
)
def test_each_kind_starts_its_runner_under_its_own_mode(vault: Path, kind: str, mode: str, runner: str) -> None:
    ev, popen = _start(kind)

    assert ev.kind == "oneoff.started"
    assert ev.payload["mode"] == mode and ev.payload["pid_spawned"] == 4242 and ev.payload["manual"] is True
    popen.assert_called_once()
    assert popen.call_args.args[0] == [str(vault / runner)]
    env = popen.call_args.kwargs["env"]
    # The caller chose the kind: the mode says briefing or consolidation, so the clock doesn't decide.
    assert env["SCOUT_FORCE_MODE"] == mode
    assert env["SCOUT_TRIGGER"] == "manual"  # the run ledger shows a hand-started run
    assert env["SCOUT_READER"] == "autonomous"
    assert [e["kind"] for e in _events(vault)] == ["oneoff.started"]


def test_the_reserved_modes_name_their_kind_first() -> None:
    """Health's lanes and the run-commits lane read a run's kind from the first word of its mode."""
    assert set(ONE_OFF_RUNS) == {"briefing", "consolidation", "dreaming", "research"}
    for kind, run in ONE_OFF_RUNS.items():
        assert run.mode.split("-", 1)[0] == kind
    assert {run.mode for run in ONE_OFF_RUNS.values()} == RESERVED_SLOT_KEYS


# --- what it must not touch ----------------------------------------------------------------------------------------


def test_no_schedule_s_last_fire_or_cooldown_changes(vault: Path) -> None:
    """The heart of it: the one-off records no fire, so the slot due at 08:00 still fires at 08:05."""
    tracker = vault / ".scout-logs" / "usage-tracker.jsonl"
    earlier = {"ts": "2026-05-10T12:00:00.000Z", "type": "briefing", "scout_mode": "morning-slot"}
    tracker.write_text(json.dumps(earlier) + "\n", encoding="utf-8")
    before_index = _get_last_fire_index(vault / ".scout-state", tracker)
    tracker_bytes = tracker.read_bytes()
    cache_bytes = (vault / ".scout-state" / "last-fire.json").read_bytes()

    ev, _ = _start("briefing", now=_NOW - timedelta(minutes=4))

    assert ev.kind == "oneoff.started"
    assert tracker.read_bytes() == tracker_bytes, "the one-off wrote a fire to the usage tracker"
    assert (vault / ".scout-state" / "last-fire.json").read_bytes() == cache_bytes, "the one-off moved a last fire"
    assert _get_last_fire_index(vault / ".scout-state", tracker) == before_index
    assert not [e for e in _events(vault) if e["kind"].startswith("slot.")], "a slot event reads as the schedule's"
    # Had it counted as the slot's run, the 600-minute cooldown would hold the slot now.
    assert _tick(_NOW) == ["morning-slot"]


def test_the_one_off_session_s_own_rows_move_no_slot(vault: Path) -> None:
    """The run's session labels its token rows with its mode; that mode is no slot, so no slot's last fire moves."""
    _start("briefing", now=_NOW - timedelta(minutes=4))
    row = {"ts": "2026-05-11T12:02:00.000Z", "type": "session", "scout_mode": "briefing-oneoff"}
    (vault / ".scout-logs" / "session-tokens.jsonl").write_text(json.dumps(row) + "\n", encoding="utf-8")

    index = _get_last_fire_index(vault / ".scout-state", vault / ".scout-logs" / "usage-tracker.jsonl")

    assert "morning-slot" not in index
    assert _tick(_NOW) == ["morning-slot"]


# --- refused, never queued -----------------------------------------------------------------------------------------


def _live_session(vault: Path, mode: str | None) -> None:
    """A session lock held by a live process (this one), with its run marker when ``mode`` is given."""
    lock = vault / ".scout-logs" / ".scout-session.lock"
    lock.write_text(f"{os.getpid()}\n", encoding="utf-8")
    if mode is not None:
        lock.with_name(lock.name + ".run").write_text(f"{os.getpid()} {mode}\n", encoding="utf-8")


def test_refused_while_a_run_is_live(vault: Path) -> None:
    _live_session(vault, "nightly-dreaming")

    ev, popen = _start("dreaming")

    assert ev.kind == "oneoff.failed"
    assert ev.payload["reason"] == "run_live"
    assert "nightly-dreaming" in ev.payload["error"]
    popen.assert_not_called()


def test_refused_while_a_lock_holder_without_a_marker_is_live(vault: Path) -> None:
    """scoutctl work (an upgrade) holds the same lock without a run marker."""
    _live_session(vault, None)

    ev, popen = _start("research")

    assert (ev.kind, ev.payload["reason"]) == ("oneoff.failed", "run_live")
    assert "another run is going" in ev.payload["error"]
    popen.assert_not_called()


def test_a_lock_left_by_a_dead_process_does_not_refuse(vault: Path) -> None:
    lock = vault / ".scout-logs" / ".scout-session.lock"
    lock.write_text("999999\n", encoding="utf-8")  # no such process
    with patch("scout.scripts.bootstrap_lock._pid_alive", return_value=False):
        ev, popen = _start("briefing")
    assert ev.kind == "oneoff.started"
    popen.assert_called_once()


def test_a_stale_run_marker_does_not_name_the_lock_s_holder(vault: Path) -> None:
    """A crashed run left its marker; an upgrade now holds the lock. The refusal must not name the dead run."""
    _live_session(vault, None)
    lock = vault / ".scout-logs" / ".scout-session.lock"
    lock.with_name(lock.name + ".run").write_text("999999 nightly-dreaming\n", encoding="utf-8")

    ev, popen = _start("briefing")

    assert (ev.kind, ev.payload["reason"]) == ("oneoff.failed", "run_live")
    assert "nightly-dreaming" not in ev.payload["error"]
    assert "another run is going" in ev.payload["error"]
    popen.assert_not_called()


# A runner is spawned before it takes the session lock. In that gap a second start must be refused too, or it
# spawns a second runner that waits for the first and then runs again. The live "runner" is this test process
# (its PID is alive); ps is faked to say it runs the runner script.


def _ps_says(command: str | None):
    return patch("scout.run_state._process_command", return_value=command)


def test_two_run_once_calls_back_to_back_start_one_run(vault: Path) -> None:
    with _ps_says(f"/bin/bash {vault}/run-scout.sh"):
        first, _ = _start("briefing", pid=os.getpid())
        second, popen = _start("briefing")

    assert first.kind == "oneoff.started"
    assert (second.kind, second.payload["reason"]) == ("oneoff.failed", "run_starting")
    assert "a briefing-oneoff run is starting" in second.payload["error"]
    popen.assert_not_called()


def test_a_slot_the_tick_just_fired_refuses_a_run_once(vault: Path) -> None:
    with (
        patch("scout.scripts.schedule_tick._now", return_value=_NOW),
        patch("scout.scripts.schedule_tick._network_ready", return_value=True),
        patch("scout.scripts.schedule_tick.subprocess.Popen") as tick_popen,
    ):
        tick_popen.return_value.pid = os.getpid()
        assert tick_run().payload["fired"] == ["morning-slot"]

    with _ps_says(f"/bin/bash {vault}/run-scout.sh"):
        ev, popen = _start("dreaming")

    assert (ev.kind, ev.payload["reason"]) == ("oneoff.failed", "run_starting")
    assert "a morning-slot run is starting" in ev.payload["error"]
    popen.assert_not_called()


def test_a_runner_that_has_exited_refuses_nothing(vault: Path) -> None:
    with _ps_says(None), patch("scout.scripts.bootstrap_lock._pid_alive", return_value=False):
        _start("briefing", pid=999999)
        ev, popen = _start("briefing")
    assert ev.kind == "oneoff.started"
    popen.assert_called_once()


def test_a_reused_pid_is_not_a_starting_run(vault: Path) -> None:
    with _ps_says("/usr/bin/python3 some-other-program"):
        _start("research", pid=os.getpid())
        ev, popen = _start("research")
    assert ev.kind == "oneoff.started"
    popen.assert_called_once()


def test_an_alive_pid_ps_can_t_read_counts_as_starting(vault: Path) -> None:
    """Refusing a start is the safe side of a duplicate run."""
    with _ps_says(None):
        _start("research", pid=os.getpid())
        ev, popen = _start("research")
    assert (ev.kind, ev.payload["reason"]) == ("oneoff.failed", "run_starting")
    popen.assert_not_called()


def _started_event(vault: Path, *, minutes_ago: int, kind: str = "oneoff.started", **payload: object) -> None:
    """A spawn event ``minutes_ago`` before ``_NOW`` naming this (live) process as its runner."""
    at = (_NOW - timedelta(minutes=minutes_ago)).astimezone(ZoneInfo("UTC"))
    row = {
        "id": "x",
        "ts": at.strftime("%Y-%m-%dT%H:%M:%S.000Z"),
        "kind": kind,
        "source": "test",
        "payload": {"mode": "research-oneoff", "runner": "run-research.sh", "pid_spawned": os.getpid(), **payload},
    }
    with (vault / ".scout-logs" / f"schedule-events-{at:%Y-%m-%d}.jsonl").open("a", encoding="utf-8") as f:
        f.write(json.dumps(row) + "\n")


def test_a_start_older_than_the_window_is_not_starting(vault: Path) -> None:
    _started_event(vault, minutes_ago=40)  # the default window: a 1800 s lock wait plus 5 minutes
    with _ps_says(f"/bin/bash {vault}/run-research.sh"):
        ev, popen = _start("research")
    assert ev.kind == "oneoff.started"
    popen.assert_called_once()


@pytest.mark.parametrize(
    ("wait", "minutes_ago", "starting"),
    [
        ("1800", 30, True),
        ("60", 10, False),  # a 1-minute lock wait: a runner 10 minutes on is past its wait
        ("60", 5, True),
        ("7200", 100, True),
        ("soon", 30, True),  # unreadable: the default, as scout-lock.sh reads it
        ("soon", 40, False),
    ],
)
def test_the_window_follows_the_runner_s_lock_wait(
    vault: Path, monkeypatch: pytest.MonkeyPatch, wait: str, minutes_ago: int, starting: bool
) -> None:
    monkeypatch.setenv("SCOUT_LOCK_WAIT_SECS", wait)
    _started_event(vault, minutes_ago=minutes_ago)
    with _ps_says(f"/bin/bash {vault}/run-research.sh"):
        ev, _ = _start("research")
    assert (ev.kind == "oneoff.failed") is starting, ev.payload


def test_a_runner_that_exits_while_it_is_looked_at_is_not_starting(vault: Path) -> None:
    """Alive at the first look, gone before ps reads it: ps finds nothing, and the second look says it exited."""
    _started_event(vault, minutes_ago=1)
    with _ps_says(None), patch("scout.scripts.bootstrap_lock._pid_alive", side_effect=[True, False]):
        ev, popen = _start("research")
    assert ev.kind == "oneoff.started"
    popen.assert_called_once()


def test_a_run_a_trigger_just_started_refuses_a_run_once(vault: Path) -> None:
    _started_event(vault, minutes_ago=1, kind="trigger.fired", mode="scout-respond", runner="run-respond.sh")
    with _ps_says(f"/bin/bash {vault}/run-respond.sh"):
        ev, popen = _start("briefing")
    assert (ev.kind, ev.payload["reason"]) == ("oneoff.failed", "run_starting")
    assert "a scout-respond run is starting" in ev.payload["error"]
    popen.assert_not_called()


def test_refused_while_the_tick_lock_is_held(vault: Path) -> None:
    lock_path = vault / ".scout-state" / ".schedule-tick.lock"
    lock_path.touch()
    with open(lock_path, "w") as held:
        fcntl.flock(held.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
        ev, popen = _start("briefing")
    assert (ev.kind, ev.payload["reason"]) == ("oneoff.failed", "lock_held")
    popen.assert_not_called()


def _rate_limited_row(vault: Path, *, finished: datetime, resets: datetime) -> None:
    row = {
        "slot": "morning-slot",
        "mode": "morning-slot",
        "started_at": int(finished.timestamp()) - 60,
        "finished_at": int(finished.timestamp()),
        "exit_code": 1,
        "outcome": "failed",
        "failure_class": "rate_limited",
        "resets_at": int(resets.timestamp()),
        "trigger": "schedule",
    }
    with (vault / ".scout-logs" / "run-outcomes.jsonl").open("a", encoding="utf-8") as f:
        f.write(json.dumps(row) + "\n")


def test_refused_while_a_usage_limit_holds_the_runs(vault: Path) -> None:
    _rate_limited_row(vault, finished=_NOW - timedelta(minutes=30), resets=_NOW + timedelta(hours=2))

    ev, popen = _start("consolidation")

    assert (ev.kind, ev.payload["reason"]) == ("oneoff.failed", "usage_limit")
    assert "10:05" in ev.payload["error"]  # when it lifts, on the host's clock
    popen.assert_not_called()


def test_a_usage_limit_that_has_lifted_holds_nothing(vault: Path) -> None:
    _rate_limited_row(vault, finished=_NOW - timedelta(hours=3), resets=_NOW - timedelta(hours=1))

    ev, popen = _start("consolidation")

    assert ev.kind == "oneoff.started"
    popen.assert_called_once()


def test_an_unknown_kind_is_refused(vault: Path) -> None:
    ev, popen = _start("morning-slot")
    assert (ev.kind, ev.payload["reason"]) == ("oneoff.failed", "unknown_kind")
    assert "briefing, consolidation, dreaming, research" in ev.payload["error"]
    popen.assert_not_called()


def test_a_runner_that_won_t_start_is_reported(vault: Path) -> None:
    with (
        patch("scout.scripts.schedule_tick._now", return_value=_NOW),
        patch("scout.scripts.schedule_tick.subprocess.Popen", side_effect=FileNotFoundError("no runner")),
    ):
        ev = run_once("research")
    assert (ev.kind, ev.payload["reason"]) == ("oneoff.failed", "spawn_failed")
    assert "run-research.sh" in ev.payload["error"]


# --- the schedule may not take the names ---------------------------------------------------------------------------


@pytest.mark.parametrize("key", sorted(RESERVED_SLOT_KEYS))
def test_a_slot_named_like_a_one_off_is_refused(tmp_path: Path, key: str) -> None:
    path = tmp_path / "schedule.yaml"
    path.write_text(
        f"schema_version: 1\nslots:\n  {key}:\n"
        "    type: dreaming\n    runner: run-dreaming.sh\n    fires_at_local: '22:00'\n"
        "    weekdays: [Mon]\n    missed_window_hours: 4\n    on_miss: fire\n    cooldown_minutes: 60\n",
        encoding="utf-8",
    )
    with pytest.raises(ConfigError, match="one-off"):
        load_schedule(path)


def test_the_shipped_schedule_takes_none_of_the_names() -> None:
    from scout.schedule import load_default_schedule

    assert not RESERVED_SLOT_KEYS & set(load_default_schedule().keys())


# --- the run's settings resolve for the new names ------------------------------------------------------------------


@pytest.mark.parametrize("kind", sorted(ONE_OFF_RUNS))
def test_model_runtime_and_kind_resolve_for_a_one_off(vault: Path, kind: str) -> None:
    from scout.agent_runtimes.limits import proven_kind, slot_kind
    from scout.agent_runtimes.resolve import resolve_runtime
    from scout.models import resolve_model
    from scout.scripts.budget_check import slot_runtime

    mode = ONE_OFF_RUNS[kind].mode
    # No slot names a model or runtime for it, so the vault's defaults apply, as for any hand-started run.
    assert resolve_model(slot_key=mode, data_dir=vault, environ={}).source in {"config", "builtin"}
    assert resolve_runtime(vault, mode, environ={}).source in {"config", "default", "builtin"}
    assert slot_runtime(vault, mode) == "claude-code"
    assert slot_kind(vault, mode) == kind
    run_type = kind if kind in {"dreaming", "research"} else mode  # run-scout passes its mode as SCOUT_RUN_TYPE
    assert proven_kind(vault, mode, run_type) == kind


def test_health_and_run_commits_put_a_one_off_in_its_lane() -> None:
    from scout.changes.run_commits import mode_lane

    for kind, run in ONE_OFF_RUNS.items():
        assert mode_lane(run.mode) == kind


# --- the redundant-run guard ---------------------------------------------------------------------------------------


def test_the_lock_library_names_the_same_one_off_modes() -> None:
    """scout-lock.sh's witness skips one-off rows by name; its list must match the engine's."""
    text = (_TEMPLATES / "scripts" / "scout-lock.sh.tmpl").read_text(encoding="utf-8")
    m = re.search(r"^ONE_OFF = \{([^}]*)\}$", text, re.MULTILINE)
    assert m, "scout-lock.sh.tmpl lost its ONE_OFF set"
    assert set(re.findall(r'"([^"]+)"', m.group(1))) == RESERVED_SLOT_KEYS


# --- the CLI -------------------------------------------------------------------------------------------------------


def test_cli_prints_what_it_started(vault: Path) -> None:
    with (
        patch("scout.scripts.schedule_tick._now", return_value=_NOW),
        patch("scout.scripts.schedule_tick.subprocess.Popen") as popen,
    ):
        popen.return_value.pid = 5151
        result = CliRunner().invoke(app, ["schedule", "run-once", "dreaming"])
    assert result.exit_code == 0, result.output
    # The runtime first: a one-off belongs to no schedule, so no schedule's own setting reaches it.
    assert result.stdout == "agent runtime: claude-code (the default)\nstarted: dreaming-oneoff (pid 5151)\n"


def test_cli_names_the_runtime_a_one_off_will_use(vault: Path) -> None:
    with (
        patch("scout.scripts.schedule_tick._now", return_value=_NOW),
        patch("scout.scripts.schedule_tick.subprocess.Popen") as popen,
    ):
        popen.return_value.pid = 5151
        config = vault / "scout-config.yaml"
        config.write_text("agent_runtimes:\n  default: claude-code-local\n", encoding="utf-8")
        chosen = CliRunner().invoke(app, ["schedule", "run-once", "research"])
        config.write_text("agent_runtimes:\n  default: no-such-runtime\n", encoding="utf-8")
        unknown = CliRunner().invoke(app, ["schedule", "run-once", "research"])
        nothing = CliRunner().invoke(app, ["schedule", "run-once", "nightly"])
    assert chosen.stdout.startswith("agent runtime: claude-code-local (agent_runtimes.default in scout-config.yaml)\n")
    assert unknown.stdout.startswith("agent runtime: can't tell (")
    assert "agent runtime" not in nothing.stdout


def test_cli_refusal_exits_non_zero_with_the_reason_on_stderr(vault: Path) -> None:
    _live_session(vault, "nightly-dreaming")
    with patch("scout.scripts.schedule_tick.subprocess.Popen") as popen:
        result = CliRunner().invoke(app, ["schedule", "run-once", "briefing"])
    assert result.exit_code == 1
    assert result.stderr.startswith("failed: a nightly-dreaming run is going")
    popen.assert_not_called()


def test_cli_json_says_what_it_started(vault: Path) -> None:
    with (
        patch("scout.scripts.schedule_tick._now", return_value=_NOW),
        patch("scout.scripts.schedule_tick.subprocess.Popen") as popen,
    ):
        popen.return_value.pid = 5151
        result = CliRunner().invoke(app, ["schedule", "run-once", "dreaming", "--json"])
    assert result.exit_code == 0, result.output
    assert json.loads(result.stdout) == {
        "ok": True,
        "kind": "dreaming",
        "mode": "dreaming-oneoff",
        "runner": "run-dreaming.sh",
        "pid": 5151,
    }


@pytest.mark.parametrize("kind", ["briefing", "nightly"])
def test_cli_json_refusal_names_the_reason_code_and_keeps_the_failed_line(vault: Path, kind: str) -> None:
    """The code is what to switch on; the exit code and the `failed: …` line stay as they are without --json."""
    _live_session(vault, "nightly-dreaming")
    with patch("scout.scripts.schedule_tick.subprocess.Popen") as popen:
        result = CliRunner().invoke(app, ["schedule", "run-once", kind, "--json"])
    assert result.exit_code == 1
    out = json.loads(result.stdout)
    reason = "run_live" if kind == "briefing" else "unknown_kind"
    assert (out["ok"], out["kind"], out["reason"]) == (False, kind, reason)
    assert result.stderr == f"failed: {out['error']}\n"
    popen.assert_not_called()
