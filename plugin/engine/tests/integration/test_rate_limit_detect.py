"""templates/scripts/rate-limit-detect.sh — decides whether later runs back off.

After a failed session the runner calls ``scripts/rate-limit-detect.sh <log>
--write-tracker``: exit 0 means the log shows a rate limit, and the
``rate_limit`` row it appends to ``usage-tracker.jsonl`` makes the budget gate
hold later slots (until ``resets_at`` when the limit's line names it, #407); exit
1 means it doesn't. The engine answers (``scoutctl run-failure limit``); with no
answer the script falls back on the engine's own pattern, so every log here is read
both ways.

The templates are rendered into a temporary vault and run by the real shell.
"""

from __future__ import annotations

import json
import os
import subprocess
import sys
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest

from scout import run_failure
from scout.scripts.phase_assembly import render_template
from tests._retry_wrapper import write_retry_wrapper
from tests._run_failure import engine_scoutctl

SCRIPTS = Path(__file__).resolve().parents[3] / "templates" / "scripts"


def _install(vault: Path, name: str, **values: str) -> Path:
    values = {"SCOUT_DIR": str(vault), "SCOUTCTL_BIN": str(vault / "bin" / "scoutctl"), **values}
    text = render_template((SCRIPTS / f"{name}.tmpl").read_text(encoding="utf-8"), values)
    assert "{{" not in text
    path = vault / "scripts" / name
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8")
    path.chmod(0o755)
    return path


@pytest.fixture
def vault(tmp_path: Path) -> Path:
    v = tmp_path / "Scout"
    (v / ".scout-logs").mkdir(parents=True)
    return v


def _log(vault: Path, text: str) -> Path:
    log = vault / ".scout-logs" / "scout-2026-01-05_08-00.log"
    log.write_text(text, encoding="utf-8")
    return log


RATE_LIMITED = [
    # Claude Code's own lines (2.1.357), and wordings older versions used.
    pytest.param("You've hit your monthly spend limit \u00b7 /usage-credits to raise it\n", id="spend-limit"),
    pytest.param("You've hit your team's shared budget\n", id="team-budget"),
    pytest.param("You're out of extra usage \u00b7 resets 3pm (UTC)\n", id="extra-usage"),
    pytest.param("You\u2019re out of usage credits. Run /usage-credits to continue\n", id="usage-credits"),
    pytest.param("Your organization is out of usage credits. Contact your admin to add more.\n", id="org-credits"),
    pytest.param(
        "The organization you're using is out of usage credits for Claude Code\n", id="org-credits-claude-code"
    ),
    pytest.param("Credit balance is too low\n", id="credit-balance"),
    pytest.param(
        "API Error: 400 You have reached your specified API usage limits. "
        "You will regain access on 2027-01-01 at 00:00 UTC.\n",
        id="api-usage-limits",
    ),
    pytest.param(
        'API Error: 400 {"type":"error","error":{"type":"invalid_request_error","message":"You have reached your '
        'specified API usage limits. You will regain access on 2027-01-01 at 00:00 UTC."}}\n',
        id="api-usage-limits-body",
    ),
    pytest.param(
        'API Error: 400 {"type":"error","error":{"type":"invalid_request_error","message":"Your credit balance is too '
        'low to access the Anthropic API."}}\n',
        id="api-credit-balance-body",
    ),
    pytest.param("Claude AI usage limit reached|1767625200\n", id="old-usage-limit"),
    pytest.param("Claude AI usage limit reached \u00b7 resets 6:50pm (UTC)\n", id="old-usage-limit-reset"),
    pytest.param("5-hour limit reached \u2219 resets 1am\n", id="5-hour"),
    pytest.param("Usage is paused for your organization. For help, please contact support.\n", id="org-paused"),
    pytest.param("This request exceeds your group's budget. Ask your admins to raise it\n", id="group-budget"),
    pytest.param(
        "API Error: Server is temporarily limiting requests (not your usage limit) \u00b7 Rate limited\n", id="server"
    ),
    pytest.param("API Error: Request rejected (429) \u00b7 may be a temporary capacity issue\n", id="rejected-429"),
    pytest.param(
        'API Error: 429 {"type":"error","error":{"type":"rate_limit_error","message":"exceeds your rate limit"}}\n',
        id="429-body",
    ),
    pytest.param("API Error: Rate limit reached\n", id="api-rate-limit"),
    pytest.param("API Error: Repeated 529 Overloaded errors\n", id="repeated-529"),
    pytest.param("Opus is experiencing high load, please use /model to switch to Sonnet\n", id="high-load"),
    pytest.param("You've hit your session limit · resets 3pm\n", id="session-limit"),
    pytest.param("Weekly limit reached · resets Mon 9am\n", id="limit-resets-rewording"),
    pytest.param("You've hit your weekly limit · resets Oct 15 at 2pm (Europe/Prague)\n", id="weekly-limit-date"),
    pytest.param("You have hit your usage limit\n", id="usage-limit"),
    pytest.param("API Error: 429 Too Many Requests\n", id="http-429"),
]


