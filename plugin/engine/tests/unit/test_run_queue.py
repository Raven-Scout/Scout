"""The run queue (#936): a run that lost its wait for the session lock is queued, then started again once it frees.

``scout.run_queue`` keeps the queued runs with an expiry, one per kind when #218's redundant-run policy folds them;
the schedule tick drains it (``_drain_queue``).
These tests use temporary vaults and never start a real runner: the spawn is a stub or a patched ``Popen``.
"""

from __future__ import annotations

import datetime as dt
import json
import os
import time
from dataclasses import asdict, replace
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

import pytest

from scout import run_queue
from scout.health import OutcomeRow
from scout.schedule import SlotType, load_default_schedule
from scout.scripts import schedule_tick
from tests._waits import has_text, wait_until

NOW = dt.datetime(2026, 12, 9, 15, 0, tzinfo=dt.UTC)
T0 = int(NOW.timestamp())
SCHEDULE = load_default_schedule()
# The default schedule plus a `type: manual` slot, such as an owner's weekly review.
WITH_REVIEW = {**dict(SCHEDULE.items()), "weekly-review": SimpleNamespace(type=SlotType.MANUAL, missed_window_hours=4)}


_HOST_ZONE = run_queue._local_tz  # the real one, before the fixture below pins it


def test_the_host_zone_is_the_ticks_own():
    with patch("scout.scripts.schedule_tick._now", return_value=NOW.astimezone(dt.timezone(dt.timedelta(hours=9)))):
        assert _HOST_ZONE().utcoffset(None) == dt.timedelta(hours=9)
    with patch("scout.scripts.schedule_tick._now", return_value=NOW.replace(tzinfo=None)):
        assert _HOST_ZONE() is dt.UTC


@pytest.fixture(autouse=True)
def _local_zone(monkeypatch):
    """A slot's missed window is read in the host's zone (``run_queue._local_tz``). Pinned, so NOW (15:00 UTC) is
    10:00 in New York on every host: inside midday-consolidation's window, wherever CI runs."""
    from zoneinfo import ZoneInfo

    monkeypatch.setattr(run_queue, "_local_tz", lambda: ZoneInfo("America/New_York"))


@pytest.fixture
def vault(tmp_path: Path) -> Path:
    v = tmp_path / "Scout"
    (v / ".scout-logs").mkdir(parents=True)
    (v / ".scout-state").mkdir()
    return v


def _add(
    vault: Path,
    *,
    runner: str = "dreaming",
    mode: str = "dreaming-manual",
    start: int = T0,
    now=NOW,
    schedule=WITH_REVIEW,
    **env,
):
    return run_queue.add(
        vault,
        runner=runner,
        mode=mode,
        run_start=start,
        log=f"{runner}-x.log",
        env=env,
        now=now,
        schedule=schedule,
        ancestors=lambda pid: {pid},
    )


def _one(vault: Path, kind: str) -> run_queue.Entry:
    (entry,) = [e for e in run_queue.read(vault).values() if e.kind == kind]
    return entry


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


def _drain(vault: Path, *, now=NOW, busy=False, rows=(), ready=True, schedule=WITH_REVIEW):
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
        schedule=schedule,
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
    assert entry.folded  # dreaming's redundant-run policy is enforce: one queued dreaming run stands for the rest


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
    assert sorted(e.kind for e in run_queue.read(vault).values()) == [
        "briefing",
        "consolidation",
        "dreaming",
        "respond",
    ]


def test_a_respond_run_expires_before_the_telegram_source_redispatches_its_messages(vault):
    from scout.telegram_inbound.ledger import DISPATCH_TIMEOUT

    _add(vault, runner="respond", mode="respond")
    entry = _one(vault, "respond")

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
    target = NOW - dt.timedelta(minutes=10)
    schedule = {"morning-briefing": replace(SCHEDULE["morning-briefing"], missed_window_hours=1)}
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
    assert _one(vault, "respond").event_path == str(good)

    (vault / ".scout-state" / "run-queue.json").unlink()
    _add(vault, runner="respond", mode="respond", SCOUT_TRIGGER_EVENT_PATH="/etc/passwd")
    assert _one(vault, "respond").event_path == ""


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


