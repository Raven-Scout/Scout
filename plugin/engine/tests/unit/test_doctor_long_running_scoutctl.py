"""`bootstrap doctor` lists long-running scoutctl processes (#928). It only reads `ps`; it never stops anything."""

from __future__ import annotations

import os
import subprocess
from datetime import timedelta
from pathlib import Path

import pytest

from scout.scripts import bootstrap_doctor as bd
from scout.scripts.bootstrap_doctor import ProcessRow

HOURS = timedelta(hours=1)


def _rows(*rows: tuple[int, timedelta, str]) -> list[ProcessRow]:
    return [ProcessRow(pid, age, command) for pid, age, command in rows]


@pytest.mark.parametrize(
    ("etime", "seconds"),
    [("00:05", 5), ("12:34", 754), ("01:02:03", 3723), ("1-05:00:00", 104400), ("29-00:00:01", 29 * 86400 + 1)],
)
def test_ps_elapsed_time_is_parsed(etime: str, seconds: int) -> None:
    assert bd._parse_etime(etime) == timedelta(seconds=seconds)


@pytest.mark.parametrize("etime", ["", "abc", "1:2:3:4", "x-01:00"])
def test_a_bad_elapsed_time_is_refused(etime: str) -> None:
    with pytest.raises(ValueError):
        bd._parse_etime(etime)


def test_an_old_sign_in_is_a_warning_with_pid_age_and_command() -> None:
    rows = _rows(
        (4242, timedelta(hours=29), "/usr/bin/python3 /opt/engine/.venv/bin/scoutctl auth setup-token"),
        (4243, timedelta(hours=29), "/bin/zsh -il"),
    )
    warnings, notes = bd._check_long_running_scoutctl(list_processes=lambda: rows, own_pid=1)
    assert notes == []
    assert len(warnings) == 1
    w = warnings[0]
    assert "4242" in w and "29 h" in w and "scoutctl auth setup-token" in w
    assert "4243" not in w


@pytest.mark.parametrize("verb", ["setup-token", "sign-in", "login"])
def test_every_sign_in_verb_warns(verb: str) -> None:
    rows = _rows((7, 3 * HOURS, f"scoutctl auth {verb} --json"))
    warnings, _ = bd._check_long_running_scoutctl(list_processes=lambda: rows, own_pid=1)
    assert len(warnings) == 1


def test_other_long_running_scoutctl_commands_are_notes() -> None:
    rows = _rows((984, timedelta(days=2), "/srv/venv/bin/python /srv/venv/bin/scoutctl mcp serve --port 8765"))
    warnings, notes = bd._check_long_running_scoutctl(list_processes=lambda: rows, own_pid=1)
    assert warnings == []
    assert len(notes) == 1 and "984" in notes[0] and "2 days" in notes[0] and "mcp serve" in notes[0]


def test_young_processes_this_one_and_other_programs_are_left_out() -> None:
    rows = _rows(
        (10, timedelta(minutes=5), "scoutctl auth setup-token"),  # still within its own limit
        (11, 9 * HOURS, "scoutctl bootstrap doctor"),  # this doctor
        (12, 9 * HOURS, "/usr/bin/vim notes-about-scoutctl.md"),
        (13, 9 * HOURS, "python -m scout.cli auth sign-in"),
    )
    warnings, notes = bd._check_long_running_scoutctl(list_processes=lambda: rows, own_pid=11)
    assert notes == []
    assert len(warnings) == 1 and "pid 13" in warnings[0]


def test_the_command_shown_hides_the_home_folder_and_anything_token_shaped(tmp_path: Path) -> None:
    home = tmp_path / "home"
    rows = _rows(
        (5, 3 * HOURS, f"{home}/bin/scoutctl kb read x --note sk-ant-oat01-FAKE-0000000000000000 " + "y" * 400)
    )
    _, notes = bd._check_long_running_scoutctl(list_processes=lambda: rows, own_pid=1, home=home)
    assert "sk-ant-oat01" not in notes[0] and str(home) not in notes[0] and "~/bin/scoutctl" in notes[0]
    assert len(notes[0]) < 400


