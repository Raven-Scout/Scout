"""A fire whose run left no ledger row: offered again when its runner was killed while it waited (#919).

The tick records a fire when it spawns the runner; the run ledger's row, written when the run ends, is the fire's
second phase. A runner killed (or a Mac that went down) before run-outcome.sh ran leaves no row at all. The
runner's own step events (run-events.jsonl, #941) say how far it got: one killed inside one of the waits every
runner takes first (the lock, the redundant-run wait, the lease), and whose process is gone, spent nothing, so its
slot is offered again like one whose run lost its lock wait. Every other fire with no row is left as it was: the
session may have run.

All times here are a fake clock: nothing reads the wall clock or a real vault.
"""

from __future__ import annotations

import dataclasses
import datetime as _dt
import json
import os
import re
import subprocess
import sys
from pathlib import Path

import pytest

from scout.health import OutcomeRow
from scout.schedule import RUNNERS, Schedule, load_default_schedule
from scout.scripts import schedule_tick as st
from scout.scripts.schedule_tick import SlotCandidate

TARGET = _dt.datetime(2026, 5, 28, 8, 30, tzinfo=_dt.UTC)  # a Thursday
FIRED = TARGET + _dt.timedelta(minutes=2)
MORNING = {"fires_at_local": "08:30", "missed_window_hours": 6, "cooldown_minutes": 600}
SEC = _dt.timedelta(seconds=1)
MIN = _dt.timedelta(minutes=1)
HOUR = _dt.timedelta(hours=1)
RUN_A, RUN_B, RUN_C = "01KILLEDRUNAAAAAAAAAAAAAAA", "01KILLEDRUNBBBBBBBBBBBBBBB", "01KILLEDRUNCCCCCCCCCCCCCCC"


@pytest.fixture(autouse=True)
def _clear_schedule_cache() -> None:
    st._SCHEDULE_CACHE = None


@pytest.fixture
def alive(monkeypatch: pytest.MonkeyPatch) -> set[int]:
    """The pids still alive: none unless a test adds one."""
    live: set[int] = set()
    monkeypatch.setattr(st, "_pid_alive", lambda pid: pid in live)
    return live


def _slot(key: str):
    template = next(iter(load_default_schedule().values()))
    return dataclasses.replace(template, key=key, weekdays=("Mon", "Tue", "Wed", "Thu", "Fri", "Sat", "Sun"), **MORNING)


def _ended(at: _dt.datetime, outcome: str, failure_class: str = "", *, run: str | None = RUN_A) -> OutcomeRow:
    return OutcomeRow(
        slot="b",
        mode="b",
        started_at=at - MIN,
        finished_at=at,
        exit_code=1 if outcome == "failed" else 0,
        failure_class=failure_class,
        outcome=outcome,
        log=None,
        commits_in_window=None,
        newest_commit=None,
        run_id=run,
    )


def _ev(at: _dt.datetime, step: str, event: str = "start", *, run: str = RUN_A, pid: int = 4242, **extra) -> dict:
    """A run-events.jsonl row as the runner (or, for ``spawn``, the tick) writes it."""
    ts = at.astimezone(_dt.UTC).strftime("%Y-%m-%dT%H:%M:%S.000Z")
    return {"ts": ts, "event": event, "step": step, "run_id": run, "pid": pid, **extra}


def _spawned(at: _dt.datetime, *, run: str = RUN_A, slot: str = "b") -> list[dict]:
    return [
        _ev(at, "spawn", run=run, pid=99, mode=slot),
        _ev(at, "spawn", "end", run=run, pid=99, mode=slot, status="ok", duration_ms=3),
    ]


def _stuck(at: _dt.datetime, *steps: str, run: str = RUN_A, pid: int = 4242) -> list[dict]:
    """A run that began, finished each of ``steps`` but the last, and stopped inside that one."""
    rows = [_ev(at + SEC, "run", run=run, pid=pid)]
    for n, name in enumerate(steps, start=2):
        rows.append(_ev(at + n * SEC, name, run=run, pid=pid))
        if n < len(steps) + 1:
            rows.append(_ev(at + n * SEC, name, "end", run=run, pid=pid, status="ok"))
    return rows