def _written_entry(vault: Path) -> tuple[str, dict]:
    _add(vault, SCOUT_RUN_ID="first-run-0001")
    data = json.loads((vault / ".scout-state" / "run-queue.json").read_text(encoding="utf-8"))
    ((key, entry),) = data["entries"].items()
    return key, entry


@pytest.mark.parametrize(
    "change",
    [
        {"requested_at": True},  # a bool is not a time
        {"times": -1},
        {"folded": "yes"},
        {"kind": "manual", "folded": True},  # only a scheduled kind is ever folded
        {"slot": 7},
        {"_drop": "kind"},  # a field missing: no entry can be built, and that is no error
    ],
)
def test_an_entry_out_of_the_shape_add_writes_is_dropped(vault, change):
    key, entry = _written_entry(vault)
    if "_drop" in change:
        del entry[change["_drop"]]
    else:
        entry.update(change)
    (vault / ".scout-state" / "run-queue.json").write_text(json.dumps({"entries": {key: entry}}), encoding="utf-8")
    assert run_queue.read(vault) == {}


def test_a_queue_file_without_an_entries_map_reads_empty(vault):
    (vault / ".scout-state" / "run-queue.json").write_text(json.dumps({"entries": []}), encoding="utf-8")
    assert run_queue.read(vault) == {}


def test_the_same_run_queued_twice_is_one_entry_with_the_later_expiry(vault):
    first = _add(vault, runner="respond", mode="respond", SCOUT_TRIGGER_ID="telegram-respond")
    again = _add(
        vault,
        runner="respond",
        mode="respond",
        now=NOW + dt.timedelta(minutes=5),
        SCOUT_TRIGGER_ID="telegram-respond",
    )
    assert again.code == run_queue.ADD_QUEUED and again.message.startswith("already queued: this run")
    assert len(run_queue.read(vault)) == 1
    assert first.entry is not None and again.entry is not None
    assert again.entry.expires_at >= first.entry.expires_at


def test_two_runs_of_one_mode_that_asked_in_the_same_second_are_two_entries(vault):
    first = _add(vault, runner="scout", mode="weekly-review", SCOUT_RUN_ID="first-run-0001")
    second = _add(vault, runner="scout", mode="weekly-review", SCOUT_RUN_ID="second-run-0002")
    again = _add(vault, runner="scout", mode="weekly-review", SCOUT_RUN_ID="second-run-0002")

    assert (first.code, second.code) == (run_queue.ADD_QUEUED, run_queue.ADD_QUEUED)
    assert second.message.startswith("queued:")
    assert again.message.startswith("already queued: this run")
    assert sorted(e.run_id for e in run_queue.read(vault).values()) == ["first-run-0001", "second-run-0002"]


def test_cli_add_queues_the_run_and_exits_with_the_queue_code(vault, monkeypatch):
    from typer.testing import CliRunner

    from scout.cli import app

    # The vault's lock is free, so add never asks who the caller descends from: no process table is read.
    assert not (vault / ".scout-logs" / ".scout-session.lock").exists()
    monkeypatch.setenv("SCOUT_RUN_ID", "first-run-0001")
    for name in ("SCOUT_FORCE_MODE", "SCOUT_TRIGGER", "SCOUT_TRIGGER_ID", "SCOUT_QUEUED_SINCE", "SCOUT_REDUNDANT_WAIT"):
        monkeypatch.delenv(name, raising=False)
    args = ["run-queue", "add", "--vault", str(vault), "--runner", "dreaming", "--mode", "dreaming-manual"]
    args += ["--run-start", str(int(time.time())), "--log", "dreaming-x.log"]

    queued = CliRunner().invoke(app, args)
    redundant = CliRunner().invoke(app, args)
    with patch("scout.scripts.schedule_tick._load_or_default", side_effect=RuntimeError("unreadable")):
        unknown = CliRunner().invoke(
            app, ["run-queue", "add", "--vault", str(vault), "--runner", "nope", "--mode", "x", "--run-start", "1"]
        )

    assert (queued.exit_code, redundant.exit_code, unknown.exit_code) == (0, 4, 3)
    assert queued.output.startswith("queued:") and "not queued" in unknown.output
    assert _one(vault, "dreaming").run_id == "first-run-0001"


