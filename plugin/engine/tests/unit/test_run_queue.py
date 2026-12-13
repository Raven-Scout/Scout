"""The run queue (#936): a run that lost its wait for the session lock is queued, then started again once it frees.

``scout.run_queue`` keeps one entry per kind of run with an expiry; the schedule tick drains it (``_drain_queue``).
These tests use temporary vaults and never start a real runner: the spawn is a stub or a patched ``Popen``.
"""

from __future__ import annotations

import datetime as dt
import json
import os
import time
from pathlib import Path
from unittest.mock import patch

import pytest

from scout import run_queue
from scout.health import OutcomeRow
from scout.schedule import load_default_schedule
from scout.scripts import schedule_tick

NOW = dt.datetime(2026, 12, 9, 15, 0, tzinfo=dt.UTC)
T0 = int(NOW.timestamp())


@pytest.fixture
def vault(tmp_path: Path) -> Path:
    v = tmp_path / "Scout"
    (v / ".scout-logs").mkdir(parents=True)
    (v / ".scout-state").mkdir()
    return v


def _add(vault: Path, *, runner: str = "dreaming", mode: str = "dreaming-manual", start: int = T0, now=NOW, **env):
    return run_queue.add(
        vault,
        runner=runner,
        mode=mode,
        run_start=start,
        log=f"{runner}-x.log",
        env=env,
        now=now,
        ancestors=lambda pid: {pid},
    )


def _row(slot: str, runner: str, finished: int, outcome: str = "ok") -> OutcomeRow:
    at = dt.datetime.fromtimestamp(finished, dt.UTC)
    return OutcomeRow(
        slot=slot,
        mode=slot,
        started_at=at - dt.timedelta(minutes=10),
        finished_at=at,
        exit_code=0,
        failure_class="ok",
        outcome=outcome,
        log=None,
        commits_in_window=None,
        newest_commit=None,
        runner=runner,
    )


def _drain(vault: Path, *, now=NOW, busy=False, rows=(), ready=True):
    spawned: list[run_queue.Entry] = []

    def spawn(entry: run_queue.Entry) -> int:
        spawned.append(entry)
        return 4242

    got = run_queue.drain(
        vault,
        now=now,
        busy=lambda: busy,
        ready=lambda: ready,
        spawn=spawn,
        outcomes=lambda: list(rows),
    )
    return got, spawned


# --- add ------------------------------------------------------------------------------------------------------


def test_a_lost_wait_is_queued_with_what_starts_the_same_run_again(vault):
    got = _add(vault, SCOUT_FORCE_MODE="dreaming-manual", SCOUT_TRIGGER="manual")

    assert got.code == run_queue.ADD_QUEUED
    (entry,) = run_queue.read(vault).values()
    assert (entry.kind, entry.runner, entry.mode, entry.slot, entry.trigger) == (
        "dreaming",
        "dreaming",
        "dreaming-manual",
        "dreaming-manual",
        "manual",
    )
    assert (entry.requested_at, entry.queued_at, entry.log) == (T0, T0, "dreaming-x.log")
    assert entry.expires_at == T0 + int(run_queue.QUEUE_TTL.total_seconds())


def test_one_entry_per_kind_a_second_request_is_redundant_and_extends_the_expiry(vault):
    assert _add(vault).code == run_queue.ADD_QUEUED
    later = NOW + dt.timedelta(minutes=40)
    got = _add(vault, mode="dreaming-nightly", start=T0 + 2400, now=later, SCOUT_FORCE_MODE="dreaming-nightly")

    assert got.code == run_queue.ADD_DUPLICATE
    entries = run_queue.read(vault)
    assert list(entries) == ["dreaming"]
    assert entries["dreaming"].mode == "dreaming-manual"  # the first request stays: it was asked for first
    assert entries["dreaming"].expires_at == T0 + 2400 + int(run_queue.QUEUE_TTL.total_seconds())


def test_different_kinds_queue_side_by_side(vault):
    assert _add(vault).code == run_queue.ADD_QUEUED
    assert _add(vault, runner="scout", mode="morning-briefing", SCOUT_FORCE_MODE="morning-briefing").code == 0
    assert _add(vault, runner="scout", mode="midday-consolidation").code == 0
    assert _add(vault, runner="respond", mode="respond", SCOUT_TRIGGER_ID="telegram-respond").code == 0
    assert sorted(run_queue.read(vault)) == ["briefing", "consolidation", "dreaming", "respond"]


def test_a_respond_run_expires_before_the_telegram_source_redispatches_its_messages(vault):
    from scout.telegram_inbound.ledger import DISPATCH_TIMEOUT

    _add(vault, runner="respond", mode="respond")
    entry = run_queue.read(vault)["respond"]

    assert entry.expires_at - entry.requested_at == int(run_queue.RESPOND_TTL.total_seconds())
    assert run_queue.RESPOND_TTL < DISPATCH_TIMEOUT


