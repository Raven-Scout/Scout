"""claude-with-retry.sh resumes a run that died after its first commit, at most once (#937; scout/run_resume.py).

The wrapper is rendered into a git vault and driven with a fake `claude` that, per attempt, may make a commit, then
prints a line and exits with a code. The stand-in `scoutctl` runs this checkout's engine for `run-failure` (the
verdict from scout/run_failure.py, then the resume decision and prompt) and does nothing for anything else.
"""

from __future__ import annotations

import json
import os
import subprocess
import time
from pathlib import Path

import pytest

from tests._run_failure import engine_scoutctl

REPO_ROOT = Path(__file__).resolve().parents[3]  # …/plugin
TEMPLATE = REPO_ROOT / "templates" / "scripts" / "claude-with-retry.sh.tmpl"
RUN_ID = "run-20261222-0800-abcd"

# Attempt n: save argv, commit when commits[n-1] is 1, print outputs[n-1], exit codes[n-1].
FAKE_CLAUDE = """#!/bin/bash
n=$(cat "{counter}" 2>/dev/null || echo 0); n=$((n + 1)); echo "$n" > "{counter}"
printf '%s\\n' "$@" > "{work}/argv.$n"
commits=({commits}); outputs=({outputs}); codes=({codes})
if [ "${{commits[$((n - 1))]}}" = 1 ]; then
  git -C "{vault}" commit -q --allow-empty -m "kb: attempt $n update"
fi
echo "${{outputs[$((n - 1))]}}"
exit "${{codes[$((n - 1))]}}"
"""

TRANSIENT = "API Error: Connection closed mid-response. The response above may be incomplete."
CRASH = "Error: something else went wrong"
USAGE_LIMIT = "You've hit your session limit · resets 3pm"


@pytest.fixture(autouse=True)
def _quiet_notifier(tmp_path_factory: pytest.TempPathFactory, monkeypatch: pytest.MonkeyPatch) -> None:
    quiet = tmp_path_factory.mktemp("quiet-notifier")
    for name in ("osascript", "notify-send"):
        p = quiet / name
        p.write_text("#!/bin/bash\nexit 0\n", encoding="utf-8")
        p.chmod(0o755)
    monkeypatch.setenv("PATH", f"{quiet}{os.pathsep}{os.environ['PATH']}")


def _exe(path: Path, body: str) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(body, encoding="utf-8")
    path.chmod(0o755)
    return path


class Rig:
    def __init__(self, tmp_path: Path, *, commits: list[int], outputs: list[str], codes: list[int]) -> None:
        self.home = tmp_path / "home"
        self.home.mkdir()
        self.vault = tmp_path / "Scout"
        (self.vault / ".scout-logs").mkdir(parents=True)
        for args in (["init", "-q"], ["config", "user.email", "test@example.com"], ["config", "user.name", "Test"]):
            subprocess.run(["git", "-C", str(self.vault), *args], check=True)
        # An hour before the run, so it is outside the run's window.
        hour_ago = f"@{int(time.time()) - 3600}"
        subprocess.run(
            ["git", "-C", str(self.vault), "commit", "-q", "--allow-empty", "-m", "before"],
            check=True,
            env={**os.environ, "GIT_AUTHOR_DATE": hour_ago, "GIT_COMMITTER_DATE": hour_ago},
        )
        self.work = tmp_path / "work"
        self.work.mkdir()
        self.log = self.vault / ".scout-logs" / "run.log"
        text = (
            TEMPLATE.read_text(encoding="utf-8")
            .replace("{{INSTANCE_NAME}}", "Scout")
            .replace("{{SCOUT_DIR}}", str(self.vault))
        )
        self.wrapper = _exe(self.vault / "scripts" / "claude-with-retry.sh", text)
        self.scoutctl = engine_scoutctl(tmp_path / "bin" / "scoutctl")
        self.claude = _exe(
            tmp_path / "fake-claude.sh",
            FAKE_CLAUDE.format(
                counter=self.work / "count",
                work=self.work,
                vault=self.vault,
                commits=" ".join(str(c) for c in commits),
                outputs=" ".join(json.dumps(o) for o in outputs),
                codes=" ".join(str(c) for c in codes),
            ),
        )

    def run(self, **extra: str) -> subprocess.CompletedProcess[str]:
        env = {k: v for k, v in os.environ.items() if not k.startswith(("SCOUT", "CLAUDE"))}
        env.update(
            HOME=str(self.home),
            SCOUT_RETRY_BACKOFF_S="0",
            SCOUT_RETRY_MAX="2",
            SCOUT_NO_CAFFEINATE="1",
            SCOUT_PRERUN_REFRESH="0",
            SCOUT_DATA_DIR=str(self.vault),
            SCOUT_RUN_ID=RUN_ID,
            SCOUTCTL_BIN=str(self.scoutctl),
        )
        env.update(extra)
        return subprocess.run(
            [str(self.wrapper), str(self.log), str(self.claude), "--model", "opus", "-p", "You are Scout."],
            env=env,
            cwd=self.vault,
            capture_output=True,
            text=True,
            timeout=120,
        )

    def attempts(self) -> int:
        return int((self.work / "count").read_text().strip())

    def prompt_of(self, attempt: int) -> str:
        argv = (self.work / f"argv.{attempt}").read_text(encoding="utf-8")
        return argv.split("-p\n", 1)[1]

    def text(self) -> str:
        return self.log.read_text(encoding="utf-8")

    def resume_events(self) -> list[dict]:
        path = self.vault / ".scout-logs" / "run-events.jsonl"
        rows = [json.loads(line) for line in path.read_text(encoding="utf-8").splitlines()] if path.exists() else []
        return [r for r in rows if r.get("step") == "resume" and r.get("event") == "end"]