def _env(**extra: str) -> dict[str, str]:
    """No ``scoutctl`` but the vault's own, and no locale, as launchd starts a run."""
    env = {k: v for k, v in os.environ.items() if k not in ("LANG", "LC_ALL", "LC_CTYPE", "SCOUTCTL_BIN")}
    return {**env, "PATH": "/usr/bin:/bin", **extra}


@pytest.mark.parametrize("engine", [True, False], ids=["engine", "no-engine"])
@pytest.mark.parametrize("log_text", RATE_LIMITED)
def test_a_rate_limited_log_is_detected(vault: Path, log_text: str, engine: bool) -> None:
    if engine:
        _real_scoutctl(vault)
    detect = _install(vault, "rate-limit-detect.sh")

    result = subprocess.run(
        [str(detect), str(_log(vault, log_text)), "--write-tracker"],
        env=_env(),
        capture_output=True,
        text=True,
        check=False,
    )

    assert result.returncode == 0, result.stderr
    (row,) = _tracker(vault)  # valid JSON, whatever the line holds
    assert row["signal"] == log_text.strip()


@pytest.mark.parametrize("line", ["Traceback line {}: something went wrong in the engine", "{}"])
def test_an_engine_that_crashes_does_not_hide_a_usage_limit(vault: Path, line: str) -> None:
    """The retry wrapper logs only the end of what the engine printed: the detector reads the log's last 100 lines."""
    detect = _install(vault, "rate-limit-detect.sh")
    wrapper = write_retry_wrapper(vault / "scripts" / "claude-with-retry.sh", vault)
    log = _log(vault, "")
    claude = vault / "claude"
    claude.write_text("#!/bin/bash\necho 'API Error: 429 Too Many Requests'\nexit 1\n", encoding="utf-8")
    crash = vault / "bin" / "scoutctl"
    crash.parent.mkdir()
    crash.write_text(
        '#!/bin/bash\nfor i in $(seq 300); do echo "' + line.format("$i") + '" >&2; done\necho -n last >&2\nexit 1\n',
        encoding="utf-8",
    )
    for script in (claude, crash):
        script.chmod(0o755)
    env = {**os.environ, "SCOUT_RETRY_BACKOFF_S": "0", "SCOUTCTL_BIN": str(crash)}

    ran = subprocess.run([str(wrapper), str(log), str(claude), "--name", "a run"], env=env, check=False)
    found = subprocess.run([str(detect), str(log)], capture_output=True, text=True, check=False)

    said = log.read_text(encoding="utf-8")
    assert ran.returncode == 1
    assert found.returncode == 0, said
    assert "\nlast\n=== Couldn't ask the engine why this attempt failed" in said, "the end of the crash is kept"


NOT_LIMITED = [
    # Each of these used to pause every run for two hours.
    "slack: rate limited, trying again in 30 s",
    "pre-session hook: the tracker API answered 429",
    "wrote 4291 bytes",
    "=== Scout run finished (exit code: 1, duration: 1429s) ===",
    "the vendor's page says it is overloaded",
    "webhook deliveries are throttled",
    "Team capacity for next sprint is 40 points",
    "Request too large (max 32MB)",
    "API Error: 400 messages: at least one message is required",
    "The tracker says you have reached your specified API usage limits",
    "token limit exceeded for one tool result",
    "Reminder: the GitHub rate limit resets at 3pm",
    "GitHub rate limit reached, resets at 3pm",
    "Noted: we hit your usage limit in the demo",
    # These never did.
    "Traceback: KeyError 'title'",
    "The vendor is experiencing high load",
    "Context limit reached \u00b7 /compact or /clear to continue",
    "Concurrent subagent limit reached: 10",
]