def test_cli_list_shows_the_queue_in_order_as_text_and_json(vault, monkeypatch):
    from typer.testing import CliRunner

    from scout.cli import app

    monkeypatch.setenv("SCOUT_DATA_DIR", str(vault))
    assert CliRunner().invoke(app, ["run-queue", "list"]).output == "No run is queued.\n"
    _add(vault, SCOUT_FORCE_MODE="dreaming-nightly")
    _add(vault, runner="respond", mode="respond", SCOUT_TRIGGER_ID="telegram-respond")

    text = CliRunner().invoke(app, ["run-queue", "list"]).output.splitlines()
    as_json = json.loads(CliRunner().invoke(app, ["run-queue", "list", "--json"]).output)

    assert [line.split(":")[0] for line in text] == ["respond", "dreaming"]
    assert text[0].startswith("respond: respond (event), asked for at ")
    assert [e["kind"] for e in as_json["entries"]] == ["respond", "dreaming"]


def test_explain_lists_the_queued_runs(vault, monkeypatch):
    monkeypatch.setenv("SCOUT_DATA_DIR", str(vault))
    monkeypatch.setattr(schedule_tick, "_SCHEDULE_CACHE", None)
    _add(vault, SCOUT_FORCE_MODE="dreaming-nightly")
    with (
        patch("scout.scripts.schedule_tick._now", return_value=NOW),
        patch("scout.scripts.schedule_tick._network_ready", side_effect=AssertionError("probed")),
        patch("scout.scripts.schedule_tick.subprocess.Popen", side_effect=AssertionError("spawned")),
    ):
        text = schedule_tick.explain()
    (line,) = [line for line in text.splitlines() if line.startswith("Queued:")]
    assert line.startswith("Queued: a dreaming run (dreaming-manual) that lost its wait for the lock, asked for at ")
    assert "it starts on a tick once no run is going, until " in line


def test_ancestry_follows_parents_and_passes_over_lines_it_cannot_read():
    table = "  4242   300\n garbage line\n   300     1\n pid ppid\n"
    with patch("scout.run_queue.subprocess.run", return_value=SimpleNamespace(stdout=table)):
        assert run_queue._ancestors(4242) == {4242, 300}


def test_a_run_another_drain_took_meanwhile_is_not_started_twice(vault):
    _add(vault)

    def busy() -> bool:  # another tick's drain picks it while this one asks whether a run is going
        (vault / ".scout-state" / "run-queue.json").write_text('{"version": 1, "entries": {}}', encoding="utf-8")
        return False

    spawned: list[run_queue.Entry] = []
    got = run_queue.drain(
        vault,
        now=NOW,
        busy=busy,
        spawn=lambda e: spawned.append(e) or 1,
        outcomes=list,
        schedule=WITH_REVIEW,
    )
    assert spawned == [] and got.started is None and got.waiting == []


def test_a_row_for_a_run_with_no_log_or_id_is_still_written(vault):
    writer = vault / "scripts" / "run-outcome.sh"
    writer.parent.mkdir()
    writer.write_text("#!/bin/bash\n", encoding="utf-8")
    writer.chmod(0o755)
    _add(vault, runner="respond", mode="respond", SCOUT_TRIGGER_ID="telegram-respond")
    entry = run_queue.Entry(**{**asdict(_one(vault, "respond")), "log": "", "run_id": ""})
    with patch("scout.run_queue.subprocess.Popen") as popen:
        run_queue.record_row(vault, entry, "skipped_lock", "it expired")
    assert popen.call_args.args[0][-2:] == ["", "skipped_lock"]
    assert "SCOUT_RUN_ID" not in popen.call_args.kwargs["env"]


def test_ancestry_is_just_the_caller_when_ps_cannot_run():
    with patch("scout.run_queue.subprocess.run", side_effect=OSError("no ps")):
        assert run_queue._ancestors(4242) == {4242}


