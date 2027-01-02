"""scout.run_failure: one judgement of why a run's attempt failed, from the CLI's own words (#937)."""

from __future__ import annotations

import json
import os
import re
import time
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

import pytest
from typer.testing import CliRunner

from scout import run_failure
from scout.agent_runtimes.base import Failure, FailureKind
from scout.cli import app
from scout.kb import hook_paths
from scout.run_failure import judge
from tests._agent_runtimes import DummyRuntime, registered

TEMPLATES = Path(__file__).resolve().parents[3] / "templates"
NAME = "scout-morning-briefing-20261222-0800"
RACE = "Claude Code couldn't verify your sign-in with Anthropic yet: the sign-in token was still being refreshed."
DROPPED = "API Error: Connection closed mid-response. The response above may be incomplete."
REJECTED = "Failed to authenticate. API Error: 401"
LIMIT = "You've hit your weekly limit \u00b7 resets Oct 13 at 2pm (UTC)"


@pytest.fixture
def vault(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    v = tmp_path / "Scout"
    (v / ".scout-logs").mkdir(parents=True)
    monkeypatch.setenv("CLAUDE_CONFIG_DIR", str(tmp_path / "claude"))
    return v


def _log(vault: Path, text: str, name: str = "scout-1.log") -> Path:
    path = vault / ".scout-logs" / name
    path.write_text(text, encoding="utf-8")
    return path


def _model_row(text: str, message_id: str = "msg_1", **extra: object) -> dict:
    message = {
        "id": message_id,
        "model": "claude-opus",
        "usage": {"output_tokens": 12},
        "content": [{"type": "text", "text": text}],
    }
    return {"type": "assistant", "message": message, **extra}


def _error_row(text: str) -> dict:
    message = {
        "id": "a-uuid",
        "model": "<synthetic>",
        "usage": {"output_tokens": 0},
        "content": [{"type": "text", "text": text}],
    }
    return {"type": "assistant", "isApiErrorMessage": True, "message": message}


def _transcript(vault: Path, *rows: dict | str, name: str = NAME, stem: str = "s1") -> Path:
    from scout.scripts import run_cost

    folder = run_cost.projects_dir() / "".join(c if c.isalnum() and c.isascii() else "-" for c in str(vault))
    folder.mkdir(parents=True, exist_ok=True)
    path = folder / f"{stem}.jsonl"
    head = {"type": "custom-title", "customTitle": name}
    lines = [r if isinstance(r, str) else json.dumps(r) for r in (head, *rows)]
    path.write_text("\n".join(lines) + "\n", encoding="utf-8")
    return path


# --- the classes, and what is retried ---------------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("line", "code", "klass", "retry"),
    [
        # The login or the token: a person has to act.
        (REJECTED, 1, "oauth_expired", False),
        ("OAuth session expired and could not be refreshed", 1, "oauth_expired", False),
        # Its access token ended: the wrapper renews the login first, where it can (#893).
        ("Failed to authenticate. API Error: 401 OAuth access token has expired.", 1, "oauth_expired", True),
        ("OAuth token has expired", 1, "oauth_expired", True),
        ("Not logged in \u00b7 Please run /login", 1, "oauth_expired", False),
        # The account itself may not use Claude Code: not a login to renew, and no retry helps.
        ("Your account does not have access to Claude Code. Please run /login.", 1, "no_access", False),
        (
            "Your organization does not have access to Claude. Please login again or contact your administrator.",
            1,
            "no_access",
            False,
        ),
        (
            "Your organization has disabled Claude subscription access for Claude Code \u00b7 Use an Anthropic API key "
            "instead, or ask your admin to enable access",
            1,
            "no_access",
            False,
        ),
        (
            "Your account is on hold and can't use Claude Code. View details or appeal: https://claude.ai/restricted",
            1,
            "no_access",
            False,
        ),
        ("A note says: Your account does not have access to Claude", 1, "unknown", False),
        # Spent or stopped on purpose.
        ("Error: Exceeded USD budget (16.6)", 1, "budget", False),
        ("budget spent, no retry: this run's attempts spent $25.00 of its $25.00 cap", 1, "budget", False),
        ("=== Scout run timeout: 90 min of awake time ===", 124, "timeout", False),
        ("=== Scout run timeout: 90 min of awake time ===", 1, "unknown", False),
        # A limit that lifts hours later.
        (LIMIT, 1, "rate_limited", False),
        ("5-hour limit reached \u2219 resets 1am", 1, "rate_limited", False),
        ("API Error: 429 Too Many Requests", 1, "rate_limited", False),
        ("You have hit your usage limit", 1, "rate_limited", False),
        # What a fresh attempt gets past.
        (RACE, 1, "auth_race", True),
        ("Claude Code is still loading your organization's settings. Acme Co requires them", 1, "org_settings", True),
        ("=== Scout session start timeout: Claude Code started no session ===", 75, "start_timeout", True),
        ("=== Scout session start timeout: Claude Code started no session ===", 1, "unknown", False),
        ("Failed to authenticate. API Error: 403 Attention Required! | Cloudflare", 1, "network", True),
        ("API Error: 529 Overloaded", 1, "rate_limited", True),
        ("API Error: 500 Internal server error.", 1, "network", True),
        (DROPPED, 1, "network", True),
        ("API Error: Your computer went to sleep mid-response.", 1, "network", True),
        ("API Error: Can't reach the API server (ENOTFOUND)", 1, "network", True),
        ("API Error: Unable to connect to API (ConnectionRefused)", 1, "network", True),
        # In step now: these were named network in the ledger and never retried (#937).
        ("API Error: connect ETIMEDOUT 203.0.113.7:443", 1, "network", True),
        ("Error: socket hang up", 1, "network", True),
        # Named, not retried.
        ("a hook said ECONNRESET", 1, "network", False),
        ("the page fetch ended in ETIMEDOUT", 1, "network", False),
        ("fatal: Unable to create '/v/.git/index.lock': File exists.", 1, "git_lock", False),
        ("Error: something else broke", 1, "unknown", False),
        ("API Error: 5000 things", 1, "unknown", False),
    ],
)
def test_every_failure_has_one_class_and_one_answer(line: str, code: int, klass: str, retry: bool) -> None:
    verdict = judge(["hook output", line], code)

    assert (verdict.failure_class, verdict.retry) == (klass, retry)


