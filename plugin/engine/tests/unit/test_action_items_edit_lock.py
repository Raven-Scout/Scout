"""Action-item edits at the same moment: each one lands, or says it didn't (scout.action_items.edit_lock)."""

from __future__ import annotations

import datetime as dt
import fcntl
import os
import subprocess
import sys
import threading
import time
from collections.abc import Callable
from pathlib import Path

import pytest

from scout.action_items import edit_lock as el
from scout.action_items import fit, plan_marks, stale
from scout.action_items.add_comment import add_comment
from scout.action_items.backfill import backfill_prefixes
from scout.action_items.delete_comment import delete_comment
from scout.action_items.dismissed import dismiss
from scout.action_items.edit_comment import edit_comment
from scout.action_items.mark_done import mark_done
from scout.action_items.materialize import materialize
from scout.action_items.snooze import snooze
from scout.action_items.writer import flip_checkbox
from scout.errors import ActionItemError, ActionItemsBusy

DAY = dt.date(2026, 4, 26)
TAGS = [f"T{n}" for n in range(10, 22)]


@pytest.fixture
def daily(fake_data_dir: Path) -> Path:
    path = fake_data_dir / "action-items" / f"action-items-{DAY}.md"
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text("## To Do\n\n" + "".join(f"- [ ] [#{t}] **Task {t}**\n  - alex: note\n" for t in TAGS))
    return path


def test_twelve_processes_at_once_all_land(daily: Path) -> None:
    code = "import sys; from scout.cli import main; sys.stdin.readline(); sys.argv[0] = 'scoutctl'; main()"
    procs = [
        subprocess.Popen(
            [sys.executable, "-c", code, "action-items", "mark-done", "--by-id", tag, str(daily)],
            stdin=subprocess.PIPE,
            stderr=subprocess.PIPE,
        )
        for tag in TAGS
    ]
    for p in procs:  # every process has imported before the first is let go
        assert p.stdin is not None
        p.stdin.write(b"go\n")
        p.stdin.flush()
    results = [(p.communicate()[1], p.returncode) for p in procs]
    assert [code for _err, code in results] == [0] * len(TAGS), results
    assert daily.read_text().count("- [x]") == len(TAGS)


def test_different_edits_from_threads_all_land(daily: Path, fake_data_dir: Path) -> None:
    until = dt.date(2026, 5, 1)
    start = threading.Barrier(len(TAGS))
    errors: list[BaseException] = []

    def work(n: int, tag: str) -> None:
        start.wait()
        try:
            if n % 3 == 0:
                snooze(by_id=tag, until=until, date=DAY, data_dir=fake_data_dir)
            elif n % 3 == 1:
                add_comment(by_id=tag, comment="new", date=DAY, data_dir=fake_data_dir)
            else:
                plan_marks.set_estimate(by_id=tag, minutes=45, date=DAY, data_dir=fake_data_dir)
        except BaseException as e:  # noqa: BLE001
            errors.append(e)

    threads = [threading.Thread(target=work, args=(n, t)) for n, t in enumerate(TAGS)]
    for t in threads:
        t.start()
    for t in threads:
        t.join()
    text = daily.read_text()
    assert errors == []
    assert (text.count("snoozed-until"), text.count("scout: new"), text.count("estimate: 45m")) == (4, 4, 4)


def _hold(folder: Path) -> int:
    fd = os.open(folder, os.O_RDONLY)
    fcntl.flock(fd, fcntl.LOCK_EX)
    return fd


EDITS: dict[str, Callable[[Path, Path], object]] = {
    "mark_done": lambda v, f: mark_done(by_id="T10", date=DAY, data_dir=v),
    "snooze": lambda v, f: snooze(by_id="T10", until=DAY, date=DAY, data_dir=v),
    "add_comment": lambda v, f: add_comment(by_id="T10", comment="x", date=DAY, data_dir=v),
    "edit_comment": lambda v, f: edit_comment(by_id="T10", index=1, new_text="x", date=DAY, data_dir=v),
    "delete_comment": lambda v, f: delete_comment(by_id="T10", index=1, date=DAY, data_dir=v),
    "set_estimate": lambda v, f: plan_marks.set_estimate(by_id="T10", minutes=45, date=DAY, data_dir=v),
    "set_actual": lambda v, f: plan_marks.set_actual(by_id="T10", minutes=45, date=DAY, data_dir=v),
    "clear_plan": lambda v, f: plan_marks.clear_plan(by_id="T10", date=DAY, data_dir=v),
    "backfill": lambda v, f: backfill_prefixes(target=f, data_dir=v),
    "dismiss": lambda v, f: dismiss("https://a.example/1", data_dir=v),
    "fit": lambda v, f: fit.fit(date=DAY, data_dir=v, apply=True),
    "archive_stale": lambda v, f: stale.archive_stale(date=DAY, data_dir=v),
    "flip_checkbox": lambda v, f: flip_checkbox(f, line_number=3, to_done=True),
}