def test_a_vault_without_the_ledger_writer_gets_only_the_log_line(vault):
    _add(vault, runner="respond", mode="respond", SCOUT_TRIGGER_ID="telegram-respond")
    entry = _one(vault, "respond")
    with patch("scout.run_queue.subprocess.Popen") as popen:
        run_queue.record_row(vault, entry, "skipped_lock", "it expired")
    popen.assert_not_called()
    assert "Queued run not started: it expired" in (vault / ".scout-logs" / "respond-x.log").read_text(encoding="utf-8")


def test_a_trigger_runs_row_names_its_trigger(vault):
    writer = vault / "scripts" / "run-outcome.sh"
    writer.parent.mkdir()
    writer.write_text("#!/bin/bash\n", encoding="utf-8")
    writer.chmod(0o755)
    _add(vault, runner="respond", mode="respond", SCOUT_TRIGGER_ID="telegram-respond", SCOUT_RUN_ID="first-run-0001")
    with patch("scout.run_queue.subprocess.Popen") as popen:
        run_queue.record_row(vault, _one(vault, "respond"), "skipped_redundant", "superseded")
    env = popen.call_args.kwargs["env"]
    assert (env["SCOUT_TRIGGER_ID"], env["SCOUT_RUN_ID"], env["SCOUT_TRIGGER"]) == (
        "telegram-respond",
        "first-run-0001",
        "event",
    )


def test_kinds_of_run():
    """Only the slot's type, a one-off mode or the runner says what a run is; nothing is guessed from a name."""
    assert run_queue.kind_of("scout", "morning-briefing", "morning-briefing", WITH_REVIEW) == "briefing"
    assert run_queue.kind_of("scout", "midday-consolidation", "midday-consolidation", WITH_REVIEW) == "consolidation"
    assert run_queue.kind_of("scout", "briefing-oneoff") == "briefing"
    assert run_queue.kind_of("scout", "consolidation-oneoff") == "consolidation"
    assert run_queue.kind_of("scout", "weekly-review", "weekly-review", WITH_REVIEW) == "manual"  # a manual slot
    assert run_queue.kind_of("scout", "manual") == "manual"
    assert run_queue.kind_of("scout", "briefing-digest") == "manual"  # "briefing" in a name the schedule lacks
    # An event trigger's skill, even one named like a slot.
    assert run_queue.kind_of("scout", "midday-consolidation", "midday-consolidation", WITH_REVIEW, trigger_id="t") == (
        "manual"
    )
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


def test_a_run_queued_while_the_tick_looks_at_the_process_table_is_kept(vault):
    """busy() and ready() (ps, the network: seconds) run outside the queue's lock, so a runner's add during them
    neither waits nor is lost."""
    _add(vault)
    added = []

    def busy() -> bool:
        added.append(_add(vault, runner="scout", mode="morning-briefing", SCOUT_FORCE_MODE="morning-briefing"))
        return True

    run_queue.drain(vault, now=NOW, busy=busy, spawn=lambda _e: 1, outcomes=list, schedule=WITH_REVIEW)

    assert [a.code for a in added] == [run_queue.ADD_QUEUED]
    assert sorted(e.kind for e in run_queue.read(vault).values()) == ["briefing", "dreaming"]


def test_a_run_queued_while_the_tick_checks_the_network_is_still_started_in_order(vault):
    _add(vault, runner="research", mode="research-manual")

    def ready() -> bool:
        _add(vault, runner="respond", mode="respond")
        return True

    started = []
    run_queue.drain(
        vault, now=NOW, busy=lambda: False, ready=ready, spawn=lambda e: started.append(e) or 1, outcomes=list
    )

    assert [e.kind for e in started] == ["respond"]  # the newcomer goes first: a person waits on a reply
    assert [e.kind for e in run_queue.read(vault).values()] == ["research"]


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


def test_no_more_than_max_entries_wait(vault):
    for n in range(run_queue.MAX_ENTRIES):
        assert _add(vault, runner="scout", mode="midday-consolidation", start=T0 - n).code == run_queue.ADD_QUEUED

    got = _add(vault, runner="scout", mode="midday-consolidation", start=T0 - 99)

    assert got.code == run_queue.ADD_NOT_QUEUED and "waiting already" in got.message
    assert len(run_queue.read(vault)) == run_queue.MAX_ENTRIES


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


