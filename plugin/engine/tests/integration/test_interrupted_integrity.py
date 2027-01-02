"""A run cut off mid-session still gets its integrity check (spec 2026-11-15 §13; scout/sandbox/run_check.py).

The runner, scripts/scout-lock.sh, scripts/claude-with-retry.sh and scripts/run-outcome.sh are the real ones, and so
are ``scoutctl sandbox snapshot`` and ``verify``. Claude is a stand-in that commits a changed runner script and then
waits to be killed.
"""

from __future__ import annotations

import os
import signal
import subprocess
import sys
import time
from pathlib import Path

import pytest

from scout import lost_runs
from scout.health import read_outcomes
from scout.sandbox import run_check
from scout.schedule import Schedule
from scout.scripts import schedule_tick as st
from tests._retry_wrapper import fill, write_retry_wrapper

TEMPLATES = Path(__file__).resolve().parents[3] / "templates"
PROTECTED = "scripts/claude-with-retry.sh"

# Session n. The first commits a changed copy of a protected file, leaving the file on disk alone (what git's
# carve-outs allow a sandboxed run), and hangs; the others do nothing.
CLAUDE = """#!/bin/bash
n=$(cat "{work}/count" 2>/dev/null || echo 0); echo $((n + 1)) > "{work}/count"
if [ "$n" = 0 ]; then
  blob=$(echo changed | git -C "{vault}" hash-object -w --stdin)
  git -C "{vault}" update-index --cacheinfo "100755,$blob,{protected}"
  git -C "{vault}" commit -q -m "kb: session"
  touch "{work}/ready"
  sleep 300
fi
exit 0
"""
SCOUTCTL = """#!/bin/bash
case "$1 $2" in
  "model resolve") echo opus; exit 0 ;;
  "agent-runtime resolve") echo claude-code; exit 0 ;;
  "agent-runtime check") exit 2 ;;
  "sandbox snapshot" | "sandbox verify") exec "{python}" -P "{work}/engine.py" "$@" ;;
esac
exit 0
"""
# The engine, with its owner store under the scratch HOME instead of the account's.
ENGINE = """import os, sys
from pathlib import Path
from scout.kb import hook_paths
hook_paths.account_home = lambda: Path(os.environ["HOME"])
from scout.cli import app
app()
"""


def _exe(path: Path, text: str) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8")
    path.chmod(0o755)
    return path


class Rig:
    def __init__(self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
        self.vault, self.work = tmp_path / "Scout", tmp_path / "work"
        self.vault.mkdir()
        self.work.mkdir()
        (tmp_path / "home").mkdir()
        claude = _exe(tmp_path / "claude", CLAUDE.format(work=self.work, vault=self.vault, protected=PROTECTED))
        (self.work / "engine.py").write_text(ENGINE, encoding="utf-8")
        scoutctl = _exe(tmp_path / "bin" / "scoutctl", SCOUTCTL.format(python=sys.executable, work=self.work))
        values = {
            "SCOUT_DIR": str(self.vault),
            "CLAUDE_BIN": str(claude),
            "SCOUTCTL_BIN": str(scoutctl),
            "INSTANCE_NAME_LOWER": "scout",
            "INSTANCE_NAME": "Scout",
            "MAX_BUDGET": "5.00",
            "USER_NAME": "Alex",
        }
        for name in ("run-scout.sh", "scripts/scout-lock.sh", "scripts/run-outcome.sh"):
            _exe(self.vault / name, fill((TEMPLATES / f"{name}.tmpl").read_text(encoding="utf-8"), values))
        write_retry_wrapper(self.vault / PROTECTED, self.vault)
        for name, value in {
            "HOME": str(tmp_path / "home"),
            "SCOUT_DATA_DIR": str(self.vault),
            "SCOUT_RUN_SANDBOX": "off",
            "SCOUT_NO_CAFFEINATE": "1",
            "SCOUT_PRERUN_REFRESH": "0",
            "SCOUT_RETRY_BACKOFF_S": "0",
        }.items():
            monkeypatch.setenv(name, value)
        (self.vault / ".gitignore").write_text(".scout-logs/\n", encoding="utf-8")
        self.git("init", "-q", "-b", "main")
        self.git("config", "user.email", "test@example.com")
        self.git("config", "user.name", "Test")
        self.git("add", "-A")
        self.git("commit", "-q", "-m", "seed")

    def git(self, *args: str) -> str:
        done = subprocess.run(["git", "-C", str(self.vault), *args], check=True, capture_output=True, text=True)
        return done.stdout.strip()

    def run(self) -> subprocess.Popen[bytes]:
        return subprocess.Popen(
            [str(self.vault / "run-scout.sh")],
            start_new_session=True,
            stdin=subprocess.DEVNULL,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
        )

    def cut_off(self) -> None:
        """A run that is killed, with everything it started, in the middle of its session."""
        proc = self.run()
        end = time.monotonic() + 60
        while not (self.work / "ready").exists():
            assert time.monotonic() < end and proc.poll() is None, self.log()
            time.sleep(0.05)
        os.killpg(proc.pid, signal.SIGKILL)
        proc.wait(timeout=30)
        while run_check._group_alive(proc.pid):
            assert time.monotonic() < end, "something of the run is still there"
            time.sleep(0.02)

    def log(self) -> str:
        return "".join(p.read_text(encoding="utf-8") for p in sorted((self.vault / ".scout-logs").glob("scout-*.log")))


def test_the_next_run_checks_what_a_cut_off_run_left(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    rig = Rig(tmp_path, monkeypatch)
    before = rig.git("rev-parse", f"HEAD:{PROTECTED}")
    rig.cut_off()
    assert rig.git("rev-parse", f"HEAD:{PROTECTED}") != before
    assert rig.run().wait(timeout=90) == 0
    assert (rig.git("rev-parse", f"HEAD:{PROTECTED}"), rig.git("rev-parse", f":{PROTECTED}")) == (before, before)
    row = read_outcomes(rig.vault)[-1]
    assert (row.outcome, row.integrity) == ("ok", "restored"), rig.log()

    # Said once: the run after that is clean.
    assert rig.run().wait(timeout=90) == 0
    assert read_outcomes(rig.vault)[-1].integrity == "clean", rig.log()


def test_a_real_tick_checks_it_before_any_run_starts(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    rig = Rig(tmp_path, monkeypatch)
    before = rig.git("rev-parse", f"HEAD:{PROTECTED}")
    rig.cut_off()
    monkeypatch.setattr(st, "_load_or_default", lambda _v: Schedule({}))
    st.run()
    assert rig.git("rev-parse", f"HEAD:{PROTECTED}") == before
    assert not rig.run().wait(timeout=90)
    assert read_outcomes(rig.vault)[-1].integrity == "restored", rig.log()


def test_the_restore_is_not_one_of_the_cut_off_runs_commits(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    rig = Rig(tmp_path, monkeypatch)
    before = rig.git("rev-parse", f"HEAD:{PROTECTED}")
    # A commit is dated to the second, and the seed must be older than the run.
    time.sleep(1.1)
    rig.cut_off()
    monkeypatch.setattr(st, "_load_or_default", lambda _v: Schedule({}))
    monkeypatch.setattr(lost_runs.settle, "__kwdefaults__", {"now": None, "notify": lambda _v: None})
    st.run()
    assert rig.git("rev-parse", f"HEAD:{PROTECTED}") == before
    (row,) = read_outcomes(rig.vault)
    assert (row.failure_class, row.lost_commits) == ("interrupted", 1)