def _due(
    events: list[dict],
    rows: list[OutcomeRow] | None = None,
    *,
    now: _dt.datetime,
    fired: _dt.datetime = FIRED,
    busy: bool = False,
    reads: list[str] | None = None,
    notes: dict[str, str] | None = None,
) -> list[SlotCandidate]:
    def run_events() -> list[dict]:
        if reads is not None:
            reads.append("events")
        return events

    def is_busy() -> bool:
        if reads is not None:
            reads.append("busy")
        return busy

    return st._compute_due_slots(
        Schedule({"b": _slot("b")}),
        {"b": fired},
        now,
        outcomes=lambda: rows or [],
        run_events=run_events,
        busy=is_busy,
        notes=notes,
    )


# ----- offered again ---------------------------------------------------------


@pytest.mark.parametrize("steps", [(), ("lock",), ("lock", "redundant_wait"), ("lock", "redundant_wait", "lease")])
def test_a_run_killed_while_it_waited_is_offered_again(alive: set[int], steps: tuple[str, ...]) -> None:
    events = _spawned(FIRED) + _stuck(FIRED, *steps)
    stopped_at = FIRED + (len(steps) + 1) * SEC
    assert _due(events, now=stopped_at + st.REOFFER_GAP - SEC) == []
    candidates = _due(events, now=stopped_at + st.REOFFER_GAP)
    assert [(c.slot_key, c.target, c.attempt) for c in candidates] == [("b", TARGET, 2)]


def test_the_gap_runs_from_the_fire_when_the_run_stopped_before_it_was_recorded(alive: set[int]) -> None:
    # The index holds the fire a moment after the spawn: the runner's first event can come before it.
    events = _spawned(FIRED - SEC) + [_ev(FIRED - SEC, "run")]
    assert _due(events, now=FIRED + st.REOFFER_GAP - SEC) == []
    assert [c.attempt for c in _due(events, now=FIRED + st.REOFFER_GAP)] == [2]


def test_a_killed_run_after_one_that_ended_with_a_row_is_counted_with_it(alive: set[int]) -> None:
    refired = FIRED + 20 * MIN
    first = _ended(FIRED + 3 * MIN, "skipped_lock")
    events = _spawned(FIRED) + _stuck(FIRED, "lock") + _spawned(refired, run=RUN_B) + _stuck(refired, "lock", run=RUN_B)
    assert [c.attempt for c in _due(events, [first], now=refired + HOUR, fired=refired)] == [3]
    # The first run happened: the second, killed, is no reason to run the slot a third time.
    ran = dataclasses.replace(first, outcome="ok", failure_class="ok")
    assert _due(events, [ran], now=refired + HOUR, fired=refired) == []


# ----- never offered again: a session may have run ---------------------------


@pytest.mark.parametrize(
    "tail",
    [
        [("session", "start")],  # killed during its session
        [("session", "start"), ("session", "end"), ("integrity_verify", "start")],
        [("outcome", "start")],  # killed while writing its row
        [("queue", "start")],  # lost its lock wait: the run queue starts it again
        [("lock", "end")],  # ended a step and wrote nothing after: not killed inside one
        [("run", "end")],  # the whole run ended
        [("some_new_step", "start")],  # a step this engine does not know
        # Past its waits: a few seconds before its session, where a kill is unlikely and a full disk that lost
        # every later event (a completed run) is not.
        [("lock", "end"), ("lease", "start"), ("lease", "end"), ("budget_check", "start")],
        [("lock", "end"), ("integrity_snapshot", "start")],
    ],
)
def test_a_run_that_reached_its_session_or_did_not_stop_inside_a_wait_is_not_offered_again(
    alive: set[int], tail: list[tuple[str, str]]
) -> None:
    events = _spawned(FIRED) + _stuck(FIRED, "lock")
    events += [_ev(FIRED + (n + 5) * SEC, step, event) for n, (step, event) in enumerate(tail)]
    assert _due(events, now=FIRED + HOUR) == []


def test_a_run_whose_runner_is_still_alive_is_not_offered_again(alive: set[int]) -> None:
    """A run waiting for the lock writes nothing for up to half an hour. While its process lives (or its pid was
    reused since: the same answer) it is not offered again."""
    alive.add(4242)
    assert _due(_spawned(FIRED) + _stuck(FIRED, "lock"), now=FIRED + HOUR) == []
    # Any process that wrote one of the run's events counts.
    events = _spawned(FIRED) + _stuck(FIRED, "lock", pid=4243) + [_ev(FIRED + 9 * SEC, "lock", pid=4242)]
    assert _due(events, now=FIRED + HOUR) == []