# --- #218's policy and what a run is (B1, B2) ------------------------------------------------------------------


def test_a_trigger_skill_a_manual_slot_and_a_consolidation_are_three_runs(vault):
    """A trigger's skill and a manual slot are never consolidations: none takes another's place or row."""
    trigger = _add(vault, runner="scout", mode="inbox-triage", SCOUT_FORCE_MODE="inbox-triage", SCOUT_TRIGGER_ID="t1")
    review = _add(vault, runner="scout", mode="weekly-review", SCOUT_FORCE_MODE="weekly-review", SCOUT_TRIGGER="manual")
    midday = _add(
        vault,
        runner="scout",
        mode="midday-consolidation",
        start=T0 + 60,
        SCOUT_FORCE_MODE="midday-consolidation",
        SCOUT_TRIGGER="schedule",
    )

    assert [trigger.code, review.code, midday.code] == [run_queue.ADD_QUEUED] * 3
    entries = run_queue.read(vault).values()
    assert sorted((e.kind, e.mode) for e in entries) == [
        ("consolidation", "midday-consolidation"),
        ("manual", "inbox-triage"),
        ("manual", "weekly-review"),
    ]
    assert not any(e.folded for e in entries)

    # An ok weekly review (or consolidation) afterwards supersedes none of them: each is its own work.
    rows = [_row("weekly-review", "scout", T0 + 600), _row("evening-consolidation", "scout", T0 + 900)]
    got, _ = _drain(vault, now=NOW + dt.timedelta(minutes=20), busy=True, rows=rows)
    assert got.superseded == []
    assert len(run_queue.read(vault)) == 3


def test_a_second_consolidation_is_queued_as_itself_under_the_default_warn_policy(vault):
    """#218 runs a waited briefing or consolidation (policy warn): the queue doesn't fold them either."""
    a = _add(vault, runner="scout", mode="midday-consolidation", SCOUT_FORCE_MODE="midday-consolidation")
    b = _add(vault, runner="scout", mode="afternoon-consolidation", SCOUT_FORCE_MODE="afternoon-consolidation")

    assert (a.code, b.code) == (run_queue.ADD_QUEUED, run_queue.ADD_QUEUED)
    assert len(run_queue.read(vault)) == 2


def test_enforce_folds_consolidations_but_a_manual_slot_never_stands_in(vault):
    _add(
        vault,
        runner="scout",
        mode="midday-consolidation",
        SCOUT_FORCE_MODE="midday-consolidation",
        SCOUT_REDUNDANT_WAIT="enforce",
    )
    second = _add(
        vault,
        runner="scout",
        mode="afternoon-consolidation",
        start=T0 + 60,
        SCOUT_FORCE_MODE="afternoon-consolidation",
        SCOUT_REDUNDANT_WAIT="enforce",
    )
    assert second.code == run_queue.ADD_DUPLICATE
    assert list(run_queue.read(vault)) == ["consolidation"]

    review_ok = [_row("weekly-review", "scout", T0 + 600)]
    got, _ = _drain(vault, now=NOW + dt.timedelta(minutes=20), busy=True, rows=review_ok)
    assert got.superseded == []

    consolidation_ok = [_row("evening-consolidation", "scout", T0 + 600)]
    got, _ = _drain(vault, now=NOW + dt.timedelta(minutes=20), busy=True, rows=consolidation_ok)
    assert [e.kind for e in got.superseded] == ["consolidation"]


@pytest.mark.parametrize("policy", ["off", "warn"])
def test_a_dreaming_run_is_never_folded_when_the_policy_says_run_it(vault, policy):
    first = _add(vault, SCOUT_REDUNDANT_WAIT=policy)
    second = _add(vault, mode="dreaming-nightly", start=T0 + 60, SCOUT_REDUNDANT_WAIT=policy)

    assert (first.code, second.code) == (run_queue.ADD_QUEUED, run_queue.ADD_QUEUED)
    assert len(run_queue.read(vault)) == 2
    got, _ = _drain(vault, busy=True, rows=[_row("dreaming-evening", "dreaming", T0 + 600)])
    assert got.superseded == []


