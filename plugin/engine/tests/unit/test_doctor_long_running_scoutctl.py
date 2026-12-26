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


def test_only_the_matched_engine_words_are_shown_never_the_rest_of_the_line() -> None:
    """A line can carry paths, a note's name or a token: the doctor names the command, not its arguments."""
    rows = _rows(
        (5, 3 * HOURS, "/made/up/home/bin/scoutctl kb read secret-note.md --token sk-ant-oat01-FAKE-0000000000"),
        (6, 3 * HOURS, "/made/up/home/bin/scoutctl ask what did the board decide about the merger"),
    )
    _, notes = bd._check_long_running_scoutctl(list_processes=lambda: rows, own_pid=1)
    out = "\n".join(notes)
    assert "pid 5, running 3 h: scoutctl kb read" in out
    assert "pid 6, running 3 h: scoutctl\n" in out + "\n"  # not a command of this engine: nothing after it
    for leak in ("/made/up", "secret-note", "sk-ant", "what", "board", "merger", "--token"):
        assert leak not in out, leak


def test_a_sign_in_is_still_a_warning_when_the_command_list_cannot_be_built() -> None:
    rows = _rows((7, timedelta(hours=29), "/v/bin/scoutctl auth setup-token --timeout 86400"))
    warnings, _ = bd._check_long_running_scoutctl(list_processes=lambda: rows, own_pid=1, commands={})
    assert len(warnings) == 1 and "(pid 7: scoutctl)" in warnings[0]


def test_the_engine_command_tree_is_read_from_the_live_cli() -> None:
    tree = bd._engine_commands()
    assert "setup-token" in tree["auth"] and "serve" in tree["mcp"] and "read" in tree["kb"]


# --- what counts as a scoutctl process (review of #1021) ----------------------------------


@pytest.mark.parametrize(
    "command",
    [
        # claude's argv carries the whole prompt, and health's own fix text names the command.
        "claude -p Fix the run: Open Terminal and run: scoutctl auth setup-token",
        "/bin/bash -c until scoutctl kb read x; do sleep 1; done",
        "less /opt/engine/.venv/bin/scoutctl",
        "/usr/bin/vim /opt/engine/.venv/bin/scoutctl auth setup-token",
        "grep -r scoutctl auth setup-token .",
    ],
)
def test_a_command_that_only_mentions_scoutctl_is_not_listed(command: str) -> None:
    rows = _rows((40, timedelta(hours=29), command))
    assert bd._check_long_running_scoutctl(list_processes=lambda: rows, own_pid=1) == ([], [])


@pytest.mark.parametrize(
    "command",
    [
        "scoutctl auth setup-token",
        "/opt/engine/.venv/bin/scoutctl auth sign-in --json",
        "/usr/bin/python3 -I /opt/engine/.venv/bin/scoutctl auth login",
        "/bin/bash /vault/scripts/scoutctl auth setup-token",
        "python3 -m scout auth setup-token",
        "/usr/bin/python3.12 -P -m scout.cli auth setup-token --stdin",
    ],
)
def test_the_engine_started_any_usual_way_is_listed(command: str) -> None:
    rows = _rows((41, timedelta(hours=29), command))
    warnings, _ = bd._check_long_running_scoutctl(list_processes=lambda: rows, own_pid=1)
    assert len(warnings) == 1 and "pid 41" in warnings[0]


def test_a_shell_wrapper_and_the_scoutctl_it_started_are_listed_once() -> None:
    rows = [
        ProcessRow(50, timedelta(hours=29), "/bin/bash /vault/scripts/scoutctl auth setup-token", ppid=1),
        ProcessRow(51, timedelta(hours=29), "/v/.venv/bin/python /v/.venv/bin/scoutctl auth setup-token", ppid=50),
    ]
    warnings, notes = bd._check_long_running_scoutctl(list_processes=lambda: rows, own_pid=1)
    assert notes == [] and len(warnings) == 1 and "pid 51" in warnings[0]


def test_a_long_running_scoutctl_and_its_own_scoutctl_child_are_both_listed() -> None:
    """Only a shell or python that runs the same engine command is a wrapper; a server's child is its own line."""
    rows = [
        ProcessRow(53, timedelta(days=2), "/v/.venv/bin/python /v/.venv/bin/scoutctl mcp serve --port 8765", ppid=1),
        ProcessRow(54, timedelta(hours=3), "/v/.venv/bin/python /v/.venv/bin/scoutctl kb read x", ppid=53),
        ProcessRow(55, timedelta(hours=29), "/v/bin/scoutctl auth sign-in --json", ppid=1),
        ProcessRow(
            56, timedelta(hours=29), "/v/bin/scoutctl auth sign-in --json", ppid=55
        ),  # no interpreter: not a wrapper
    ]
    warnings, notes = bd._check_long_running_scoutctl(list_processes=lambda: rows, own_pid=1)
    assert any("pid 53" in n for n in notes) and any("pid 54" in n for n in notes)
    assert any("pid 55" in w for w in warnings) and any("pid 56" in w for w in warnings)


