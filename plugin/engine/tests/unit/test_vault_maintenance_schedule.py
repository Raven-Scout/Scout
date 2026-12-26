"""The weekly run of ``scoutctl vault maintenance``: when the schedule tick starts it, what it records (#923).

Every repository here is made in a temp directory, with git's own auto-maintenance off. No test starts a real
detached process: the tick's spawn is a stand-in, and the command is run in this process.
"""

from __future__ import annotations

import contextlib
import errno
import fcntl
import json
import os
import subprocess
import time
from collections.abc import Iterator
from datetime import datetime, timedelta
from pathlib import Path
from typing import Any
from zoneinfo import ZoneInfo

import pytest
import yaml
from typer.testing import CliRunner

from scout import safe_write
from scout import vault_maintenance as vm
from scout.cli import app
from scout.scripts import schedule_tick

runner = CliRunner()

HOUR = 3600
DAY = 24 * HOUR
NOW = 1_800_000_000.0
NO_AUTO = ("-c", "maintenance.auto=false", "-c", "gc.auto=0")


def _git(repo: Path, *args: str) -> str:
    done = subprocess.run(["git", *NO_AUTO, "-C", str(repo), *args], check=True, capture_output=True, text=True)
    return done.stdout


@pytest.fixture
def vault(tmp_path: Path) -> Path:
    v = tmp_path / "vault"
    v.mkdir()
    _git(v, "init", "-q", "-b", "main")
    _git(v, "config", "user.email", "alex@example.com")
    _git(v, "config", "user.name", "Alex")
    _git(v, "config", "maintenance.auto", "false")
    (v / "note.md").write_text("one\n", encoding="utf-8")
    _git(v, "add", "note.md")
    _git(v, "commit", "-q", "-m", "first")
    return v


def _config(vault: Path, text: str) -> None:
    (vault / "scout-config.yaml").write_text(text, encoding="utf-8")


def _record(vault: Path, **fields: object) -> None:
    path = vault / vm.STATE_REL
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps({"schema_version": 1, **fields}), encoding="utf-8")


def _iso(ts: float) -> str:
    return datetime.fromtimestamp(ts, ZoneInfo("UTC")).isoformat(timespec="seconds")


def _hold_session_lock(vault: Path) -> None:
    lock = vault / ".scout-logs" / ".scout-session.lock"
    lock.parent.mkdir(parents=True, exist_ok=True)
    lock.write_text(str(os.getpid()), encoding="utf-8")


def _events(vault: Path) -> list[dict]:
    rows: list[dict] = []
    for log in sorted((vault / ".scout-logs").glob("schedule-events-*.jsonl")):
        rows.extend(json.loads(line) for line in log.read_text(encoding="utf-8").splitlines() if line.strip())
    return rows


def _failing_gc(monkeypatch: pytest.MonkeyPatch, stderr: str, code: int = 128) -> None:
    real = vm._git

    def failing(vault_: Path, *args: str, timeout: float = 60) -> subprocess.CompletedProcess[str]:
        if "gc" in args:
            return subprocess.CompletedProcess(["git", *args], code, "", stderr)
        return real(vault_, *args, timeout=timeout)

    monkeypatch.setattr(vm, "_git", failing)


# ----- when it is due -------------------------------------------------------------------


def test_a_vault_that_was_never_maintained_is_due(vault: Path) -> None:
    assert vm.due(vault, now=NOW)


def test_a_folder_with_no_repository_is_never_due(tmp_path: Path) -> None:
    assert not vm.due(tmp_path, now=NOW)


def test_it_is_due_again_a_week_after_the_last_good_run(vault: Path) -> None:
    _record(vault, last_started=_iso(NOW), last_finished=_iso(NOW + 60), last_ok=_iso(NOW + 60), outcome="ok")
    assert not vm.due(vault, now=NOW + 6 * DAY)
    assert vm.due(vault, now=NOW + 60 + 7 * DAY)


def test_the_interval_comes_from_the_config(vault: Path) -> None:
    _record(vault, last_started=_iso(NOW), last_finished=_iso(NOW), last_ok=_iso(NOW), outcome="ok")
    _config(vault, "vault_maintenance:\n  interval_days: 2\n")
    assert not vm.due(vault, now=NOW + DAY)
    assert vm.due(vault, now=NOW + 2 * DAY)