def test_a_one_off_is_queued_as_itself_and_never_supersedes(vault):
    """A one-off belongs to no schedule (#218's witness skips it): it isn't folded and stands in for nothing."""
    _add(vault)
    one_off = _add(vault, mode="dreaming-oneoff", start=T0 + 60, SCOUT_FORCE_MODE="dreaming-oneoff")

    assert one_off.code == run_queue.ADD_QUEUED
    assert sorted(e.folded for e in run_queue.read(vault).values()) == [False, True]
    got, _ = _drain(vault, busy=True, rows=[_row("dreaming-oneoff", "dreaming", T0 + 600)])
    assert got.superseded == []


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
    entry = _one(vault, "respond")

    base = {
        "PATH": "/usr/bin",
        "SCOUT_QUEUED_SINCE": "1",
        "SCOUT_MODE": "x",
        "SCOUT_RUN_ID": "tick-own-run-1",
        "SCOUT_RUN_ID_FRESH": "1",
    }
    env = run_queue.spawn_env(vault, entry, base=base)

    assert env["SCOUT_FORCE_MODE"] == "scout-respond"
    assert env["SCOUT_TRIGGER"] == "event"
    assert env["SCOUT_TRIGGER_ID"] == "telegram-respond"
    assert env["SCOUT_TRIGGER_EVENT_PATH"] == str(event)
    assert env["SCOUT_QUEUED_SINCE"] == str(T0)
    assert env["SCOUT_READER"] == "autonomous"
    assert "SCOUT_MODE" not in env
    # Whatever starts it gives it an id of its own (#941): none is passed on from the tick's environment.
    assert "SCOUT_RUN_ID" not in env and "SCOUT_RUN_ID_FRESH" not in env


def test_a_run_started_on_a_local_model_never_starts_again_on_claude_code(vault):
    chosen = {"SCOUT_AGENT_RUNTIME": "claude-code-local", "SCOUT_MODEL": "inkling-2-mini"}
    assert _add(vault).code == run_queue.ADD_QUEUED
    # A Claude run queued already doesn't stand in for it, nor it for one.
    assert _add(vault, **chosen).code == run_queue.ADD_QUEUED
    assert _add(vault, **chosen).code == run_queue.ADD_DUPLICATE

    plain, local = run_queue.read(vault).values()
    base = {"PATH": "/usr/bin"}
    env = run_queue.spawn_env(vault, local, base=base)
    assert {name: env.get(name) for name in chosen} == chosen
    assert not set(chosen) & set(run_queue.spawn_env(vault, plain, base=base))


# --- the tick: lose the wait -> queued -> fires -----------------------------------------------------------------


def _events(vault: Path) -> list[dict]:
    rows = []
    for log in sorted((vault / ".scout-logs").glob("schedule-events-*.jsonl")):
        rows += [json.loads(line) for line in log.read_text(encoding="utf-8").splitlines()]
    return rows