def test_a_run_already_past_its_expiry_is_not_queued(vault):
    got = _add(vault, start=T0 - 3 * 3600)

    assert got.code == run_queue.ADD_NOT_QUEUED
    assert run_queue.read(vault) == {}


def test_a_run_the_queue_started_keeps_its_first_request_time(vault):
    """It lost the lock again: queued under SCOUT_QUEUED_SINCE, so its expiry never moves."""
    got = _add(vault, start=T0, SCOUT_QUEUED_SINCE=str(T0 - 3000))

    assert got.code == run_queue.ADD_QUEUED
    entry = run_queue.read(vault)["dreaming"]
    assert entry.requested_at == T0 - 3000
    assert entry.expires_at == T0 - 3000 + int(run_queue.QUEUE_TTL.total_seconds())


def test_a_scheduled_slot_run_never_outlives_its_missed_window(monkeypatch):
    from types import SimpleNamespace

    target = NOW - dt.timedelta(minutes=10)
    schedule = {"morning-briefing": SimpleNamespace(missed_window_hours=1)}
    monkeypatch.setattr(schedule_tick, "_due_target", lambda _slot, _now: target)
    requested = NOW

    capped = run_queue.expiry_for("briefing", requested, slot="morning-briefing", trigger="schedule", schedule=schedule)
    by_hand = run_queue.expiry_for("briefing", requested, slot="morning-briefing", trigger="manual", schedule=schedule)
    late = run_queue.expiry_for(
        "briefing", target + dt.timedelta(hours=2), slot="morning-briefing", trigger="schedule", schedule=schedule
    )

    assert capped == target + dt.timedelta(hours=1)
    assert by_hand == requested + run_queue.QUEUE_TTL
    assert late == target + dt.timedelta(hours=2) + run_queue.QUEUE_TTL  # fired outside its window: no cap


def test_a_session_inside_the_run_holding_the_lock_cannot_queue(vault, monkeypatch):
    lock = vault / ".scout-logs" / ".scout-session.lock"
    lock.write_text(f"{os.getppid()}\n", encoding="utf-8")

    got = run_queue.add(vault, runner="dreaming", mode="dreaming-manual", run_start=T0, env={}, now=NOW)

    assert got.code == run_queue.ADD_NOT_QUEUED
    assert "part of the run holding the lock" in got.message
    assert run_queue.read(vault) == {}


@pytest.mark.parametrize(
    ("runner", "mode"),
    [("nobody", "dreaming-manual"), ("dreaming", "../../etc"), ("scout", "rm -rf"), ("dreaming", "")],
)
def test_nothing_that_would_not_start_the_same_run_is_queued(vault, runner, mode):
    assert _add(vault, runner=runner, mode=mode).code == run_queue.ADD_NOT_QUEUED
    assert run_queue.read(vault) == {}


def test_an_event_file_is_kept_only_when_run_skill_wrote_it(vault):
    good = vault / ".scout-cache" / "trigger-events" / "telegram-respond-12_2.json"
    _add(vault, runner="respond", mode="respond", SCOUT_TRIGGER_EVENT_PATH=str(good))
    assert run_queue.read(vault)["respond"].event_path == str(good)

    (vault / ".scout-state" / "run-queue.json").unlink()
    _add(vault, runner="respond", mode="respond", SCOUT_TRIGGER_EVENT_PATH="/etc/passwd")
    assert run_queue.read(vault)["respond"].event_path == ""


def test_a_hand_edited_entry_is_never_started(vault):
    (vault / ".scout-state" / "run-queue.json").write_text(
        json.dumps(
            {
                "entries": {
                    "dreaming": {
                        "kind": "dreaming",
                        "runner": "../../bin/sh",
                        "mode": "x",
                        "slot": "",
                        "trigger": "manual",
                        "requested_at": T0,
                        "queued_at": T0,
                        "expires_at": T0 + 60,
                    },
                    "research": "not an entry",
                }
            }
        ),
        encoding="utf-8",
    )
    assert run_queue.read(vault) == {}


def test_kinds_of_run():
    schedule = load_default_schedule()
    briefing = next(k for k, s in schedule.items() if s.type.value == "briefing")
    assert run_queue.kind_of("scout", briefing, briefing, schedule) == "briefing"
    assert run_queue.kind_of("scout", "briefing-oneoff") == "briefing"
    assert run_queue.kind_of("scout", "consolidation-oneoff") == "consolidation"
    assert run_queue.kind_of("scout", "manual") == "consolidation"
    assert run_queue.kind_of("respond", "respond", "scout-respond") == "respond"
    assert run_queue.kind_of("research", "research-manual") == "research"
    assert run_queue.kind_of(None, "manual") is None


