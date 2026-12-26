"""A slot whose run died partway: what the tick offers once scout.lost_runs wrote its row (#1181).

All times here are a fake clock. The whole path, with real runners, is tests/integration/test_lost_run_resume.py.
"""

from __future__ import annotations

import contextlib
import dataclasses
import datetime as _dt
import os
from pathlib import Path

import pytest

from scout import lost_runs, run_steps
from scout.schedule import Schedule
from scout.scripts import schedule_tick as st
from tests.unit.test_schedule_tick_killed_runs import (
    FIRED,
    HOUR,
    MIN,
    RUN_A,
    RUN_B,
    RUN_C,
    SEC,
    _ended,
    _slot,
    _spawned,
)

DIED = FIRED + 5 * MIN
LATER = DIED + st.REOFFER_GAP


def _died(at: _dt.datetime = DIED, *, commits: int | None, run: str = RUN_A, resumed: bool = False):
    return dataclasses.replace(_ended(at, "failed", "interrupted", run=run), lost_commits=commits, resumed=resumed)


def _due(rows, *, now=LATER, fired=FIRED, can_resume=True, notes=None):
    events = [e for n, r in enumerate(rows) for e in _spawned(FIRED + n * SEC, run=r.run_id)]
    return st._compute_due_slots(
        Schedule({"b": _slot("b")}),
        {"b": fired},
        now,
        outcomes=lambda: rows,
        run_events=lambda: events,
        busy=lambda: False,
        can_resume=lambda: can_resume,
        notes=notes,
    )


def test_a_run_with_no_commits_is_offered_again_as_a_new_run() -> None:
    (cand,) = _due([_died(commits=0)], can_resume=False)
    assert (cand.attempt, cand.resumes) == (2, None)


def test_a_run_with_commits_is_offered_as_one_that_continues_it() -> None:
    notes: dict[str, str] = {}
    (cand,) = _due([_died(commits=3)], notes=notes)
    assert (cand.attempt, cand.resumes) == (2, RUN_A)
    assert "failed (interrupted)" in notes["b"] and "it continues from its commits" in notes["b"]


def test_the_offer_waits_as_any_other() -> None:
    assert _due([_died(commits=3)], now=LATER - SEC) == []
    assert _due([_died(commits=0)], now=LATER - SEC) == []


def test_commits_are_never_redone_from_the_top() -> None:
    notes: dict[str, str] = {}
    assert _due([_died(commits=3)], can_resume=False, notes=notes) == []
    assert "resuming is off or this vault's runner can't" in notes["b"]
    assert _due([_died(commits=None)], notes=notes) == []
    assert "commits that couldn't be counted" in notes["b"]


def test_a_run_is_resumed_once() -> None:
    dead_again = _died(LATER + 5 * MIN, commits=0, run=RUN_B, resumed=True)
    assert _due([_died(commits=3), dead_again], fired=LATER, now=LATER + HOUR) == []


def test_a_resume_that_never_got_the_lock_is_offered_again_as_a_resume() -> None:
    lost = _ended(LATER + MIN, "skipped_lock", run=RUN_B)
    (cand,) = _due([_died(commits=3), lost], fired=LATER, now=LATER + HOUR)
    assert (cand.attempt, cand.resumes) == (3, RUN_A)


def test_the_cap_is_shared_with_every_other_reoffer() -> None:
    rows = [
        _ended(DIED, "skipped_lock", run=RUN_A),
        _ended(DIED + 11 * MIN, "failed", "auth_race", run=RUN_B),
        _died(DIED + 22 * MIN, commits=0, run=RUN_C),
    ]
    notes: dict[str, str] = {}
    assert _due(rows, fired=DIED + 21 * MIN, now=DIED + HOUR, notes=notes) == []
    assert f"offered again {st.REOFFER_MAX} times" in notes["b"]


def test_past_its_missed_window_a_run_is_not_resumed() -> None:
    assert _due([_died(commits=3)], now=FIRED + 7 * HOUR) == []


def test_the_runner_is_told_which_run_it_continues(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    runner = tmp_path / "run-x.sh"
    runner.write_text('#!/bin/bash\necho "${SCOUT_RESUME_RUN-unset}" > "$SCOUT_DATA_DIR/said"\n', encoding="utf-8")
    runner.chmod(0o755)
    monkeypatch.setattr("scout.schedule.check_runner", lambda *_a, **_k: runner)
    # One the tick itself was started with is not passed on.
    monkeypatch.setenv(lost_runs.RESUME_ENV, RUN_C)
    for resumes, said in ((RUN_A, RUN_A), (None, "unset")):
        pid = st._spawn_runner(tmp_path, "b", dataclasses.replace(_slot("b"), runner="run-x.sh"), resumes=resumes)
        with contextlib.suppress(ChildProcessError):  # the Popen that started it reaped it already
            os.waitpid(pid, 0)
        assert (tmp_path / "said").read_text(encoding="utf-8").strip() == said


def test_a_failure_to_settle_is_an_event_and_the_tick_goes_on(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    said: list[tuple[str, dict]] = []
    monkeypatch.setattr(st, "_emit_event", lambda _d, *, kind, source, payload: said.append((kind, payload)))
    monkeypatch.setattr(st, "_in_a_run", lambda: False)
    monkeypatch.setattr(lost_runs, "settle", lambda _v: [RUN_A])
    st._settle_lost_runs(vault=tmp_path, log_dir=tmp_path)

    def broken(_v: Path) -> list[str]:
        raise OSError("disk")

    monkeypatch.setattr(lost_runs, "settle", broken)
    st._settle_lost_runs(vault=tmp_path, log_dir=tmp_path)
    monkeypatch.setattr(st, "_in_a_run", lambda: True)
    st._settle_lost_runs(vault=tmp_path, log_dir=tmp_path)
    assert said == [("run.interrupted", {"run_id": RUN_A}), ("run.settle_failed", {"error": "OSError: disk"})]
    assert not (tmp_path / ".scout-logs" / run_steps.FILENAME).exists()