def test_the_tick_starts_a_queued_run_and_names_it_as_starting(vault, monkeypatch):
    _add(vault, SCOUT_FORCE_MODE="dreaming-nightly", SCOUT_TRIGGER="schedule", SCOUT_RUN_ID="first-run-0001")
    assert _one(vault, "dreaming").run_id == "first-run-0001"
    monkeypatch.setattr(schedule_tick, "_run_busy", lambda *_a: False)
    monkeypatch.setattr(schedule_tick, "_network_ready", lambda **_k: True)

    class Proc:
        pid = 31337

    with patch("scout.scripts.schedule_tick.subprocess.Popen", return_value=Proc()) as popen:
        schedule_tick._drain_queue(
            vault=vault, log_dir=vault / ".scout-logs", now=NOW, schedule=load_default_schedule(), may_start=True
        )

    (call,) = popen.call_args_list
    env = call.kwargs["env"]
    assert call.args[0] == [str(vault / "run-dreaming.sh")]
    assert env["SCOUT_FORCE_MODE"] == "dreaming-nightly"
    assert env["SCOUT_TRIGGER"] == "schedule"
    assert call.kwargs["start_new_session"] is True
    (fired,) = [e for e in _events(vault) if e["kind"] == "queue.fired"]
    assert fired["payload"]["pid_spawned"] == 31337
    assert fired["payload"]["runner"] == "run-dreaming.sh"
    # Started as the tick starts a slot (#941): an id of its own, kept by the runner, on the event and the
    # `spawn` step; the event also names the run that was queued.
    run_id = fired["payload"]["run_id"]
    assert run_id != "first-run-0001"
    assert (env["SCOUT_RUN_ID"], env["SCOUT_RUN_ID_FRESH"]) == (run_id, "1")
    assert fired["payload"]["queued_run_id"] == "first-run-0001"
    steps = [json.loads(line) for line in (vault / ".scout-logs" / "run-events.jsonl").read_text().splitlines()]
    assert [(s["event"], s["step"], s["run_id"]) for s in steps] == [
        ("start", "spawn", run_id),
        ("end", "spawn", run_id),
    ]
    assert run_queue.read(vault) == {}


def test_a_hand_edited_run_id_is_never_started(vault):
    _add(vault, SCOUT_RUN_ID="first-run-0001")
    path = vault / ".scout-state" / "run-queue.json"
    data = json.loads(path.read_text(encoding="utf-8"))
    for entry in data["entries"].values():
        entry["run_id"] = "../../etc"
    path.write_text(json.dumps(data), encoding="utf-8")
    assert run_queue.read(vault) == {}


def test_a_run_without_a_valid_id_is_queued_without_one(vault):
    _add(vault, SCOUT_RUN_ID="no")
    assert _one(vault, "dreaming").run_id == ""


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
        f'#!/bin/bash\nprintf "%s|%s|%s|%s|%s\\n" "$*" "${{SCOUT_FORCE_MODE:-}}" "${{SCOUT_QUEUED_SINCE:-}}" '
        f'"${{SCOUT_FINISHED_AT:-}}" "${{SCOUT_RUN_ID:-}}" >> "{calls}"\n',
        encoding="utf-8",
    )
    writer.chmod(0o755)
    _add(vault, SCOUT_FORCE_MODE="dreaming-nightly", SCOUT_RUN_ID="first-run-0001")
    monkeypatch.setattr(schedule_tick, "_run_busy", lambda *_a: True)

    # Noticed three days later (the Mac slept): the row still ends at the expiry, not at this tick.
    schedule_tick._drain_queue(
        vault=vault,
        log_dir=vault / ".scout-logs",
        now=NOW + run_queue.QUEUE_TTL + dt.timedelta(days=3),
        schedule=load_default_schedule(),
        may_start=True,
    )

    wait_until(lambda: has_text(calls), timeout=60, message="the ledger writer was never run")
    args, slot, since, finished, run_id = calls.read_text(encoding="utf-8").strip().split("|")
    assert args.split() == [
        "record",
        "dreaming-manual",
        "0",
        str(T0),
        str(vault / ".scout-logs" / "dreaming-x.log"),
        "skipped_lock",
    ]
    assert (slot, since) == ("dreaming-nightly", str(T0))
    assert finished == str(T0 + int(run_queue.QUEUE_TTL.total_seconds()))
    assert run_id == "first-run-0001"  # the row joins the run's own `queued` row
    assert "Queued run not started: it expired" in (vault / ".scout-logs" / "dreaming-x.log").read_text(
        encoding="utf-8"
    )
    (expired,) = _events(vault)
    assert expired["kind"] == "queue.expired" and expired["payload"]["queued_run_id"] == "first-run-0001"
    assert run_queue.read(vault) == {}