def test_switched_off_in_the_config_it_is_never_due(vault: Path) -> None:
    _config(vault, "vault_maintenance:\n  enabled: false\n")
    assert not vm.due(vault, now=NOW)
    assert vm.settings(vault) == vm.Settings(enabled=False, interval_days=7)


@pytest.mark.parametrize(
    "block", ["interval_days: 0", "interval_days: 400", "interval_days: weekly", "interval_days: true"]
)
def test_an_interval_that_makes_no_sense_falls_back_to_the_default_and_is_named(vault: Path, block: str) -> None:
    _config(vault, f"vault_maintenance:\n  {block}\n")
    found = vm.settings(vault)
    assert (found.enabled, found.interval_days) == (True, 7)
    assert found.problem and "interval_days" in found.problem and "7 days" in found.problem
    assert block.split(": ")[1] not in found.problem.replace("7 days", "")  # the value itself is not repeated
    assert any("vault_maintenance" in w and found.problem in w for w in vm.doctor_warnings(vault))
    assert vm.due(vault, now=NOW)


@pytest.mark.parametrize("value", ['"false"', "0", "sometimes", "'off'", "[false]", "null"])
def test_a_mistyped_off_switch_means_off_and_is_named(vault: Path, value: str) -> None:
    """Someone who wrote ``enabled:`` and got the value wrong was far more likely switching it off than on."""
    _config(vault, f"vault_maintenance:\n  enabled: {value}\n  interval_days: 3\n")
    found = vm.settings(vault)
    assert (found.enabled, found.interval_days) == (False, 3)
    assert found.problem and "enabled must be true or false" in found.problem and "off" in found.problem
    assert value.strip("\"'[]") not in found.problem.replace("true or false", "").replace("off", "")
    assert not vm.due(vault, now=NOW)
    assert any("vault_maintenance" in w and found.problem in w for w in vm.doctor_warnings(vault))


def test_both_settings_wrong_are_both_named(vault: Path) -> None:
    _config(vault, "vault_maintenance:\n  enabled: nope\n  interval_days: 0\n")
    found = vm.settings(vault)
    assert (found.enabled, found.interval_days) == (False, 7)
    assert found.problem and "enabled" in found.problem and "interval_days" in found.problem


@pytest.mark.parametrize(
    ("block", "on"), [("false", False), ("off", False), ("0", False), ("weekly", False), ("true", True)]
)
def test_a_block_that_is_not_a_mapping_is_named_and_only_a_plain_true_leaves_it_on(
    vault: Path, block: str, on: bool
) -> None:
    _config(vault, f"vault_maintenance: {block}\n")
    found = vm.settings(vault)
    assert (found.enabled, found.interval_days) == (on, 7)
    assert found.problem and "enabled" in found.problem and "interval_days" in found.problem
    assert ("off" in found.problem) is not on
    assert vm.due(vault, now=NOW) is on
    assert any(found.problem in w for w in vm.doctor_warnings(vault))