@pytest.mark.parametrize("engine", [True, False], ids=["engine", "no-engine"])
@pytest.mark.parametrize("line", NOT_LIMITED)
def test_a_line_that_only_mentions_a_limit_pauses_nothing(vault: Path, line: str, engine: bool) -> None:
    if engine:
        _real_scoutctl(vault)
    detect = _install(vault, "rate-limit-detect.sh")

    result = subprocess.run([str(detect), str(_log(vault, line + "\n")), "--write-tracker"], env=_env(), check=False)

    assert result.returncode == 1
    assert not (vault / ".scout-logs" / "usage-tracker.jsonl").exists()


def test_the_fallback_pattern_is_the_engines(vault: Path) -> None:
    script = _install(vault, "rate-limit-detect.sh").read_text(encoding="utf-8")

    assert f"LIMIT_RE='{run_failure.LIMIT_PATTERN}'\n" in script


@pytest.mark.parametrize("engine", [True, False], ids=["engine", "no-engine"])
def test_a_limit_an_earlier_attempt_got_past_pauses_nothing(vault: Path, engine: bool) -> None:
    if engine:
        _real_scoutctl(vault)
    detect = _install(vault, "rate-limit-detect.sh")
    log = _log(
        vault,
        "API Error: 529 Overloaded\n=== Claude retry attempt 2/2 at Mon Jan  5 ===\nError: something else broke\n",
    )

    assert subprocess.run([str(detect), str(log)], env=_env(), check=False).returncode == 1


@pytest.mark.parametrize("own_error", [False, True])
def test_the_sessions_last_message_quoting_a_limit_pauses_nothing(vault: Path, own_error: bool) -> None:
    """The run's transcript says what the model wrote; Claude Code's own line beside it still counts."""
    from scout.scripts import run_cost

    _real_scoutctl(vault)
    detect = _install(vault, "rate-limit-detect.sh")
    said = "API Error: 429 Too Many Requests"
    folder = run_cost.projects_dir() / "".join(c if c.isalnum() and c.isascii() else "-" for c in str(vault))
    folder.mkdir(parents=True)
    message = {"id": "m1", "model": "claude-x", "usage": {"output_tokens": 9}}
    message["content"] = [{"type": "text", "text": said}]
    rows = [{"type": "custom-title", "customTitle": "a run"}, {"type": "assistant", "message": message}]
    (folder / "s1.jsonl").write_text("".join(json.dumps(r) + "\n" for r in rows), encoding="utf-8")
    log = _log(vault, f"{said}\n" * (2 if own_error else 1))

    env = _env(SCOUT_RUN_NAME="a run", SCOUT_RUN_STARTED="1")
    result = subprocess.run([str(detect), str(log)], env=env, check=False)

    assert result.returncode == (0 if own_error else 1)


@pytest.mark.parametrize("beside", ["budget spent, no retry: this run's attempts spent $9.00", "a hook said ETIMEDOUT"])
def test_nothing_beside_a_limit_hides_it(vault: Path, beside: str) -> None:
    _real_scoutctl(vault)
    detect = _install(vault, "rate-limit-detect.sh")
    log = _log(vault, f"API Error: 429 Too Many Requests\n{beside}\n")

    assert subprocess.run([str(detect), str(log)], env=_env(), check=False).returncode == 0


@pytest.mark.parametrize("log_text", RATE_LIMITED)
def test_run_outcome_labels_what_the_detector_pauses_for(vault: Path, tmp_path: Path, log_text: str) -> None:
    """Every log that pauses later runs is a `rate_limited` row in the ledger."""
    stub = engine_scoutctl(tmp_path / "scoutctl")
    outcome = _install(vault, "run-outcome.sh", SCOUTCTL_BIN=str(stub), INSTANCE_NAME="Scout")
    detect = _install(vault, "rate-limit-detect.sh")
    log = _log(vault, log_text)

    assert subprocess.run([str(detect), str(log)], check=False).returncode == 0
    subprocess.run([str(outcome), "record", "dreaming-nightly", "1", "0", str(log)], check=True, capture_output=True)

    rows = [json.loads(line) for line in (vault / ".scout-logs" / "run-outcomes.jsonl").read_text().splitlines()]
    assert rows[-1]["failure_class"] == "rate_limited"


# ---------- the tracker row names the reset (#407) ----------


def _real_scoutctl(vault: Path) -> Path:
    """The installed path the template names, running this checkout's engine."""
    path = vault / "bin" / "scoutctl"
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(f'#!/bin/sh\nexec "{sys.executable}" -m scout.cli "$@"\n', encoding="utf-8")
    path.chmod(0o755)
    return path


