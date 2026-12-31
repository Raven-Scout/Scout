"""claude-with-retry.sh resumes a run that died after its first commit, at most once (#937; scout/run_resume.py).

The wrapper is rendered into a git vault and driven with a fake `claude` that, per attempt, may make a commit, then
prints a line and exits with a code. The stand-in `scoutctl` runs this checkout's engine for `run-failure` (the
verdict from scout/run_failure.py, then the resume decision) and does nothing for anything else, unless a test gives
it more to do. No broker runs here, so the run's commits are the ones that landed while it ran (the window): which
commits a broker's record names is tested in tests/unit/test_run_resume.py.
"""

from __future__ import annotations

import json
import os
import subprocess
import time
from pathlib import Path

import pytest

from scout import run_resume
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
ORG_SETTINGS = "Claude Code is still loading your organization's settings. Try again in a moment."
RACE = "Claude Code couldn't verify your sign-in with Anthropic yet: the sign-in token was still being refreshed."
# `auth refresh-login` answering "rejected" (its exit 5): the login has ended.
REFRESH_REJECTED = 'if [ "$1 $2" = "auth refresh-login" ]; then echo "Claude rejected the login"; exit 5; fi\n'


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


def _before_engine(scoutctl: Path, body: str) -> None:
    """Put ``body`` in the stand-in ahead of its engine call, so it can answer a `run-failure` command itself."""
    text = scoutctl.read_text(encoding="utf-8").replace("#!/bin/bash\n", "#!/bin/bash\n" + body, 1)
    scoutctl.write_text(text, encoding="utf-8")


def _git(vault: Path, *args: str, at: int | None = None) -> str:
    env = {**os.environ, **({"GIT_AUTHOR_DATE": f"@{at}", "GIT_COMMITTER_DATE": f"@{at}"} if at else {})}
    return subprocess.run(
        ["git", "-C", str(vault), *args], check=True, capture_output=True, text=True, env=env
    ).stdout.strip()


class Rig:
    def __init__(
        self,
        tmp_path: Path,
        *,
        commits: list[int],
        outputs: list[str],
        codes: list[int],
        scoutctl_body: str = "",
    ) -> None:
        self.home = tmp_path / "home"
        self.home.mkdir()
        self.vault = tmp_path / "Scout"
        (self.vault / ".scout-logs").mkdir(parents=True)
        for args in (["init", "-q"], ["config", "user.email", "test@example.com"], ["config", "user.name", "Test"]):
            _git(self.vault, *args)
        # An hour before the run, so it is outside the run's window.
        _git(self.vault, "commit", "-q", "--allow-empty", "-m", "before", at=int(time.time()) - 3600)
        self.before = _git(self.vault, "rev-parse", "HEAD")
        self.work = tmp_path / "work"
        self.work.mkdir()
        self.log = self.vault / ".scout-logs" / "run.log"
        text = (
            TEMPLATE.read_text(encoding="utf-8")
            .replace("{{INSTANCE_NAME}}", "Scout")
            .replace("{{SCOUT_DIR}}", str(self.vault))
        )
        self.wrapper = _exe(self.vault / "scripts" / "claude-with-retry.sh", text)
        self.scoutctl = engine_scoutctl(tmp_path / "bin" / "scoutctl", scoutctl_body)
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

    def run(self, *args: str, **extra: str) -> subprocess.CompletedProcess[str]:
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
        argv = list(args) or ["--model", "opus", "-p", "You are Scout."]
        return subprocess.run(
            [str(self.wrapper), str(self.log), str(self.claude), *argv],
            env=env,
            cwd=self.vault,
            capture_output=True,
            text=True,
            timeout=120,
        )

    def attempts(self) -> int:
        return int((self.work / "count").read_text().strip())

    def argv_of(self, attempt: int) -> list[str]:
        return (self.work / f"argv.{attempt}").read_text(encoding="utf-8").split("\n")

    def prompt_of(self, attempt: int) -> str:
        argv = (self.work / f"argv.{attempt}").read_text(encoding="utf-8")
        return argv.rsplit("-p\n", 1)[1]

    def text(self) -> str:
        return self.log.read_text(encoding="utf-8")

    def resume_events(self) -> list[dict]:
        path = self.vault / ".scout-logs" / "run-events.jsonl"
        rows = [json.loads(line) for line in path.read_text(encoding="utf-8").splitlines()] if path.exists() else []
        return [r for r in rows if r.get("step") == "resume" and r.get("event") == "end"]

    def recalled(self) -> int | None:
        env = {"SCOUT_STATE_DIR": str(self.home / ".local" / "state" / "scout")}
        old = {k: os.environ.get(k) for k in env}
        os.environ.update(env)
        try:
            return run_resume.recalled(self.vault, self.log, started=int(time.time()) - 600)
        finally:
            for k, v in old.items():
                if v is None:
                    os.environ.pop(k, None)
                else:
                    os.environ[k] = v


