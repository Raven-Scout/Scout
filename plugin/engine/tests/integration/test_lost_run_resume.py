"""A run cut off partway, from its death to the run that finishes it (#1181; scout/lost_runs.py).

The schedule tick, the runner, scripts/scout-lock.sh, scripts/claude-with-retry.sh and scripts/run-outcome.sh are the
real ones. Claude is a stand-in that commits, or not, and then waits to be killed; scoutctl is the engine for what
these scripts ask it here and a yes for everything else.
"""

from __future__ import annotations

import contextlib
import json
import os
import signal
import subprocess
import sys
import time
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest

from scout import lost_runs, run_steps
from scout.health import read_outcomes
from scout.schedule import Schedule, load_default_schedule
from scout.scripts import schedule_tick as st
from tests._retry_wrapper import fill, write_retry_wrapper

TEMPLATES = Path(__file__).resolve().parents[3] / "templates"
SLOT = "midday-consolidation"

# Session n: save its arguments, commit when commits[n] is 1, then hang when hang[n] is 1.
CLAUDE = """#!/bin/bash
n=$(cat "{work}/count" 2>/dev/null || echo 0); echo $((n + 1)) > "{work}/count"
printf '%s\\n' "$@" > "{work}/argv.$n"
env > "{work}/env.$n"
commits=({commits}); hang=({hang})
if [ "${{commits[$n]}}" = 1 ]; then git -C "{vault}" commit -q --allow-empty -m "kb: session $n"; fi
touch "{work}/ready.$n"
if [ "${{hang[$n]}}" = 1 ]; then sleep 300; fi
exit 0
"""
SCOUTCTL = """#!/bin/bash
case "$1 $2" in
  "model resolve") echo opus; exit 0 ;;
  "agent-runtime resolve") echo claude-code; exit 0 ;;
  "agent-runtime check") exit 2 ;;
  "run-failure "* | "budget record-run") exec "{python}" -P -m scout "$@" ;;
esac
exit 0
"""


def _exe(path: Path, text: str) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8")
    path.chmod(0o755)
    return path


