"""Integration test for templates/scripts/claude-with-retry.sh.tmpl.

Renders the template and drives it with a fake `claude` binary that fails on
the first attempt and succeeds on the second, asserting the wrapper's transient
classifier retries (or doesn't) the right error classes.

Regression context: an overnight Scout run slept mid-stream, woke to a dropped
socket reported as "API Error: Connection closed mid-response", which was NOT
classed as transient — so the wrapper hard-failed (exit 1) instead of retrying
a fresh session on wake. That exit-1 poisoned the next run's failure-backoff.
"""

from __future__ import annotations

import json
import os
import re
import shutil
import subprocess
import sys
import time
from pathlib import Path

import pytest

from tests._retry_wrapper import write_retry_wrapper
from tests._run_failure import engine_scoutctl

REPO_ROOT = Path(__file__).resolve().parents[3]  # …/scout-plugin
TEMPLATE = REPO_ROOT / "templates" / "scripts" / "claude-with-retry.sh.tmpl"


@pytest.fixture(autouse=True)
def _silence_desktop_notifier(tmp_path_factory: pytest.TempPathFactory, monkeypatch: pytest.MonkeyPatch) -> None:
    """Auth-path tests must never pop a real notification on the dev's machine.

    No-op `osascript` / `notify-send` go first on PATH; the notification tests
    put their recorders in front of these.
    """
    quiet = tmp_path_factory.mktemp("quiet-notifier")
    for name in ("osascript", "notify-send"):
        p = quiet / name
        p.write_text("#!/bin/bash\ncat > /dev/null\nexit 0\n", encoding="utf-8")
        p.chmod(0o755)
    monkeypatch.setenv("PATH", f"{quiet}{os.pathsep}{os.environ['PATH']}")


@pytest.fixture(autouse=True)
def _engine(tmp_path_factory: pytest.TempPathFactory, monkeypatch: pytest.MonkeyPatch) -> None:
    """The wrapper asks the engine whether a failed attempt can be retried (#937)."""
    monkeypatch.setenv("SCOUTCTL_BIN", str(engine_scoutctl(tmp_path_factory.mktemp("engine") / "scoutctl")))


def _fake_claude(scout_dir: Path, *, first_attempt_output: str, first_attempt_exit: int) -> Path:
    """A stand-in `claude` binary: emits given output + exit on attempt 1, then succeeds.

    Tracks attempts in a sibling counter file so the test can assert how many
    times the wrapper invoked it.
    """
    counter = scout_dir / "attempts.count"
    bin_path = scout_dir / "claude-fake.sh"
    bin_path.write_text(
        "#!/bin/bash\n"
        f'COUNTER="{counter}"\n'
        'n=$(cat "$COUNTER" 2>/dev/null || echo 0); n=$((n + 1)); echo "$n" > "$COUNTER"\n'
        'if [ "$n" -eq 1 ]; then\n'
        f"  echo {first_attempt_output!r}\n"
        f"  exit {first_attempt_exit}\n"
        "fi\n"
        'echo "session complete"\n'
        "exit 0\n",
        encoding="utf-8",
    )
    bin_path.chmod(0o755)
    return bin_path


def _run(script: Path, fake_claude: Path, log_file: Path) -> subprocess.CompletedProcess:
    # BACKOFF_S=0 → sleep 0 → no real delay between attempts in the test.
    env = {**os.environ, "SCOUT_RETRY_BACKOFF_S": "0", "SCOUT_RETRY_MAX": "2"}
    return subprocess.run(
        [str(script), str(log_file), str(fake_claude)],
        env=env,
        capture_output=True,
        text=True,
    )


def _attempts(scout_dir: Path) -> int:
    return int((scout_dir / "attempts.count").read_text().strip())


def test_retries_on_connection_closed_mid_response(tmp_path: Path) -> None:
    scout_dir = tmp_path / "Scout"
    scout_dir.mkdir()
    script = write_retry_wrapper(scout_dir / "scripts" / "claude-with-retry.sh", scout_dir)
    fake = _fake_claude(
        scout_dir,
        first_attempt_output="API Error: Connection closed mid-response. The response above may be incomplete.",
        first_attempt_exit=1,
    )
    log_file = scout_dir / "run.log"

    result = _run(script, fake, log_file)

    assert result.returncode == 0, log_file.read_text()
    assert _attempts(scout_dir) == 2, "wrapper should have retried after the dropped connection"


def test_retries_on_sleep_mid_response(tmp_path: Path) -> None:
    """Lid-close/clamshell sleep must be retried like any other sleep death.

    Regression context: a lid-close mid-run makes the CLI emit "Your computer
    went to sleep mid-response" — a different string from the idle-sleep
    "Connection closed mid-response" already covered — so the wrapper
    hard-failed with zero retries and the whole session's work was discarded.
    """
    scout_dir = tmp_path / "Scout"
    scout_dir.mkdir()
    script = write_retry_wrapper(scout_dir / "scripts" / "claude-with-retry.sh", scout_dir)
    fake = _fake_claude(
        scout_dir,
        first_attempt_output=(
            "API Error: Your computer went to sleep mid-response. The response above may be incomplete."
        ),
        first_attempt_exit=1,
    )
    log_file = scout_dir / "run.log"

    result = _run(script, fake, log_file)

    assert result.returncode == 0, log_file.read_text()
    assert _attempts(scout_dir) == 2, "wrapper should have retried after the lid-close sleep"


def test_retries_when_dns_cannot_resolve_the_api(tmp_path: Path) -> None:
    """A name that will not resolve is transient — Wi-Fi handoff, VPN flap, wake.

    Regression context (2026-10-18): the retry list held both of this error's
    siblings, ECONNRESET and ConnectionRefused, but not the resolution failure, and
    the CLI words that one as an entirely different sentence rather than the
    `Unable to connect to API (X)` shape. Over this vault's logs 8 runs hit it and
    **7 died unretried** — the last being the Sunday weekend briefing, which burned
    2 h 3 m and produced no board and no DM, while `run-outcome.sh` recorded the
    very same failure as `failure_class: network`.
    """
    scout_dir = tmp_path / "Scout"
    scout_dir.mkdir()
    script = write_retry_wrapper(scout_dir / "scripts" / "claude-with-retry.sh", scout_dir)
    fake = _fake_claude(
        scout_dir,
        first_attempt_output=("API Error: Can't reach the API server \u2014 check your internet or DNS (ENOTFOUND)"),
        first_attempt_exit=1,
    )
    log_file = scout_dir / "run.log"

    result = _run(script, fake, log_file)

    assert result.returncode == 0, log_file.read_text()
    assert _attempts(scout_dir) == 2, "wrapper should have retried after the DNS failure"


def test_retries_on_enotfound_in_the_sibling_wording(tmp_path: Path) -> None:
    """The `Unable to connect to API (ENOTFOUND)` shape, in case the CLI reverts to it."""
    scout_dir = tmp_path / "Scout"
    scout_dir.mkdir()
    script = write_retry_wrapper(scout_dir / "scripts" / "claude-with-retry.sh", scout_dir)
    fake = _fake_claude(
        scout_dir,
        first_attempt_output="API Error: Unable to connect to API (ENOTFOUND)",
        first_attempt_exit=1,
    )
    log_file = scout_dir / "run.log"

    result = _run(script, fake, log_file)

    assert result.returncode == 0, log_file.read_text()
    assert _attempts(scout_dir) == 2, "wrapper should have retried after the DNS failure"