def test_a_runner_that_writes_no_events_is_not_offered_again(alive: set[int]) -> None:
    """A runner rendered before run events (#941) writes none: nothing says how far it got."""
    assert _due(_spawned(FIRED), now=FIRED + HOUR) == []
    assert _due([], now=FIRED + HOUR) == []


@pytest.mark.parametrize("bad", [{"pid": "4242"}, {"pid": True}, {"event": "progress"}, {"ts": "not a time"}])
def test_an_event_that_cannot_be_read_leaves_the_fire_as_it_is(alive: set[int], bad: dict) -> None:
    events = _spawned(FIRED) + _stuck(FIRED, "lock")
    events[-1] = {**events[-1], **bad}
    assert _due(events, now=FIRED + HOUR) == []


def test_the_fire_in_the_index_must_be_the_latest_spawn(alive: set[int]) -> None:
    """The index also takes session-tokens rows: a later one there means a session ran under the slot's name."""
    events = _spawned(FIRED) + _stuck(FIRED, "lock")
    assert _due(events, now=FIRED + HOUR, fired=FIRED + 20 * MIN) == []
    # Spawns of another slot, before the target, or with no usable id or time are not this slot's fires.
    other = [
        *_spawned(FIRED, run=RUN_B, slot="other"),
        *_spawned(TARGET - HOUR, run=RUN_C),
        _ev(FIRED, "spawn", run="bad id", mode="b"),
        {**_ev(FIRED, "spawn", mode="b", run=RUN_C), "ts": None},
    ]
    assert [c.attempt for c in _due(other + events, now=FIRED + HOUR)] == [2]
    assert _due(other, now=FIRED + HOUR) == []


def test_runs_killed_again_and_again_are_offered_again_twice_at_most(alive: set[int]) -> None:
    events: list[dict] = []
    for run, at, attempts in ((RUN_A, FIRED, [2]), (RUN_B, FIRED + 20 * MIN, [3]), (RUN_C, FIRED + 40 * MIN, [])):
        events += _spawned(at, run=run) + _stuck(at, "lock", run=run)
        assert [c.attempt for c in _due(events, now=at + 15 * MIN, fired=at)] == attempts, run
    assert st.REOFFER_MAX == 2


def test_a_killed_run_counts_toward_the_cap_when_the_runs_after_it_end_with_rows(alive: set[int]) -> None:
    """Review of #1075: the ledger's rows alone don't see a killed run. Killed, then skipped_lock twice, used to
    start a fourth run (attempts 2, 2, 3); every spawn since the target counts, so the third run is the last."""
    second, third = FIRED + 20 * MIN, FIRED + 40 * MIN
    events = _spawned(FIRED) + _stuck(FIRED, "lock")
    assert [c.attempt for c in _due(events, now=FIRED + 15 * MIN)] == [2]
    events += _spawned(second, run=RUN_B)
    rows = [_ended(second + MIN, "skipped_lock", run=RUN_B)]
    assert [c.attempt for c in _due(events, rows, now=second + 15 * MIN, fired=second)] == [3]
    events += _spawned(third, run=RUN_C)
    rows.append(_ended(third + MIN, "skipped_lock", run=RUN_C))
    notes: dict[str, str] = {}
    assert _due(events, rows, now=third + 15 * MIN, fired=third, notes=notes) == []
    assert notes["b"].endswith("offered again 2 times for this target already")
    # Busy or not: counting reads the spawns, and a run going only adds one.
    assert _due(events, rows, now=third + 15 * MIN, fired=third, busy=True) == []


def test_a_row_with_no_run_id_may_be_any_spawns(alive: set[int]) -> None:
    """An older run-outcome.sh writes no run id: its row stands for one of the spawns, not one more run."""
    second = FIRED + 20 * MIN
    events = _spawned(FIRED) + _spawned(second, run=RUN_B)
    rows = [_ended(FIRED + MIN, "skipped_lock", run=None), _ended(second + MIN, "skipped_lock", run=None)]
    assert [c.attempt for c in _due(events, rows, now=second + 15 * MIN, fired=second)] == [3]
    # Without run events the rows count alone, as before.
    assert [c.attempt for c in _due([], rows[:1], now=FIRED + 15 * MIN)] == [2]