class Rig:
    def __init__(self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, *, commits: list[int], hang: list[int]) -> None:
        self.vault, self.work = tmp_path / "Scout", tmp_path / "work"
        self.vault.mkdir()
        self.work.mkdir()
        old = {"GIT_AUTHOR_DATE": "@1700000000 +0000", "GIT_COMMITTER_DATE": "@1700000000 +0000"}
        self.git("init", "-q")
        self.git("config", "user.email", "test@example.com")
        self.git("config", "user.name", "Test")
        self.git("commit", "-q", "--allow-empty", "-m", "before", env=old)
        lists = {"commits": " ".join(map(str, commits)), "hang": " ".join(map(str, hang))}
        claude = _exe(tmp_path / "claude", CLAUDE.format(work=self.work, vault=self.vault, **lists))
        scoutctl = _exe(tmp_path / "bin" / "scoutctl", SCOUTCTL.format(python=sys.executable))
        values = {
            "SCOUT_DIR": str(self.vault),
            "CLAUDE_BIN": str(claude),
            "SCOUTCTL_BIN": str(scoutctl),
            "INSTANCE_NAME_LOWER": "scout",
            "INSTANCE_NAME": "Scout",
            "MAX_BUDGET": "5.00",
            "USER_NAME": "Alex",
        }
        for name, path in {
            "run-scout.sh.tmpl": self.vault / "run-scout.sh",
            "scripts/scout-lock.sh.tmpl": self.vault / "scripts" / "scout-lock.sh",
            "scripts/run-outcome.sh.tmpl": self.vault / "scripts" / "run-outcome.sh",
        }.items():
            _exe(path, fill((TEMPLATES / name).read_text(encoding="utf-8"), values))
        write_retry_wrapper(self.vault / "scripts" / "claude-with-retry.sh", self.vault)

        for name, value in {
            "SCOUT_DATA_DIR": str(self.vault),
            "SCOUT_RUN_SANDBOX": "off",
            "SCOUT_NO_CAFFEINATE": "1",
            "SCOUT_PRERUN_REFRESH": "0",
            "SCOUT_RETRY_BACKOFF_S": "0",
        }.items():
            monkeypatch.setenv(name, value)
        slot = next(s for s in load_default_schedule().values() if s.runner == "run-scout.sh")
        now = st._now()
        self.schedule = Schedule(
            {
                SLOT: slot.__class__(
                    **{f: getattr(slot, f) for f in slot.__dataclass_fields__}
                    | {
                        "key": SLOT,
                        "weekdays": ("Mon", "Tue", "Wed", "Thu", "Fri", "Sat", "Sun"),
                        "fires_at_local": f"{now - timedelta(minutes=1):%H:%M}",
                        "missed_window_hours": 6,
                        "cooldown_minutes": 0,
                    }
                )
            }
        )
        monkeypatch.setattr(st, "_load_or_default", lambda _v: self.schedule)
        monkeypatch.setattr(st, "_network_ready", lambda **_k: True)
        monkeypatch.setattr(st, "REOFFER_GAP", timedelta(0))
        monkeypatch.setattr(lost_runs, "_notify", lambda _v: None)
        monkeypatch.setattr(lost_runs.settle, "__kwdefaults__", {"now": None, "notify": lambda _v: None})

    def git(self, *args: str, env: dict[str, str] | None = None) -> str:
        done = subprocess.run(
            ["git", "-C", str(self.vault), *args],
            check=True,
            capture_output=True,
            text=True,
            env={**os.environ, **(env or {})},
        )
        return done.stdout.strip()

    def tick(self) -> dict | None:
        """Run a tick, and return the payload of the slot it started, if it did."""
        before = len(self.fired())
        st.run()
        fired = self.fired()
        return fired[-1] if len(fired) > before else None

    def fired(self) -> list[dict]:
        logs = sorted((self.vault / ".scout-logs").glob("schedule-events-*.jsonl"))
        rows = [json.loads(line) for p in logs for line in p.read_text(encoding="utf-8").splitlines()]
        assert not [r for r in rows if r["kind"] == "run.settle_failed"]
        return [r["payload"] for r in rows if r["kind"] == "slot.fired"]

    def wait(self, what, seconds: float = 60) -> None:
        end = time.monotonic() + seconds
        while not what():
            assert time.monotonic() < end, "timed out; run log:\n" + self.log()
            time.sleep(0.05)

    def in_session(self, n: int) -> None:
        self.wait((self.work / f"ready.{n}").exists)

    def ended(self, run_id: str) -> None:
        self.wait(
            lambda: any(r["run_id"] == run_id and (r["step"], r["event"]) == ("run", "end") for r in self.events())
        )
        self.wait(lambda: not (self.vault / ".scout-logs" / ".scout-session.lock").exists())

    def events(self) -> list[dict]:
        return list(run_steps.read(self.vault))

    def log(self) -> str:
        return "".join(p.read_text(encoding="utf-8") for p in sorted((self.vault / ".scout-logs").glob("scout-*.log")))

    def argv(self, n: int) -> str:
        return (self.work / f"argv.{n}").read_text(encoding="utf-8")


def _reap(pid: int) -> None:
    with contextlib.suppress(ChildProcessError):  # a later Popen reaped it already
        os.waitpid(pid, 0)


def _kill(pid: int, sig: signal.Signals) -> None:
    """End the run's whole process group, and wait until nothing of it is left (this process started the runner, so
    it reaps it)."""
    os.killpg(pid, sig)
    _reap(pid)
    end = time.monotonic() + 30
    while lost_runs._group_alive(pid):
        assert time.monotonic() < end, f"process group {pid} is still there"
        time.sleep(0.02)