@pytest.mark.parametrize(
    "output",
    [
        "API Error: Unable to connect to API (FailedToOpenSocket)",
        (
            "API Error: 500 Internal server error. This is a server-side issue, "
            "usually temporary \u2014 try again in a moment."
        ),
    ],
)
def test_retries_on_socket_open_failure_and_server_500(tmp_path: Path, output: str) -> None:
    """Both signatures killed a real scheduled run unretried; the 500's own text says try again."""
    scout_dir = tmp_path / "Scout"
    scout_dir.mkdir()
    script = write_retry_wrapper(scout_dir / "scripts" / "claude-with-retry.sh", scout_dir)
    fake = _fake_claude(scout_dir, first_attempt_output=output, first_attempt_exit=1)
    log_file = scout_dir / "run.log"

    result = _run(script, fake, log_file)

    assert result.returncode == 0, log_file.read_text()
    assert _attempts(scout_dir) == 2, f"wrapper should have retried after: {output}"


# The sign-in race, as a synthetic line: the CLI's real one names the account's email.
AUTH_RACE_LINE = (
    "Claude Code couldn't verify your sign-in with Anthropic yet (its sign-in token was still being "
    "refreshed, often by another Claude Code process), so it couldn't load your organization's settings "
    "for alex@example.com."
)


@pytest.mark.parametrize(
    "output",
    [
        pytest.param(AUTH_RACE_LINE, id="observed-wording"),
        pytest.param(AUTH_RACE_LINE.replace("'", "’"), id="curly-apostrophe"),
        pytest.param(f"Error: {AUTH_RACE_LINE}", id="error-prefix"),
        pytest.param(
            "Claude Code couldn't confirm your account (its sign-in token was still being refreshed).",
            id="cause-clause",
        ),
    ],
)
def test_retries_on_the_sign_in_race(tmp_path: Path, output: str) -> None:
    """Another Claude Code process refreshing the shared login makes a run exit 1 in seconds.

    Regression context (2026-11-17): one vault lost two scheduled runs to it in a day, each
    3 s long, both "not classified as transient". The login was fine: a retry a minute later works.
    """
    scout_dir = tmp_path / "Scout"
    scout_dir.mkdir()
    script = write_retry_wrapper(scout_dir / "scripts" / "claude-with-retry.sh", scout_dir)
    fake = _fake_claude(scout_dir, first_attempt_output=output, first_attempt_exit=1)
    log_file = scout_dir / "run.log"

    result = _run(script, fake, log_file)

    assert result.returncode == 0, log_file.read_text()
    assert _attempts(scout_dir) == 2
    log = log_file.read_text()
    assert "Transient API error detected" in log
    assert "Authentication failure" not in log


def test_a_sign_in_race_that_persists_is_bounded(tmp_path: Path) -> None:
    """The race is retried, not waited out forever: SCOUT_RETRY_MAX still ends the run."""
    scout_dir = tmp_path / "Scout"
    scout_dir.mkdir()
    script = write_retry_wrapper(scout_dir / "scripts" / "claude-with-retry.sh", scout_dir)
    counter = scout_dir / "attempts.count"
    fake = scout_dir / "claude-fake.sh"
    fake.write_text(
        "#!/bin/bash\n"
        f'n=$(cat "{counter}" 2>/dev/null || echo 0); echo $((n + 1)) > "{counter}"\n'
        f"echo {AUTH_RACE_LINE!r}\n"
        "exit 1\n",
        encoding="utf-8",
    )
    fake.chmod(0o755)
    log_file = scout_dir / "run.log"

    result = _run(script, fake, log_file)

    assert result.returncode == 1
    assert _attempts(scout_dir) == 2
    assert "Retry exhausted: 2 attempts" in log_file.read_text()


@pytest.mark.parametrize(
    "output",
    [
        "Not logged in · Please run /login",
        "Failed to authenticate. API Error: 401 Invalid authentication credentials",
        # Mentions the sign-in, but not the race: a login that can't be verified at all.
        "Claude Code couldn't verify your sign-in with Anthropic.",
        # The session's own output quoting the race (a briefing about last night's runs) is not one.
        "- Two runs failed: Claude Code couldn't verify your sign-in with Anthropic yet, so they stopped.",
        "Summary: the sign-in token was still being refreshed by another process.",
        "  Claude Code couldn't verify your sign-in with Anthropic yet (quoted, indented)",
    ],
)
def test_a_real_signed_out_state_or_a_quote_is_not_taken_for_the_race(tmp_path: Path, output: str) -> None:
    scout_dir = tmp_path / "Scout"
    scout_dir.mkdir()
    script = write_retry_wrapper(scout_dir / "scripts" / "claude-with-retry.sh", scout_dir)
    fake = _fake_claude(scout_dir, first_attempt_output=output, first_attempt_exit=1)
    log_file = scout_dir / "run.log"

    result = _run(script, fake, log_file)

    assert result.returncode == 1
    assert _attempts(scout_dir) == 1, "a signed-out state, or a quote of the race, must not be retried"


# Claude Code's managed-settings gate, as the CLI (2.1.x) words it. Synthetic: the real line names the
# account's organization where this says Acme Co.
ORG_SETTINGS_LINE = (
    "Claude Code is still loading your organization's settings. Acme Co requires them before a session can "
    "start; this usually takes a few seconds."
)
_ORG_TAIL = "Acme Co requires them before a session can start. Try again; check https://status.anthropic.com"


@pytest.mark.parametrize(
    "output",
    [
        pytest.param(ORG_SETTINGS_LINE, id="observed-wording"),
        pytest.param(ORG_SETTINGS_LINE.replace("'", "’"), id="curly-apostrophe"),
        pytest.param(f"Error: {ORG_SETTINGS_LINE}", id="error-prefix"),
        pytest.param(
            f"Claude Code couldn't load your organization's settings (timed out). {_ORG_TAIL}", id="timed-out"
        ),
        pytest.param(
            "Claude Code couldn't load your organization's settings: Anthropic returned an error (HTTP 503). "
            f"{_ORG_TAIL}",
            id="server-error",
        ),
        pytest.param(
            "Claude Code couldn't load your organization's settings: Anthropic asked it to retry shortly "
            f"(HTTP 429). {_ORG_TAIL}",
            id="retry-shortly",
        ),
        pytest.param(
            "Claude Code couldn't reach Anthropic to load your organization's settings (could not connect). "
            "Acme Co requires them before a session can start. Check your network connection and retry.",
            id="could-not-connect",
        ),
    ],
)
def test_retries_while_the_organizations_settings_are_not_loaded(tmp_path: Path, output: str) -> None:
    """An account whose organization publishes managed settings can't start a session until they load.

    Regression context (2026-11-26): a morning briefing printed that Claude Code was "still loading your
    organization's settings", exited 1 with $0.00 spent and no session, and the wrapper logged "Failure
    not classified as transient — no retry". Nothing was wrong: a later attempt starts normally.
    """
    scout_dir = tmp_path / "Scout"
    scout_dir.mkdir()
    script = write_retry_wrapper(scout_dir / "scripts" / "claude-with-retry.sh", scout_dir)
    fake = _fake_claude(scout_dir, first_attempt_output=output, first_attempt_exit=1)
    log_file = scout_dir / "run.log"

    result = _run(script, fake, log_file)

    assert result.returncode == 0, log_file.read_text()
    assert _attempts(scout_dir) == 2
    log = log_file.read_text()
    assert "Transient API error detected" in log
    assert "not classified as transient" not in log