@pytest.mark.parametrize(
    "command",
    [
        "/Library/Frameworks/Python.framework/Versions/3.12/Resources/Python.app/Contents/MacOS/Python "
        "/v/bin/scoutctl auth setup-token",
        "/usr/bin/python3 -W ignore -X utf8 /v/bin/scoutctl auth setup-token",
    ],
)
def test_a_framework_python_and_flags_that_take_a_value_are_the_engine(command: str) -> None:
    rows = _rows((57, timedelta(hours=29), command))
    warnings, _ = bd._check_long_running_scoutctl(list_processes=lambda: rows, own_pid=1)
    assert len(warnings) == 1 and "pid 57" in warnings[0]


# --- a `claude setup-token` left running with no scoutctl around it ----------------------


@pytest.mark.parametrize(
    "command",
    [
        "/opt/bin/claude setup-token",
        "claude setup-token",
        "/made/up/.local/share/claude/versions/2.1.337 setup-token",
        "node /usr/lib/node_modules/@anthropic-ai/claude-code/cli.js setup-token",
    ],
)
def test_an_orphaned_claude_setup_token_is_listed(command: str) -> None:
    rows = [ProcessRow(60, timedelta(hours=29), command, ppid=1)]
    warnings, notes = bd._check_long_running_scoutctl(list_processes=lambda: rows, own_pid=1)
    assert warnings == []
    assert len(notes) == 1 and "pid 60" in notes[0] and "29 h" in notes[0] and "setup-token" in notes[0]
    assert "/" not in notes[0].split(": ", 1)[1].split(")")[0]  # the program's name, not its path


def test_an_orphaned_claude_line_shows_only_its_name_and_setup_token() -> None:
    rows = [ProcessRow(61, timedelta(hours=29), "/made/up/home/.local/bin/claude setup-token", ppid=1)]
    _, notes = bd._check_long_running_scoutctl(list_processes=lambda: rows, own_pid=1)
    assert "(pid 61: claude setup-token)" in notes[0] and "/made/up" not in notes[0]


def test_a_claude_setup_token_under_its_scoutctl_is_covered_by_the_scoutctl_line() -> None:
    rows = [
        ProcessRow(70, timedelta(hours=29), "/v/bin/scoutctl auth setup-token", ppid=1),
        ProcessRow(71, timedelta(hours=29), "/opt/bin/claude setup-token", ppid=70),
    ]
    warnings, notes = bd._check_long_running_scoutctl(list_processes=lambda: rows, own_pid=1)
    assert notes == [] and len(warnings) == 1 and "pid 70" in warnings[0]


@pytest.mark.parametrize(
    ("command", "age"),
    [
        ("/opt/bin/claude setup-token", timedelta(minutes=20)),  # young: someone is signing in
        ("claude -p please run claude setup-token for me", timedelta(hours=29)),  # a prompt that mentions it
        ("/opt/bin/claude auth status", timedelta(hours=29)),
        # Interactive claude with a prompt that starts with the word: the real command takes no arguments.
        ("claude setup-token is stuck, what do I do about my sign-in", timedelta(hours=29)),
    ],
)
def test_other_claude_processes_are_left_out(command: str, age: timedelta) -> None:
    rows = [ProcessRow(80, age, command, ppid=1)]
    assert bd._check_long_running_scoutctl(list_processes=lambda: rows, own_pid=1) == ([], [])


def test_ps_that_fails_is_a_note_not_a_crash() -> None:
    warnings, notes = bd._check_long_running_scoutctl(list_processes=lambda: None, own_pid=1)
    assert warnings == [] and len(notes) == 1 and "couldn't list" in notes[0]


def test_listing_reads_ps_and_never_signals(monkeypatch: pytest.MonkeyPatch) -> None:
    calls: list[list[str]] = []

    def fake_run(argv: list[str], **kw: object) -> subprocess.CompletedProcess[str]:
        calls.append(argv)
        out = (
            "  101 1 1-02:00:00 /x/bin/scoutctl auth setup-token\n"
            "  garbage\n"
            "  9 1 soon /bin/sh\n"
            "  102 101 00:03 /bin/sh\n"
        )
        return subprocess.CompletedProcess(argv, 0, out, "")

    def no_kill(*_a: object) -> None:
        pytest.fail("the doctor must never signal a process")

    monkeypatch.setattr(bd.subprocess, "run", fake_run)
    monkeypatch.setattr(os, "kill", no_kill)
    monkeypatch.setattr(os, "killpg", no_kill)
    rows = bd._list_processes()
    assert calls and calls[0][0] == "ps"
    assert rows == [
        ProcessRow(101, timedelta(days=1, hours=2), "/x/bin/scoutctl auth setup-token", ppid=1),
        ProcessRow(102, timedelta(seconds=3), "/bin/sh", ppid=101),
    ]
    assert "ppid=" in calls[0][-1]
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