def test_success_is_ok() -> None:
    assert judge([REJECTED], 0).failure_class == "ok"


@pytest.mark.parametrize("first", [True, False])
@pytest.mark.parametrize(("line", "klass"), [(REJECTED, "oauth_expired"), (LIMIT, "rate_limited")])
def test_what_a_retry_cannot_help_beats_a_dropped_connection_beside_it(line: str, klass: str, first: bool) -> None:
    verdict = judge([line, DROPPED] if first else [DROPPED, line], 1)

    assert (verdict.failure_class, verdict.retry) == (klass, False)


def test_a_race_with_a_login_rejected_outside_the_sandbox_is_a_login_that_ended() -> None:
    verdict = judge([RACE], 1, login_refresh="rejected")

    assert (verdict.failure_class, verdict.retry, verdict.why) == ("oauth_expired", False, "login_rejected")


@pytest.mark.parametrize("said", ["", "ok", "failed", "timed_out", "token", "off", "unavailable"])
def test_any_other_refresh_outcome_leaves_a_race_a_race(said: str) -> None:
    verdict = judge([RACE], 1, login_refresh=said)

    assert (verdict.failure_class, verdict.retry) == ("auth_race", True)


def test_a_rejected_refresh_says_nothing_about_another_failure() -> None:
    assert judge([DROPPED], 1, login_refresh="rejected").retry is True


@pytest.mark.parametrize(
    ("line", "klass"),
    [(DROPPED, "budget"), ("Error: something else", "budget"), (REJECTED, "oauth_expired"), (LIMIT, "rate_limited")],
)
def test_with_no_money_left_nothing_is_retried_and_only_an_alert_or_a_limit_is_named_before_it(
    line: str, klass: str
) -> None:
    verdict = judge([line], 1, budget_spent=True)

    assert (verdict.failure_class, verdict.retry) == (klass, False)