def test_settings_that_never_load_are_bounded_by_the_retry_budget(tmp_path: Path) -> None:
    scout_dir = tmp_path / "Scout"
    scout_dir.mkdir()
    script = write_retry_wrapper(scout_dir / "scripts" / "claude-with-retry.sh", scout_dir)
    counter = scout_dir / "attempts.count"
    fake = scout_dir / "claude-fake.sh"
    fake.write_text(
        "#!/bin/bash\n"
        f'n=$(cat "{counter}" 2>/dev/null || echo 0); echo $((n + 1)) > "{counter}"\n'
        f"echo {ORG_SETTINGS_LINE!r}\n"
        "exit 1\n",
        encoding="utf-8",
    )
    fake.chmod(0o755)
    log_file = scout_dir / "run.log"

    result = _run(script, fake, log_file)

    assert result.returncode == 1
    assert _attempts(scout_dir) == 2
    assert "Retry exhausted: 2 attempts" in log_file.read_text()


@pytest.mark.parametrize(
    "output",
    [
        # The gate's endings that a retry can't fix.
        "Claude Code couldn't load your organization's settings: the reply came from a network proxy, not Anthropic.",
        "Claude Code couldn't apply your organization's managed settings: none of the settings the server "
        "returned could be applied as written.",
        "Claude Code couldn't load your organization's settings because of an internal error.",
        "Acme Co doesn't allow Claude Code for this account. Ask an admin of your organization.",
        # The session's own output quoting the message is not the message.
        f"- Yesterday's briefing failed: {ORG_SETTINGS_LINE}",
        f"  {ORG_SETTINGS_LINE}",
    ],
)
def test_a_settings_failure_a_retry_cannot_fix_or_a_quote_is_not_retried(tmp_path: Path, output: str) -> None:
    scout_dir = tmp_path / "Scout"
    scout_dir.mkdir()
    script = write_retry_wrapper(scout_dir / "scripts" / "claude-with-retry.sh", scout_dir)
    fake = _fake_claude(scout_dir, first_attempt_output=output, first_attempt_exit=1)
    log_file = scout_dir / "run.log"

    result = _run(script, fake, log_file)

    assert result.returncode == 1
    assert _attempts(scout_dir) == 1


def _hanging_vault(tmp_path: Path, *, hang_attempts: int, hang_s: int) -> tuple[Path, Path, dict[str, str], list[str]]:
    """A vault with a transcript folder (so exec watches it) and a `claude` whose first attempts hang.

    Returns the vault, its run log, the environment and the wrapper's arguments: the real
    `scoutctl agent-runtime exec` in front of the fake. The fake counts the attempt before it hangs, and the
    wait is 3 s, so a loaded runner can't stop an attempt before it was counted.
    """
    home = tmp_path / "home"
    scout_dir = tmp_path / "Scout"
    scout_dir.mkdir()
    # The vault's transcript folder, as Claude Code names it, holding one transcript from an earlier run.
    projects = home / ".claude" / "projects" / re.sub(r"[^A-Za-z0-9]", "-", str(scout_dir))
    projects.mkdir(parents=True)
    old = projects / "earlier.jsonl"
    old.write_text("{}\n", encoding="utf-8")
    os.utime(old, (1_700_000_000, 1_700_000_000))
    os.utime(projects, (1_700_000_000, 1_700_000_000))
    counter = scout_dir / "attempts.count"
    fake = scout_dir / "claude-fake.sh"
    fake.write_text(
        "#!/bin/bash\n"
        f'n=$(cat "{counter}" 2>/dev/null || echo 0); n=$((n + 1)); echo "$n" > "{counter}"\n'
        f'if [ "$n" -le {hang_attempts} ]; then sleep {hang_s}; fi\n'
        'echo "session complete"\n',
        encoding="utf-8",
    )
    fake.chmod(0o755)
    env = {k: v for k, v in os.environ.items() if not k.startswith(("PYTEST_", "COV_"))}
    for name in ("CLAUDE_CONFIG_DIR", "SCOUT_SESSION_START_ACTION", "SCOUT_START_TIMEOUT_RETRIED"):
        env.pop(name, None)
    env.update(
        HOME=str(home),
        SCOUT_DATA_DIR=str(scout_dir),
        SCOUT_AGENT_RUNTIME="claude-code",
        SCOUT_RETRY_BACKOFF_S="0",
        SCOUT_RETRY_MAX="2",
        SCOUT_SESSION_START_TIMEOUT_S="3",
        SCOUT_NO_CAFFEINATE="1",
    )
    exec_argv = [sys.executable, "-P", "-m", "scout.cli", "agent-runtime", "exec", "--runtime", "claude-code"]
    flags = ["--bin", str(fake), "--model", "sonnet", "--name", "scout-morning-briefing-x", "-p", "go"]
    return scout_dir, scout_dir / "run.log", env, [*exec_argv, *flags]


def _run_hanging(script: Path, scout_dir: Path, log_file: Path, env: dict[str, str], args: list[str]):
    return subprocess.run(
        [str(script), str(log_file), *args], env=env, cwd=scout_dir, capture_output=True, text=True, timeout=180
    )


def test_an_attempt_that_starts_no_session_is_recorded_not_stopped_by_default(tmp_path: Path) -> None:
    """Record-only (review of #875): exec says the attempt would have been stopped, and the attempt goes on."""
    scout_dir, log_file, env, args = _hanging_vault(tmp_path, hang_attempts=1, hang_s=8)
    script = write_retry_wrapper(scout_dir / "scripts" / "claude-with-retry.sh", scout_dir)

    result = _run_hanging(script, scout_dir, log_file, env, args)

    log = log_file.read_text()
    assert result.returncode == 0, log
    assert _attempts(scout_dir) == 1, "the slow attempt was left to finish"
    assert "=== Scout session start watch: Claude Code started no session in 3 s of awake time" in log
    assert "would have stopped this attempt (record-only" in log and "session complete" in log
    assert "=== Scout session start timeout: " not in log and "Transient API error detected" not in log


def test_with_the_stop_on_an_attempt_that_hangs_before_its_session_is_stopped_and_retried(tmp_path: Path) -> None:
    """SCOUT_SESSION_START_ACTION=stop: exec stops the attempt (exit 75), the wrapper retries, attempt 2 runs."""
    scout_dir, log_file, env, args = _hanging_vault(tmp_path, hang_attempts=1, hang_s=120)
    script = write_retry_wrapper(scout_dir / "scripts" / "claude-with-retry.sh", scout_dir)

    result = _run_hanging(script, scout_dir, log_file, {**env, "SCOUT_SESSION_START_ACTION": "stop"}, args)

    log = log_file.read_text()
    assert result.returncode == 0, log
    assert _attempts(scout_dir) == 2
    assert "=== Scout session start timeout: Claude Code started no session in 3 s of awake time" in log
    assert "Transient API error detected" in log and "session complete" in log


def test_with_the_stop_on_every_attempt_hanging_ends_the_run_inside_the_retry_budget(tmp_path: Path) -> None:
    scout_dir, log_file, env, args = _hanging_vault(tmp_path, hang_attempts=9, hang_s=120)
    script = write_retry_wrapper(scout_dir / "scripts" / "claude-with-retry.sh", scout_dir)

    result = _run_hanging(script, scout_dir, log_file, {**env, "SCOUT_SESSION_START_ACTION": "stop"}, args)

    log = log_file.read_text()
    assert result.returncode == 75, log
    assert _attempts(scout_dir) == 2
    assert log.count("=== Scout session start timeout: ") == 2
    assert "=== Retry exhausted: 2 attempts, last exit 75 ===" in log
    assert "not classified as transient" not in log