def test_a_crash_after_a_commit_is_resumed_from_that_commit(tmp_path: Path) -> None:
    rig = Rig(tmp_path, commits=[1, 0], outputs=[CRASH, "session complete"], codes=[1, 0])

    res = rig.run()

    assert res.returncode == 0, rig.text()
    assert rig.attempts() == 2
    assert rig.prompt_of(1).strip() == "You are Scout."
    resumed = rig.prompt_of(2)
    first = _git(rig.vault, "rev-parse", "HEAD")
    assert resumed.startswith("You are Scout.\n\n---\nRESUMING THIS RUN.")
    assert "(unknown)" in resumed and first[:12] in resumed
    assert f"scoutctl kb delta --since {rig.before}" in resumed
    assert "kb: attempt 1 update" not in resumed  # shas only: nothing a commit says
    assert "some may not be yours" in resumed  # no broker: the window, worded as such
    assert (
        "=== Scout resume: attempt 2 continues the run from its 1 commit(s); attempt 1 stopped (unknown, exit 1) ==="
        in rig.text()
    )
    (event,) = rig.resume_events()
    assert (event["action"], event["commits"], event["attempt"], event["run_id"]) == ("resume", 1, 1, RUN_ID)
    assert rig.recalled() == 1


def test_a_transient_failure_after_a_commit_resumes_instead_of_starting_over(tmp_path: Path) -> None:
    rig = Rig(tmp_path, commits=[1, 0], outputs=[TRANSIENT, "session complete"], codes=[1, 0])

    assert rig.run().returncode == 0, rig.text()
    assert "RESUMING THIS RUN." in rig.prompt_of(2) and "(network)" in rig.prompt_of(2)
    assert "Transient API error detected" in rig.text()  # the verdict's backoff, as before


def test_already_resumed_once_so_the_run_stops(tmp_path: Path) -> None:
    rig = Rig(tmp_path, commits=[1, 1, 0], outputs=[TRANSIENT, TRANSIENT, "session complete"], codes=[1, 1, 0])

    res = rig.run(SCOUT_RETRY_MAX="3")

    assert res.returncode == 1 and rig.attempts() == 2, rig.text()
    text = rig.text()
    assert "the run was resumed once already; starting again from the top would redo its 2 commit(s)." in text
    assert text.rstrip().endswith("=== Resumed once already — no retry (exit 1) ===")
    assert [e["action"] for e in rig.resume_events()] == ["resume", "stop"]


def test_the_wrapper_resumes_once_whatever_the_engine_says(tmp_path: Path) -> None:
    """An engine that always answers resume still gets one resume: the wrapper counts its own."""
    always = (
        'if [ "$1 $2" = "run-failure resume" ]; then\n'
        "  printf 'action=resume\\ncommits=1\\nexact=0\\nsince=\\nshas=abcdef123456\\nwhy=x\\n'; exit 0\n"
        "fi\n"
    )
    rig = Rig(tmp_path, commits=[0] * 12, outputs=[CRASH] * 12, codes=[1] * 12)
    _before_engine(rig.scoutctl, always)

    res = rig.run()

    assert res.returncode == 1 and rig.attempts() == 2, rig.text()
    assert rig.text().rstrip().endswith("=== Resumed once already — no retry (exit 1) ===")
    # No `since` (the run's first commit is the vault's root): the hours since the first attempt, as a duration.
    assert "`scoutctl kb delta --since 1h` first" in rig.prompt_of(2)