def test_a_queued_run_started_again_is_one_run(alive: set[int]) -> None:
    """The run queue starts a run that lost its lock wait under a new id (#936): its `queued` row and the run
    after it are one attempt, as the rows alone said."""
    again = FIRED + 30 * MIN
    events = _spawned(FIRED) + _spawned(again, run=RUN_B)
    rows = [_ended(FIRED + MIN, "queued"), _ended(again + MIN, "skipped_lock", run=RUN_B)]
    assert [c.attempt for c in _due(events, rows, now=again + 15 * MIN)] == [2]


def test_a_queued_run_started_again_is_left_alone_until_it_ends(alive: set[int]) -> None:
    """While the run the queue started works, or after it was killed in its session, its slot is not offered again:
    the `queued` row is no lost wait any more. Killed while it waited for the lock, it is one."""
    again = FIRED + 35 * MIN
    rows = [_ended(FIRED + 30 * MIN, "queued")]
    waited = _spawned(FIRED) + _stuck(FIRED, "lock") + _spawned(again, run=RUN_B)
    worked = waited + _stuck(again, "lock", "session", run=RUN_B)
    notes: dict[str, str] = {}
    assert _due(worked, rows, now=again + 10 * MIN, busy=True, notes=notes) == []
    assert notes["b"].endswith("the run queue started its run again; that run has not ended yet")
    assert _due(worked, rows, now=again + HOUR) == []
    stuck = waited + _stuck(again, "lock", run=RUN_B)
    assert _due(stuck, rows, now=again + 5 * MIN) == []
    assert [c.attempt for c in _due(stuck, rows, now=again + 15 * MIN)] == [3]


def test_a_fire_the_index_never_recorded_is_not_offered_again(alive: set[int]) -> None:
    """The tick spawned a re-offer and then failed to record it (``_record_fire`` raised): the index still holds
    the fire before. The latest spawn is not that fire, so the slot is left as it is however its run went, and a
    row that run writes counts it with the rest."""
    second = FIRED + 20 * MIN
    events = _spawned(FIRED) + _stuck(FIRED, "lock") + _spawned(second, run=RUN_B)
    for later in (second + 15 * MIN, second + HOUR):
        assert _due(events, now=later) == []
        assert _due(events + _stuck(second, "lock", run=RUN_B), now=later) == []
    rows = [_ended(second + MIN, "skipped_lock", run=RUN_B)]
    assert [c.attempt for c in _due(events, rows, now=second + 15 * MIN)] == [3]


def test_a_run_a_signal_killed_while_it_waited_is_offered_again(alive: set[int]) -> None:
    """A logout or a launchd bootout TERMs the runner: its EXIT trap ends the `run` step with 128 + the signal."""
    stopped = _spawned(FIRED) + _stuck(FIRED, "lock")
    end = _ev(FIRED + 9 * SEC, "run", "end", status="failed", exit_code=143, duration_ms=8000)
    assert [c.attempt for c in _due(stopped + [end], now=FIRED + HOUR)] == [2]


@pytest.mark.parametrize(
    ("before", "end"),
    [
        ([], {"status": "failed", "exit_code": 1}),  # it gave up by itself
        ([], {"status": "failed", "exit_code": 128}),
        ([], {"status": "failed", "exit_code": "143"}),
        ([], {"status": "failed", "exit_code": True}),
        ([], {"status": "failed"}),
        ([], {"status": "skipped_lock", "exit_code": 143}),  # a skip it recorded
        ([("lock", "end")], {"status": "failed", "exit_code": 143}),  # not inside a wait
        ([("lock", "end"), ("budget_check", "start")], {"status": "failed", "exit_code": 143}),
    ],
)
def test_a_run_that_ended_otherwise_is_not_offered_again(
    alive: set[int], before: list[tuple[str, str]], end: dict
) -> None:
    events = _spawned(FIRED) + _stuck(FIRED, "lock")
    events += [_ev(FIRED + (n + 5) * SEC, step, event) for n, (step, event) in enumerate(before)]
    events.append(_ev(FIRED + 9 * SEC, "run", "end", **end))
    assert _due(events, now=FIRED + HOUR) == []
    # A run killed right after it began has no wait the signal stopped.
    begun = _spawned(FIRED) + [_ev(FIRED, "run"), _ev(FIRED + SEC, "run", "end", status="failed", exit_code=143)]
    assert _due(begun, now=FIRED + HOUR) == []


