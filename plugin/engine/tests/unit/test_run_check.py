"""The integrity check of a run that was cut off before its own (scout/sandbox/run_check.py; spec 2026-11-15 §13)."""

from __future__ import annotations

import json
import os
import subprocess
from pathlib import Path

import pytest
from typer.testing import CliRunner

from scout.changes import run_commits
from scout.cli import app
from scout.kb import live_run
from scout.sandbox import integrity, run_check
from scout.sandbox import profile as sbx
from scout.scripts import bootstrap_lock
from scout.scripts import schedule_tick as st
from tests.unit.test_run_integrity import RUNNER_SCRIPT, SCHEDULE, Vault

runner = CliRunner()
LOCK = ".scout-logs/.scout-session.lock"


@pytest.fixture
def vault(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Vault:
    """A vault whose snapshots are its runner's, with nothing of an earlier run alive."""
    v = Vault(tmp_path)
    for key, value in v.env.items():
        monkeypatch.setenv(key, value)
    monkeypatch.setenv("SCOUT_MODE", "dreaming")
    monkeypatch.setenv("SCOUT_RUN_ID", "20261226T010000Z-41-7")
    monkeypatch.setattr(run_check, "_in_runner", lambda _v: True)
    monkeypatch.setattr(live_run, "process_table", dict)
    return v


def _start(v: Vault):  # noqa: ANN202
    return runner.invoke(app, ["sandbox", "snapshot", "--vault", str(v.path)])


def _end(v: Vault, start: str):  # noqa: ANN202
    return runner.invoke(app, ["sandbox", "verify", "--vault", str(v.path), "--label", "dreaming"], input=start)


def _tamper(v: Vault, rel: str = RUNNER_SCRIPT) -> None:
    v.write(rel, "changed\n")
    v.git("commit", "-qam", "run commit")


def _git_fails(monkeypatch: pytest.MonkeyPatch) -> None:
    def fail(*_a: object, **_k: object) -> str:
        raise integrity.IntegrityError("git status failed")

    monkeypatch.setattr(integrity, "_index_entries", fail)


def _saved(v: Vault) -> dict:
    return json.loads(run_check.path(v.path).read_text(encoding="utf-8"))


def test_a_run_that_ends_leaves_nothing_saved(vault: Vault) -> None:
    start = _start(vault)
    assert (start.exit_code, start.stderr) == (0, "")
    assert _saved(vault)["start"] == json.loads(start.stdout)
    assert run_check.path(vault.path).stat().st_mode & 0o777 == 0o600
    assert _end(vault, start.stdout).exit_code == 0
    assert not run_check.path(vault.path).exists()


def test_the_next_snapshot_puts_a_cut_off_runs_change_back_and_the_next_row_says_so(vault: Vault) -> None:
    before = vault.blob("HEAD", RUNNER_SCRIPT)
    _start(vault)
    _tamper(vault)
    start = _start(vault)
    assert start.exit_code == 0
    assert vault.blob("HEAD", RUNNER_SCRIPT) == vault.staged(RUNNER_SCRIPT) == before
    assert "run 20261226T010000Z-41-7 was cut off before its own check" in start.stderr
    assert RUNNER_SCRIPT in start.stderr
    assert "a dreaming run changed" in vault.git("log", "-1", "--format=%s")
    # The commits are in the changes map's record, as those of a run that ended are.
    assert vault.git("rev-parse", "HEAD~1").strip() in run_commits.recorded_shas()

    end = _end(vault, start.stdout)
    assert end.exit_code == integrity.STATUS_EXIT["restored"]
    assert "was cut off" in end.stdout and end.stdout.rstrip().endswith("protected tracked files unchanged")
    third = _start(vault)
    assert _end(vault, third.stdout).exit_code == 0  # said once


def test_two_runs_cut_off_in_a_row_are_both_reported(vault: Vault) -> None:
    _start(vault)
    _tamper(vault)
    _start(vault)
    _tamper(vault, SCHEDULE)
    start = _start(vault)
    end = _end(vault, start.stdout)
    assert end.exit_code == 10
    assert end.stdout.count("was cut off") == 2
    assert RUNNER_SCRIPT in end.stdout and SCHEDULE in end.stdout


def test_a_cut_off_run_that_changed_nothing_is_no_finding(vault: Vault) -> None:
    _start(vault)
    start = _start(vault)
    assert "was cut off" in start.stderr
    end = _end(vault, start.stdout)
    assert (end.exit_code, "was cut off" in end.stdout) == (0, False)


def test_the_check_uses_the_sandbox_status_the_cut_off_run_had(vault: Vault, monkeypatch: pytest.MonkeyPatch) -> None:
    seen: list[str | None] = []
    real = integrity.verify

    def verify(v: Path, start: dict, env, **kw):  # noqa: ANN001, ANN003, ANN202
        seen.append(env.get("SCOUT_SANDBOX_STATUS"))
        return real(v, start, env, **kw)

    monkeypatch.setattr(integrity, "verify", verify)
    monkeypatch.setenv("SCOUT_SANDBOX_STATUS", "off")
    _start(vault)
    monkeypatch.setenv("SCOUT_SANDBOX_STATUS", "enforced")
    _start(vault)
    assert seen == ["off"]


def test_a_check_that_cant_run_keeps_the_older_start(vault: Vault, monkeypatch: pytest.MonkeyPatch) -> None:
    before = vault.blob("HEAD", RUNNER_SCRIPT)
    monkeypatch.setenv("SCOUT_SANDBOX_STATUS", "enforced")
    _start(vault)
    _tamper(vault)
    first = _saved(vault)["start"]
    monkeypatch.setenv("SCOUT_SANDBOX_STATUS", "off")
    with monkeypatch.context() as m:
        _git_fails(m)
        failed = _start(vault)
    assert (failed.exit_code, failed.stdout) == (12, "")
    assert "git status failed" in failed.stderr
    # That run went unsandboxed and unchecked, so the older start is trusted no more than it was.
    assert (_saved(vault)["start"], _saved(vault)["sandbox"], _saved(vault)["tries"]) == (first, "off", 1)
    start = _start(vault)
    assert vault.blob("HEAD", RUNNER_SCRIPT) == before
    assert _end(vault, start.stdout).exit_code == 10


def test_a_check_that_never_runs_is_given_up_in_red(vault: Vault, monkeypatch: pytest.MonkeyPatch) -> None:
    _start(vault)
    with monkeypatch.context() as m:
        _git_fails(m)
        assert [_start(vault).exit_code for _ in range(run_check.MAX_TRIES)] == [12] * run_check.MAX_TRIES
    start = _start(vault)
    end = _end(vault, start.stdout)
    assert (start.exit_code, end.exit_code) == (0, integrity.STATUS_EXIT["unrestored"])
    assert "given up after 3 runs" in end.stdout


def test_a_run_whose_own_check_couldnt_run_is_checked_later(vault: Vault, monkeypatch: pytest.MonkeyPatch) -> None:
    before = vault.blob("HEAD", RUNNER_SCRIPT)
    start = _start(vault)
    _tamper(vault)
    with monkeypatch.context() as m:
        _git_fails(m)
        assert _end(vault, start.stdout).exit_code == 12
    _start(vault)
    assert vault.blob("HEAD", RUNNER_SCRIPT) == before


@pytest.mark.parametrize("junk", ["", "[]", "{", '{"schema":99}', '{"schema":1,"start":7}'])
def test_a_saved_start_that_cant_be_read_is_reported_not_trusted(vault: Vault, junk: str) -> None:
    _start(vault)
    run_check.path(vault.path).write_text(junk, encoding="utf-8")
    start = _start(vault)
    assert start.exit_code == 0
    end = _end(vault, start.stdout)
    assert end.exit_code == 12
    assert "its start snapshot can't be read" in end.stdout


def test_a_file_that_cant_be_opened_is_a_record_of_nothing(vault: Vault) -> None:
    run_check.path(vault.path).mkdir(parents=True)
    assert run_check._read(vault.path) == {}


def test_a_start_from_before_the_vault_was_a_repository_is_not_tried_again(vault: Vault) -> None:
    git_dir = vault.path / ".git"
    git_dir.rename(vault.path.parent / "aside")
    _start(vault)
    (vault.path.parent / "aside").rename(git_dir)
    start = _start(vault)
    assert start.exit_code == 0
    assert _end(vault, start.stdout).exit_code == 12


def test_an_owner_store_that_cant_be_written_costs_only_the_copy(vault: Vault) -> None:
    folder = run_check.path(vault.path).parent
    folder.parent.mkdir(parents=True, exist_ok=True)
    folder.write_text("not a folder", encoding="utf-8")
    start = _start(vault)
    assert start.exit_code == 0 and "couldn't be saved" in start.stderr
    assert run_check.close_run(vault.path, json.loads(start.stdout), again=False)[0] == "clean"


def test_a_run_cant_write_where_the_start_is_saved(vault: Vault) -> None:
    rules = sbx.build_rules(vault.path, vault.env)
    target = run_check.path(vault.path)
    assert target.is_relative_to(vault.home)
    for r in (rules, rules + sbx.broker_rules(vault.path, vault.path.parent / "b", vault.env)):
        assert sbx.decide(r, str(target)) == "deny"
        assert sbx.decide(r, str(target.with_suffix(".lock"))) == "deny"


# -- whose snapshot it is ---------------------------------------------------------------------------------------------


def _lock(v: Vault, pid: int) -> None:
    v.write(LOCK, str(pid))


def test_a_snapshot_taken_by_hand_is_only_printed(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    v = Vault(tmp_path)
    for key, value in v.env.items():
        monkeypatch.setenv(key, value)
    other = subprocess.Popen(["sleep", "60"], start_new_session=True)
    try:
        assert _start(v).exit_code == 0  # no run is going
        _lock(v, other.pid)
        assert not run_check._in_runner(v.path)  # one is, and this process isn't its
        assert _start(v).exit_code == 0
        assert not run_check.path(v.path).exists()
        _lock(v, os.getpid())
        assert run_check._in_runner(v.path)

        def no_ps() -> dict:
            raise OSError("no ps")

        monkeypatch.setattr(live_run, "process_table", no_ps)
        assert run_check._in_runner(v.path)  # without ps: the runner's process group
        _lock(v, other.pid)
        assert not run_check._in_runner(v.path)
    finally:
        other.kill()
        other.wait()
    assert not run_check._in_runner(v.path)  # a holder that is gone has no group


# -- the schedule tick ------------------------------------------------------------------------------------------------


def _events(v: Vault) -> list[dict]:
    logs = sorted((v.path / ".scout-logs").glob("schedule-events-*.jsonl"))
    return [json.loads(line) for p in logs for line in p.read_text(encoding="utf-8").splitlines()]


def _tick(v: Vault) -> list[dict]:
    before = len(_events(v))
    with pytest.MonkeyPatch.context() as m:
        m.delenv("SCOUT_MODE", raising=False)  # the scheduler's environment, not a run's
        st._check_cut_off_run(vault=v.path, log_dir=v.path / ".scout-logs")
    return _events(v)[before:]


def test_the_tick_checks_a_cut_off_run_and_the_next_row_says_so(vault: Vault) -> None:
    assert _tick(vault) == []
    before = vault.blob("HEAD", RUNNER_SCRIPT)
    _start(vault)
    _tamper(vault)
    (event,) = _tick(vault)
    assert (event["kind"], event["payload"]["status"]) == ("run.integrity_checked", "restored")
    assert event["payload"]["run"] == "20261226T010000Z-41-7"
    assert vault.blob("HEAD", RUNNER_SCRIPT) == before
    assert _tick(vault) == []

    # A commit of the owner's after the check is not the run's.
    vault.write(RUNNER_SCRIPT, "the owner's\n")
    vault.git("commit", "-qam", "owner")
    owners = vault.blob("HEAD", RUNNER_SCRIPT)
    start = _start(vault)
    assert vault.blob("HEAD", RUNNER_SCRIPT) == owners
    assert _end(vault, start.stdout).exit_code == 10


def test_the_tick_finds_nothing_to_say_about_a_clean_one(vault: Vault) -> None:
    _start(vault)
    assert [e["payload"]["status"] for e in _tick(vault)] == ["clean"]
    assert not run_check.path(vault.path).exists()


def test_the_tick_leaves_a_run_that_is_going_alone(vault: Vault, monkeypatch: pytest.MonkeyPatch) -> None:
    _start(vault)
    _lock(vault, os.getpid())
    assert bootstrap_lock.is_lock_held_by_live_pid(vault.path / LOCK)
    assert _tick(vault) == []
    (vault.path / LOCK).unlink()
    session = live_run.Proc(77, 1, "S", f"/bin/bash {vault.path}/scripts/claude-with-retry.sh", 60)
    monkeypatch.setattr(live_run, "process_table", lambda: {77: session})
    assert _tick(vault) == []  # its runner is gone, its session isn't

    def no_ps() -> dict:
        raise OSError("no ps")

    monkeypatch.setattr(live_run, "process_table", no_ps)
    assert _tick(vault) == []
    assert _saved(vault)["start"] is not None


def test_the_tick_waits_for_the_runners_process_group(vault: Vault, monkeypatch: pytest.MonkeyPatch) -> None:
    child = subprocess.Popen(["sleep", "60"], start_new_session=True)
    try:
        _lock(vault, child.pid)
        _start(vault)
        (vault.path / LOCK).unlink()
        assert _saved(vault)["runner"] == child.pid
        assert _tick(vault) == []
    finally:
        child.kill()
        child.wait()
    assert len(_tick(vault)) == 1
    assert [run_check._group_alive(pid) for pid in (None, True, 1, child.pid)] == [False] * 4

    def refused(*_a: object) -> None:
        raise PermissionError

    monkeypatch.setattr(os, "killpg", refused)
    assert run_check._group_alive(child.pid)


def test_a_tick_inside_a_run_checks_nothing(vault: Vault) -> None:
    _start(vault)
    st._check_cut_off_run(vault=vault.path, log_dir=vault.path / ".scout-logs")  # SCOUT_MODE is set
    assert _events(vault) == [] and _saved(vault)["start"] is not None


def test_the_tick_tries_again_until_the_check_can_run(vault: Vault) -> None:
    """A run killed in the middle of a commit leaves git's index lock: HEAD can be put back, the index can't yet."""
    before = vault.blob("HEAD", RUNNER_SCRIPT)
    _start(vault)
    _tamper(vault)
    lock = vault.path / ".git" / "index.lock"
    lock.touch()
    assert [e["payload"]["status"] for e in _tick(vault)] == ["error"]
    assert _tick(vault) == []  # said once
    assert vault.staged(RUNNER_SCRIPT) != before
    lock.unlink()
    assert [e["payload"]["status"] for e in _tick(vault)] == ["restored"]
    assert vault.blob("HEAD", RUNNER_SCRIPT) == vault.staged(RUNNER_SCRIPT) == before
    start = _start(vault)
    assert _end(vault, start.stdout).exit_code == 10


def test_a_repeated_check_records_the_runs_commits_once_and_never_its_own(vault: Vault) -> None:
    _start(vault)
    _tamper(vault)
    theirs = vault.git("rev-parse", "HEAD").strip()
    lock = vault.path / ".git" / "index.lock"
    lock.touch()
    for _ in range(3):
        _tick(vault)
    lock.unlink()
    assert [e["payload"]["status"] for e in _tick(vault)] == ["restored"]
    assert vault.git("rev-parse", "HEAD~1").strip() == theirs  # HEAD is the restore, made by the first try
    assert run_commits.recorded_shas() == {theirs}
    assert len(run_commits.path().read_text(encoding="utf-8").splitlines()) == 1


@pytest.mark.parametrize("ended", [True, False])
def test_what_a_failed_check_put_back_is_reported_when_the_rest_was_put_right_by_hand(
    vault: Vault, ended: bool
) -> None:
    start = _start(vault)
    _tamper(vault)
    lock = vault.path / ".git" / "index.lock"
    lock.touch()
    if ended:
        assert _end(vault, start.stdout).exit_code == 12
    else:
        _tick(vault)
    lock.unlink()
    vault.git("reset", "-q")
    (event,) = _tick(vault)
    assert event["payload"]["status"] == "error"
    assert "may have put protected files back" in event["payload"]["lines"][-1]


@pytest.mark.parametrize("by_tick", [True, False])
def test_nothing_is_put_back_when_that_couldnt_be_reported(
    vault: Vault, monkeypatch: pytest.MonkeyPatch, by_tick: bool
) -> None:
    before = vault.blob("HEAD", RUNNER_SCRIPT)
    _start(vault)
    _tamper(vault)

    def full(*_a: object, **_k: object) -> None:
        raise OSError(28, "No space left on device")

    with monkeypatch.context() as m:
        m.setattr(run_check, "_write", full)
        if by_tick:
            assert [e["kind"] for e in _tick(vault)] == ["run.integrity_check_failed"]
        else:
            assert "couldn't be saved" in _start(vault).stderr
    assert vault.blob("HEAD", RUNNER_SCRIPT) != before
    assert [e["payload"]["status"] for e in _tick(vault)] == ["restored"]
    assert vault.blob("HEAD", RUNNER_SCRIPT) == before


def test_a_check_that_is_cut_off_itself_is_reported(vault: Vault, monkeypatch: pytest.MonkeyPatch) -> None:
    before = vault.blob("HEAD", RUNNER_SCRIPT)
    _start(vault)
    _tamper(vault)

    def killed(*_a: object) -> None:
        raise OSError("killed here")

    with monkeypatch.context() as m:
        m.setattr(run_check, "_finish", killed)
        _tick(vault)
    assert vault.blob("HEAD", RUNNER_SCRIPT) == before
    start = _start(vault)
    end = _end(vault, start.stdout)
    assert end.exit_code == 12 and "may have put protected files back" in end.stdout


def test_a_restart_ends_the_wait_for_a_process_group(vault: Vault, monkeypatch: pytest.MonkeyPatch) -> None:
    """After a restart the runner's PID can be any program's."""
    monkeypatch.setattr(run_check, "_group_alive", lambda _pid: True)
    _start(vault)
    up = [3600]
    monkeypatch.setattr(live_run, "process_table", lambda: {1: live_run.Proc(1, 0, "S", "/sbin/init", up[0])})
    assert _tick(vault) == []
    saved = run_check.path(vault.path)
    os.utime(saved, (saved.stat().st_atime, saved.stat().st_mtime - 60))
    up[0] = 30
    assert [e["payload"]["status"] for e in _tick(vault)] == ["clean"]


def test_a_tick_goes_on_when_the_check_breaks(vault: Vault, monkeypatch: pytest.MonkeyPatch) -> None:
    def broken(_v: Path) -> None:
        raise OSError("disk full")

    monkeypatch.setattr(run_check, "settle", broken)
    (event,) = _tick(vault)
    assert (event["kind"], event["payload"]) == ("run.integrity_check_failed", {"error": "OSError: disk full"})