def test_a_resume_may_go_one_attempt_past_the_cap(tmp_path: Path) -> None:
    rig = Rig(tmp_path, commits=[0, 1, 0], outputs=[TRANSIENT, CRASH, "session complete"], codes=[1, 1, 0])

    res = rig.run()

    assert res.returncode == 0 and rig.attempts() == 3, rig.text()
    assert rig.prompt_of(2).strip() == "You are Scout."  # no commits yet: a plain retry
    assert "RESUMING THIS RUN." in rig.prompt_of(3)


def test_the_resumed_attempt_gets_the_reduced_budget(tmp_path: Path) -> None:
    cap = 'if [ "$1 $2" = "budget record-attempt" ]; then echo 1.25; exit 0; fi\n'
    rig = Rig(tmp_path, commits=[1, 0], outputs=[CRASH, "ok"], codes=[1, 0], scoutctl_body=cap)

    res = rig.run("--name", "scout-test", "--max-budget-usd", "5", "-p", "You are Scout.")

    assert res.returncode == 0, rig.text()
    argv = rig.argv_of(2)
    assert argv[argv.index("--max-budget-usd") + 1] == "1.25"
    # The same --name: the run's instruction reads (#1207) find its last attempt by it, so a resume is one run.
    assert argv[argv.index("--name") + 1] == "scout-test"
    assert "RESUMING THIS RUN." in rig.prompt_of(2)


def test_the_note_goes_to_the_last_prompt(tmp_path: Path) -> None:
    rig = Rig(tmp_path, commits=[1, 0], outputs=[CRASH, "ok"], codes=[1, 0])

    assert rig.run("-p", "an earlier -p", "--model", "opus", "-p", "You are Scout.").returncode == 0, rig.text()
    argv = rig.argv_of(2)
    assert argv[argv.index("-p") + 1] == "an earlier -p"
    assert rig.prompt_of(2).startswith("You are Scout.\n\n---\nRESUMING THIS RUN.")


def test_with_no_prompt_to_note_a_transient_failure_retries_as_before(tmp_path: Path) -> None:
    rig = Rig(tmp_path, commits=[1, 0], outputs=[TRANSIENT, "ok"], codes=[1, 0])

    res = rig.run("--model", "opus")

    assert res.returncode == 0 and rig.attempts() == 2, rig.text()
    assert "=== No prompt to add the resume note to: the retry starts the run again ===" in rig.text()
    assert "Scout resume:" not in rig.text() and rig.resume_events() == []


def test_with_no_prompt_to_note_a_crash_stops(tmp_path: Path) -> None:
    rig = Rig(tmp_path, commits=[1, 0], outputs=[CRASH, "ok"], codes=[1, 0])

    res = rig.run("--model", "opus")

    assert res.returncode == 1 and rig.attempts() == 1, rig.text()
    assert rig.text().rstrip().endswith("=== No resume prompt — no retry (exit 1) ===")


def test_a_commit_before_the_first_attempt_is_not_the_runs(tmp_path: Path) -> None:
    """A pre-session hook committed after the run started, but before the wrapper's first attempt."""
    rig = Rig(tmp_path, commits=[0, 0], outputs=[CRASH, "ok"], codes=[1, 0])
    now = int(time.time())
    _git(rig.vault, "commit", "-q", "--allow-empty", "-m", "hook: snapshot", at=now - 30)

    res = rig.run(SCOUT_RUN_STARTED=str(now - 120))

    assert res.returncode == 1 and rig.attempts() == 1, rig.text()
    assert "Scout resume" not in rig.text()


def test_a_hanging_resume_call_is_stopped_and_the_verdict_decides(tmp_path: Path) -> None:
    hang = 'if [ "$1 $2" = "run-failure resume" ]; then sleep 60; fi\n'
    rig = Rig(tmp_path, commits=[1, 0], outputs=[CRASH, "ok"], codes=[1, 0])
    _before_engine(rig.scoutctl, hang)
    started = time.monotonic()

    res = rig.run(SCOUT_RUN_FAILURE_TIMEOUT_S="1")

    assert time.monotonic() - started < 30
    assert res.returncode == 1 and rig.attempts() == 1, rig.text()
    assert "=== Failure not classified as transient — no retry (exit 1) ===" in rig.text()