def test_the_shell_scripts_keep_no_pattern_list_of_their_own() -> None:
    """One definition: the scripts hold only the rejected-login line they fall back on without an engine."""
    for name in ("claude-with-retry.sh.tmpl", "run-outcome.sh.tmpl"):
        code = [
            ln for ln in (TEMPLATES / "scripts" / name).read_text(encoding="utf-8").splitlines()
            if not ln.lstrip().startswith("#")
        ]  # fmt: skip
        for word in ("ECONNRESET", "mid-response", "529 Overloaded", "sign-in token was still", "resets", "hang up"):
            assert not [ln for ln in code if word in ln and "resets_at" not in ln and "resets-at" not in ln], word


def test_the_two_scripts_stop_a_hanging_engine_the_same_way() -> None:
    found = []
    for name in ("claude-with-retry.sh.tmpl", "run-outcome.sh.tmpl"):
        text = (TEMPLATES / "scripts" / name).read_text(encoding="utf-8")
        found.append(text[text.index("# bounded <seconds>") : text.index("BOUNDED_S=$(( waited / 5 ))\n}\n")])
    assert found[0] == found[1]


# --- other runtimes ---------------------------------------------------------------------------------------------------


class _Fails(DummyRuntime):
    failure = Failure(FailureKind.OTHER, None, "exit 1")

    def classify_failure(self, log_tail: str, exit_code: int) -> Failure:
        return self.failure


@pytest.mark.parametrize(
    ("kind", "klass", "retry"),
    [
        (FailureKind.TRANSIENT, "network", True),
        (FailureKind.USAGE_LIMIT, "rate_limited", False),
        (FailureKind.AUTH, "unknown", False),  # oauth_expired would say to sign in to Claude
        (FailureKind.OTHER, "unknown", False),
    ],
)
def test_another_runtime_is_judged_by_its_adapter(kind: FailureKind, klass: str, retry: bool) -> None:
    adapter = _Fails()
    adapter.failure = Failure(kind, None, "its words")
    with registered(adapter):
        verdict = judge(["its words"], 1, runtime=adapter.id)

    assert (verdict.failure_class, verdict.retry) == (klass, retry)


def test_another_runtimes_events_name_no_class_and_claudes_rejected_login_still_does() -> None:
    adapter = _Fails()
    with registered(adapter):
        assert judge(['{"text": "ECONNRESET"}'], 1, runtime=adapter.id).failure_class == "unknown"
        assert judge(["read ECONNRESET"], 1, runtime=adapter.id).failure_class == "network"
        assert judge([REJECTED], 1, runtime=adapter.id).failure_class == "oauth_expired"


def test_a_runtime_the_engine_does_not_know_is_unknown() -> None:
    assert judge([DROPPED], 1, runtime="nonesuch").failure_class == "unknown"


# --- a run whose model is on this machine -----------------------------------------------------------------------------

LOCAL = "claude-code-local"


@pytest.mark.parametrize(
    ("line", "claudes", "retry"),
    [
        (REJECTED, "oauth_expired", False),
        ("API Error: 403 forbidden", "oauth_expired", False),
        ("Not logged in \u00b7 Please run /login", "oauth_expired", False),
        (LIMIT, "rate_limited", False),
        ("API Error: 429 too many requests", "rate_limited", False),
        ("API Error: 529 Overloaded", "rate_limited", True),
        (DROPPED, "network", True),
        ("Unable to connect to API (ConnectionRefused)", "network", True),
        ("connect ECONNREFUSED 127.0.0.1:11434", "network", False),
        ("API Error: 500 the model crashed", "network", True),
        (RACE, "auth_race", True),
    ],
)
def test_a_local_servers_failure_is_never_claudes(vault: Path, line: str, claudes: str, retry: bool) -> None:
    """Whichever way it is judged: as an attempt, for the ledger, and after a login refresh said the login ended."""
    log = _log(vault, f"{line}\n")
    ours = judge([line], 1, runtime=LOCAL)

    assert (ours.failure_class, ours.retry, ours.why) == ("unknown", retry, "local_server")
    assert judge([line], 1, runtime=LOCAL, login_refresh="rejected") == ours
    assert run_failure.judge_attempt(vault, log, exit_code=1, start=0, runtime=LOCAL) == ours
    assert run_failure.recorded_or_judged(vault, log, exit_code=1, started=1, runtime=LOCAL) == "unknown"
    assert (judge([line], 1).failure_class, judge([line], 1).retry) == (claudes, retry)