def test_a_run_with_commits_is_continued_once(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    rig = Rig(tmp_path, monkeypatch, commits=[1, 0], hang=[1, 0])
    first = rig.tick()
    assert first is not None
    rig.in_session(0)
    assert rig.tick() is None  # it is going
    _kill(first["pid_spawned"], signal.SIGKILL)
    sha = rig.git("rev-parse", "HEAD")

    second = rig.tick()
    assert second is not None and (second["attempt"], second["resumes"]) == (2, first["run_id"])
    lost = read_outcomes(rig.vault)[0]
    assert (lost.run_id, lost.failure_class, lost.lost_commits) == (first["run_id"], "interrupted", 1)
    _reap(second["pid_spawned"])
    rig.ended(second["run_id"])

    prompt = rig.argv(1)
    assert "RESUMING THIS RUN. An earlier attempt of this run stopped before it finished (interrupted)." in prompt
    assert sha[:12] in prompt and "RESUMING" not in rig.argv(0)
    assert "SCOUT_RESUME_RUN" not in (rig.work / "env.1").read_text(encoding="utf-8")
    assert f"run {first['run_id']} died before it finished ===" in rig.log()
    row = read_outcomes(rig.vault)[-1]
    assert (row.run_id, row.outcome, row.resumed, row.resume_commits) == (second["run_id"], "ok", True, 1)
    assert rig.tick() is None  # done for today


def test_a_resumed_run_that_dies_too_is_not_started_again(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    rig = Rig(tmp_path, monkeypatch, commits=[1, 0, 0], hang=[1, 1, 0])
    for n in range(2):
        fired = rig.tick()
        assert fired is not None
        rig.in_session(n)
        _kill(fired["pid_spawned"], signal.SIGKILL)
    assert rig.tick() is None
    assert [(r.failure_class, r.resumed) for r in read_outcomes(rig.vault)] == [
        ("interrupted", False),
        ("interrupted", True),
    ]


def test_a_run_without_commits_starts_over_within_the_cap(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    rig = Rig(tmp_path, monkeypatch, commits=[0] * 4, hang=[1] * 4)
    for n in range(3):
        fired = rig.tick()
        assert fired is not None and fired.get("attempt", 1) == n + 1 and "resumes" not in fired
        rig.in_session(n)
        assert "RESUMING" not in rig.argv(n)
        _kill(fired["pid_spawned"], signal.SIGKILL)
    assert rig.tick() is None  # REOFFER_MAX
    assert len(read_outcomes(rig.vault)) == 3
    # No transcript says what they cost: each counts as its whole cap.
    tracker = rig.vault / ".scout-logs" / "usage-tracker.jsonl"
    rows = [json.loads(line) for line in tracker.read_text(encoding="utf-8").splitlines()]
    assert [r["budget_spent"] for r in rows if r.get("cost_source") == "cap"] == [5.0] * 3


def test_a_stop_is_left_alone_but_a_restart_is_not(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """TERM ends a runner through its EXIT trap: a restart sends it to everything, and so does a person who stops a
    run. Only a computer that started again since tells them apart."""
    rig = Rig(tmp_path, monkeypatch, commits=[1, 0], hang=[1, 0])
    first = rig.tick()
    assert first is not None
    rig.in_session(0)
    _kill(first["pid_spawned"], signal.SIGTERM)
    rig.ended(first["run_id"])
    monkeypatch.setattr(lost_runs, "boot_time", lambda: datetime.now(UTC) + timedelta(seconds=1))
    second = rig.tick()
    assert second is not None and second["resumes"] == first["run_id"]
    _reap(second["pid_spawned"])


def test_a_person_who_stops_a_run_is_not_overruled(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    rig = Rig(tmp_path, monkeypatch, commits=[1], hang=[1])
    first = rig.tick()
    assert first is not None
    rig.in_session(0)
    _kill(first["pid_spawned"], signal.SIGTERM)
    rig.ended(first["run_id"])
    assert rig.tick() is None and read_outcomes(rig.vault) == []


def test_without_an_answer_no_session_starts_from_the_top(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    rig = Rig(tmp_path, monkeypatch, commits=[0], hang=[0])
    wrapper = rig.vault / "scripts" / "claude-with-retry.sh"
    log = rig.vault / ".scout-logs" / "run.log"
    log.parent.mkdir(exist_ok=True)
    env = {**os.environ, "SCOUTCTL_BIN": str(tmp_path / "bin" / "scoutctl"), "SCOUT_RESUME_RUN": "01UNKNOWNRUN"}
    done = subprocess.run(
        [str(wrapper), str(log), str(tmp_path / "claude"), "-p", "You are Scout."], env=env, cwd=rig.vault, timeout=120
    )
    assert done.returncode == 1 and not (rig.work / "count").exists()
    assert "the run ledger has no such run) — no session" in log.read_text(encoding="utf-8")


def test_the_session_gets_what_the_dead_run_left_of_its_budget(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    rig = Rig(tmp_path, monkeypatch, commits=[1, 0], hang=[1, 0])
    first = rig.tick()
    assert first is not None
    rig.in_session(0)
    argv = rig.argv(0).split("\n")
    name, asked = argv[argv.index("--name") + 1], argv[argv.index("--max-budget-usd") + 1]
    assert asked == "5.00"
    from scout.scripts import run_cost

    folder = run_cost.projects_dir() / "".join(c if c.isalnum() else "-" for c in str(rig.vault))
    folder.mkdir(parents=True)
    rows = [{"type": "custom-title", "customTitle": name}, {"type": "cost-state", "totalCostUSD": 3.5}]
    (folder / "s.jsonl").write_text("".join(json.dumps(r) + "\n" for r in rows), encoding="utf-8")
    _kill(first["pid_spawned"], signal.SIGKILL)
    second = rig.tick()
    assert second is not None
    _reap(second["pid_spawned"])
    argv = rig.argv(1).split("\n")
    assert argv[argv.index("--max-budget-usd") + 1] == "1.50"
    assert "=== This session's budget: $1.50 ($5.00 less what that run spent) ===" in rig.log()