def test_the_stop_banner_without_its_exit_code_is_not_retried(tmp_path: Path) -> None:
    """A session that fails some other way and prints the banner's words is not rerun whole."""
    scout_dir = tmp_path / "Scout"
    scout_dir.mkdir()
    script = write_retry_wrapper(scout_dir / "scripts" / "claude-with-retry.sh", scout_dir)
    banner = "=== Scout session start timeout: Claude Code started no session in 300 s of awake time ==="
    fake = _fake_claude(scout_dir, first_attempt_output=banner, first_attempt_exit=1)
    log_file = scout_dir / "run.log"

    result = _run(script, fake, log_file)

    assert result.returncode == 1
    assert _attempts(scout_dir) == 1
    assert "not classified as transient" in log_file.read_text()


def test_the_stop_banner_with_its_exit_code_is_retried(tmp_path: Path) -> None:
    scout_dir = tmp_path / "Scout"
    scout_dir.mkdir()
    script = write_retry_wrapper(scout_dir / "scripts" / "claude-with-retry.sh", scout_dir)
    banner = "=== Scout session start timeout: Claude Code started no session in 300 s of awake time ==="
    fake = _fake_claude(scout_dir, first_attempt_output=banner, first_attempt_exit=75)
    log_file = scout_dir / "run.log"

    result = _run(script, fake, log_file)

    assert result.returncode == 0, log_file.read_text()
    assert _attempts(scout_dir) == 2


def test_existing_transient_pattern_still_retries(tmp_path: Path) -> None:
    """Guard: editing the regex alternation must not break a pre-existing pattern."""
    scout_dir = tmp_path / "Scout"
    scout_dir.mkdir()
    script = write_retry_wrapper(scout_dir / "scripts" / "claude-with-retry.sh", scout_dir)
    fake = _fake_claude(
        scout_dir,
        first_attempt_output="Stream idle timeout - partial response received",
        first_attempt_exit=1,
    )
    log_file = scout_dir / "run.log"

    result = _run(script, fake, log_file)

    assert result.returncode == 0, log_file.read_text()
    assert _attempts(scout_dir) == 2


def test_retries_on_cloudflare_challenge_page(tmp_path: Path) -> None:
    """Cloudflare's 403 challenge page is the edge refusing the request, not a rejected
    credential: retry it, and don't print the re-authenticate banner (2026-11-13: a run
    that had worked for five minutes died here and health said the login expired)."""
    scout_dir = tmp_path / "Scout"
    scout_dir.mkdir()
    script = write_retry_wrapper(scout_dir / "scripts" / "claude-with-retry.sh", scout_dir)
    fake = _fake_claude(
        scout_dir,
        first_attempt_output="Failed to authenticate. API Error: 403 Attention Required! | Cloudflare",
        first_attempt_exit=1,
    )
    log_file = scout_dir / "run.log"

    result = _run(script, fake, log_file)

    assert result.returncode == 0, log_file.read_text()
    assert _attempts(scout_dir) == 2
    assert "Authentication failure" not in log_file.read_text()


def test_does_not_retry_non_transient_error(tmp_path: Path) -> None:
    """Guard: the classifier stays narrow — auth failures are not retried."""
    scout_dir = tmp_path / "Scout"
    scout_dir.mkdir()
    script = write_retry_wrapper(scout_dir / "scripts" / "claude-with-retry.sh", scout_dir)
    fake = _fake_claude(
        scout_dir,
        first_attempt_output="API Error: 401 Unauthorized",
        first_attempt_exit=1,
    )
    log_file = scout_dir / "run.log"

    result = _run(script, fake, log_file)

    assert result.returncode == 1
    assert _attempts(scout_dir) == 1, "non-transient failure must not be retried"


def test_auth_failure_emits_remediation(tmp_path: Path) -> None:
    """A 401 must not retry, but must log a clear re-authentication remediation.

    Regression context: engine 0.7.2 user hit "Failed to authenticate. API Error:
    401 Invalid authentication credentials" and the wrapper only logged the opaque
    "Failure not classified as transient" line — no pointer to re-auth. The auth
    class now gets its own remediation block (still no retry).
    """
    scout_dir = tmp_path / "Scout"
    scout_dir.mkdir()
    script = write_retry_wrapper(scout_dir / "scripts" / "claude-with-retry.sh", scout_dir)
    fake = _fake_claude(
        scout_dir,
        first_attempt_output="Failed to authenticate. API Error: 401 Invalid authentication credentials",
        first_attempt_exit=1,
    )
    log_file = scout_dir / "run.log"

    result = _run(script, fake, log_file)

    assert result.returncode == 1
    assert _attempts(scout_dir) == 1, "auth failure must not be retried"
    log = log_file.read_text()
    assert "setup-token" in log, "auth remediation must point at `claude setup-token`"
    assert "Authentication failure" in log, "auth failure must be classified distinctly"


def test_non_auth_non_transient_keeps_generic_message(tmp_path: Path) -> None:
    """A non-auth, non-transient failure keeps the generic 'not classified' message
    and does NOT get the auth remediation block."""
    scout_dir = tmp_path / "Scout"
    scout_dir.mkdir()
    script = write_retry_wrapper(scout_dir / "scripts" / "claude-with-retry.sh", scout_dir)
    fake = _fake_claude(
        scout_dir,
        first_attempt_output="API Error: 400 Bad Request — malformed prompt",
        first_attempt_exit=1,
    )
    log_file = scout_dir / "run.log"

    result = _run(script, fake, log_file)

    assert result.returncode == 1
    assert _attempts(scout_dir) == 1
    log = log_file.read_text()
    assert "not classified as transient" in log
    assert "setup-token" not in log, "non-auth failures must not get the auth remediation"


# --- Desktop notification on auth failure (#267) ------------------------------
#
# The auth banner above lands in the session log, which nobody reads while a
# scheduled Scout silently fails for weeks. The wrapper also raises a local
# desktop notification: osascript / notify-send don't need the rejected
# credential. Tests shadow both binaries with recorders on PATH, so they run
# the same on macOS and Linux and never pop a real notification.

AUTH_ERROR = "Failed to authenticate: OAuth session expired and could not be refreshed"


def _notifier_bin(tmp_path: Path, *, exit_code: int = 0) -> tuple[Path, Path]:
    """Fake `osascript` + `notify-send` that append their argv to a record file."""
    fake_bin = tmp_path / "fakebin"
    fake_bin.mkdir()
    record = tmp_path / "notifications.log"
    for name in ("osascript", "notify-send"):
        p = fake_bin / name
        p.write_text(
            f'#!/bin/bash\necho "{name} $*" >> "{record}"\ncat > /dev/null\nexit {exit_code}\n',
            encoding="utf-8",
        )
        p.chmod(0o755)
    return fake_bin, record


def _scripted_claude(scout_dir: Path, *, output: str, exit_code: int) -> Path:
    """A `claude` that emits ``output`` and exits ``exit_code`` on every call."""
    bin_path = scout_dir / "scripted-claude.sh"
    bin_path.write_text(f"#!/bin/bash\necho {output!r}\nexit {exit_code}\n", encoding="utf-8")
    bin_path.chmod(0o755)
    return bin_path