def test_a_local_401_beside_a_dropped_connection_is_not_retried() -> None:
    assert judge([REJECTED, DROPPED], 1, runtime=LOCAL).retry is False


@pytest.mark.parametrize(
    ("line", "exit_code", "klass"),
    [
        ("=== Scout run timeout: 3600 s ===", 124, "timeout"),
        ("=== Scout session start timeout: 300 s ===", 75, "start_timeout"),
        ("Error: Exceeded USD budget (5)", 1, "budget"),
        ("fatal: Unable to create '.git/index.lock': File exists.", 128, "git_lock"),
        ("Error: something else broke", 1, "unknown"),
    ],
)
def test_a_local_run_keeps_scouts_own_classes(line: str, exit_code: int, klass: str) -> None:
    ours = judge([line], exit_code, runtime=LOCAL)

    assert ours.failure_class == klass
    assert ours == judge([line], exit_code)


def test_a_local_sessions_answer_is_left_out_too(vault: Path) -> None:
    answer = f"Yesterday's run ended with:\n{DROPPED}"
    _transcript(vault, _model_row(answer), _error_row("Error: something else broke"))
    log = _log(vault, f"{answer}\nError: something else broke\n")

    verdict = run_failure.judge_attempt(
        vault, log, exit_code=1, start=0, name=NAME, started=int(time.time()), runtime=LOCAL
    )

    assert (verdict.failure_class, verdict.retry) == ("unknown", False)


# --- never the model's words ------------------------------------------------------------------------------------------


@pytest.mark.parametrize("quoted", [REJECTED, LIMIT, "Unable to connect to API (ECONNRESET)", RACE])
def test_a_session_that_quotes_an_error_is_judged_by_the_clis_own(vault: Path, quoted: str) -> None:
    """The quote opens a line of the session's answer, word for word as the CLI prints it."""
    answer = f"Yesterday's briefing died. Its log said:\n\n{quoted}\n\nNothing else to report."
    _transcript(vault, _model_row(answer), _error_row("Error: something else broke"))
    log = _log(vault, f"{answer}\nError: something else broke\n")

    verdict = run_failure.judge_attempt(vault, log, exit_code=1, start=0, name=NAME, started=int(time.time()))

    assert (verdict.failure_class, verdict.retry) == ("unknown", False)


@pytest.mark.parametrize("line", [REJECTED, "Not logged in \u00b7 Please run /login"])
def test_a_message_that_is_only_a_rejected_login_line_never_hides_the_clis_own(vault: Path, line: str) -> None:
    _transcript(vault, _model_row(line))
    log = _log(vault, f"{line}\n")

    verdict = run_failure.judge_attempt(vault, log, exit_code=1, start=0, name=NAME, started=int(time.time()))

    assert verdict.why == "login_rejected"


@pytest.mark.parametrize(
    "row",
    ['{"type": "assistant", "n": ' + "9" * 5000 + "}", '{"type": "assistant", "n": ' + "[" * 200_000, '{"assistant"'],
    ids=["long-number", "deep", "cut"],
)
def test_a_transcript_line_that_cannot_be_read_is_skipped(vault: Path, row: str) -> None:
    answer = f"Yesterday it said:\n{DROPPED}"
    _transcript(vault, row, _model_row(answer), row)
    log = _log(vault, f"{answer}\nError: something else broke\n")

    verdict = run_failure.judge_attempt(vault, log, exit_code=1, start=0, name=NAME, started=int(time.time()))

    assert (verdict.failure_class, verdict.retry) == ("unknown", False)


def test_the_clis_own_error_counts_even_when_the_session_quoted_the_same_one(vault: Path) -> None:
    answer = f"The last run ended with:\n{REJECTED}"
    _transcript(vault, _model_row(answer), _error_row(REJECTED))
    log = _log(vault, f"{answer}\n{REJECTED}\n")

    verdict = run_failure.judge_attempt(vault, log, exit_code=1, start=0, name=NAME, started=int(time.time()))

    assert verdict.why == "login_rejected"