def test_a_resume_the_login_refresh_ends_is_never_recorded(tmp_path: Path) -> None:
    """The race's refresh finds the login ended: the run stops before the resumed attempt, so nothing says it ran."""
    rig = Rig(tmp_path, commits=[1, 0], outputs=[RACE, "ok"], codes=[1, 0], scoutctl_body=REFRESH_REJECTED)
    own_commit = (
        'if [ "$1 $2" = "run-failure resume" ]; then\n'
        "  printf 'action=resume\\ncommits=1\\nexact=1\\nsince=\\nshas=abcdef123456\\nwhy=x\\n'; exit 0\n"
        "fi\n"
    )
    _before_engine(rig.scoutctl, own_commit)

    res = rig.run(SCOUT_PRERUN_REFRESH="1", SCOUT_LOGIN_REFRESH="ok")

    assert res.returncode == 1 and rig.attempts() == 1, rig.text()
    assert "=== Authentication failure (HTTP 401/403) — no retry (exit 1) ===" in rig.text()
    assert "Scout resume" not in rig.text()
    assert rig.resume_events() == [] and rig.recalled() is None


def test_a_stop_after_a_sign_in_race_still_refreshes_and_alerts(tmp_path: Path) -> None:
    """Where the run would have started again, the refresh still runs, and an ended login is still said."""
    rig = Rig(tmp_path, commits=[1, 1, 0], outputs=[CRASH, RACE, "ok"], codes=[1, 1, 0], scoutctl_body=REFRESH_REJECTED)

    res = rig.run(SCOUT_RETRY_MAX="3", SCOUT_PRERUN_REFRESH="1", SCOUT_LOGIN_REFRESH="ok")

    assert res.returncode == 1 and rig.attempts() == 2, rig.text()
    assert "=== Authentication failure (HTTP 401/403) — no retry (exit 1) ===" in rig.text()
    assert [e["action"] for e in rig.resume_events()] == ["resume"]


def test_no_commits_so_no_resume(tmp_path: Path) -> None:
    rig = Rig(tmp_path, commits=[0, 0], outputs=[CRASH, "session complete"], codes=[1, 0])

    res = rig.run()

    assert res.returncode == 1 and rig.attempts() == 1
    assert "=== Failure not classified as transient — no retry (exit 1) ===" in rig.text()
    assert rig.resume_events() == []


@pytest.mark.parametrize("output", [pytest.param(ORG_SETTINGS, id="org-settings"), pytest.param(RACE, id="race")])
def test_an_attempt_with_no_session_is_not_resumed_from_somebody_elses_commit(tmp_path: Path, output: str) -> None:
    """The owner or the app committed while it waited. The run starts over, and its row doesn't say it was resumed, so
    the schedule may still offer the slot again."""
    rig = Rig(tmp_path, commits=[1, 0], outputs=[output, output], codes=[1, 1])

    res = rig.run()

    assert res.returncode == 1 and rig.attempts() == 2, rig.text()
    assert rig.prompt_of(2).strip() == "You are Scout."
    assert rig.text().rstrip().endswith("=== Retry exhausted: 2 attempts, last exit 1 ===")
    assert rig.resume_events() == [] and rig.recalled() is None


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


@pytest.mark.parametrize("code", [129, 130, 137, 143])
def test_an_attempt_stopped_by_a_signal_is_never_resumed(tmp_path: Path, code: int) -> None:
    rig = Rig(tmp_path, commits=[1, 0], outputs=[CRASH, "session complete"], codes=[code, 0])

    res = rig.run()

    assert res.returncode == code and rig.attempts() == 1
    assert "Scout resume" not in rig.text()


@pytest.mark.parametrize(
    "output",
    [
        pytest.param("Error: Reached max turns (25)", id="max-turns"),
        pytest.param("Credit balance is too low", id="no-credit"),
        pytest.param("API Error: 400 prompt is too long: 210000 tokens > 200000 maximum", id="prompt-too-long"),
    ],
)
def test_what_no_session_gets_past_is_never_resumed(tmp_path: Path, output: str) -> None:
    rig = Rig(tmp_path, commits=[1, 0], outputs=[output, "ok"], codes=[1, 0])

    res = rig.run()

    assert res.returncode == 1 and rig.attempts() == 1, rig.text()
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