def test_an_earlier_fire_with_no_row_that_may_have_run_ends_the_offers(alive: set[int]) -> None:
    """The scheduled run reached its session and left no row (it may still be finishing, or died after it). A Run
    now killed while it waited for that run's lock is no reason to start the slot a third time."""
    run_now = FIRED + 30 * MIN
    events = _spawned(FIRED) + _stuck(FIRED, "lock", "session")
    events += _spawned(run_now, run=RUN_B) + _stuck(run_now, "lock", run=RUN_B)
    assert _due(events, now=run_now + HOUR, fired=run_now) == []


def test_a_latest_spawn_that_has_a_row_is_not_a_killed_run(alive: set[int]) -> None:
    # The tick asks only when the latest fire has no row; asked anyway, the row wins.
    events = _spawned(FIRED) + _stuck(FIRED, "lock")
    killed = st._killed_before_session(events, slot_key="b", target=TARGET, fired=FIRED, row_ids={RUN_A})
    assert killed is None
    assert st._killed_before_session(events, slot_key="b", target=TARGET, fired=FIRED, row_ids=set()) == st.Killed(
        step="lock", at=FIRED + 2 * SEC
    )


def test_a_row_with_no_run_id_is_not_matched_to_its_spawn(alive: set[int]) -> None:
    """An older run-outcome.sh writes no run id. Its spawn then has no row to the tick, and must show it was
    killed before a session: one that ran never is."""
    refired = FIRED + 20 * MIN
    first = _ended(FIRED + 3 * MIN, "skipped_lock", run=None)
    events = _spawned(FIRED) + _stuck(FIRED, "lock", "session")
    events += _spawned(refired, run=RUN_B) + _stuck(refired, "lock", run=RUN_B)
    assert _due(events, [first], now=refired + HOUR, fired=refired) == []


def test_a_killed_run_past_the_missed_window_is_not_offered_again(alive: set[int]) -> None:
    events = _spawned(FIRED) + _stuck(FIRED, "lock")
    assert _due(events, now=TARGET + 6 * HOUR + MIN) == []


# ----- what the tick reads ---------------------------------------------------


def test_run_events_are_read_only_while_no_run_is_going(alive: set[int]) -> None:
    events = _spawned(FIRED) + _stuck(FIRED, "lock")
    reads: list[str] = []
    assert _due(events, now=FIRED + HOUR, busy=True, reads=reads) == []
    assert reads == ["busy"]
    reads.clear()
    assert [c.attempt for c in _due(events, now=FIRED + HOUR, reads=reads)] == [2]
    assert reads == ["busy", "events"]
    # Without the readers a fire with no row is still running, as before.
    assert st._compute_due_slots(Schedule({"b": _slot("b")}), {"b": FIRED}, FIRED + HOUR, outcomes=list) == []


def test_run_events_are_read_once_for_all_the_slots_of_a_tick(alive: set[int]) -> None:
    reads: list[str] = []
    events = _spawned(FIRED, slot="a") + _stuck(FIRED, "lock")
    events += _spawned(FIRED, run=RUN_B, slot="b") + _stuck(FIRED, "lock", run=RUN_B)

    def run_events() -> list[dict]:
        reads.append("events")
        return events

    def busy() -> bool:
        reads.append("busy")
        return False

    sched = Schedule({key: _slot(key) for key in ("a", "b")})
    candidates = st._compute_due_slots(
        sched, {"a": FIRED, "b": FIRED}, FIRED + HOUR, outcomes=list, run_events=run_events, busy=busy
    )
    assert [(c.slot_key, c.attempt) for c in candidates] == [("a", 2), ("b", 2)]
    assert reads == ["busy", "events"]


def test_explain_notes_say_where_a_killed_run_stopped(alive: set[int]) -> None:
    events = _spawned(FIRED) + _stuck(FIRED, "lock", "lease")
    notes: dict[str, str] = {}
    assert _due(events, now=FIRED + 5 * MIN, notes=notes) == []
    assert notes["b"] == (
        "fired at 08:32 for its 08:30 run: its run stopped in its lease step at 08:32, before a session, "
        "and left no row; offered again from 08:42"
    )
    assert [c.attempt for c in _due(events, now=FIRED + HOUR, notes=notes)] == [2]
    assert notes["b"] == "offered again: its run stopped in its lease step at 08:32, before a session, and left no row"
    alive.add(4242)
    assert _due(events, now=FIRED + HOUR, notes=notes) == []
    assert notes["b"] == "fired at 08:32 for its 08:30 run: fired at 08:32; its run has not ended yet"


