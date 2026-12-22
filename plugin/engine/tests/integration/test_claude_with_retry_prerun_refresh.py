"""claude-with-retry.sh refreshes the interactive login outside the sandbox before a run (R3 stopgap).

A run on the login can't refresh its access token inside the write sandbox, so the wrapper calls
`scoutctl auth refresh-login` first, unsandboxed. These tests use a fake `scoutctl` and a fake
`claude`: they check when the wrapper calls it, what it logs and records, and that no outcome of
it ever stops the run. HOME is a per-test temp dir (conftest); every token is an obviously fake value.
"""

from __future__ import annotations

import json
import os
import shlex
import subprocess
import time
from pathlib import Path

import pytest

from scout import run_failure
from scout.scripts import schedule_tick
from tests._retry_wrapper import write_retry_wrapper
from tests._run_failure import SH_RUN_FAILURE

REPO_ROOT = Path(__file__).resolve().parents[3]
TEMPLATE = REPO_ROOT / "templates" / "scripts" / "claude-with-retry.sh.tmpl"
FAKE = "sk-ant-oat01-FAKE-TEST-TOKEN-0000000000000000"
RACE = "Claude Code couldn't verify your sign-in with Anthropic yet: the sign-in token was still being refreshed."


@pytest.fixture
def home(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    h = tmp_path / "home"
    h.mkdir()
    monkeypatch.setenv("HOME", str(h))
    for var in ("CLAUDE_CODE_OAUTH_TOKEN", "SCOUT_PRERUN_REFRESH", "SCOUT_AGENT_RUNTIME", "SCOUT_AGENT_BIN"):
        monkeypatch.delenv(var, raising=False)
    return h


def _script(path: Path, body: str) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text("#!/bin/bash\n" + body, encoding="utf-8")
    path.chmod(0o755)
    return path


class Rig:
    def __init__(self, tmp_path: Path) -> None:
        self.root = tmp_path
        self.scout = tmp_path / "Scout"
        logs = self.scout / ".scout-logs"
        logs.mkdir(parents=True)
        self.log = logs / "scout-1.log"
        self.order = tmp_path / "order"
        self.wrapper = write_retry_wrapper(self.scout / "scripts" / "claude-with-retry.sh", self.scout)
        fake_bin = tmp_path / "fakebin"
        # The wrapper picks the token store by `uname -s`: the file store keeps the Keychain out of it.
        _script(fake_bin / "uname", "echo Linux\n")
        for name in ("osascript", "notify-send"):
            _script(fake_bin / name, "cat > /dev/null\nexit 0\n")
        self.path = f"{fake_bin}{os.pathsep}{os.environ['PATH']}"

    def scoutctl(
        self, *, line: str = "pre-run login refresh done (your login answered in 2 s)", rc: int = 0, hang: bool = False
    ) -> Path:
        hang_body = "exec sleep 60\n" if hang else ""  # exec: nothing is left behind once it's stopped
        return _script(
            self.root / "bin" / "scoutctl",
            SH_RUN_FAILURE + 'if [ "$1 $2" = "auth refresh-login" ]; then\n'
            f'  echo "refresh $*" >> "{self.order}"\n'
            '  if [ -n "${CLAUDE_CODE_OAUTH_TOKEN:-}" ]; then echo "refresh-saw-token" >> "'
            + str(self.order)
            + '"; fi\n'
            f"  {hang_body}"
            f"  echo {line!r}\n"
            f"  exit {rc}\n"
            "fi\n"
            "exit 0\n",
        )

    def claude(self, *, outputs: tuple[tuple[str, int], ...] = (("session complete", 0),)) -> Path:
        count = self.root / "claude-count"
        cases = "".join(f"  {i + 1}) echo {out!r}; exit {rc} ;;\n" for i, (out, rc) in enumerate(outputs))
        last_out, last_rc = outputs[-1]
        return _script(
            self.root / "bin" / "claude",
            f'n=$(( $(cat "{count}" 2>/dev/null || echo 0) + 1 )); echo "$n" > "{count}"\n'
            f'echo "claude" >> "{self.order}"\n'
            'case "$n" in\n' + cases + f"  *) echo {last_out!r}; exit {last_rc} ;;\nesac\n",
        )

    def run(self, claude: Path, **env: str) -> subprocess.CompletedProcess:
        full = {
            **os.environ,
            "PATH": self.path,
            "SCOUT_RETRY_BACKOFF_S": "0",
            "SCOUT_RETRY_MAX": "1",
            "SCOUT_NO_CAFFEINATE": "1",
            **env,
        }
        # A ceiling for a hang (a refresh nobody stops), not a speed check.
        return subprocess.run(
            [str(self.wrapper), str(self.log), str(claude)], env=full, capture_output=True, text=True, timeout=300
        )

    def calls(self) -> list[str]:
        return self.order.read_text().splitlines() if self.order.exists() else []

    def record(self) -> dict:
        return json.loads((self.log.parent / ".claude-sign-in.json").read_text())

    def text(self) -> str:
        return self.log.read_text() if self.log.exists() else ""


def test_login_run_refreshes_first_then_runs(tmp_path: Path, home: Path) -> None:
    rig = Rig(tmp_path)
    scoutctl, claude = rig.scoutctl(), rig.claude()
    res = rig.run(claude, SCOUTCTL_BIN=str(scoutctl))
    assert res.returncode == 0, res.stderr
    assert rig.calls() == [f"refresh auth refresh-login --timeout 60 --claude-bin {claude}", "claude"]
    assert "=== Claude sign-in: pre-run login refresh done (your login answered in 2 s) ===" in rig.text()
    assert rig.record()["source"] == "login"
    assert rig.record()["login_refresh"] == "ok"


def test_refresh_uses_the_agent_bin_and_its_own_timeout(tmp_path: Path, home: Path) -> None:
    rig = Rig(tmp_path)
    scoutctl, claude = rig.scoutctl(), rig.claude()
    rig.run(claude, SCOUTCTL_BIN=str(scoutctl), SCOUT_AGENT_BIN="/opt/claude-cli", SCOUT_PRERUN_REFRESH_TIMEOUT_S="45")
    assert rig.calls()[0] == "refresh auth refresh-login --timeout 45 --claude-bin /opt/claude-cli"


@pytest.mark.parametrize(
    ("timeout", "watchdog", "expected"),
    [("09", "", "9"), ("08", "08", "8"), ("00", "00", "60"), ("", "0", "60"), ("abc", "x", "60"), ("123456", "", "60")],
)
def test_odd_second_values_never_stop_the_wrapper(
    tmp_path: Path, home: Path, timeout: str, watchdog: str, expected: str
) -> None:
    # Leading zeros are decimal (no "value too great for base" under set -e), 0 or junk is the default.
    rig = Rig(tmp_path)
    scoutctl, claude = rig.scoutctl(), rig.claude()
    res = rig.run(
        claude,
        SCOUTCTL_BIN=str(scoutctl),
        SCOUT_PRERUN_REFRESH_TIMEOUT_S=timeout,
        SCOUT_PRERUN_REFRESH_WATCHDOG_S=watchdog,
    )
    assert res.returncode == 0, res.stderr
    assert rig.calls() == [f"refresh auth refresh-login --timeout {expected} --claude-bin {claude}", "claude"]
    assert rig.record()["login_refresh"] == "ok"


def test_a_refresh_that_ignores_term_is_killed(tmp_path: Path, home: Path) -> None:
    rig = Rig(tmp_path)
    scoutctl = _script(
        tmp_path / "bin" / "scoutctl",
        'if [ "$1 $2" = "auth refresh-login" ]; then trap "" TERM; while :; do sleep 0.1; done; fi\nexit 0\n',
    )
    claude = rig.claude()
    started = time.monotonic()
    # The watchdog's 1 s, then TERM, then KILL 3 s on: about 5 s on a dev Mac, though each of its 0.2 s steps forks a
    # `sleep`, so a loaded runner takes longer. Without the watchdog's 1 s it would wait the refresh timeout's
    # 600 s plus 15, and the run's timeout above ends that.
    res = rig.run(
        claude, SCOUTCTL_BIN=str(scoutctl), SCOUT_PRERUN_REFRESH_WATCHDOG_S="1", SCOUT_PRERUN_REFRESH_TIMEOUT_S="600"
    )
    assert time.monotonic() - started < 120
    assert res.returncode == 0, res.stderr
    assert rig.calls() == ["claude"]
    assert rig.record()["login_refresh"] == "timed_out"


@pytest.mark.parametrize(
    ("env", "expected"),
    [
        ({"SCOUT_PRERUN_REFRESH": "0"}, "off"),
        ({"SCOUT_AGENT_RUNTIME": "codex"}, "other_runtime"),
        ({"CLAUDE_CODE_OAUTH_TOKEN": FAKE}, "token"),
    ],
)
def test_no_refresh_when_off_a_token_or_another_runtime(
    tmp_path: Path, home: Path, env: dict[str, str], expected: str
) -> None:
    rig = Rig(tmp_path)
    scoutctl, claude = rig.scoutctl(), rig.claude()
    res = rig.run(claude, SCOUTCTL_BIN=str(scoutctl), **env)
    assert res.returncode == 0, res.stderr
    assert rig.calls() == ["claude"]
    assert rig.record()["login_refresh"] == expected
    assert "pre-run login refresh" not in rig.text()


def test_no_refresh_under_a_stored_token(tmp_path: Path, home: Path) -> None:
    rig = Rig(tmp_path)
    store = home / ".config" / "scout" / "claude-oauth-token"
    store.parent.mkdir(parents=True, mode=0o700)
    store.write_text(FAKE + "\n")
    store.chmod(0o600)
    scoutctl, claude = rig.scoutctl(), rig.claude()
    rig.run(claude, SCOUTCTL_BIN=str(scoutctl))
    assert rig.calls() == ["claude"]
    assert rig.record() | {"at": 0} == {"at": 0, "source": "file", "token_unreadable": False, "login_refresh": "token"}
    assert FAKE not in rig.text()


def test_without_scoutctl_the_run_goes_ahead(tmp_path: Path, home: Path) -> None:
    rig = Rig(tmp_path)
    claude = rig.claude()
    res = rig.run(claude, SCOUTCTL_BIN=str(tmp_path / "missing-scoutctl"))
    assert res.returncode == 0, res.stderr
    assert rig.calls() == ["claude"]
    assert rig.record()["login_refresh"] == "unavailable"
    assert "=== Claude sign-in: no pre-run login refresh (the runner passed no scoutctl) ===" in rig.text()


@pytest.mark.parametrize(
    ("rc", "line", "expected", "logged"),
    [
        (
            1,
            "pre-run login refresh failed (Claude couldn't be reached); the run goes ahead",
            "failed",
            "pre-run login refresh failed (Claude couldn't be reached); the run goes ahead",
        ),
        (
            3,
            "pre-run login refresh timed out (Claude didn't answer within 60 s); the run goes ahead",
            "timed_out",
            "pre-run login refresh timed out",
        ),
        (4, "pre-run login refresh skipped (…)", "token", "pre-run login refresh skipped"),
        (
            5,
            "pre-run login refresh rejected (sign in to Claude again); the run goes ahead",
            "rejected",
            "pre-run login refresh rejected",
        ),
        (
            2,
            "Usage: scoutctl auth [OPTIONS] COMMAND",
            "unavailable",
            "no pre-run login refresh (this engine has no `scoutctl auth refresh-login`)",
        ),
        (1, "", "failed", "pre-run login refresh ended with exit 1; the run goes ahead"),
    ],
)
def test_every_refresh_outcome_lets_the_run_go_ahead(
    tmp_path: Path, home: Path, rc: int, line: str, expected: str, logged: str
) -> None:
    rig = Rig(tmp_path)
    scoutctl, claude = rig.scoutctl(line=line, rc=rc), rig.claude()
    res = rig.run(claude, SCOUTCTL_BIN=str(scoutctl))
    assert res.returncode == 0, res.stderr
    assert rig.calls()[-1] == "claude"
    assert rig.record()["login_refresh"] == expected
    assert f"=== Claude sign-in: {logged}" in rig.text()


def test_a_hung_refresh_is_stopped_by_the_watchdog(tmp_path: Path, home: Path) -> None:
    rig = Rig(tmp_path)
    scoutctl, claude = rig.scoutctl(hang=True), rig.claude()
    started = time.monotonic()
    # See test_a_refresh_that_ignores_term_is_killed for the bound.
    res = rig.run(
        claude, SCOUTCTL_BIN=str(scoutctl), SCOUT_PRERUN_REFRESH_WATCHDOG_S="1", SCOUT_PRERUN_REFRESH_TIMEOUT_S="600"
    )
    assert time.monotonic() - started < 120
    assert res.returncode == 0, res.stderr
    assert rig.calls()[-1] == "claude"
    assert rig.record()["login_refresh"] == "timed_out"
    assert "=== Claude sign-in: pre-run login refresh stopped after 1 s; the run goes ahead ===" in rig.text()


def test_a_retry_after_a_sign_in_race_refreshes_again(tmp_path: Path, home: Path) -> None:
    rig = Rig(tmp_path)
    scoutctl = rig.scoutctl()
    claude = rig.claude(outputs=((RACE, 1), ("session complete", 0)))
    res = rig.run(claude, SCOUTCTL_BIN=str(scoutctl), SCOUT_RETRY_MAX="2")
    assert res.returncode == 0, res.stderr
    assert [c.split(" ", 1)[0] for c in rig.calls()] == ["refresh", "claude", "refresh", "claude"]
    assert rig.text().count("=== Claude sign-in: pre-run login refresh done") == 2


@pytest.mark.parametrize("outcome", ["ok", "rejected", "failed", "timed_out"])
def test_the_runners_sign_in_check_stands_for_the_first_attempt(tmp_path: Path, home: Path, outcome: str) -> None:
    """The runner made the call before the pre-session hooks (#922): the wrapper doesn't make it again."""
    rig = Rig(tmp_path)
    scoutctl, claude = rig.scoutctl(), rig.claude()
    res = rig.run(claude, SCOUTCTL_BIN=str(scoutctl), SCOUT_LOGIN_REFRESH=outcome)
    assert res.returncode == 0, res.stderr
    assert rig.calls() == ["claude"]
    assert rig.record()["login_refresh"] == outcome
    assert f"the runner's sign-in check already refreshed the login ({outcome})" in rig.text()


@pytest.mark.parametrize("value", ["", "token", "off", "nonsense"])
def test_a_runner_value_that_isnt_a_refresh_is_ignored(tmp_path: Path, home: Path, value: str) -> None:
    rig = Rig(tmp_path)
    scoutctl, claude = rig.scoutctl(), rig.claude()
    res = rig.run(claude, SCOUTCTL_BIN=str(scoutctl), SCOUT_LOGIN_REFRESH=value)
    assert res.returncode == 0, res.stderr
    assert [c.split(" ", 1)[0] for c in rig.calls()] == ["refresh", "claude"]


def test_a_retry_after_a_sign_in_race_refreshes_even_after_the_runners_check(tmp_path: Path, home: Path) -> None:
    rig = Rig(tmp_path)
    scoutctl = rig.scoutctl()
    claude = rig.claude(outputs=((RACE, 1), ("session complete", 0)))
    res = rig.run(claude, SCOUTCTL_BIN=str(scoutctl), SCOUT_RETRY_MAX="2", SCOUT_LOGIN_REFRESH="ok")
    assert res.returncode == 0, res.stderr
    assert [c.split(" ", 1)[0] for c in rig.calls()] == ["claude", "refresh", "claude"]


def test_a_token_wins_over_the_runners_check(tmp_path: Path, home: Path) -> None:
    rig = Rig(tmp_path)
    scoutctl, claude = rig.scoutctl(), rig.claude()
    res = rig.run(claude, SCOUTCTL_BIN=str(scoutctl), CLAUDE_CODE_OAUTH_TOKEN=FAKE, SCOUT_LOGIN_REFRESH="rejected")
    assert res.returncode == 0, res.stderr
    assert rig.record()["login_refresh"] == "token"


def test_a_retry_after_another_transient_error_does_not_refresh_again(tmp_path: Path, home: Path) -> None:
    rig = Rig(tmp_path)
    scoutctl = rig.scoutctl()
    claude = rig.claude(outputs=(("529 Overloaded", 1), ("session complete", 0)))
    res = rig.run(claude, SCOUTCTL_BIN=str(scoutctl), SCOUT_RETRY_MAX="2")
    assert res.returncode == 0, res.stderr
    assert [c.split(" ", 1)[0] for c in rig.calls()] == ["refresh", "claude", "claude"]


def _refresh_kinds(rig: Rig) -> list[str]:
    return [c.split(" ", 1)[0] for c in rig.calls()]


def test_a_race_whose_refresh_finds_the_login_rejected_ends_the_run_and_alerts(tmp_path: Path, home: Path) -> None:
    """Inside the sandbox an ended login looks like the race; outside, Claude says which it is (#893, #937)."""
    rig = Rig(tmp_path)
    scoutctl = rig.scoutctl(line="pre-run login refresh rejected (sign in to Claude again); the run goes ahead", rc=5)
    claude = rig.claude(outputs=((RACE, 1), ("session complete", 0)))

    res = rig.run(
        claude, SCOUTCTL_BIN=str(scoutctl), SCOUT_RETRY_MAX="2", SCOUT_LOGIN_REFRESH="ok", SCOUT_DATA_DIR=str(rig.scout)
    )

    assert res.returncode == 1
    assert _refresh_kinds(rig) == ["claude", "refresh"], "no second session"
    assert "=== Authentication failure (HTTP 401/403) — no retry (exit 1) ===" in rig.text()
    assert "Desktop notification sent." in rig.text()
    assert run_failure.recorded(rig.scout, rig.log, 1, started=int(time.time()) - 60) == "oauth_expired"


def test_a_verdict_that_could_not_be_kept_still_names_the_ended_login(
    tmp_path: Path, home: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """With no verdict the log shows only the race, which the scheduler offers again: a second full session that
    can't sign in either. The wrapper's banner says what happened."""
    _no_store(tmp_path, monkeypatch)
    rig = Rig(tmp_path)
    claude = rig.claude(outputs=((RACE, 1), ("session complete", 0)))

    res = rig.run(claude, SCOUTCTL_BIN=str(rig.scoutctl(rc=5)), SCOUT_RETRY_MAX="2", SCOUT_LOGIN_REFRESH="ok")

    assert res.returncode == 1
    assert _refresh_kinds(rig) == ["claude", "refresh"]
    started = int(time.time()) - 60
    assert run_failure.recorded(rig.scout, rig.log, 1, started=started) is None
    klass = run_failure.recorded_or_judged(rig.scout, rig.log, exit_code=1, started=started)
    assert klass == "oauth_expired" and klass not in schedule_tick.REOFFER_FAILURES


REJECTED_BANNER = "=== Authentication failure (HTTP 401/403) \u2014 no retry (exit 1) ==="


def _no_store(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    in_the_way = tmp_path / "in-the-way"
    in_the_way.write_text("a file, so no store can be made below it", encoding="utf-8")
    monkeypatch.setenv("SCOUT_STATE_DIR", str(in_the_way / "state"))


def test_a_session_that_prints_the_banner_and_succeeds_is_ok(
    tmp_path: Path, home: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _no_store(tmp_path, monkeypatch)
    rig = Rig(tmp_path)

    res = rig.run(rig.claude(outputs=((REJECTED_BANNER, 0),)), SCOUTCTL_BIN=str(rig.scoutctl()))

    assert res.returncode == 0 and REJECTED_BANNER in rig.text()
    assert run_failure.recorded_or_judged(rig.scout, rig.log, exit_code=0, started=int(time.time()) - 60) == "ok"


@pytest.mark.parametrize(
    ("failure", "retries", "klass"),
    [
        ("Error: something else broke", "2", "unknown"),
        ("API Error: Connection closed mid-response.", "1", "network"),
        ("You've hit your weekly limit \u00b7 resets Oct 13 at 2pm", "2", "rate_limited"),
        ("Error: Exceeded USD budget (5)", "2", "budget"),
    ],
)
@pytest.mark.parametrize("printed_last", [False, True])
def test_a_session_that_prints_the_banner_and_fails_is_judged_by_its_own_failure(
    tmp_path: Path,
    home: Path,
    monkeypatch: pytest.MonkeyPatch,
    failure: str,
    retries: str,
    klass: str,
    printed_last: bool,
) -> None:
    """With no verdict kept, only the line the wrapper itself ended the run with counts: the session's came first."""
    _no_store(tmp_path, monkeypatch)
    rig = Rig(tmp_path)
    said = [failure, REJECTED_BANNER] if printed_last else [REJECTED_BANNER, failure]
    claude = _script(rig.root / "bin" / "claude", "".join(f"echo {shlex.quote(line)}\n" for line in said) + "exit 1\n")

    res = rig.run(claude, SCOUTCTL_BIN=str(rig.scoutctl()), SCOUT_RETRY_MAX=retries)

    assert res.returncode == 1 and "Desktop notification sent." not in rig.text()
    got = run_failure.recorded_or_judged(rig.scout, rig.log, exit_code=1, started=int(time.time()) - 60)
    assert got == klass


@pytest.mark.parametrize("rc", [0, 5])
def test_only_a_refresh_made_after_the_race_can_end_the_run(tmp_path: Path, home: Path, rc: int) -> None:
    """The runner's check said rejected before the attempt. Someone may have signed in since: it is asked again."""
    rig = Rig(tmp_path)
    claude = rig.claude(outputs=((RACE, 1), ("session complete", 0)))

    res = rig.run(claude, SCOUTCTL_BIN=str(rig.scoutctl(rc=rc)), SCOUT_RETRY_MAX="2", SCOUT_LOGIN_REFRESH="rejected")

    assert res.returncode == (1 if rc else 0)
    assert _refresh_kinds(rig) == ["claude", "refresh"] + ([] if rc else ["claude"])
    assert ("=== Authentication failure (HTTP 401/403)" in rig.text()) == bool(rc)


@pytest.mark.parametrize("rc", [1, 2, 3])
def test_an_unclear_refresh_after_a_race_leaves_the_retry(tmp_path: Path, home: Path, rc: int) -> None:
    rig = Rig(tmp_path)
    claude = rig.claude(outputs=((RACE, 1),))

    res = rig.run(
        claude,
        SCOUTCTL_BIN=str(rig.scoutctl(line="", rc=rc)),
        SCOUT_RETRY_MAX="2",
        SCOUT_LOGIN_REFRESH="ok",
        SCOUT_DATA_DIR=str(rig.scout),
    )

    assert res.returncode == 1
    assert _refresh_kinds(rig) == ["claude", "refresh", "claude"]
    assert "Authentication failure" not in rig.text()
    assert run_failure.recorded(rig.scout, rig.log, 1, started=int(time.time()) - 60) == "auth_race"


def test_a_run_refreshes_once_after_races_however_many_there_are(tmp_path: Path, home: Path) -> None:
    rig = Rig(tmp_path)
    claude = rig.claude(outputs=((RACE, 1),))

    rig.run(claude, SCOUTCTL_BIN=str(rig.scoutctl()), SCOUT_RETRY_MAX="4", SCOUT_LOGIN_REFRESH="ok")

    assert _refresh_kinds(rig) == ["claude", "refresh", "claude", "claude", "claude"]