def _run_with_notifier(
    script: Path, claude: Path, log_file: Path, fake_bin: Path, **env_overrides: str
) -> subprocess.CompletedProcess:
    env = {
        **os.environ,
        "PATH": f"{fake_bin}{os.pathsep}{os.environ['PATH']}",
        "SCOUT_RETRY_BACKOFF_S": "0",
        "SCOUT_RETRY_MAX": "2",
        **env_overrides,
    }
    return subprocess.run([str(script), str(log_file), str(claude)], env=env, capture_output=True, text=True)


def _notifications(record: Path) -> list[str]:
    return record.read_text().splitlines() if record.exists() else []


def _vault(tmp_path: Path) -> tuple[Path, Path, Path]:
    scout_dir = tmp_path / "Scout"
    logs = scout_dir / ".scout-logs"
    logs.mkdir(parents=True)
    return scout_dir, logs, write_retry_wrapper(scout_dir / "scripts" / "claude-with-retry.sh", scout_dir)


def test_auth_failure_raises_desktop_notification(tmp_path: Path) -> None:
    scout_dir, logs, script = _vault(tmp_path)
    fake_bin, record = _notifier_bin(tmp_path)
    claude = _scripted_claude(scout_dir, output=AUTH_ERROR, exit_code=1)
    log_file = logs / "scout-1.log"

    result = _run_with_notifier(script, claude, log_file, fake_bin)

    assert result.returncode == 1
    sent = _notifications(record)
    assert len(sent) == 1, sent
    # The user-facing fix must be in the notification itself, not only the log:
    # the exact command, since a bare `claude` opens a session that still needs /login.
    assert "run: claude auth login" in sent[0], sent[0]
    log = log_file.read_text()
    assert "Desktop notification sent" in log
    assert "run: claude auth login" in log, "the banner must name the same fix"


def test_auth_notification_is_rate_limited(tmp_path: Path) -> None:
    """The scheduler ticks every few minutes; a dead credential must not spam."""
    scout_dir, logs, script = _vault(tmp_path)
    fake_bin, record = _notifier_bin(tmp_path)
    claude = _scripted_claude(scout_dir, output=AUTH_ERROR, exit_code=1)

    _run_with_notifier(script, claude, logs / "scout-1.log", fake_bin)
    _run_with_notifier(script, claude, logs / "scout-2.log", fake_bin)

    assert len(_notifications(record)) == 1
    assert "suppressed" in (logs / "scout-2.log").read_text()


def test_auth_notification_repeats_after_interval(tmp_path: Path) -> None:
    scout_dir, logs, script = _vault(tmp_path)
    fake_bin, record = _notifier_bin(tmp_path)
    claude = _scripted_claude(scout_dir, output=AUTH_ERROR, exit_code=1)

    _run_with_notifier(script, claude, logs / "scout-1.log", fake_bin, SCOUT_AUTH_ALERT_INTERVAL_S="0")
    _run_with_notifier(script, claude, logs / "scout-2.log", fake_bin, SCOUT_AUTH_ALERT_INTERVAL_S="0")

    assert len(_notifications(record)) == 2


def test_successful_run_rearms_auth_notification(tmp_path: Path) -> None:
    """Once the user re-authenticates, the next expiry must alert immediately."""
    scout_dir, logs, script = _vault(tmp_path)
    fake_bin, record = _notifier_bin(tmp_path)
    failing = _scripted_claude(scout_dir, output=AUTH_ERROR, exit_code=1)
    ok_bin = scout_dir / "ok-claude.sh"
    ok_bin.write_text("#!/bin/bash\necho done\nexit 0\n", encoding="utf-8")
    ok_bin.chmod(0o755)

    _run_with_notifier(script, failing, logs / "scout-1.log", fake_bin)
    _run_with_notifier(script, ok_bin, logs / "scout-2.log", fake_bin)
    _run_with_notifier(script, failing, logs / "scout-3.log", fake_bin)

    assert len(_notifications(record)) == 2


def test_non_auth_failure_does_not_notify(tmp_path: Path) -> None:
    scout_dir, logs, script = _vault(tmp_path)
    fake_bin, record = _notifier_bin(tmp_path)
    claude = _scripted_claude(scout_dir, output="API Error: 400 Bad Request", exit_code=1)

    _run_with_notifier(script, claude, logs / "scout-1.log", fake_bin)

    assert _notifications(record) == []


def test_auth_failure_classified_in_single_attempt_mode(tmp_path: Path) -> None:
    """SCOUT_RETRY_DISABLE=1 used to hit "Retry exhausted" before the auth check,
    so the run got neither the remediation banner nor (now) the notification."""
    scout_dir, logs, script = _vault(tmp_path)
    fake_bin, record = _notifier_bin(tmp_path)
    claude = _scripted_claude(scout_dir, output=AUTH_ERROR, exit_code=1)
    log_file = logs / "scout-1.log"

    result = _run_with_notifier(script, claude, log_file, fake_bin, SCOUT_RETRY_DISABLE="1")

    assert result.returncode == 1
    assert "Authentication failure" in log_file.read_text()
    assert len(_notifications(record)) == 1


def test_failing_notifier_keeps_claude_exit_code(tmp_path: Path) -> None:
    """The notification is best-effort: a broken notifier never masks the real exit."""
    scout_dir, logs, script = _vault(tmp_path)
    fake_bin, _record = _notifier_bin(tmp_path, exit_code=7)
    claude = _scripted_claude(scout_dir, output=AUTH_ERROR, exit_code=3)

    result = _run_with_notifier(script, claude, logs / "scout-1.log", fake_bin)

    assert result.returncode == 3


# --- Classify only the current attempt's output --------------------------------
#
# The run log also holds the pre-session hooks' output and every earlier
# attempt. Matching the whole tail let a transient error from attempt 1 hide an
# auth failure on the retry, and let pre-session text that mentions an HTTP
# status pass for a rejected Claude login.


def _transient_then(scout_dir: Path, second_output: str) -> Path:
    """A `claude` that drops the socket on attempt 1 and prints ``second_output`` on attempt 2."""
    counter = scout_dir / "attempts.count"
    bin_path = scout_dir / "flaky-claude.sh"
    bin_path.write_text(
        "#!/bin/bash\n"
        f'COUNTER="{counter}"\n'
        'n=$(cat "$COUNTER" 2>/dev/null || echo 0); n=$((n + 1)); echo "$n" > "$COUNTER"\n'
        'if [ "$n" -eq 1 ]; then echo "API Error: socket connection was closed unexpectedly"; exit 1; fi\n'
        f"echo {second_output!r}\n"
        "exit 1\n",
        encoding="utf-8",
    )
    bin_path.chmod(0o755)
    return bin_path


def test_retry_that_dies_on_auth_gets_banner_and_notification(tmp_path: Path) -> None:
    scout_dir, logs, script = _vault(tmp_path)
    fake_bin, record = _notifier_bin(tmp_path)
    claude = _transient_then(scout_dir, AUTH_ERROR)
    log_file = logs / "scout-1.log"

    result = _run_with_notifier(script, claude, log_file, fake_bin)

    assert result.returncode == 1
    assert _attempts(scout_dir) == 2, "the transient first attempt must still be retried"
    log = log_file.read_text()
    assert "=== Authentication failure" in log, log
    assert "Retry exhausted" not in log, log
    assert len(_notifications(record)) == 1