def test_waiting_steps_are_the_steps_every_runner_takes_first() -> None:
    """WAITING_STEPS are the steps every runner takes first, after its `run` begins and long before its session,
    and never again. One taken later would run a slot twice."""
    templates = Path(__file__).resolve().parents[3] / "templates"
    for runner in RUNNERS:
        text = (templates / f"{runner}.tmpl").read_text()
        steps = re.findall(r"scout_step ([a-z_]+)", text)
        assert text.index("scout_run_begin") < text.index("scout_step lock"), runner
        assert steps[:3] == ["lock", "redundant_wait", "lease"], runner
        assert "session" in steps[3:] and not set(steps[3:]) & st.WAITING_STEPS, runner
    assert {"run", "lock", "redundant_wait", "lease"} == st.WAITING_STEPS
    assert st.SPAWN_STEP not in st.WAITING_STEPS


@pytest.mark.parametrize("written", [True, False])
def test_a_runner_that_must_be_recorded_starts_only_once_its_spawn_is_written(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, written: bool
) -> None:
    from scout import run_steps

    started: list[list[str]] = []

    class Proc:
        pid = 4242

    def popen(cmd: list[str], **_kw: object) -> Proc:
        started.append(cmd)
        return Proc()

    monkeypatch.setattr(st.subprocess, "Popen", popen)
    monkeypatch.setattr(run_steps, "record", lambda _vault, _row: written)
    slot = _slot("b")
    # Any other start goes ahead with its event lost, as before.
    assert st._spawn_runner(tmp_path, "b", slot, run_id=RUN_A) == 4242
    if written:
        assert st._spawn_runner(tmp_path, "b", slot, run_id=RUN_B, recorded_spawn=True) == 4242
        assert len(started) == 2
    else:
        with pytest.raises(st.UnrecordedSpawn, match=r"slot b: its spawn could not be written"):
            st._spawn_runner(tmp_path, "b", slot, run_id=RUN_B, recorded_spawn=True)
        assert len(started) == 1


def test_a_step_says_whether_its_start_was_written(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    from scout import run_steps

    monkeypatch.setattr(run_steps, "_reported", True)  # the error log is another test's
    with run_steps.step(tmp_path, "work") as recorded:
        assert recorded is True
    (tmp_path / ".scout-logs" / "run-events.jsonl").unlink()
    (tmp_path / ".scout-logs" / "run-events.jsonl").mkdir()  # a folder at its name: it can't be written
    with run_steps.step(tmp_path, "work") as recorded:
        assert recorded is False


def test_pid_alive(monkeypatch: pytest.MonkeyPatch) -> None:
    assert st._pid_alive(os.getpid())
    assert st._pid_alive(0) and st._pid_alive(1)  # never a run's: left alone
    proc = subprocess.Popen([sys.executable, "-c", "pass"])
    proc.wait()
    assert not st._pid_alive(proc.pid)

    def refused(_pid: int, _sig: int) -> None:
        raise PermissionError

    monkeypatch.setattr(st.os, "kill", refused)
    assert st._pid_alive(proc.pid)  # another user's process has the pid


def test_read_run_events(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]) -> None:
    from scout import run_steps

    (tmp_path / ".scout-logs").mkdir()
    (tmp_path / ".scout-logs" / "run-events.jsonl").write_text(json.dumps(_ev(FIRED, "lock")) + "\n")
    assert [r["step"] for r in st._read_run_events(tmp_path)] == ["lock"]

    def boom(_vault: Path) -> list[dict]:
        raise RuntimeError(f"cannot read {tmp_path}")

    monkeypatch.setattr(run_steps, "read", boom)
    assert st._read_run_events(tmp_path) == []
    err = capsys.readouterr().err
    assert "run events not read: RuntimeError" in err and str(tmp_path) not in err


def test_once_asks_once() -> None:
    asked: list[int] = []
    once = st._once(lambda: not asked.append(1))
    assert once() and once() and asked == [1]


def test_a_ledger_row_carries_its_run_id(tmp_path: Path) -> None:
    logs = tmp_path / ".scout-logs"
    logs.mkdir()
    row = {"slot": "b", "started_at": 1780000000, "finished_at": 1780000060, "exit_code": 0}
    lines = [{**row, "run_id": RUN_A}, {**row, "run_id": "no spaces allowed"}, row]
    (logs / "run-outcomes.jsonl").write_text("".join(json.dumps(r) + "\n" for r in lines))
    assert [r.run_id for r in st._run_outcomes(tmp_path)] == [RUN_A, None, None]