# --- drain ------------------------------------------------------------------------------------------------------


def test_a_queued_run_waits_while_a_run_is_going(vault):
    _add(vault)

    got, spawned = _drain(vault, busy=True)

    assert spawned == [] and got.started is None
    assert got.waiting == ["dreaming"]
    assert list(run_queue.read(vault)) == ["dreaming"]


def test_a_queued_run_starts_once_no_run_is_going_and_leaves_the_queue(vault):
    _add(vault)

    got, spawned = _drain(vault, now=NOW + dt.timedelta(minutes=20))

    assert [e.kind for e in spawned] == ["dreaming"]
    assert (got.started, got.pid) == (spawned[0], 4242)
    assert run_queue.read(vault) == {}


def test_no_network_keeps_it_queued(vault):
    _add(vault)

    got, spawned = _drain(vault, ready=False)

    assert spawned == [] and list(run_queue.read(vault)) == ["dreaming"]


def test_one_start_per_drain_respond_first_then_the_schedule_order(vault):
    _add(vault, runner="research", mode="research-manual")
    _add(vault, runner="scout", mode="morning-briefing")
    _add(vault, runner="respond", mode="respond")

    order = []
    for _ in range(4):
        _, spawned = _drain(vault)
        order += [e.kind for e in spawned]
    assert order == ["respond", "briefing", "research"]


def test_an_expired_entry_is_dropped_whatever_is_going(vault):
    _add(vault)

    got, spawned = _drain(vault, now=NOW + run_queue.QUEUE_TTL, busy=True)

    assert spawned == []
    assert [e.kind for e in got.expired] == ["dreaming"]
    assert run_queue.read(vault) == {}


def test_a_run_of_the_same_kind_that_finished_ok_supersedes_the_queued_one(vault):
    _add(vault)
    _add(vault, runner="research", mode="research-manual")
    rows = [
        _row("dreaming-nightly", "dreaming", T0 + 600),  # a dreaming run did the work
        _row("weekly-research", "research", T0 - 600),  # finished before the research run asked
    ]

    got, spawned = _drain(vault, now=NOW + dt.timedelta(minutes=15), busy=True, rows=rows)

    assert [e.kind for e in got.superseded] == ["dreaming"]
    assert list(run_queue.read(vault)) == ["research"]


def test_a_spawn_that_fails_is_reported_not_retried(vault):
    _add(vault)

    def boom(_entry):
        raise FileNotFoundError("run-dreaming.sh")

    got = run_queue.drain(vault, now=NOW, busy=lambda: False, spawn=boom, outcomes=list)

    assert [(e.kind, why.split(":")[0]) for e, why in got.failed] == [("dreaming", "FileNotFoundError")]
    assert run_queue.read(vault) == {}


def test_a_vault_with_no_queue_reads_nothing_and_writes_nothing(vault):
    got, spawned = _drain(vault)
    assert spawned == [] and got.started is None
    assert not (vault / ".scout-state" / "run-queue.json").exists()


def test_the_started_run_is_the_same_run(vault):
    event = vault / ".scout-cache" / "trigger-events" / "telegram-respond-7_1.json"
    _add(
        vault,
        runner="respond",
        mode="respond",
        SCOUT_FORCE_MODE="scout-respond",
        SCOUT_TRIGGER_ID="telegram-respond",
        SCOUT_TRIGGER_EVENT_PATH=str(event),
    )
    entry = run_queue.read(vault)["respond"]

    env = run_queue.spawn_env(vault, entry, base={"PATH": "/usr/bin", "SCOUT_QUEUED_SINCE": "1", "SCOUT_MODE": "x"})

    assert env["SCOUT_FORCE_MODE"] == "scout-respond"
    assert env["SCOUT_TRIGGER"] == "event"
    assert env["SCOUT_TRIGGER_ID"] == "telegram-respond"
    assert env["SCOUT_TRIGGER_EVENT_PATH"] == str(event)
    assert env["SCOUT_QUEUED_SINCE"] == str(T0)
    assert env["SCOUT_READER"] == "autonomous"
    assert "SCOUT_MODE" not in env


# --- the tick: lose the wait -> queued -> fires -----------------------------------------------------------------


def _events(vault: Path) -> list[dict]:
    rows = []
    for log in sorted((vault / ".scout-logs").glob("schedule-events-*.jsonl")):
        rows += [json.loads(line) for line in log.read_text(encoding="utf-8").splitlines()]
    return rows