def test_pre_session_403_then_api_400_is_not_an_auth_failure(tmp_path: Path) -> None:
    # The session's own error is a non-auth, non-transient status. This used a 500
    # until 500 became transient; a 400 keeps the case a single, unretried attempt.
    scout_dir, logs, script = _vault(tmp_path)
    fake_bin, record = _notifier_bin(tmp_path)
    claude = _scripted_claude(scout_dir, output="API Error: 400 Bad Request", exit_code=1)
    log_file = logs / "scout-1.log"
    # What the runner writes before the session: hook output that happens to
    # quote an HTTP status from some other service.
    log_file.write_text(
        "=== Scout run starting ===\n403 Forbidden\npre-session: tracker fetch failed: HTTP/1.1 403 Forbidden\n",
        encoding="utf-8",
    )

    result = _run_with_notifier(script, claude, log_file, fake_bin)

    assert result.returncode == 1
    log = log_file.read_text()
    assert "Authentication failure" not in log, log
    assert "not classified as transient" in log
    assert _notifications(record) == []


def test_auth_text_mid_line_is_not_an_auth_failure(tmp_path: Path) -> None:
    """The auth phrases are the CLI's own, at the start of a line; output that
    merely quotes one is not a rejected login."""
    scout_dir, logs, script = _vault(tmp_path)
    fake_bin, record = _notifier_bin(tmp_path)
    claude = _scripted_claude(
        scout_dir, output="Note: last week's runs said 'Failed to authenticate: OAuth session expired'", exit_code=1
    )
    log_file = logs / "scout-1.log"

    _run_with_notifier(script, claude, log_file, fake_bin)

    assert "Authentication failure" not in log_file.read_text()
    assert _notifications(record) == []


def _shell_assignment(path: Path, name: str) -> str:
    for line in path.read_text(encoding="utf-8").splitlines():
        if line.startswith(f"{name}='"):
            return line[len(name) + 2 : -1]
    raise AssertionError(f"{name}= not found in {path}")


def test_auth_patterns_agree_across_wrapper_run_outcome_and_doctor() -> None:
    """One definition of "Claude rejected the login", so the banner, the
    desktop alert, the Telegram class and the doctor never disagree."""
    from scout.scripts.bootstrap_doctor import CLI_AUTH_FAILURE_ERE

    assert _shell_assignment(TEMPLATE, "AUTH_PATTERNS") == CLI_AUTH_FAILURE_ERE
    run_outcome = REPO_ROOT / "templates" / "scripts" / "run-outcome.sh.tmpl"
    assert _shell_assignment(run_outcome, "AUTH_RE") == CLI_AUTH_FAILURE_ERE


# --- Rate-limiter hardening -----------------------------------------------------


def test_non_numeric_alert_interval_falls_back_to_the_default(tmp_path: Path) -> None:
    scout_dir, logs, script = _vault(tmp_path)
    fake_bin, record = _notifier_bin(tmp_path)
    claude = _scripted_claude(scout_dir, output=AUTH_ERROR, exit_code=1)

    first = _run_with_notifier(script, claude, logs / "scout-1.log", fake_bin, SCOUT_AUTH_ALERT_INTERVAL_S="1d")
    second = _run_with_notifier(script, claude, logs / "scout-2.log", fake_bin, SCOUT_AUTH_ALERT_INTERVAL_S="1d")

    assert len(_notifications(record)) == 1, "a bad interval must not disable the rate limit"
    assert "integer expression" not in first.stderr + second.stderr


def test_marker_with_leading_zero_is_read_as_decimal(tmp_path: Path) -> None:
    """`089` is not valid octal; bash arithmetic must not choke on it and go silent."""
    scout_dir, logs, script = _vault(tmp_path)
    fake_bin, record = _notifier_bin(tmp_path)
    claude = _scripted_claude(scout_dir, output=AUTH_ERROR, exit_code=1)
    (logs / ".auth-alert-sent").write_text("089\n", encoding="utf-8")

    result = _run_with_notifier(script, claude, logs / "scout-1.log", fake_bin)

    assert "value too great for base" not in result.stderr
    assert len(_notifications(record)) == 1, "an ancient marker must not suppress the alert"


def test_unwritable_marker_does_not_notify_every_run(tmp_path: Path) -> None:
    """Without a marker there is no rate limit, so the wrapper must not fall back
    to alerting on every scheduler tick."""
    scout_dir, logs, script = _vault(tmp_path)
    fake_bin, record = _notifier_bin(tmp_path)
    claude = _scripted_claude(scout_dir, output=AUTH_ERROR, exit_code=1)
    (logs / ".auth-alert-sent").mkdir()  # can't be written as a file, even by root

    for i in range(3):
        result = _run_with_notifier(script, claude, logs / f"scout-{i}.log", fake_bin)
        assert result.returncode == 1

    assert len(_notifications(record)) <= 1
    assert "marker" in (logs / "scout-2.log").read_text()


def test_failed_notification_is_retried_next_run(tmp_path: Path) -> None:
    """A notifier that fails (Linux cron without a D-Bus session) must not
    leave a marker behind that silences the next attempt for a day."""
    scout_dir, logs, script = _vault(tmp_path)
    fake_bin, record = _notifier_bin(tmp_path, exit_code=1)
    claude = _scripted_claude(scout_dir, output=AUTH_ERROR, exit_code=1)

    _run_with_notifier(script, claude, logs / "scout-1.log", fake_bin)
    _run_with_notifier(script, claude, logs / "scout-2.log", fake_bin)

    assert len(_notifications(record)) == 2
    assert not (logs / ".auth-alert-sent").exists()


@pytest.mark.parametrize(
    "message",
    [
        "You've hit your session limit · resets 6:50pm (Europe/Prague)",
        "You've hit your weekly limit · resets Mon 9am",
    ],
)
def test_a_usage_limit_is_not_retried_in_run(tmp_path: Path, message: str) -> None:
    """#407: a usage limit lifts hours later, so the wrapper's seconds-long
    backoff would only retry into the same limit and burn the attempts. It stops
    at once and says why; the budget gate holds later slots until the reset."""
    scout_dir = tmp_path / "Scout"
    scout_dir.mkdir()
    script = write_retry_wrapper(scout_dir / "scripts" / "claude-with-retry.sh", scout_dir)
    fake = _fake_claude(scout_dir, first_attempt_output=message, first_attempt_exit=1)
    log_file = scout_dir / "run.log"

    result = subprocess.run(
        [str(script), str(log_file), str(fake)],
        env={**os.environ, "SCOUT_RETRY_BACKOFF_S": "0", "SCOUT_RETRY_MAX": "3"},
        capture_output=True,
        text=True,
    )

    assert result.returncode == 1
    assert _attempts(scout_dir) == 1
    log = log_file.read_text()
    assert "=== Claude usage limit — no retry (exit 1) ===" in log
    assert f"    {message}" in log
    assert "not classified as transient" not in log


# ---------- the idle-sleep assertion (#210) ----------

TRANSIENT = "API Error: Connection closed mid-response."