@pytest.mark.parametrize("name", EDITS)
def test_an_edit_that_cant_get_the_lock_says_so_and_writes_nothing(
    name: str, daily: Path, fake_data_dir: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(el, "WAIT_SECONDS", 0.05)
    before = daily.read_bytes()
    fd = _hold(daily.parent)
    try:
        with pytest.raises(ActionItemsBusy, match="nothing was changed, try again"):
            EDITS[name](fake_data_dir, daily)
    finally:
        os.close(fd)
    assert daily.read_bytes() == before
    EDITS[name](fake_data_dir, daily)  # and goes through once it is free


def test_a_waiting_edit_goes_ahead_when_the_lock_is_let_go(daily: Path, fake_data_dir: Path) -> None:
    fd = _hold(daily.parent)
    timer = threading.Timer(0.2, os.close, args=(fd,))
    timer.start()
    began = time.monotonic()
    mark_done(by_id="T10", date=DAY, data_dir=fake_data_dir)
    assert time.monotonic() - began >= 0.15
    assert "- [x] [#T10]" in daily.read_text()


def test_a_running_scheduled_run_doesnt_hold_edits_up(
    daily: Path, fake_data_dir: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The run's session lock is another lock: held, it changes nothing here."""
    monkeypatch.setattr(el, "WAIT_SECONDS", 0.05)
    lock = fake_data_dir / ".scout-logs" / ".scout-session.lock"
    lock.parent.mkdir(parents=True, exist_ok=True)
    lock.write_text(f"{os.getpid()}\n")
    fd = os.open(lock, os.O_RDONLY)
    fcntl.flock(fd, fcntl.LOCK_EX)
    try:
        mark_done(by_id="T10", date=DAY, data_dir=fake_data_dir)
    finally:
        os.close(fd)
    assert "- [x] [#T10]" in daily.read_text()


def test_the_lock_leaves_no_file_and_is_let_go_after_an_error(daily: Path, fake_data_dir: Path) -> None:
    before = sorted(p.name for p in daily.parent.iterdir())
    with pytest.raises(ActionItemError):
        mark_done(by_id="NOPE", date=DAY, data_dir=fake_data_dir)
    assert sorted(p.name for p in daily.parent.iterdir()) == before
    os.close(_hold(daily.parent))  # free again


def test_a_nested_hold_keeps_the_lock_until_the_outer_one_ends(daily: Path) -> None:
    probe = os.open(daily.parent, os.O_RDONLY)
    try:
        with el.edit_lock(daily.parent):
            flip_checkbox(daily, line_number=3, to_done=True)
            with pytest.raises(BlockingIOError):
                fcntl.flock(probe, fcntl.LOCK_EX | fcntl.LOCK_NB)
        fcntl.flock(probe, fcntl.LOCK_EX | fcntl.LOCK_NB)
    finally:
        os.close(probe)


def test_a_file_system_without_flock_still_edits(
    daily: Path, fake_data_dir: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    def refuse(_fd: int, _op: int) -> None:
        raise OSError(el.errno.EOPNOTSUPP, "no flock here")

    monkeypatch.setattr(fcntl, "flock", refuse)
    mark_done(by_id="T10", date=DAY, data_dir=fake_data_dir)
    assert "- [x] [#T10]" in daily.read_text()


def test_a_missing_folder_reports_the_missing_task(fake_data_dir: Path) -> None:
    with pytest.raises(ActionItemError, match="not found"):
        mark_done(by_id="T10", date=DAY, data_dir=fake_data_dir / "nowhere")


DRY_RUNS: dict[str, Callable[[Path, Path], object]] = {
    "backfill": lambda v, f: backfill_prefixes(target=f, data_dir=v, dry_run=True),
    "fit": lambda v, f: fit.fit(date=DAY, data_dir=v, apply=False),
    "archive_stale": lambda v, f: stale.archive_stale(date=DAY, data_dir=v, dry_run=True),
}


@pytest.mark.parametrize("name", DRY_RUNS)
def test_a_dry_run_doesnt_wait_for_the_lock(
    name: str, daily: Path, fake_data_dir: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(el, "WAIT_SECONDS", 0.05)
    fd = _hold(daily.parent)
    try:
        DRY_RUNS[name](fake_data_dir, daily)
    finally:
        os.close(fd)


def test_the_slow_replay_runs_before_the_lock_is_taken(
    daily: Path, fake_data_dir: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    replays: list[bool] = []
    catch_up = stale.ActivityLedger.catch_up

    def spy(self: stale.ActivityLedger, data_dir: Path, before: dt.date) -> None:
        os.close(_hold_now(daily.parent))
        replays.append(True)
        catch_up(self, data_dir, before)

    monkeypatch.setattr(stale.ActivityLedger, "catch_up", spy)
    stale.archive_stale(date=DAY, data_dir=fake_data_dir)
    materialize(data_dir=fake_data_dir, date=DAY + dt.timedelta(days=1))
    assert len(replays) >= 2


def _hold_now(folder: Path) -> int:
    """The lock, or BlockingIOError when someone has it."""
    fd = os.open(folder, os.O_RDONLY)
    fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
    return fd


def test_a_second_materialize_keeps_a_tick_made_since_the_first(daily: Path, fake_data_dir: Path) -> None:
    """Both saw the day's file missing. The one that waits looks again and leaves the file alone."""
    tomorrow = DAY + dt.timedelta(days=1)
    made = daily.with_name(f"action-items-{tomorrow}.md")
    fd = _hold(daily.parent)
    results: list[Path | None] = []
    second = threading.Thread(target=lambda: results.append(materialize(data_dir=fake_data_dir, date=tomorrow)))
    second.start()
    time.sleep(0.3)  # it is past its first look, waiting
    assert not made.exists()
    made.write_text(daily.read_text().replace("- [ ] [#T10]", "- [x] [#T10]"))
    os.close(fd)
    second.join()
    assert results == [None]
    assert "- [x] [#T10]" in made.read_text()


def test_a_folder_it_cant_open_is_a_plain_error(daily: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    def refuse(*_a: object, **_kw: object) -> int:
        raise PermissionError(13, "Permission denied")

    monkeypatch.setattr(el.os, "open", refuse)
    with pytest.raises(ActionItemError, match="permission denied; nothing was changed"), el.edit_lock(daily.parent):
        pass