def test_a_config_that_does_not_load_means_the_defaults_and_no_noise_on_every_tick(
    vault: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    _config(vault, "vault_maintenance: {enabled: [\n")
    assert vm.settings(vault) == vm.Settings()
    assert vm.due(vault, now=NOW)
    assert capsys.readouterr().err == ""  # the doctor reports a config that does not load; the tick stays quiet


def test_the_packaged_defaults_are_the_codes_defaults() -> None:
    from importlib.resources import files

    shipped = yaml.safe_load((files("scout") / "defaults" / "scout-config.yaml").read_text(encoding="utf-8"))
    assert shipped["vault_maintenance"] == {"enabled": True, "interval_days": vm.DEFAULT_INTERVAL_DAYS}
    assert vm.Settings() == vm.Settings(enabled=True, interval_days=7)


def test_it_never_starts_while_a_run_holds_the_vaults_lock(vault: Path) -> None:
    _hold_session_lock(vault)
    assert not vm.due(vault, now=NOW)
    assert not (vault / vm.STATE_REL).exists()  # held back, not recorded: the next tick asks again


def _longest_git_call(timeout: float) -> float:
    """Its timeout, then the two waits it gets when stopped (asked, then killed)."""
    return timeout + 2 * vm.STOP_GRACE_S


def test_it_never_starts_where_a_slot_would_find_it_still_running(vault: Path) -> None:
    whole_run = vm.GIT_CALLS_BESIDE_GC * _longest_git_call(vm.GIT_TIMEOUT_S) + _longest_git_call(vm.GC_TIMEOUT_S)
    assert vm.SLOT_GUARD_S > whole_run  # and Python has to start first
    assert not vm.due(vault, now=NOW, slot_times=[NOW + whole_run])
    assert not vm.due(vault, now=NOW, slot_times=[NOW + 31 * 60])  # the pack alone may take thirty minutes
    assert not vm.due(vault, now=NOW, slot_times=[NOW])
    assert vm.due(vault, now=NOW, slot_times=[NOW + vm.SLOT_GUARD_S + 60])
    assert vm.due(vault, now=NOW, slot_times=[NOW - 60])  # a slot whose time has passed is the tick's to judge


def test_the_guard_before_a_slot_counts_every_git_call_of_a_run(vault: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """The guard is added up from the run's git calls, so a call added to the run has to be added to it too."""
    called: list[tuple[str, ...]] = []
    real = vm._git

    def counting(v: Path, *args: str, timeout: float = vm.GIT_TIMEOUT_S) -> subprocess.CompletedProcess[str]:
        called.append(args)
        return real(v, *args, timeout=timeout)

    monkeypatch.setattr(vm, "_git", counting)
    assert vm.run(vault).ok

    gc = [args for args in called if "gc" in args]
    assert len(gc) == 1
    assert len(called) - 1 == vm.GIT_CALLS_BESIDE_GC


def test_a_run_that_just_started_is_not_started_again(vault: Path) -> None:
    """Two ticks five minutes apart: the first one's maintenance may still be packing."""
    vm.mark_started(vault, now=NOW)
    assert not vm.due(vault, now=NOW + 5 * 60)
    assert not vm.due(vault, now=NOW + 59 * 60)


def test_a_failed_run_is_retried_the_next_day_then_less_and_less_often(vault: Path) -> None:
    def failed(times: int) -> None:
        _record(
            vault,
            last_started=_iso(NOW - 60),
            last_finished=_iso(NOW),
            last_failed=_iso(NOW),
            failures=times,
            outcome="failed",
            summary="`git gc --auto` failed: exit 128",
        )

    failed(1)
    assert not vm.due(vault, now=NOW + 5 * 60)
    assert not vm.due(vault, now=NOW + 23 * HOUR)
    assert vm.due(vault, now=NOW + DAY)
    failed(2)
    assert not vm.due(vault, now=NOW + DAY)
    assert vm.due(vault, now=NOW + 2 * DAY)
    failed(3)
    assert not vm.due(vault, now=NOW + 3 * DAY)
    assert vm.due(vault, now=NOW + 4 * DAY)
    failed(9)  # never further apart than the interval itself
    assert not vm.due(vault, now=NOW + 6 * DAY)
    assert vm.due(vault, now=NOW + 7 * DAY)


def test_a_run_that_was_killed_before_it_finished_counts_as_a_failure(vault: Path) -> None:
    vm.mark_started(vault, now=NOW)
    assert not vm.due(vault, now=NOW + 2 * HOUR)  # not every tick from the second hour on
    assert vm.due(vault, now=NOW + DAY)
    vm.mark_started(vault, now=NOW + DAY)
    record = vm.read_record(vault)
    assert record.failures == 1 and record.outcome == "failed" and record.summary == vm.STOPPED_EARLY
    assert any("stopped before it finished" in w for w in vm.doctor_warnings(vault, now=_dt(NOW + DAY + 2 * HOUR)))


@contextlib.contextmanager
def _a_scheduled_run_going(vault: Path) -> Iterator[None]:
    """What a scheduled run holds for as long as it lives: its own lock."""
    (vault / vm.RUN_LOCK_REL).parent.mkdir(parents=True, exist_ok=True)
    with safe_write.open_lock(vault / vm.RUN_LOCK_REL) as held:
        fcntl.flock(held.fileno(), fcntl.LOCK_EX)
        yield


def _says_it_failed(vault: Path, at: float) -> bool:
    return any("weekly maintenance" in w and "failed" in w for w in vm.doctor_warnings(vault, now=_dt(at)))


def test_a_pack_still_going_hours_later_is_not_a_failure(vault: Path) -> None:
    """The Mac slept mid-pack: hours later by the clock, the run that started is the one still packing."""
    vm.mark_started(vault, now=NOW)
    with _a_scheduled_run_going(vault):
        for later in (2 * HOUR, DAY, 3 * DAY):
            assert not _says_it_failed(vault, NOW + later)
            assert not vm.due(vault, now=NOW + later)  # and no second one is started beside it
    # with nothing holding the lock, a start with no end is the failure it always was
    assert _says_it_failed(vault, NOW + 3 * DAY)
    assert vm.due(vault, now=NOW + 3 * DAY)


def test_asking_whether_one_is_still_going_makes_no_file_and_keeps_no_lock(vault: Path) -> None:
    vm.mark_started(vault, now=NOW)
    assert _says_it_failed(vault, NOW + 2 * HOUR) and not vm.due(vault, now=NOW + 2 * HOUR)
    assert not (vault / vm.RUN_LOCK_REL).exists()

    with _a_scheduled_run_going(vault):
        assert not _says_it_failed(vault, NOW + 2 * HOUR)
    assert _says_it_failed(vault, NOW + 2 * HOUR)
    with safe_write.open_lock(vault / vm.RUN_LOCK_REL) as free:
        fcntl.flock(free.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)  # raises if the question left it held


def test_a_lock_that_is_a_link_is_held_by_nobody(vault: Path, tmp_path: Path) -> None:
    """Whatever holds the file the link points at is not the weekly run."""
    vm.mark_started(vault, now=NOW)
    elsewhere = tmp_path / "elsewhere.lock"
    elsewhere.touch()
    (vault / vm.RUN_LOCK_REL).symlink_to(elsewhere)
    with elsewhere.open("rb") as held:
        fcntl.flock(held.fileno(), fcntl.LOCK_EX)
        assert _says_it_failed(vault, NOW + 2 * HOUR)


def test_a_lock_that_is_a_folder_is_held_by_nobody(vault: Path) -> None:
    vm.mark_started(vault, now=NOW)
    (vault / vm.RUN_LOCK_REL).mkdir()
    assert _says_it_failed(vault, NOW + 2 * HOUR)


def test_a_lock_that_cannot_be_asked_about_is_held_by_nobody(vault: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """A file system with no locks: an error that is not "someone has it" must not read as a run still going,
    or the start with no end would never count as failed and nothing would ever be started again."""
    vm.mark_started(vault, now=NOW)
    (vault / vm.RUN_LOCK_REL).touch()

    def no_locks(_fd: int, _how: int) -> None:
        raise OSError(errno.ENOLCK, "No locks available")

    monkeypatch.setattr(vm.fcntl, "flock", no_locks)
    assert _says_it_failed(vault, NOW + 2 * HOUR)
    assert vm.due(vault, now=NOW + DAY)


def test_a_scheduled_run_counts_the_one_that_died_before_it(vault: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """It holds the lock itself, so no other one is going: the earlier start with no end is a failure too."""
    vm.mark_started(vault, now=time.time() - 2 * HOUR)
    _failing_gc(monkeypatch, "fatal: could not write the pack\n")
    assert vm.run_scheduled(vault, echo=lambda _line: None) == 1
    assert vm.read_record(vault).failures == 2


def test_a_run_held_back_by_a_live_scout_run_is_tried_again_within_hours(vault: Path) -> None:
    _record(
        vault,
        last_started=_iso(NOW),
        last_finished=_iso(NOW + 1),
        last_ok=_iso(NOW - 8 * DAY),
        outcome="deferred",
    )
    assert not vm.due(vault, now=NOW + 30 * 60)
    assert vm.due(vault, now=NOW + HOUR)


def test_a_clock_that_moved_back_does_not_strand_it(vault: Path) -> None:
    _record(vault, last_started=_iso(NOW + 30 * DAY), last_finished=_iso(NOW + 30 * DAY), last_ok=_iso(NOW + 30 * DAY))
    assert vm.due(vault, now=NOW)


@pytest.mark.parametrize(
    "content",
    [
        "",
        "not json",
        "[]",
        '{"schema_version": 99}',
        '{"failures": 1}',
        '{"schema_version": 1, "failures": "many"}',
        '{"schema_version": 1, "failures": -1}',
        '{"schema_version": 1, "failures": true}',
        '{"schema_version": 1, "outcome": "splendid"}',
        '{"schema_version": 1, "summary": 5}',
        '{"schema_version": 1, "last_ok": "yesterday"}',
        '{"schema_version": 1, "last_ok": 5}',
        "x" * 100_000,
    ],
)
def test_a_record_that_cannot_be_read_means_never_ran(vault: Path, content: str) -> None:
    (vault / vm.STATE_REL).parent.mkdir()
    (vault / vm.STATE_REL).write_text(content, encoding="utf-8")
    assert vm.read_record(vault) == vm.Record()
    assert vm.due(vault, now=NOW)


def test_the_record_is_never_read_through_a_link_or_a_pipe(vault: Path, tmp_path: Path) -> None:
    """A run may write in ``.scout-logs``: a FIFO there must not hang the tick, a link must not be followed."""
    (vault / vm.STATE_REL).parent.mkdir()
    elsewhere = tmp_path / "elsewhere.json"
    elsewhere.write_text(json.dumps({"schema_version": 1, "last_ok": _iso(NOW), "outcome": "ok"}), encoding="utf-8")
    (vault / vm.STATE_REL).symlink_to(elsewhere)
    assert vm.read_record(vault) == vm.Record()
    (vault / vm.STATE_REL).unlink()
    os.mkfifo(vault / vm.STATE_REL)
    assert vm.read_record(vault) == vm.Record()
    vm.mark_started(vault, now=NOW)  # and the write replaces the pipe, never opens it
    assert vm.read_record(vault).last_started == NOW


# ----- what the scheduled command records -------------------------------------------------


def _dt(ts: float) -> datetime:
    return datetime.fromtimestamp(ts, ZoneInfo("UTC"))


def test_a_good_scheduled_run_is_recorded_and_not_due_for_a_week(vault: Path) -> None:
    said: list[str] = []

    assert vm.run_scheduled(vault, echo=said.append) == 0

    record = vm.read_record(vault)
    assert record.outcome == "ok" and record.failures == 0 and record.summary == ""
    assert record.last_ok is not None and record.last_ok == record.last_finished
    assert abs(record.last_ok - time.time()) < 60
    assert "vault maintenance" in "\n".join(said) and "loose objects" in "\n".join(said)
    assert not vm.due(vault, now=record.last_ok + 6 * DAY)
    assert vm.due(vault, now=record.last_ok + 7 * DAY)
    assert vm.doctor_warnings(vault) == []
    saved = json.loads((vault / vm.STATE_REL).read_text(encoding="utf-8"))
    assert saved["schema_version"] == 1 and saved["last_ok"].endswith("+00:00")  # times a person can read


def test_a_scheduled_run_leaves_nothing_for_the_next_session_to_commit(vault: Path) -> None:
    """The record, the lock and the log are this computer's: they sit where a vault's ``.gitignore`` already
    reaches (``.scout-state`` is not ignored as a whole, and a vault gets new ignore lines only on an update)."""
    template = Path(__file__).resolve().parents[3] / "templates" / ".gitignore.tmpl"
    (vault / ".gitignore").write_text(template.read_text(encoding="utf-8"), encoding="utf-8")
    _git(vault, "add", ".gitignore")
    _git(vault, "commit", "-q", "-m", "ignore")

    vm.mark_started(vault)
    assert vm.run_scheduled(vault, echo=lambda _line: None) == 0

    assert (vault / vm.STATE_REL).exists() and (vault / vm.RUN_LOCK_REL).exists()
    assert _git(vault, "status", "--porcelain", "--untracked-files=all") == ""


def test_a_scheduled_run_beside_a_live_scout_run_is_put_off_not_failed(vault: Path) -> None:
    _record(vault, last_ok=_iso(NOW), failures=0, outcome="ok")
    _hold_session_lock(vault)
    said: list[str] = []

    assert vm.run_scheduled(vault, echo=said.append) == 0

    record = vm.read_record(vault)
    assert record.outcome == "deferred" and record.failures == 0 and record.last_ok == NOW
    assert record.last_failed is None
    assert "tried again" in "\n".join(said)
    assert vm.doctor_warnings(vault) == []


def test_a_put_off_run_does_not_hide_the_failure_before_it(vault: Path) -> None:
    _record(vault, last_failed=_iso(NOW), failures=2, outcome="failed", summary="`git gc --auto` failed: exit 128")
    before = vm.doctor_warnings(vault)
    _hold_session_lock(vault)

    assert vm.run_scheduled(vault, echo=lambda _line: None) == 0

    record = vm.read_record(vault)
    assert record.outcome == "deferred" and record.failures == 2 and record.last_failed == NOW
    assert record.summary == "`git gc --auto` failed: exit 128"
    assert before and vm.doctor_warnings(vault) == before


def test_a_failed_scheduled_run_is_recorded_for_the_doctor(vault: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    _failing_gc(monkeypatch, "fatal: unable to write '/somewhere/else/objects/pack/tmp_pack_x'\n")
    said: list[str] = []

    assert vm.run_scheduled(vault, echo=said.append) == 1

    record = vm.read_record(vault)
    assert record.outcome == "failed" and record.failures == 1 and record.last_ok is None
    assert record.last_failed == record.last_finished
    assert "`git gc --auto` failed: exit 128" in record.summary
    state_text = (vault / vm.STATE_REL).read_text(encoding="utf-8")
    assert "/somewhere" not in state_text and str(vault) not in state_text
    warnings = vm.doctor_warnings(vault)
    assert len(warnings) == 1 and "`git gc --auto` failed: exit 128" in warnings[0]
    assert "scoutctl vault maintenance" in warnings[0] and str(vault) not in warnings[0]
    # the text holds still from one failed try to the next, so an owner's review of it stands
    assert vm.run_scheduled(vault, echo=said.append) == 1
    assert vm.read_record(vault).failures == 2 and vm.doctor_warnings(vault) == warnings


def test_a_scheduled_run_whose_pack_timed_out_is_a_failure(vault: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    _failing_gc(monkeypatch, "did not finish in 30 minutes", code=124)
    assert vm.run_scheduled(vault, echo=lambda _line: None) == 1
    record = vm.read_record(vault)
    assert record.failures == 1 and "did not finish in 30 minutes" in record.summary


def test_a_scheduled_run_on_a_folder_that_is_no_repository_is_a_failure(tmp_path: Path) -> None:
    plain = tmp_path / "plain"
    plain.mkdir()
    assert vm.run_scheduled(plain, echo=lambda _line: None) == 1
    record = vm.read_record(plain)
    assert record.outcome == "failed" and "not a git repository" in record.summary
    assert str(tmp_path) not in (plain / vm.STATE_REL).read_text(encoding="utf-8")


def test_a_scheduled_run_that_hits_a_bug_is_recorded_before_it_surfaces(
    vault: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    def boom(_vault: Path) -> vm.Report:
        raise RuntimeError(f"unexpected, at {vault}")

    monkeypatch.setattr(vm, "run", boom)
    with pytest.raises(RuntimeError):
        vm.run_scheduled(vault, echo=lambda _line: None)
    record = vm.read_record(vault)
    assert record.outcome == "failed" and record.failures == 1
    assert "RuntimeError" in record.summary and str(vault) not in record.summary


def test_a_good_run_after_failures_clears_them(vault: Path) -> None:
    _record(vault, last_failed=_iso(NOW), failures=3, outcome="failed", summary="`git gc --auto` failed: exit 128")
    assert vm.doctor_warnings(vault)
    assert vm.run_scheduled(vault, echo=lambda _line: None) == 0
    record = vm.read_record(vault)
    assert record.failures == 0 and record.outcome == "ok" and record.summary == ""
    assert vm.doctor_warnings(vault) == []


def test_only_one_scheduled_run_at_a_time(vault: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """A second one, started while the first still packs (two ticks, or a Mac that slept through the first)."""
    (vault / vm.RUN_LOCK_REL).parent.mkdir()
    ran: list[Path] = []
    monkeypatch.setattr(vm, "run", lambda v: ran.append(v))
    said: list[str] = []
    with safe_write.open_lock(vault / vm.RUN_LOCK_REL) as held:
        fcntl.flock(held.fileno(), fcntl.LOCK_EX)
        assert vm.run_scheduled(vault, echo=said.append) == 0
    assert ran == [] and not (vault / vm.STATE_REL).exists()
    assert "already running" in "\n".join(said)


def test_run_by_hand_leaves_no_record(vault: Path) -> None:
    """The command without ``--scheduled`` is what it was: it neither reads nor writes the weekly run's record."""
    done = runner.invoke(app, ["vault", "maintenance", "--vault", str(vault)])
    assert done.exit_code == 0, done.output
    assert not (vault / vm.STATE_REL).exists() and not (vault / vm.RUN_LOCK_REL).exists()


def test_cli_scheduled_runs_and_records(vault: Path) -> None:
    done = runner.invoke(app, ["vault", "maintenance", "--scheduled", "--vault", str(vault)])
    assert done.exit_code == 0, done.output
    assert "vault maintenance" in done.output and str(vault) not in done.output
    assert vm.read_record(vault).outcome == "ok"


def test_cli_scheduled_exits_1_when_a_step_failed(vault: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    _failing_gc(monkeypatch, "fatal: something\n")
    done = runner.invoke(app, ["vault", "maintenance", "--scheduled", "--vault", str(vault)])
    assert done.exit_code == 1


@pytest.mark.parametrize("flag", ["--dry-run", "--json"])
def test_cli_scheduled_takes_no_dry_run_or_json(vault: Path, flag: str) -> None:
    done = runner.invoke(app, ["vault", "maintenance", "--scheduled", flag, "--vault", str(vault)])
    assert done.exit_code == 2
    assert not (vault / vm.STATE_REL).exists()


# ----- the tick's side ------------------------------------------------------------------

_TZ = ZoneInfo("America/New_York")
_MONDAY_3AM = datetime(2026, 5, 11, 3, 0, tzinfo=_TZ)


def _schedule(vault: Path, fires_at: str) -> None:
    state = vault / ".scout-state"
    state.mkdir(exist_ok=True)
    (state / "schedule.yaml").write_text(
        "schema_version: 1\nslots:\n  only-slot:\n"
        f"    type: briefing\n    runner: run-scout.sh\n    fires_at_local: '{fires_at}'\n"
        "    weekdays: [Mon, Tue, Wed, Thu, Fri, Sat, Sun]\n"
        "    missed_window_hours: 2\n    on_miss: fire\n    cooldown_minutes: 5\n",
        encoding="utf-8",
    )


def _maintain(vault: Path, now: datetime, spawn) -> None:
    schedule_tick._maintain_vault(
        vault=vault,
        log_dir=vault / ".scout-logs",
        now=now,
        schedule=schedule_tick._load_or_default(vault),
        spawn=spawn,
    )


def test_the_tick_starts_maintenance_when_due_and_only_once(vault: Path) -> None:
    _schedule(vault, "08:00")
    started: list[tuple[Path, Path]] = []

    def spawn(v: Path, logs: Path) -> int:
        started.append((v, logs))
        return 4242

    _maintain(vault, _MONDAY_3AM, spawn)
    assert started == [(vault, vault / ".scout-logs")]
    assert any(e["kind"] == "vault_maintenance.started" and e["payload"] == {"pid": 4242} for e in _events(vault))
    assert vm.read_record(vault).last_started == _MONDAY_3AM.timestamp()

    _maintain(vault, _MONDAY_3AM + timedelta(minutes=5), spawn)  # the next tick
    assert len(started) == 1


def test_the_tick_holds_maintenance_back_before_a_slot(vault: Path) -> None:
    _schedule(vault, "03:20")
    started: list[Path] = []
    _maintain(vault, _MONDAY_3AM, lambda v, _logs: started.append(v) or 1)
    assert started == [] and not (vault / vm.STATE_REL).exists()
    # tomorrow's first slot counts too, across midnight
    _schedule(vault, "00:10")
    _maintain(vault, datetime(2026, 5, 11, 23, 50, tzinfo=_TZ), lambda v, _logs: started.append(v) or 1)
    assert started == []


def test_the_tick_does_not_start_maintenance_while_a_run_holds_the_lock(vault: Path) -> None:
    _schedule(vault, "08:00")
    _hold_session_lock(vault)
    started: list[Path] = []
    _maintain(vault, _MONDAY_3AM, lambda v, _logs: started.append(v) or 1)
    assert started == [] and not (vault / vm.STATE_REL).exists()
    assert not any(e["kind"].startswith("vault_maintenance.") for e in _events(vault))


def test_a_tick_inside_a_run_starts_no_maintenance(vault: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """A run that calls the tick itself is not the owner's scheduler: it starts none of the owner's upkeep."""
    _schedule(vault, "08:00")
    monkeypatch.setenv("SCOUT_MODE", "morning-briefing")
    monkeypatch.setenv("SCOUT_READER", "autonomous")
    started: list[Path] = []
    _maintain(vault, _MONDAY_3AM, lambda v, _logs: started.append(v) or 1)
    assert started == [] and not (vault / vm.STATE_REL).exists()


def test_a_spawn_that_fails_is_recorded_and_not_tried_again_every_tick(vault: Path) -> None:
    _schedule(vault, "08:00")
    calls: list[datetime] = []

    def spawn(_v: Path, _logs: Path) -> int:
        calls.append(_MONDAY_3AM)
        raise OSError("no python")

    _maintain(vault, _MONDAY_3AM, spawn)  # never raises
    failed = [e for e in _events(vault) if e["kind"] == "vault_maintenance.spawn_failed"]
    assert failed and "no python" in failed[-1]["payload"]["error"]
    for minutes in (5, 60, 180):
        _maintain(vault, _MONDAY_3AM + timedelta(minutes=minutes), spawn)
    assert len(calls) == 1
    _maintain(vault, _MONDAY_3AM + timedelta(days=1), spawn)
    assert len(calls) == 2


def test_a_bug_in_the_due_check_never_breaks_the_tick(vault: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    def boom(*_a: object, **_k: object) -> bool:
        raise RuntimeError("synthetic")

    monkeypatch.setattr(vm, "due", boom)
    _schedule(vault, "08:00")
    _maintain(vault, _MONDAY_3AM, lambda _v, _logs: 1)
    assert any(e["kind"] == "vault_maintenance.spawn_failed" for e in _events(vault))


def test_the_tick_spawns_maintenance_detached_with_its_output_logged(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    seen: dict = {}

    class FakePopen:
        def __init__(self, argv: list[str], **kw: object) -> None:
            seen["argv"], seen["kw"] = argv, kw
            self.pid = 99

    monkeypatch.setattr(schedule_tick.subprocess, "Popen", FakePopen)
    vault_dir, logs = tmp_path / "v", tmp_path / "v" / ".scout-logs"
    vault_dir.mkdir()

    assert schedule_tick._spawn_vault_maintenance(vault_dir, logs) == 99

    assert seen["argv"][1:] == ["-P", "-m", "scout", "vault", "maintenance", "--scheduled", "--vault", str(vault_dir)]
    kw = seen["kw"]
    assert kw["start_new_session"] is True and not kw["cwd"].startswith(str(vault_dir))
    assert kw["stdin"] is subprocess.DEVNULL and kw["stderr"] is subprocess.STDOUT
    assert kw["env"]["SCOUT_DATA_DIR"] == str(vault_dir)
    assert (logs / "vault-maintenance.log").exists()


def _tick(vault: Path, now: datetime, monkeypatch: pytest.MonkeyPatch) -> list[list[str]]:
    """One whole tick at ``now``; returns the argv of every process it started. The git it asks along the way runs."""
    spawned: list[list[str]] = []
    real_popen = subprocess.Popen

    class FakePopen:
        def __new__(cls, argv: list[str], **kw: Any) -> Any:
            if Path(str(argv[0])).name == "git":
                return real_popen(argv, **kw)
            return super().__new__(cls)

        def __init__(self, argv: list[str], **_kw: object) -> None:
            spawned.append([str(a) for a in argv])
            self.pid = 4000 + len(spawned)

    monkeypatch.setenv("SCOUT_DATA_DIR", str(vault))
    monkeypatch.setattr(schedule_tick.subprocess, "Popen", FakePopen)
    monkeypatch.setattr(schedule_tick, "_now", lambda: now)
    monkeypatch.setattr(schedule_tick, "_network_ready", lambda **_kw: True)
    monkeypatch.setattr(schedule_tick, "_SCHEDULE_CACHE", None)
    assert schedule_tick.run().kind == "schedule.tick.completed"
    return spawned


def test_a_quiet_tick_starts_maintenance(vault: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    _schedule(vault, "08:00")
    spawned = _tick(vault, _MONDAY_3AM, monkeypatch)
    assert len(spawned) == 1 and spawned[0][2:6] == ["-m", "scout", "vault", "maintenance"]


def test_a_tick_with_a_slot_due_fires_the_slot_and_leaves_maintenance_for_later(
    vault: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _schedule(vault, "02:30")  # half an hour ago, inside its window
    spawned = _tick(vault, _MONDAY_3AM, monkeypatch)
    assert len(spawned) == 1 and spawned[0][0].endswith("run-scout.sh")
    assert not (vault / vm.STATE_REL).exists()
    fired = [e for e in _events(vault) if e["kind"] == "slot.fired"]
    assert len(fired) == 1


def test_a_tick_on_a_vault_without_a_repository_starts_nothing(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    _schedule(tmp_path, "08:00")
    assert _tick(tmp_path, _MONDAY_3AM, monkeypatch) == []