def test_a_crash_after_a_commit_is_resumed_from_that_commit(tmp_path: Path) -> None:
    rig = Rig(tmp_path, commits=[1, 0], outputs=[CRASH, "session complete"], codes=[1, 0])

    res = rig.run()

    assert res.returncode == 0, rig.text()
    assert rig.attempts() == 2
    assert rig.prompt_of(1).strip() == "You are Scout."
    resumed = rig.prompt_of(2)
    assert resumed.startswith("You are Scout.\n\n---\nRESUMING THIS RUN.") and "kb: attempt 1 update" in resumed
    assert (
        "=== Scout resume: attempt 2 continues the run from its 1 commit(s); attempt 1 stopped (unknown, exit 1) ==="
        in (rig.text())
    )
    (event,) = rig.resume_events()
    assert (event["action"], event["reason"], event["commits"], event["run_id"]) == ("resume", "resume", 1, RUN_ID)


def test_a_transient_failure_after_a_commit_resumes_instead_of_starting_over(tmp_path: Path) -> None:
    rig = Rig(tmp_path, commits=[1, 0], outputs=[TRANSIENT, "session complete"], codes=[1, 0])

    assert rig.run().returncode == 0, rig.text()
    assert "RESUMING THIS RUN." in rig.prompt_of(2) and "(cause: network)" in rig.prompt_of(2)


def test_already_resumed_once_so_the_run_stops(tmp_path: Path) -> None:
    rig = Rig(tmp_path, commits=[1, 1, 0], outputs=[TRANSIENT, TRANSIENT, "session complete"], codes=[1, 1, 0])

    res = rig.run(SCOUT_RETRY_MAX="3")

    assert res.returncode == 1 and rig.attempts() == 2, rig.text()
    text = rig.text()
    assert "the run was resumed once already; starting again from the top would redo its 2 commit(s)." in text
    assert text.rstrip().endswith("=== Resumed once already — no retry (exit 1) ===")
    assert [e["action"] for e in rig.resume_events()] == ["resume", "stop"]


def test_a_resume_may_go_one_attempt_past_the_cap(tmp_path: Path) -> None:
    rig = Rig(tmp_path, commits=[0, 1, 0], outputs=[TRANSIENT, CRASH, "session complete"], codes=[1, 1, 0])

    res = rig.run()

    assert res.returncode == 0 and rig.attempts() == 3, rig.text()
    assert rig.prompt_of(2).strip() == "You are Scout."  # no commits yet: a plain retry
    assert "RESUMING THIS RUN." in rig.prompt_of(3)


def test_no_commits_so_no_resume(tmp_path: Path) -> None:
    rig = Rig(tmp_path, commits=[0, 0], outputs=[CRASH, "session complete"], codes=[1, 0])

    res = rig.run()

    assert res.returncode == 1 and rig.attempts() == 1
    assert "=== Failure not classified as transient — no retry (exit 1) ===" in rig.text()
    assert rig.resume_events() == []


def test_a_transient_failure_without_commits_still_starts_over(tmp_path: Path) -> None:
    rig = Rig(tmp_path, commits=[0, 0], outputs=[TRANSIENT, "session complete"], codes=[1, 0])

    assert rig.run().returncode == 0
    assert rig.prompt_of(2).strip() == "You are Scout."
    assert "Transient API error detected" in rig.text()


def test_resuming_can_be_turned_off(tmp_path: Path) -> None:
    rig = Rig(tmp_path, commits=[1, 0], outputs=[CRASH, "session complete"], codes=[1, 0])

    res = rig.run(SCOUT_RETRY_RESUME="0")

    assert res.returncode == 1 and rig.attempts() == 1
    assert "=== Failure not classified as transient — no retry (exit 1) ===" in rig.text()


def test_an_attempt_stopped_by_a_signal_is_never_resumed(tmp_path: Path) -> None:
    rig = Rig(tmp_path, commits=[1, 0], outputs=[CRASH, "session complete"], codes=[143, 0])

    res = rig.run()

    assert res.returncode == 143 and rig.attempts() == 1
    assert "Scout resume" not in rig.text()


def test_a_usage_limit_after_a_commit_is_not_resumed(tmp_path: Path) -> None:
    rig = Rig(tmp_path, commits=[1, 0], outputs=[USAGE_LIMIT, "ok"], codes=[1, 0])

    res = rig.run()

    assert res.returncode == 1 and rig.attempts() == 1
    assert "=== Claude usage limit — no retry (exit 1) ===" in rig.text()


def test_a_rejected_login_after_a_commit_is_not_resumed(tmp_path: Path) -> None:
    rig = Rig(tmp_path, commits=[1, 0], outputs=["API Error: 401", "ok"], codes=[1, 0])

    res = rig.run()

    assert res.returncode == 1 and rig.attempts() == 1
    assert "=== Authentication failure (HTTP 401/403) — no retry (exit 1) ===" in rig.text()
    assert "Scout resume" not in rig.text()


def test_retries_off_means_no_resume(tmp_path: Path) -> None:
    rig = Rig(tmp_path, commits=[1, 0], outputs=[CRASH, "ok"], codes=[1, 0])

    res = rig.run(SCOUT_RETRY_DISABLE="1")

    assert res.returncode == 1 and rig.attempts() == 1
    assert "Scout resume" not in rig.text()