def _tracker(vault: Path) -> list[dict]:
    path = vault / ".scout-logs" / "usage-tracker.jsonl"
    return [json.loads(line) for line in path.read_text(encoding="utf-8").splitlines()]


def _in_three_hours() -> datetime:
    return (datetime.now(UTC) + timedelta(hours=3)).replace(second=0, microsecond=0)


def test_the_tracker_row_records_when_the_limit_lifts(vault: Path) -> None:
    _real_scoutctl(vault)
    detect = _install(vault, "rate-limit-detect.sh")
    lifts = _in_three_hours()
    log = _log(vault, f"You've hit your session limit · resets {lifts:%H:%M} (UTC)\n")

    subprocess.run([str(detect), str(log), "--write-tracker"], check=True, capture_output=True)

    (row,) = _tracker(vault)
    assert row["type"] == "rate_limit"
    assert row["resets_at"] == lifts.strftime("%Y-%m-%dT%H:%M:%SZ")


@pytest.mark.parametrize(
    "log_text",
    [
        pytest.param("You've hit your session limit · resets soon\n", id="no-time"),
        pytest.param("API Error: 429 Too Many Requests\n", id="no-reset-named"),
    ],
)
def test_a_row_without_a_readable_reset_has_no_resets_at(vault: Path, log_text: str) -> None:
    _real_scoutctl(vault)
    detect = _install(vault, "rate-limit-detect.sh")

    subprocess.run([str(detect), str(_log(vault, log_text)), "--write-tracker"], check=True, capture_output=True)

    (row,) = _tracker(vault)
    assert row["type"] == "rate_limit" and "resets_at" not in row


@pytest.mark.parametrize("engine", ["", "exit 2"], ids=["engine", "older-engine"])
def test_the_reset_is_the_limits_own(vault: Path, engine: str) -> None:
    """Another "limit resets" in the log, later than Claude's, says nothing about when Scout resumes."""
    scoutctl = _real_scoutctl(vault)
    if engine:  # one without `run-failure limit`
        real = scoutctl.read_text(encoding="utf-8").replace("#!/bin/sh\n", "")
        scoutctl.write_text(f'#!/bin/sh\n[ "$1" = run-failure ] && {engine}\n{real}', encoding="utf-8")
    detect = _install(vault, "rate-limit-detect.sh")
    lifts = _in_three_hours()
    other = lifts + timedelta(hours=2)
    log = _log(
        vault,
        f"You've hit your session limit \u00b7 resets {lifts:%H:%M} (UTC)\n"
        f"the tracker's limit resets {other:%H:%M} (UTC)\n",
    )

    subprocess.run([str(detect), str(log), "--write-tracker"], env=_env(), check=True)

    (row,) = _tracker(vault)
    assert row["resets_at"] == lifts.strftime("%Y-%m-%dT%H:%M:%SZ")


@pytest.mark.parametrize(
    ("limit", "named"), [("You've hit your session limit \u00b7 resets {} (UTC)", True), ("API Error: 429 {}", False)]
)
def test_the_ledger_and_the_pause_name_the_same_reset(vault: Path, limit: str, named: bool) -> None:
    """The scheduler offers a held slot again at the ledger's time, and the budget gate holds it until the pause's."""
    _real_scoutctl(vault)
    detect = _install(vault, "rate-limit-detect.sh")
    outcome = _install(vault, "run-outcome.sh", INSTANCE_NAME="Scout")
    lifts = _in_three_hours()
    other = lifts + timedelta(hours=2)
    log = _log(vault, f"{limit.format(f'{lifts:%H:%M}')}\ntracker: API limit resets {other:%H:%M} (UTC)\n")

    subprocess.run([str(detect), str(log), "--write-tracker"], env=_env(), check=True)
    subprocess.run([str(outcome), "record", "dreaming-nightly", "1", "0", str(log)], env=_env(), check=True)

    (pause,) = _tracker(vault)
    (row,) = [json.loads(ln) for ln in (vault / ".scout-logs" / "run-outcomes.jsonl").read_text().splitlines()]
    assert pause.get("resets_at") == (lifts.strftime("%Y-%m-%dT%H:%M:%SZ") if named else None)
    assert row.get("resets_at") == (int(lifts.timestamp()) if named else None)


