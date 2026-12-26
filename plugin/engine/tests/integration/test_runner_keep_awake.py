"""Every runner holds an idle-sleep assertion from before the lock wait to its exit (scout_keep_awake).

claude-with-retry.sh only covers the session itself (#210). The gate probe, the pre-filter and the commit ran
bare, so a slot fired in a one-minute maintenance wake lost the machine to sleep mid-probe and was skipped as
"gates not loaded" (2026-11-29). The power tools are the recording stand-ins from tests/conftest.py.
"""

from __future__ import annotations

import os
import re
import subprocess
import time
from pathlib import Path

import pytest

REPO_ROOT = Path(__file__).resolve().parents[3]  # …/plugin
TEMPLATES = REPO_ROOT / "templates"
RUNNERS = ("run-scout.sh.tmpl", "run-dreaming.sh.tmpl", "run-research.sh.tmpl", "run-respond.sh.tmpl")


def _lock_lib(tmp_path: Path) -> Path:
    text = (TEMPLATES / "scripts" / "scout-lock.sh.tmpl").read_text(encoding="utf-8")
    text = text.replace("{{INSTANCE_NAME_LOWER}}", "scout").replace("{{INSTANCE_NAME}}", "Scout")
    assert "{{" not in text
    out = tmp_path / "scout-lock.sh"
    out.write_text(text, encoding="utf-8")
    return out


def _run(tmp_path: Path, env: dict[str, str]) -> int:
    """Source the lock library in a runner-like shell, call scout_keep_awake, print the shell's PID."""
    logs = tmp_path / "logs"
    logs.mkdir(exist_ok=True)
    script = (
        "set -euo pipefail\n"
        f'SCOUT_DIR="{tmp_path}"; LOG_DIR="{logs}"; LOG_FILE="{logs}/run.log"\n'
        f'LOCK_FILE="{logs}/.scout-session.lock"; MODE=test; RUN_START=$(date +%s); RUNNER_KIND=scout\n'
        f'. "{_lock_lib(tmp_path)}"\n'
        "scout_keep_awake\n"
        "echo $$\n"
        "sleep 0.5\n"
    )
    out = subprocess.run(
        ["bash", "-c", script], env={**os.environ, **env}, capture_output=True, text=True, timeout=30, check=True
    )
    return int(out.stdout.strip())


def _wait_for(record: Path, timeout_s: float = 5.0) -> str:
    deadline = time.monotonic() + timeout_s
    while time.monotonic() < deadline:
        if record.exists() and record.read_text().strip():
            return record.read_text()
        time.sleep(0.05)
    return record.read_text() if record.exists() else ""


def test_the_assertion_waits_on_the_runner_itself(tmp_path: Path, power_assertions: Path) -> None:
    pid = _run(tmp_path, {"SCOUT_NO_CAFFEINATE": "0"})
    assert f"caffeinate -i -m -s -w {pid}" in _wait_for(power_assertions).splitlines()


def test_scout_no_caffeinate_takes_none(tmp_path: Path, power_assertions: Path) -> None:
    _run(tmp_path, {"SCOUT_NO_CAFFEINATE": "1"})
    time.sleep(0.3)
    assert not power_assertions.exists()


@pytest.mark.parametrize("runner", RUNNERS)
def test_every_runner_keeps_awake_before_it_waits_for_the_lock(runner: str) -> None:
    text = (TEMPLATES / runner).read_text(encoding="utf-8")
    assert re.search(
        r'^\. "\$LOCK_LIB"\nscout_run_begin\nscout_keep_awake\nif ! scout_step lock scout_lock_acquire; then$',
        text,
        re.M,
    ), runner