def test_a_queued_run_whose_slot_or_trigger_is_gone_is_dropped(vault, monkeypatch):
    _add(vault, runner="scout", mode="old-slot", SCOUT_FORCE_MODE="old-slot", SCOUT_TRIGGER="schedule")
    _add(vault, runner="scout", mode="inbox-triage", SCOUT_FORCE_MODE="inbox-triage", SCOUT_TRIGGER_ID="gone")
    _add(vault, runner="scout", mode="adhoc", SCOUT_FORCE_MODE="adhoc", SCOUT_TRIGGER="manual")  # a person's run
    monkeypatch.setattr(schedule_tick, "_run_busy", lambda *_a: True)
    monkeypatch.setattr(run_queue, "record_row", lambda *_a, **_k: None)

    schedule_tick._drain_queue(
        vault=vault, log_dir=vault / ".scout-logs", now=NOW, schedule=load_default_schedule(), may_start=True
    )

    assert [e.mode for e in run_queue.read(vault).values()] == ["adhoc"]
    dropped = sorted(e["payload"]["mode"] for e in _events(vault) if e["kind"] == "queue.dropped")
    assert dropped == ["inbox-triage", "old-slot"]


def test_a_trigger_still_in_triggers_yaml_keeps_its_queued_run(vault, monkeypatch):
    _add(vault, runner="scout", mode="inbox-triage", SCOUT_FORCE_MODE="inbox-triage", SCOUT_TRIGGER_ID="t1")
    monkeypatch.setattr(schedule_tick, "_trigger_ids", lambda _v: {"t1"})
    assert schedule_tick._queue_wanted(vault, load_default_schedule())(next(iter(run_queue.read(vault).values())))
    monkeypatch.setattr(schedule_tick, "_trigger_ids", lambda _v: None)  # unreadable: can't say it's gone
    assert schedule_tick._queue_wanted(vault, load_default_schedule())(next(iter(run_queue.read(vault).values())))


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

    live = frozenset({slot})
    waiting = schedule_tick._next_attempt(
        [queued], slot, target=target, fired=fired, now=NOW, queued_slots=lambda: live
    )
    assert waiting.attempt is None and "queued" in waiting.why

    # The run the queue started then lost the lock again and expired: offered again, as a lock skip always was.
    # The queued row before it is not a second attempt.
    expired = _row(slot, "scout", int((NOW - dt.timedelta(minutes=15)).timestamp()), outcome="skipped_lock")
    again = schedule_tick._next_attempt([queued, expired], slot, target=target, fired=fired, now=NOW)
    assert again.attempt == 2


def test_a_queued_row_with_no_queue_entry_behind_it_is_a_lost_wait():
    """The tick died between the queue's write and the spawn, the entry was unreadable, or its row never came: the
    slot is offered again as for skipped_lock, not held forever (N1)."""
    slot = "morning-briefing"
    target = NOW - dt.timedelta(hours=1)
    fired = target + dt.timedelta(minutes=1)
    queued = _row(slot, "scout", int((target + dt.timedelta(minutes=31)).timestamp()), outcome="queued")

    got = schedule_tick._next_attempt([queued], slot, target=target, fired=fired, now=NOW)

    assert got.attempt == 2


def test_the_tick_reads_only_live_slot_entries_as_queued(vault):
    _add(vault, runner="scout", mode="morning-briefing", SCOUT_FORCE_MODE="morning-briefing", SCOUT_TRIGGER="schedule")
    _add(vault, runner="scout", mode="inbox-triage", SCOUT_FORCE_MODE="inbox-triage", SCOUT_TRIGGER_ID="t1")

    assert schedule_tick._queued_slots(vault, NOW) == frozenset({"morning-briefing"})
    assert schedule_tick._queued_slots(vault, NOW + run_queue.QUEUE_TTL) == frozenset()


def test_a_run_that_continues_a_dead_one_is_not_queued(vault):
    """The queue would start it from the top, without the run it continues (#1181). The tick offers it again."""
    assert _add(vault, runner="scout", mode="morning-briefing").code != run_queue.ADD_NOT_QUEUED
    other = vault.parent / "Other"
    (other / ".scout-logs").mkdir(parents=True)
    (other / ".scout-state").mkdir()
    got = _add(other, runner="scout", mode="morning-briefing", SCOUT_RESUME_RUN="01DEADRUNAAAAAAAAAAAAAAAA")
    assert got.code == run_queue.ADD_NOT_QUEUED and "continues one that died" in got.message