def test_an_error_row_is_never_taken_for_the_models_answer(vault: Path) -> None:
    unmarked = _error_row(REJECTED)
    del unmarked["isApiErrorMessage"]
    _transcript(vault, _model_row("Working on it."), unmarked)
    log = _log(vault, f"{REJECTED}\n")

    verdict = run_failure.judge_attempt(vault, log, exit_code=1, start=0, name=NAME, started=int(time.time()))

    assert verdict.why == "login_rejected"


def test_only_this_runs_last_message_is_left_out(vault: Path) -> None:
    now = int(time.time())
    _transcript(
        vault,
        _model_row("first answer"),
        _model_row("part one", "msg_2"),
        _model_row("part two", "msg_2"),
        _model_row("a subagent's", "msg_3", isSidechain=True),
        '{"type": "assistant", not json',
        '["assistant"]',
        {"type": "assistant", "message": "odd"},
    )
    _transcript(vault, _model_row("another run's"), name="another", stem="s2")
    old = _transcript(vault, _model_row("last week's"), stem="s3")
    os.utime(old, (now - 9000, now - 9000))
    os.mkfifo(old.with_name("s4.jsonl"))  # a pipe is never opened

    assert run_failure.last_messages(vault, NAME, started=now) == ["part one", "part two"]
    assert run_failure.last_messages(vault, "", started=now) == []


# --- one attempt ------------------------------------------------------------------------------------------------------


def test_an_attempt_is_judged_on_its_own_bytes(vault: Path) -> None:
    before, own = f"{REJECTED}\n", f"{DROPPED}\n"
    log = _log(vault, f"{before}{own}{LIMIT}\n")
    start = len(before)

    verdict = run_failure.judge_attempt(vault, log, exit_code=1, start=start, end=start + len(own))

    assert verdict.failure_class == "network"


@pytest.mark.parametrize("left", [RACE, DROPPED, REJECTED])
def test_a_log_cut_short_during_the_attempt_is_empty(vault: Path, left: str) -> None:
    """What is left isn't known to be the attempt's: an earlier one's dropped connection would start another session."""
    log = _log(vault, f"{left}\n")

    verdict = run_failure.judge_attempt(vault, log, exit_code=1, start=9999, end=12000)

    assert (verdict.failure_class, verdict.retry) == ("unknown", False)