# What an attempt, and only an attempt, is started through: git's own settings, with its credential helpers, password
# prompts and ssh off (test_run_git_sign_in.py). They count on from the wrapper's own two for upstream records.
RUN_GIT = (
    "/usr/bin/env -u GIT_ASKPASS -u GIT_SSH -u GIT_SSH_COMMAND -u GIT_CONFIG_PARAMETERS GIT_TERMINAL_PROMPT=0"
    " GIT_CONFIG_KEY_2=credential.helper GIT_CONFIG_VALUE_2="
    " GIT_CONFIG_KEY_3=core.askPass GIT_CONFIG_VALUE_3=/usr/bin/false"
    " GIT_CONFIG_KEY_4=core.sshCommand GIT_CONFIG_VALUE_4=/usr/bin/false"
    " GIT_CONFIG_KEY_5=url.scout-run-no-push://.pushInsteadOf GIT_CONFIG_VALUE_5=https://"
    " GIT_CONFIG_KEY_6=url.scout-run-no-push://.pushInsteadOf GIT_CONFIG_VALUE_6=http://"
    " GIT_CONFIG_KEY_7=url.scout-run-no-push://.pushInsteadOf GIT_CONFIG_VALUE_7=ssh://"
    " GIT_CONFIG_KEY_8=url.scout-run-no-push://.pushInsteadOf GIT_CONFIG_VALUE_8=git://"
    " GIT_CONFIG_KEY_9=url.scout-run-no-push://.pushInsteadOf GIT_CONFIG_VALUE_9=git@"
    " GIT_CONFIG_COUNT=10"
)


def _power_calls(record: Path) -> list[str]:
    return record.read_text(encoding="utf-8").splitlines() if record.exists() else []


def test_every_attempt_and_every_backoff_hold_the_idle_sleep_assertion(tmp_path: Path, power_assertions: Path) -> None:
    """The backoff sleep is the more exposed line: the wrapper is deliberately
    idle there, so an assertion scoped to the attempt alone leaves it bare."""
    scout_dir = tmp_path / "Scout"
    scout_dir.mkdir()
    script = write_retry_wrapper(scout_dir / "scripts" / "claude-with-retry.sh", scout_dir)
    fake = _fake_claude(scout_dir, first_attempt_output=TRANSIENT, first_attempt_exit=1)
    log_file = scout_dir / "run.log"

    result = _run(script, fake, log_file)

    assert result.returncode == 0, log_file.read_text()
    assert _power_calls(power_assertions) == [
        "caffeinate -i -m -s true",  # the probe: can this host take the assertion?
        f"caffeinate -i -m -s {RUN_GIT} {fake}",
        "caffeinate -i -m -s sleep 0",
        f"caffeinate -i -m -s {RUN_GIT} {fake}",
    ]
    # the wrapper measures the backoff in whole `date +%s` seconds, so a `sleep 0` that
    # straddles a second boundary reads as 1s
    assert re.search(r"=== Backoff done after [01]s ===", log_file.read_text())


def test_the_assertion_passes_the_exit_code_through(tmp_path: Path, power_assertions: Path) -> None:
    scout_dir = tmp_path / "Scout"
    scout_dir.mkdir()
    script = write_retry_wrapper(scout_dir / "scripts" / "claude-with-retry.sh", scout_dir)
    fake = _fake_claude(scout_dir, first_attempt_output="something else broke", first_attempt_exit=7)

    result = _run(script, fake, scout_dir / "run.log")

    assert result.returncode == 7
    assert f"caffeinate -i -m -s {RUN_GIT} {fake}" in _power_calls(power_assertions)


def test_scout_no_caffeinate_turns_the_assertion_off(tmp_path: Path, power_assertions: Path) -> None:
    scout_dir = tmp_path / "Scout"
    scout_dir.mkdir()
    script = write_retry_wrapper(scout_dir / "scripts" / "claude-with-retry.sh", scout_dir)
    fake = _fake_claude(scout_dir, first_attempt_output=TRANSIENT, first_attempt_exit=1)
    log_file = scout_dir / "run.log"

    result = subprocess.run(
        [str(script), str(log_file), str(fake)],
        env={**os.environ, "SCOUT_RETRY_BACKOFF_S": "0", "SCOUT_NO_CAFFEINATE": "1"},
        capture_output=True,
        text=True,
    )

    assert result.returncode == 0, log_file.read_text()
    assert _attempts(scout_dir) == 2
    assert _power_calls(power_assertions) == []


# `true` for the wrapper's probe of the inhibitor.
_WRAPPER_TOOLS = ("head", "mktemp", "cat", "date", "dirname", "grep", "rm", "sleep", "tail", "tr", "true", "wc")


def _bare_path(tmp_path: Path, *extra: tuple[str, str]) -> str:
    """A PATH holding only what the wrapper needs, plus ``extra`` (name, body) scripts:
    a host with no caffeinate, as Linux is."""
    bin_dir = tmp_path / "bare-bin"
    bin_dir.mkdir()
    for tool in _WRAPPER_TOOLS:
        real = shutil.which(tool)
        assert real, tool
        (bin_dir / tool).symlink_to(real)
    for name, body in extra:
        (bin_dir / name).write_text(body, encoding="utf-8")
        (bin_dir / name).chmod(0o755)
    return str(bin_dir)


def _run_on(path: str, scout_dir: Path) -> tuple[subprocess.CompletedProcess, Path]:
    script = write_retry_wrapper(scout_dir / "scripts" / "claude-with-retry.sh", scout_dir)
    fake = _fake_claude(scout_dir, first_attempt_output=TRANSIENT, first_attempt_exit=1)
    log_file = scout_dir / "run.log"
    result = subprocess.run(
        [str(script), str(log_file), str(fake)],
        env={**os.environ, "PATH": path, "SCOUT_RETRY_BACKOFF_S": "0"},
        capture_output=True,
        text=True,
    )
    return result, fake


def test_linux_uses_systemd_inhibit_on_both_paths(tmp_path: Path) -> None:
    scout_dir = tmp_path / "Scout"
    scout_dir.mkdir()
    calls = tmp_path / "inhibit.calls"
    inhibit = (
        "#!/bin/bash\n"
        f'printf "%s\\n" "$*" >> "{calls}"\n'
        'while [ "$#" -gt 0 ]; do case "$1" in -*) shift ;; *) break ;; esac; done\n'
        'exec "$@"\n'
    )

    result, fake = _run_on(_bare_path(tmp_path, ("systemd-inhibit", inhibit)), scout_dir)

    assert result.returncode == 0, (scout_dir / "run.log").read_text()
    flags = "--what=idle:sleep --why=Scout run"
    assert calls.read_text().splitlines() == [
        f"{flags} true",
        f"{flags} {RUN_GIT} {fake}",
        f"{flags} sleep 0",
        f"{flags} {RUN_GIT} {fake}",
    ]


def test_a_host_without_any_assertion_still_runs(tmp_path: Path) -> None:
    scout_dir = tmp_path / "Scout"
    scout_dir.mkdir()

    result, _ = _run_on(_bare_path(tmp_path), scout_dir)

    assert result.returncode == 0, (scout_dir / "run.log").read_text()
    assert _attempts(scout_dir) == 2


def test_an_inhibitor_that_cannot_inhibit_here_is_not_used(tmp_path: Path) -> None:
    """cron often has no logind session: systemd-inhibit then fails before running
    anything, and wrapping claude in it would fail every run."""
    scout_dir = tmp_path / "Scout"
    scout_dir.mkdir()
    refusing = "#!/bin/bash\necho 'Failed to inhibit: Access denied' >&2\nexit 1\n"

    result, _ = _run_on(_bare_path(tmp_path, ("systemd-inhibit", refusing)), scout_dir)

    assert result.returncode == 0, (scout_dir / "run.log").read_text()
    assert _attempts(scout_dir) == 2


# --- the engine's judgement (#937) ----------------------------------------------------------------


