"""`scoutctl auth keep-login`: the login is checked outside the sandbox while a run is going (#893).

Every `claude` here is a fake script; nothing reaches Anthropic and no real login is touched.
"""

from __future__ import annotations

import os
import signal
import subprocess
import sys
from pathlib import Path

import pytest

from scout import run_login_keep as keep
from scout import run_login_refresh as rlr
from tests._waits import wait_until


def _fake_claude(tmp_path: Path, body: str) -> tuple[Path, Path]:
    calls = tmp_path / "calls"
    path = tmp_path / "fake-claude"
    path.write_text(f'#!/bin/bash\necho "$*" >> "{calls}"\n{body}', encoding="utf-8")
    path.chmod(0o755)
    return path, calls


def _start(tmp_path: Path, claude: Path, *, every: float = 0.1, parent: int | None = None) -> subprocess.Popen[str]:
    code = (
        "from scout.run_login_keep import keep_login\n"
        f"keep_login(claude_bin={str(claude)!r}, parent={parent or os.getpid()}, every={every})\n"
    )
    env = {"PATH": os.environ["PATH"], "HOME": str(tmp_path / "home")}
    return subprocess.Popen([sys.executable, "-c", code], env=env, stdout=subprocess.PIPE, text=True)


def _lines(path: Path) -> list[str]:
    return path.read_text().splitlines() if path.exists() else []


def test_it_checks_again_and_again_without_a_model_call_until_it_is_stopped(tmp_path: Path) -> None:
    claude, calls = _fake_claude(tmp_path, "exit 0\n")
    proc = _start(tmp_path, claude)
    try:
        wait_until(lambda: len(_lines(calls)) >= 3, timeout=60, message="three checks")
    finally:
        proc.send_signal(signal.SIGTERM)
        out, _ = proc.communicate(timeout=60)
    assert proc.returncode == 0
    assert set(_lines(calls)) == {"plugin list --json"}
    assert out == ""


def test_it_ends_with_the_run_that_started_it(tmp_path: Path) -> None:
    claude, _ = _fake_claude(tmp_path, "exit 0\n")
    wrapper = subprocess.Popen(["sleep", "300"])
    proc = _start(tmp_path, claude, parent=wrapper.pid)
    wrapper.kill()
    wrapper.wait()
    assert proc.wait(timeout=60) == 0
    assert proc.stdout is not None
    proc.stdout.close()


def test_a_stop_during_a_check_leaves_nothing_running(tmp_path: Path) -> None:
    pid_file = tmp_path / "pid"
    claude, _ = _fake_claude(tmp_path, f'echo $$ > "{pid_file}"\nexec sleep 300\n')
    proc = _start(tmp_path, claude)
    wait_until(lambda: bool(_lines(pid_file)), timeout=60, message="a check under way")
    proc.send_signal(signal.SIGTERM)
    out, _ = proc.communicate(timeout=60)
    assert proc.returncode == 0
    assert out == ""
    assert not keep._alive(int(_lines(pid_file)[0]))


@pytest.fixture
def played(monkeypatch: pytest.MonkeyPatch) -> dict:
    """keep_login on a clock of its own: `run(outcomes, slept=…)` gives the seconds each check was made at, and what
    was logged. The run ends once every outcome is used."""

    def run(outcomes: list[str], *, jump: tuple[float, float] | None = None) -> tuple[list[float], list[str]]:
        now = [1000.0]
        at: list[float] = []
        said: list[str] = []
        left = list(outcomes)
        jumps = [jump] if jump else []

        def sleep(seconds: float) -> None:
            now[0] += seconds
            if jumps and now[0] - 1000 >= jumps[0][0]:
                now[0] += jumps.pop()[1]

        def check(**_kw: object) -> rlr.RefreshResult:
            at.append(now[0] - 1000)
            return rlr.RefreshResult(left.pop(0), None, "why")

        monkeypatch.setattr(keep.time, "time", lambda: now[0])
        monkeypatch.setattr(keep.time, "sleep", sleep)
        monkeypatch.setattr(keep.refresh, "refresh_login", check)
        monkeypatch.setattr(keep, "_alive", lambda _pid: bool(left))
        keep.keep_login(claude_bin="claude", parent=1, say=said.append)
        return at, said

    return {"run": run}


def test_a_check_is_due_every_three_minutes_inside_the_five_claude_code_renews_in(played: dict) -> None:
    at, said = played["run"](["ok", "ok", "ok"])
    assert at == [180, 360, 540]
    assert said == []


def test_a_failed_check_is_tried_again_soon_and_logged_once(played: dict) -> None:
    at, said = played["run"](["failed", "timed_out", "ok", "failed"])
    assert at == [180, 210, 240, 420]
    line = "=== Claude sign-in: couldn't check the login while the run was going (why) ==="
    assert said == [line, line]  # one for each row of failures


def test_after_the_computer_slept_a_check_is_due_at_once(played: dict) -> None:
    at, _ = played["run"](["ok"], jump=(10, 3600))
    assert at == [3610]


def test_a_clock_set_back_does_not_stop_the_checks(played: dict) -> None:
    at, _ = played["run"](["ok"], jump=(10, -86400))
    assert at == [10 - 86400]


def test_a_run_on_a_token_has_nothing_to_keep(played: dict) -> None:
    at, said = played["run"](["skipped", "ok"])
    assert at == [180]
    assert said == []