def test_ps_that_fails_is_a_note_not_a_crash() -> None:
    warnings, notes = bd._check_long_running_scoutctl(list_processes=lambda: None, own_pid=1)
    assert warnings == [] and len(notes) == 1 and "couldn't list" in notes[0]


def test_listing_reads_ps_and_never_signals(monkeypatch: pytest.MonkeyPatch) -> None:
    calls: list[list[str]] = []

    def fake_run(argv: list[str], **kw: object) -> subprocess.CompletedProcess[str]:
        calls.append(argv)
        out = "  101 1-02:00:00 /x/bin/scoutctl auth setup-token\n  garbage\n  9 soon /bin/sh\n  102 00:03 /bin/sh\n"
        return subprocess.CompletedProcess(argv, 0, out, "")

    def no_kill(*_a: object) -> None:
        pytest.fail("the doctor must never signal a process")

    monkeypatch.setattr(bd.subprocess, "run", fake_run)
    monkeypatch.setattr(os, "kill", no_kill)
    monkeypatch.setattr(os, "killpg", no_kill)
    rows = bd._list_processes()
    assert calls and calls[0][0] == "ps"
    assert rows == _rows(
        (101, timedelta(days=1, hours=2), "/x/bin/scoutctl auth setup-token"), (102, timedelta(seconds=3), "/bin/sh")
    )
    warnings, _ = bd._check_long_running_scoutctl(own_pid=1)
    assert len(warnings) == 1 and "pid 101" in warnings[0]


@pytest.mark.parametrize("result", [OSError("no ps"), subprocess.TimeoutExpired("ps", 10), 1])
def test_listing_gives_none_when_ps_does(monkeypatch: pytest.MonkeyPatch, result: object) -> None:
    def fake_run(argv: list[str], **kw: object) -> subprocess.CompletedProcess[str]:
        if isinstance(result, BaseException):
            raise result
        return subprocess.CompletedProcess(argv, 1, "", "ps: no")

    monkeypatch.setattr(bd.subprocess, "run", fake_run)
    assert bd._list_processes() is None


def test_the_real_ps_lists_this_process() -> None:
    rows = bd._list_processes()
    assert rows is not None
    assert any(r.pid == os.getpid() for r in rows)


# --- in run_doctor: a host check, so only with the job checks --------------------------


def test_run_doctor_reports_an_old_sign_in_with_the_host_checks(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from tests.unit.test_bootstrap_doctor_jobs import _cron_block, _fake, _populate_minimal_vault

    _populate_minimal_vault(tmp_path)
    _fake(monkeypatch, "Linux", _cron_block(tmp_path))
    rows = _rows(
        (4242, timedelta(hours=29), "scoutctl auth setup-token"), (984, timedelta(days=2), "scoutctl mcp serve")
    )
    monkeypatch.setattr(bd, "_list_processes", lambda: rows)
    report = bd.run_doctor(vault=tmp_path, check_jobs=True, home=tmp_path)
    assert any("pid 4242" in w for w in report.warnings)
    assert any("pid 984" in n for n in report.notes)


def test_a_bug_in_the_listing_does_not_break_the_doctor(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    from tests.unit.test_bootstrap_doctor_jobs import _cron_block, _fake, _populate_minimal_vault

    def boom() -> list[ProcessRow]:
        raise RuntimeError("boom")

    _populate_minimal_vault(tmp_path)
    _fake(monkeypatch, "Linux", _cron_block(tmp_path))
    monkeypatch.setattr(bd, "_list_processes", boom)
    report = bd.run_doctor(vault=tmp_path, check_jobs=True, home=tmp_path)
    assert any("couldn't look for long-running scoutctl" in n for n in report.notes)


def test_run_doctor_lists_no_processes_without_the_host_checks(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    from tests.unit.test_bootstrap_doctor_jobs import _populate_minimal_vault

    _populate_minimal_vault(tmp_path)
    monkeypatch.setattr(bd, "_list_processes", lambda: pytest.fail("no ps without the host checks"))
    bd.run_doctor(vault=tmp_path, check_jobs=False, home=tmp_path)