def test_the_tick_starts_a_queued_run_and_names_it_as_starting(vault, monkeypatch):
    _add(vault, SCOUT_FORCE_MODE="dreaming-manual")
    monkeypatch.setattr(schedule_tick, "_run_busy", lambda *_a: False)
    monkeypatch.setattr(schedule_tick, "_network_ready", lambda **_k: True)

    class Proc:
        pid = 31337

    with patch("scout.scripts.schedule_tick.subprocess.Popen", return_value=Proc()) as popen:
        schedule_tick._drain_queue(
            vault=vault, log_dir=vault / ".scout-logs", now=NOW, schedule=load_default_schedule(), may_start=True
        )

    (call,) = popen.call_args_list
    assert call.args[0] == [str(vault / "run-dreaming.sh")]
    assert call.kwargs["env"]["SCOUT_FORCE_MODE"] == "dreaming-manual"
    assert call.kwargs["start_new_session"] is True
    (fired,) = [e for e in _events(vault) if e["kind"] == "queue.fired"]
    assert fired["payload"]["pid_spawned"] == 31337
    assert fired["payload"]["runner"] == "run-dreaming.sh"
    assert run_queue.read(vault) == {}


def test_a_tick_that_fired_a_slot_starts_no_queued_run(vault, monkeypatch):
    _add(vault)
    monkeypatch.setattr(schedule_tick, "_run_busy", lambda *_a: False)
    with patch("scout.scripts.schedule_tick.subprocess.Popen") as popen:
        schedule_tick._drain_queue(
            vault=vault, log_dir=vault / ".scout-logs", now=NOW, schedule=load_default_schedule(), may_start=False
        )
    popen.assert_not_called()
    assert list(run_queue.read(vault)) == ["dreaming"]


def test_an_expired_queued_run_gets_its_skipped_lock_row_and_an_event(vault, monkeypatch):
    calls = vault / "writer-calls"
    writer = vault / "scripts" / "run-outcome.sh"
    writer.parent.mkdir()
    writer.write_text(
        f'#!/bin/bash\nprintf "%s|%s|%s\\n" "$*" "${{SCOUT_FORCE_MODE:-}}" "${{SCOUT_QUEUED_SINCE:-}}" >> "{calls}"\n',
        encoding="utf-8",
    )
    writer.chmod(0o755)
    _add(vault, SCOUT_FORCE_MODE="dreaming-nightly")
    monkeypatch.setattr(schedule_tick, "_run_busy", lambda *_a: True)

    schedule_tick._drain_queue(
        vault=vault,
        log_dir=vault / ".scout-logs",
        now=NOW + run_queue.QUEUE_TTL + dt.timedelta(minutes=1),
        schedule=load_default_schedule(),
        may_start=True,
    )

    deadline = time.monotonic() + 10
    while not calls.exists():
        assert time.monotonic() < deadline, "the ledger writer was never run"
        time.sleep(0.05)
    args, slot, since = calls.read_text(encoding="utf-8").strip().split("|")
    assert args.split() == [
        "record",
        "dreaming-manual",
        "0",
        str(T0),
        str(vault / ".scout-logs" / "dreaming-x.log"),
        "skipped_lock",
    ]
    assert (slot, since) == ("dreaming-nightly", str(T0))
    assert "Queued run not started: it expired" in (vault / ".scout-logs" / "dreaming-x.log").read_text(
        encoding="utf-8"
    )
    assert [e["kind"] for e in _events(vault)] == ["queue.expired"]
    assert run_queue.read(vault) == {}


def test_a_queue_the_tick_cannot_read_never_stops_it(vault, monkeypatch, capsys):
    monkeypatch.setattr(run_queue, "drain", lambda *_a, **_k: (_ for _ in ()).throw(OSError("disk")))
    schedule_tick._drain_queue(
        vault=vault, log_dir=vault / ".scout-logs", now=NOW, schedule=load_default_schedule(), may_start=True
    )
    assert "run queue not drained: OSError" in capsys.readouterr().err


# --- the scheduler's re-offers read past a queued row (#919) ----------------------------------------------------


def test_a_queued_row_neither_ends_nor_counts_as_a_reoffer():
    slot = "morning-briefing"
    target = NOW - dt.timedelta(hours=1)
    fired = target + dt.timedelta(minutes=1)
    queued = _row(slot, "scout", int((target + dt.timedelta(minutes=31)).timestamp()), outcome="queued")

    waiting = schedule_tick._next_attempt([queued], slot, target=target, fired=fired, now=NOW)
    assert waiting.attempt is None and "queued" in waiting.why

    # The run the queue started then lost the lock again and expired: offered again, as a lock skip always was.
    expired = _row(slot, "scout", int((NOW - dt.timedelta(minutes=15)).timestamp()), outcome="skipped_lock")
    again = schedule_tick._next_attempt([queued, expired], slot, target=target, fired=fired, now=NOW)
    assert again.attempt == 2