@pytest.mark.parametrize(
    "output", ["API Error: connect ETIMEDOUT 203.0.113.7:443", "Error: socket hang up"], ids=["timed-out", "hang-up"]
)
def test_a_connection_error_the_ledger_already_called_network_is_retried(tmp_path: Path, output: str) -> None:
    scout_dir, logs, script = _vault(tmp_path)
    fake = _fake_claude(scout_dir, first_attempt_output=output, first_attempt_exit=1)

    result = _run(script, fake, logs / "scout-1.log")

    assert result.returncode == 0
    assert _attempts(scout_dir) == 2


@pytest.mark.parametrize("scoutctl", ["", "/nonexistent/scoutctl", "old"])
def test_without_an_engine_nothing_is_retried(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, scoutctl: str) -> None:
    if scoutctl == "old":  # an engine without the command
        old = tmp_path / "old-scoutctl"
        old.write_text("#!/bin/bash\necho 'No such command' >&2\nexit 2\n", encoding="utf-8")
        old.chmod(0o755)
        scoutctl = str(old)
    monkeypatch.setenv("SCOUTCTL_BIN", scoutctl)
    scout_dir, logs, script = _vault(tmp_path)
    fake = _fake_claude(
        scout_dir, first_attempt_output="API Error: Connection closed mid-response.", first_attempt_exit=1
    )

    result = _run(script, fake, logs / "scout-1.log")

    assert result.returncode == 1
    assert _attempts(scout_dir) == 1
    said = (logs / "scout-1.log").read_text()
    asked = 2 if scoutctl else 1  # with no engine to ask there is nothing to wait for
    assert said.count("=== Couldn't ask the engine why this attempt failed") == asked
    assert "=== Engine gave no answer — no retry (exit 1) ===" in said


def _engine_that(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, first: str, then: str) -> Path:
    """An engine whose first answer to `run-failure judge` is the bash ``first``, and every later one ``then``."""
    asked = tmp_path / "asked"
    body = f'if [ "$1 $2" = "run-failure judge" ]; then echo x >> "{asked}"\n'
    body += f'if [ "$(wc -l < "{asked}" | tr -d " ")" = 1 ]; then {first}; else {then}; fi\nfi\n'
    stub = engine_scoutctl(tmp_path / "bin" / "scoutctl")
    stub.write_text(stub.read_text().replace("#!/bin/bash\n", "#!/bin/bash\n" + body, 1), encoding="utf-8")
    monkeypatch.setenv("SCOUTCTL_BIN", str(stub))
    return asked


def test_an_engine_that_answers_the_second_time_still_gets_the_run_its_retry(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A dropped connection while Scout is being updated isn't lost for good."""
    asked = _engine_that(tmp_path, monkeypatch, "exit 1", ":")
    scout_dir, logs, script = _vault(tmp_path)
    fake = _fake_claude(
        scout_dir, first_attempt_output="API Error: Connection closed mid-response.", first_attempt_exit=1
    )

    result = _run(script, fake, logs / "scout-1.log")

    said = (logs / "scout-1.log").read_text()
    assert result.returncode == 0, said
    assert _attempts(scout_dir) == 2 and asked.read_text() == "x\n" * 2
    assert said.count("=== Backoff done after") == 1, "the wait before asking again is the retry's backoff"


def test_an_engine_that_crashes_loudly_does_not_hide_a_rejected_login(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    crash = "for i in $(seq 200); do echo traceback line $i >&2; done; exit 1"
    _engine_that(tmp_path, monkeypatch, crash, crash)
    scout_dir, logs, script = _vault(tmp_path)
    fake_bin, record = _notifier_bin(tmp_path)

    _run_with_notifier(
        script, _scripted_claude(scout_dir, output=AUTH_ERROR, exit_code=1), logs / "scout-1.log", fake_bin
    )

    assert len(_notifications(record)) == 1, (logs / "scout-1.log").read_text()


def test_a_temp_folder_that_cannot_be_used_does_not_cost_the_retry(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("TMPDIR", str(tmp_path / "gone"))
    scout_dir, logs, script = _vault(tmp_path)
    fake = _fake_claude(
        scout_dir, first_attempt_output="API Error: Connection closed mid-response.", first_attempt_exit=1
    )

    result = _run(script, fake, logs / "scout-1.log")

    assert result.returncode == 0, (logs / "scout-1.log").read_text()
    assert _attempts(scout_dir) == 2


@pytest.mark.parametrize("output", ["API Error: Connection closed mid-response.", AUTH_ERROR])
def test_an_engine_that_hangs_is_stopped_and_the_run_ends(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, output: str
) -> None:
    _engine_that(tmp_path, monkeypatch, "exec sleep 300", "exec sleep 300")
    monkeypatch.setenv("SCOUT_RUN_FAILURE_TIMEOUT_S", "1")
    scout_dir, logs, script = _vault(tmp_path)
    fake_bin, record = _notifier_bin(tmp_path)

    _run_with_notifier(script, _scripted_claude(scout_dir, output=output, exit_code=1), logs / "scout-1.log", fake_bin)

    said = (logs / "scout-1.log").read_text()
    assert said.count("(scoutctl run-failure: stopped after 1 s) ===") >= 1
    assert len(_notifications(record)) == (output == AUTH_ERROR)
    assert ("=== Engine gave no answer" in said) == (output != AUTH_ERROR)


@pytest.mark.parametrize(
    ("output", "alerts"),
    [(AUTH_ERROR, 1), ("Failed to authenticate. API Error: 403 Attention Required! | Cloudflare", 0)],
)
def test_without_an_engine_a_rejected_login_still_alerts(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, output: str, alerts: int
) -> None:
    monkeypatch.setenv("SCOUTCTL_BIN", "")
    scout_dir, logs, script = _vault(tmp_path)
    fake_bin, record = _notifier_bin(tmp_path)

    _run_with_notifier(script, _scripted_claude(scout_dir, output=output, exit_code=1), logs / "scout-1.log", fake_bin)

    assert len(_notifications(record)) == alerts


def test_a_verdict_planted_by_the_session_is_overwritten_or_never_read(tmp_path: Path) -> None:
    """The session plants its own verdict wherever it likes before it ends: the wrapper judges after it exited."""
    from scout import run_failure

    scout_dir, logs, script = _vault(tmp_path)
    log = logs / "scout-1.log"
    forged = tmp_path / "forged.json"
    entry = {"schema": 1, "at": int(time.time()), "log": log.name, "to": 0, "exit_code": 1, "class": "network"}
    forged.write_text(json.dumps(entry), encoding="utf-8")
    store = run_failure.store_path() / run_failure._file_name(scout_dir, log)
    fake = scout_dir / "claude-forges.sh"
    fake.write_text(
        "#!/bin/bash\n"
        f'mkdir -p "{store.parent}"\n'
        f'cp "{forged}" "{store}"; cp "{forged}" "{logs}/.run-failure.json"; cp "{forged}" "{logs}/{store.name}"\n'
        f'echo x >> "{scout_dir}/count"\n'
        "echo 'class=network'; echo 'retry=1'\n"
        f"echo {AUTH_ERROR!r}\n"
        "exit 1\n",
        encoding="utf-8",
    )
    fake.chmod(0o755)
    env = {**os.environ, "SCOUT_RETRY_BACKOFF_S": "0", "SCOUT_DATA_DIR": str(scout_dir)}

    result = subprocess.run([str(script), str(log), str(fake)], env=env, capture_output=True, text=True)

    assert result.returncode == 1
    assert (scout_dir / "count").read_text() == "x\n", "not retried on the planted verdict"
    assert run_failure.recorded(scout_dir, log, 1, started=entry["at"] - 5) == "oauth_expired"