def test_the_row_is_written_without_scoutctl(vault: Path) -> None:
    """No engine (a broken install): the row is still written, as before #407."""
    detect = _install(vault, "rate-limit-detect.sh")
    log = _log(vault, "You've hit your session limit · resets 3pm\n")

    result = subprocess.run(
        [str(detect), str(log), "--write-tracker"],
        env={**os.environ, "PATH": "/usr/bin:/bin"},
        capture_output=True,
        text=True,
        check=False,
    )

    assert result.returncode == 0, result.stderr
    (row,) = _tracker(vault)
    assert "resets_at" not in row


# ---------- a runtime that isn't Claude Code (plan 2F.2) ----------

AGY_QUOTA = 'AGY_ERROR: {"status":"RESOURCE_EXHAUSTED","message":"individual quota reached"}\n'


def _agy_env(vault: Path, **extra: str) -> dict[str, str]:
    return {**os.environ, "SCOUT_AGENT_RUNTIME": "antigravity", "SCOUT_DATA_DIR": str(vault), **extra}


def test_an_agy_quota_is_detected_by_its_adapter_and_names_the_runtime(vault: Path) -> None:
    _real_scoutctl(vault)
    detect = _install(vault, "rate-limit-detect.sh")
    log = _log(vault, "=== Scout run starting ===\n" + AGY_QUOTA)

    result = subprocess.run(
        [str(detect), str(log), "--write-tracker"], env=_agy_env(vault), capture_output=True, text=True, check=False
    )

    assert result.returncode == 0, result.stderr
    (row,) = _tracker(vault)
    assert row["type"] == "rate_limit" and row["agent_runtime"] == "antigravity" and row["provider"] == "google"


@pytest.mark.parametrize("log_text", RATE_LIMITED)
def test_claudes_patterns_never_read_an_agy_log(vault: Path, log_text: str) -> None:
    """In an agy run's log those words are the model's text in the event stream, or nobody's: not agy's quota."""
    _real_scoutctl(vault)
    detect = _install(vault, "rate-limit-detect.sh")
    event = json.dumps({"type": "step_update", "step_type": "agent_response", "text": log_text})

    result = subprocess.run(
        [str(detect), str(_log(vault, event + "\n")), "--write-tracker"], env=_agy_env(vault), check=False
    )

    assert result.returncode == 1
    assert not (vault / ".scout-logs" / "usage-tracker.jsonl").exists()


def test_an_agy_run_without_an_engine_detects_nothing(vault: Path) -> None:
    detect = _install(vault, "rate-limit-detect.sh")
    log = _log(vault, AGY_QUOTA + "You've hit your session limit · resets 3pm\n")

    result = subprocess.run(
        [str(detect), str(log), "--write-tracker"], env=_agy_env(vault, PATH="/usr/bin:/bin"), check=False
    )

    assert result.returncode == 1
    assert not (vault / ".scout-logs" / "usage-tracker.jsonl").exists()


def _recording_scoutctl(tmp_path: Path) -> tuple[Path, Path]:
    """A scoutctl elsewhere than the template's path, that records its arguments and finds no limit."""
    calls = tmp_path / "calls.txt"
    stub = tmp_path / "other-bin" / "scoutctl"
    stub.parent.mkdir()
    stub.write_text(f'#!/bin/sh\nprintf "%s\\n" "$*" >> "{calls}"\nexit 1\n', encoding="utf-8")
    stub.chmod(0o755)
    return stub, calls


@pytest.mark.parametrize(
    ("args", "passed"),
    [
        (["--write-tracker", "--exit-code", "7"], "--exit-code 7 --write-tracker"),
        (["--exit-code", "7", "--write-tracker"], "--exit-code 7 --write-tracker"),
        (["--write-tracker", "--exit-code"], "--exit-code 1 --write-tracker"),  # no value: the default, no crash
        (["--exit-code", "x7"], "--exit-code 1"),  # not a number: the default
    ],
)
def test_an_agy_run_passes_its_exit_code_to_the_scoutctl_it_names(
    vault: Path, tmp_path: Path, args: list[str], passed: str
) -> None:
    """#909 review: SCOUTCTL_BIN (as run-outcome.sh reads it) wins over the template's path, and the run's exit
    code reaches the adapter's classify_failure."""
    stub, calls = _recording_scoutctl(tmp_path)
    detect = _install(vault, "rate-limit-detect.sh")
    log = _log(vault, AGY_QUOTA)

    result = subprocess.run([str(detect), str(log), *args], env=_agy_env(vault, SCOUTCTL_BIN=str(stub)), check=False)

    assert result.returncode == 1
    assert calls.read_text().splitlines() == [f"agent-runtime classify --runtime antigravity {passed} {log}"]