def test_a_long_log_is_read_from_its_end_in_whole_lines(vault: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(run_failure, "MAX_ATTEMPT_BYTES", 40)
    log = _log(vault, "x" * 50 + f"API Error: 529 Overloaded\n{REJECTED}")

    assert run_failure.read_attempt(log) == REJECTED


def test_the_error_is_looked_for_at_the_attempts_end(vault: Path) -> None:
    log = _log(vault, f"{REJECTED}\n" + "a line of output\n" * 3000 + f"{DROPPED}\n")

    assert run_failure.judge_attempt(vault, log, exit_code=1, start=0).failure_class == "network"


def test_a_log_that_is_not_a_regular_file_is_empty(vault: Path) -> None:
    pipe = vault / ".scout-logs" / "pipe.log"
    os.mkfifo(pipe)

    assert run_failure.read_attempt(pipe) == "" == run_failure.read_attempt(vault / "gone.log")


def test_an_unreadable_log_is_unknown(vault: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    log = _log(vault, REJECTED)
    monkeypatch.setattr(Path, "open", lambda *a, **k: (_ for _ in ()).throw(PermissionError()))

    assert run_failure.judge_attempt(vault, log, exit_code=1, start=0).failure_class == "unknown"


def test_without_a_verdict_the_logs_last_attempt_is_judged_and_a_rejected_login_on_any(vault: Path) -> None:
    then = "=== Claude retry attempt 2/2 at Mon Nov  2 13:20:00 CET 2026 ===\nError: something else\n"

    dropped = run_failure.judge_attempt(vault, _log(vault, f"{DROPPED}\n{then}"), exit_code=1)
    rejected = run_failure.judge_attempt(vault, _log(vault, f"{REJECTED}\n{then}"), exit_code=1)

    assert (dropped.failure_class, rejected.failure_class) == ("unknown", "oauth_expired")


def _ended(why: str, code: int = 1) -> str:
    return f"=== {why} \u2014 no retry (exit {code}) ==="


BANNER = _ended("Authentication failure (HTTP 401/403)")


@pytest.mark.parametrize(
    ("lines", "klass"),
    [
        ([RACE, BANNER, "    Claude Code's API credentials were rejected."], "oauth_expired"),
        # A session's own copy comes before the line the wrapper ended the run with, whichever that is.
        ([BANNER, DROPPED, "=== Retry exhausted: 1 attempts, last exit 1 ==="], "network"),
        ([DROPPED, BANNER, "=== Retry exhausted: 1 attempts, last exit 1 ==="], "network"),
        ([BANNER, "Error: x", _ended("Failure not classified as transient")], "unknown"),
        ([BANNER, LIMIT, _ended("Claude usage limit")], "rate_limited"),
        ([BANNER, "Error: Exceeded USD budget (5)", _ended("Budget spent")], "budget"),
        # Not the wrapper's line: another exit code, or only part of a line.
        ([DROPPED, _ended("Authentication failure (HTTP 401/403)", 7)], "network"),
        ([DROPPED, f"The log says: {BANNER}"], "network"),
        ([DROPPED, f"{BANNER} again"], "network"),
    ],
)
def test_without_a_verdict_the_line_the_wrapper_ended_with_decides(vault: Path, lines: list[str], klass: str) -> None:
    log = _log(vault, "\n".join(lines) + "\n")

    assert run_failure.judge_attempt(vault, log, exit_code=1).failure_class == klass


def test_every_way_the_wrapper_gives_up_ends_with_a_line_the_engine_knows() -> None:
    text = (TEMPLATES / "scripts" / "claude-with-retry.sh.tmpl").read_text(encoding="utf-8")
    loop = text[text.index("end_on_rejected_login() {") :]
    endings = re.findall(r'echo "(=== .*(?:no retry|Retry exhausted).*===)"', loop)

    # Six from the verdict, two from the resume decision (scout/run_resume.py).
    assert len(endings) == 8 and loop.count('exit "$exit_code"') == 8
    for line in endings:
        said = line.replace("$MAX_ATTEMPTS", "3").replace("$exit_code", "1")
        assert run_failure._ending(["=== other ===", said], 1), said


# --- the verdict the recorder reads -----------------------------------------------------------------------------------


def _class(vault: Path, log: Path, started: int, code: int = 1) -> str:
    return run_failure.recorded_or_judged(vault, log, exit_code=code, started=started)


def test_the_recorder_gets_the_wrappers_verdict(vault: Path) -> None:
    now = int(time.time())
    log = _log(vault, f"{RACE}\n")
    assert run_failure.remember(vault, log, 1, run_failure.Verdict("oauth_expired", False, "login_rejected"))

    assert _class(vault, log, now - 30) == "oauth_expired"
    assert _class(vault, log, now - 30, code=0) == "ok"


def test_an_earlier_attempts_verdict_never_names_the_last_ones_failure(vault: Path) -> None:
    """Attempt 1's was kept, attempt 2's wasn't: called a race, the slot would be offered again."""
    log = _log(vault, f"{RACE}\n")
    assert run_failure.remember(vault, log, 1, run_failure.Verdict("auth_race", True, "auth_race"))
    started = int(time.time()) - 30
    assert _class(vault, log, started) == "auth_race"
    with log.open("a", encoding="utf-8") as f:
        f.write(f"=== Backoff done after 60s ===\n=== Claude retry attempt 2/2 at Tue Dec 22 ===\n{REJECTED}\n")

    assert run_failure.recorded(vault, log, 1, started=started) is None
    assert _class(vault, log, started) == "oauth_expired"


def test_a_retry_line_the_session_printed_itself_does_not_drop_its_verdict(vault: Path) -> None:
    log = _log(vault, f"=== Claude retry attempt 2/2 at Tue Dec 22 ===\n{RACE}\n")
    run_failure.remember(vault, log, 1, run_failure.Verdict("oauth_expired", False, "login_rejected"))

    assert _class(vault, log, int(time.time()) - 30) == "oauth_expired"


def test_a_verdict_on_a_log_that_was_cut_since_is_ignored(vault: Path) -> None:
    log = _log(vault, f"{RACE}\n" * 4)
    run_failure.remember(vault, log, 1, run_failure.Verdict("auth_race", True, "auth_race"))
    log.write_text(f"{REJECTED}\n", encoding="utf-8")

    assert _class(vault, log, int(time.time()) - 30) == "oauth_expired"


def test_a_race_the_wrapper_then_ended_as_a_rejected_login_is_one(vault: Path) -> None:
    """The second verdict wasn't kept; the wrapper's ending line says what the refresh found."""
    log = _log(vault, f"{RACE}\n")
    run_failure.remember(vault, log, 1, run_failure.Verdict("auth_race", True, "auth_race"))
    with log.open("a", encoding="utf-8") as f:
        f.write(f"{BANNER}\n    Claude Code's API credentials were rejected.\n")

    assert _class(vault, log, int(time.time()) - 30) == "oauth_expired"


@pytest.mark.parametrize(
    ("line", "klass"),
    [
        (DROPPED, "engine_unreachable"),
        (RACE, "engine_unreachable"),  # as a race the slot would be offered again
        ("Error: something else", "engine_unreachable"),
        (LIMIT, "rate_limited"),
        (REJECTED, "oauth_expired"),
        ("fatal: Unable to create '.git/index.lock': File exists.", "git_lock"),
    ],
)
def test_a_run_that_stopped_for_want_of_an_answer_says_so_unless_its_cause_stands_by_itself(
    vault: Path, line: str, klass: str
) -> None:
    log = _log(vault, f"{line}\n{_ended('Engine gave no answer')}\n")

    assert _class(vault, log, int(time.time()) - 30) == klass


def test_a_verdict_that_is_not_this_runs_is_ignored(vault: Path, tmp_path: Path) -> None:
    now = int(time.time())
    log = _log(vault, f"{RACE}\n")
    ended = run_failure.Verdict("oauth_expired", False, "login_rejected")

    run_failure.remember(vault, log, 1, ended, now=now - 500)
    assert _class(vault, log, now - 30) == "auth_race", "an earlier run's"
    run_failure.remember(vault, log, 1, ended, now=now + 9000)
    assert _class(vault, log, now - 30) == "auth_race", "from the future"
    run_failure.remember(vault, log, 1, ended)
    assert _class(vault, log, now - 30, code=2) == "auth_race", "another exit code"
    assert _class(vault, _log(vault, f"{RACE}\n", "other.log"), now - 30) == "auth_race", "another log"
    assert _class(vault, log, 0) == "auth_race", "no start to hold it to"
    other = tmp_path / "Other"
    other.mkdir()
    assert run_failure.recorded(other, log, 1, started=now - 30) is None, "another vault's"


@pytest.mark.parametrize(
    "text", ["", "[]", '{"schema": 9}', '{"schema": 1, "to": true}', "[" * 200_000, "[" + "9" * 5000 + "]"]
)
def test_a_store_that_cannot_be_read_is_no_verdict(vault: Path, text: str) -> None:
    log = _log(vault, f"{REJECTED}\n")
    kept = run_failure.store_path() / run_failure._file_name(vault, log)
    kept.parent.mkdir(parents=True, exist_ok=True)
    kept.write_text(text, encoding="utf-8")

    assert _class(vault, log, int(time.time()) - 30) == "oauth_expired"


def test_a_class_that_is_no_class_is_ignored(vault: Path) -> None:
    log = _log(vault, f"{REJECTED}\n")
    run_failure.remember(vault, log, 1, run_failure.Verdict("ok; rm", False, "x"))

    assert _class(vault, log, int(time.time()) - 30) == "oauth_expired"


def test_the_store_keeps_the_newest_runs(vault: Path, tmp_path: Path) -> None:
    log = _log(vault, "")
    verdict = run_failure.Verdict("network", True, "network")
    for i in range(run_failure.STORE_MAX_RUNS + 2):
        v = tmp_path / f"v{i}"
        v.mkdir()
        assert run_failure.remember(v, log, 1, verdict, now=1000 + i)

        kept = run_failure.store_path() / run_failure._file_name(v, log)
        os.utime(kept, (1000 + i, 1000 + i))

    left = [json.loads(p.read_text())["at"] for p in run_failure.store_path().iterdir()]
    assert len(left) == run_failure.STORE_MAX_RUNS and min(left) == 1002


def test_two_vaults_saving_at_once_lose_nothing(vault: Path, tmp_path: Path) -> None:
    other = tmp_path / "Other"
    other.mkdir()
    verdict = run_failure.Verdict("oauth_expired", False, "login_rejected")
    lost = []
    for i in range(20):
        log = _log(vault, "", f"scout-{i}.log")
        with ThreadPoolExecutor(2) as pool:
            assert all(pool.map(lambda v, log=log: run_failure.remember(v, log, 1, verdict), (vault, other)))
        lost += [v for v in (vault, other) if run_failure.recorded(v, log, 1, started=1) is None]
    assert not lost


def test_a_store_that_cannot_be_written_only_costs_the_verdict(vault: Path) -> None:
    folder = run_failure.store_path().parent
    folder.parent.mkdir(parents=True, exist_ok=True)
    folder.write_text("in the way", encoding="utf-8")
    log = _log(vault, f"{DROPPED}\n")

    assert run_failure.remember(vault, log, 1, run_failure.Verdict("network", True, "network")) is False
    assert _class(vault, log, int(time.time()) - 30) == "network"


@pytest.mark.parametrize("name", [hook_paths.RUN_FAILURE_NAME, hook_paths.LOGIN_REFRESH_LOCK_NAME])
def test_a_run_cannot_write_the_store_or_the_refresh_lock(
    name: str, vault: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    env = {"HOME": os.environ["HOME"], "SCOUT_STATE_DIR": str(tmp_path / "state")}
    roots = {Path(p) for p in hook_paths.engine_roots(env)}

    assert Path(os.environ["HOME"]) / ".local" / "state" / "scout" / name in roots
    assert tmp_path / "state" / name in roots
    assert name in hook_paths.PROTECTED_TOKENS
    monkeypatch.setenv("SCOUT_STATE_DIR", str(tmp_path / "state"))
    assert run_failure.store_path() == tmp_path / "state" / hook_paths.RUN_FAILURE_NAME
    assert run_failure.remember(vault, _log(vault, ""), 1, run_failure.Verdict("network", True, "network"))
    assert run_failure.store_path().is_dir()


# --- the commands -----------------------------------------------------------------------------------------------------


def test_judge_prints_the_verdict_and_class_reads_it_back(vault: Path) -> None:
    log = _log(vault, f"{RACE}\n")
    now = str(int(time.time()) - 5)
    base = ["--vault", str(vault), "--log", str(log), "--exit-code", "1", "--started", now]

    judged = CliRunner().invoke(app, ["run-failure", "judge", *base, "--login-refresh", "rejected"])
    klass = CliRunner().invoke(app, ["run-failure", "class", *base])

    assert judged.exit_code == 0, judged.output
    assert judged.stdout.splitlines() == ["class=oauth_expired", "retry=0", "why=login_rejected", f"line={RACE}"]
    assert klass.stdout.strip() == "oauth_expired"


def test_judge_says_when_a_retry_can_help(vault: Path) -> None:
    log = _log(vault, f"{DROPPED}\n")

    got = CliRunner().invoke(
        app, ["run-failure", "judge", "--vault", str(vault), "--log", str(log), "--exit-code", "1"]
    )

    assert got.stdout.splitlines()[:3] == ["class=network", "retry=1", "why=network"]


EXPIRED = "Failed to authenticate. API Error: 401 OAuth access token has expired."


@pytest.mark.parametrize(
    ("refresh", "why", "retry"),
    [("", "login_expired", True), ("ok", "login_expired", True), ("rejected", "login_rejected", False)],
)
def test_an_expired_access_token_is_retried_unless_the_login_has_ended(refresh: str, why: str, retry: bool) -> None:
    verdict = judge([EXPIRED], 1, login_refresh=refresh)

    assert (verdict.failure_class, verdict.why, verdict.retry) == ("oauth_expired", why, retry)


def test_another_runtime_never_retries_an_expired_claude_login() -> None:
    assert not judge([EXPIRED], 1, runtime="codex").retry
