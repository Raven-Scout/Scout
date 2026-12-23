"""scout.run_failure: the one failure classifier, its policy table and the resume decision (#937).

The log tails below are the ones the retry wrapper's, the outcome recorder's and the Claude Code adapter's
own tests have always used (tests/integration/test_claude_with_retry.py, test_run_outcome.py,
tests/unit/test_agent_runtime_claude_code.py), so the classes the three gave keep coming out of the one.
Synthetic lines name Acme Co and alex@example.com where the CLI names the real organization and account.
"""

from __future__ import annotations

import json
import subprocess
import time
from datetime import UTC, datetime
from pathlib import Path

import pytest
from typer.testing import CliRunner

from scout import run_failure as rf
from scout import run_steps
from scout.cli import app
from scout.run_failure import Action, Backoff, Cause

AUTH_RACE_LINE = (
    "Claude Code couldn't verify your sign-in with Anthropic yet (its sign-in token was still being "
    "refreshed, often by another Claude Code process), so it couldn't load your organization's settings "
    "for alex@example.com."
)
ORG_SETTINGS_LINE = (
    "Claude Code is still loading your organization's settings. Acme Co requires them before a session can "
    "start; this usually takes a few seconds."
)
START_BANNER = (
    "=== Scout session start timeout: Claude Code started no session in 300 s of awake time "
    "(SCOUT_SESSION_START_TIMEOUT_S) — stopping this attempt ==="
)
CLOUDFLARE = "Failed to authenticate. API Error: 403 Attention Required! | Cloudflare"
TRANSIENT = "API Error: Connection closed mid-response. The response above may be incomplete."


# ---------- one attempt (the retry wrapper's view) ----------


@pytest.mark.parametrize(
    ("text", "exit_code", "cause"),
    [
        pytest.param(TRANSIENT, 1, Cause.NETWORK, id="connection-closed"),
        pytest.param(
            "API Error: Your computer went to sleep mid-response. The response above may be incomplete.",
            1,
            Cause.NETWORK,
            id="lid-close-sleep",
        ),
        pytest.param(
            "API Error: Can't reach the API server — check your internet or DNS (ENOTFOUND)", 1, Cause.NETWORK, id="dns"
        ),
        pytest.param("API Error: Unable to connect to API (ENOTFOUND)", 1, Cause.NETWORK, id="enotfound"),
        pytest.param("API Error: Unable to connect to API (FailedToOpenSocket)", 1, Cause.NETWORK, id="socket-open"),
        pytest.param("Error: socket connection was closed unexpectedly", 1, Cause.NETWORK, id="socket-closed"),
        pytest.param("Stream idle timeout - partial response received", 1, Cause.NETWORK, id="stream-idle"),
        pytest.param(
            "API Error: 500 Internal server error. This is a server-side issue, usually temporary — try again.",
            1,
            Cause.API_SERVER_ERROR,
            id="server-500",
        ),
        pytest.param("API Error: 5000 things", 1, Cause.CRASH, id="5000-is-not-500"),
        pytest.param("API Error: 529 Overloaded", 1, Cause.OVERLOADED, id="overloaded-529"),
        pytest.param(CLOUDFLARE, 1, Cause.EDGE_CHALLENGE, id="cloudflare"),
        pytest.param(AUTH_RACE_LINE, 1, Cause.AUTH_RACE, id="sign-in-race"),
        pytest.param(
            "Claude Code couldn't confirm it: its sign-in token was still being refreshed",
            1,
            Cause.AUTH_RACE,
            id="race-2",
        ),
        pytest.param(
            "Summary: Claude Code couldn't verify your sign-in with Anthropic yet", 1, Cause.CRASH, id="quoted-race"
        ),
        pytest.param(ORG_SETTINGS_LINE, 1, Cause.ORG_SETTINGS, id="org-settings"),
        pytest.param(
            "Claude Code couldn't reach Anthropic to load your organization's settings (could not connect).",
            1,
            Cause.ORG_SETTINGS,
            id="org-settings-unreachable",
        ),
        pytest.param(
            "Claude Code couldn't apply your organization's managed settings: none of …",
            1,
            Cause.CRASH,
            id="org-unusable",
        ),
        pytest.param(START_BANNER, 75, Cause.START_TIMEOUT, id="start-timeout"),
        pytest.param(START_BANNER, 1, Cause.CRASH, id="start-banner-needs-exit-75"),
        pytest.param("Failed to authenticate. API Error: 401", 1, Cause.AUTH_REJECTED, id="401"),
        pytest.param("OAuth token has expired", 1, Cause.AUTH_REJECTED, id="oauth-expired"),
        pytest.param("Not logged in · Please run /login", 1, Cause.AUTH_REJECTED, id="not-logged-in"),
        pytest.param("the log says: API Error: 401", 1, Cause.CRASH, id="quoted-401"),
        # The mixed case (#937 review): a bare "Failed to authenticate." is no proof of a bad login when the
        # CLI was losing its connection at the same time; any proof of one still wins over the connection.
        pytest.param(
            "Failed to authenticate.\nAPI Error: Unable to connect to API (ECONNRESET)",
            1,
            Cause.AUTH_UNCONFIRMED,
            id="bare-auth-during-network",
        ),
        pytest.param("Failed to authenticate.", 1, Cause.AUTH_REJECTED, id="bare-auth-alone"),
        pytest.param(
            "Failed to authenticate.\nError: ECONNRESET from a tool", 1, Cause.AUTH_REJECTED, id="bare-auth-tool-hint"
        ),
        pytest.param(
            "Failed to authenticate. API Error: 401\nStream idle timeout - partial response received",
            1,
            Cause.AUTH_REJECTED,
            id="401-during-network",
        ),
        pytest.param(
            "OAuth token has expired\nAPI Error: Connection closed mid-response.",
            1,
            Cause.AUTH_REJECTED,
            id="expired-during-network",
        ),
        pytest.param(
            "Not logged in · Please run /login\nAPI Error: Unable to connect to API (ENOTFOUND)",
            1,
            Cause.AUTH_REJECTED,
            id="logged-out-during-network",
        ),
        pytest.param(
            f"{CLOUDFLARE}\nFailed to authenticate. API Error: 401", 1, Cause.AUTH_REJECTED, id="edge-then-401"
        ),
        pytest.param("You've hit your session limit · resets 6:50pm", 1, Cause.USAGE_LIMIT, id="usage-limit"),
        pytest.param("API Error: 429 Too Many Requests", 1, Cause.RATE_LIMIT, id="429"),
        pytest.param("Error: Exceeded USD budget (5)", 1, Cause.BUDGET, id="budget"),
        pytest.param(
            f"{TRANSIENT}\nbudget spent, no retry: this run's attempts spent $25.00 of its $25.00 cap",
            1,
            Cause.BUDGET,
            id="budget-beats-network",
        ),
        pytest.param("fatal: Unable to create '/v/.git/index.lock': File exists.", 1, Cause.GIT_LOCK, id="git-lock"),
        pytest.param("getaddrinfo ENOTFOUND api.example.com", 1, Cause.NETWORK_HINT, id="tool-dns-error"),
        pytest.param(
            "=== Scout run timeout: stopped after 3600 s of awake time ===", 124, Cause.RUN_TIMEOUT, id="timeout"
        ),
        pytest.param(TRANSIENT, 143, Cause.SIGNALLED, id="terminated"),
        pytest.param("", 130, Cause.SIGNALLED, id="interrupted"),
        pytest.param("something else broke", 1, Cause.CRASH, id="crash"),
        pytest.param("all done", 0, Cause.OK, id="ok"),
    ],
)
def test_one_attempt_is_classified_by_its_own_output(text: str, exit_code: int, cause: Cause) -> None:
    assert rf.classify(text, exit_code).cause is cause


def test_a_usage_limit_carries_the_reset_it_names() -> None:
    now = datetime(2026, 12, 22, 14, 0, tzinfo=UTC)

    c = rf.classify("You've hit your session limit · resets 6:50pm (UTC)", 1, now=now)

    assert c.cause is Cause.USAGE_LIMIT and c.resets_at == datetime(2026, 12, 22, 18, 50, tzinfo=UTC)
    assert c.detail == "You've hit your session limit · resets 6:50pm (UTC)"


def test_the_detail_is_the_whole_line_that_decided_it() -> None:
    c = rf.classify(f"hook output\n{TRANSIENT}\nmore", 1)

    assert c.detail == TRANSIENT


def test_another_runtime_is_classified_by_its_adapter() -> None:
    # Claude's wording means nothing to another runtime's CLI: its adapter decides, mapped onto a cause.
    assert rf.classify(TRANSIENT, 1, runtime="codex").cause is not Cause.NETWORK
    assert rf.classify("all done", 0, runtime="codex").cause is Cause.OK
    assert rf.classify(START_BANNER, 75, runtime="codex").cause is Cause.START_TIMEOUT
    with pytest.raises(KeyError):
        rf.classify("x", 1, runtime="no-such-runtime")


# ---------- a whole run (the ledger's view) ----------


@pytest.mark.parametrize(
    ("log_text", "klass"),
    [
        ("Error: Exceeded USD budget (20)\n", "budget"),
        (
            f"{TRANSIENT}\nattempt cost: $25.00 (1 attempt recorded); this run so far $25.00\n"
            "budget spent, no retry: this run's attempts spent $25.00 of its $25.00 cap\n"
            "=== Budget spent — no retry (exit 1) ===\n",
            "budget",
        ),
        (
            f"{TRANSIENT}\n=== Transient API error detected — sleeping 60s before retry ===\n"
            "=== Claude retry attempt 2/2 at Mon Nov  2 13:20:00 CET 2026 ===\nError: Exceeded USD budget (16.6)\n",
            "budget",
        ),
        (
            "Error: something else\n=== Claude retry attempt 2/2 at Mon Nov  2 13:20:00 CET 2026 ===\n"
            "API Error: Connection closed mid-response.\n=== Retry exhausted: 2 attempts, last exit 1 ===\n",
            "network",
        ),
        ("Failed to authenticate. API Error: 401\n", "oauth_expired"),
        (f"{CLOUDFLARE}\n", "network"),
        (f"{CLOUDFLARE}\n=== Claude retry attempt 2/3 ===\nFailed to authenticate. API Error: 401\n", "oauth_expired"),
        (f"{CLOUDFLARE}\n=== Claude retry attempt 2/2 ===\nError: something unrelated broke\n", "network"),
        (
            "Research summary: the vendor site returned Attention Required! | Cloudflare\n"
            "Failed to authenticate. API Error: 401\n",
            "oauth_expired",
        ),
        (f"{AUTH_RACE_LINE}\n=== Claude retry attempt 2/2 ===\n{AUTH_RACE_LINE}\n", "auth_race"),
        (
            f"{AUTH_RACE_LINE}\n=== Claude retry attempt 2/2 ===\nAPI Error: Connection closed mid-response.\n",
            "network",
        ),
        (f"{AUTH_RACE_LINE}\n=== Claude retry attempt 2/2 ===\nNot logged in · Please run /login\n", "oauth_expired"),
        (
            f"API Error: Connection closed mid-response.\n=== Claude retry attempt 2/2 ===\n{AUTH_RACE_LINE}\n",
            "auth_race",
        ),
        (f"{ORG_SETTINGS_LINE}\n", "org_settings"),
        (f"Briefing: yesterday's run said {ORG_SETTINGS_LINE}\n", "unknown"),
        ("Summary: last week's runs failed to authenticate (OAuth session expired)\n", "unknown"),
        ("tracker fetch: HTTP/1.1 403 Forbidden\n", "unknown"),
        ("getaddrinfo ENOTFOUND api.example.com\n", "network"),
        ("fatal: Unable to create '/v/.git/index.lock': File exists.\n", "git_lock"),
        ("API Error: 429 Too Many Requests\n", "rate_limited"),
        ("You have hit your usage limit\n", "rate_limited"),
        ("Weekly limit reached · resets Mon 9am\n", "rate_limited"),
        ('API Error: 529 {"type":"overloaded_error"}\n', "rate_limited"),
        ("[budget-check] Window budget: $18.75, Skip at: $16.88\nsomething else broke\n", "unknown"),
        ("run finished (exit code: 1, duration: 4291s)\n", "unknown"),
    ],
)
def test_a_run_is_classified_by_its_last_attempt_then_the_rest(log_text: str, klass: str) -> None:
    assert rf.classify_run(log_text, 1).failure_class == klass


def test_a_start_timeout_on_the_last_attempt_is_one() -> None:
    log = f"{START_BANNER}\n=== Claude retry attempt 2/2 ===\n{START_BANNER}\n=== Retry exhausted: 2 attempts ===\n"

    assert rf.classify_run(log, 75).failure_class == "start_timeout"


def test_every_cause_has_a_ledger_class_the_ledger_already_knew() -> None:
    known = {"ok", "timeout", "budget", "oauth_expired", "auth_race", "org_settings", "start_timeout"}
    known |= {"network", "git_lock", "rate_limited", "unknown"}

    assert set(rf.LEDGER_CLASS) == set(Cause)
    assert set(rf.LEDGER_CLASS.values()) <= known


# ---------- the policy table ----------


def test_every_cause_has_a_policy() -> None:
    assert set(rf.POLICY) == set(Cause)


@pytest.mark.parametrize(
    "cause", [Cause.AUTH_REJECTED, Cause.BUDGET, Cause.RUN_TIMEOUT, Cause.SIGNALLED, Cause.GIT_LOCK]
)
def test_what_a_retry_cannot_fix_is_never_retried_or_resumed(cause: Cause) -> None:
    policy = rf.POLICY[cause]

    assert not policy.restart and not policy.resume and policy.backoff is Backoff.NONE


@pytest.mark.parametrize("cause", [Cause.USAGE_LIMIT, Cause.RATE_LIMIT])
def test_a_limit_backs_off_until_its_reset_instead_of_retrying(cause: Cause) -> None:
    policy = rf.POLICY[cause]

    assert policy.backoff is Backoff.UNTIL_RESET and not policy.restart and not policy.resume


@pytest.mark.parametrize(
    "cause",
    [
        Cause.NETWORK,
        Cause.EDGE_CHALLENGE,
        Cause.API_SERVER_ERROR,
        Cause.OVERLOADED,
        Cause.AUTH_RACE,
        Cause.AUTH_UNCONFIRMED,
        Cause.ORG_SETTINGS,
        Cause.START_TIMEOUT,
    ],
)
def test_a_transient_failure_is_retried_with_a_backoff_and_resumed_with_commits(cause: Cause) -> None:
    policy = rf.POLICY[cause]

    assert policy.restart and policy.resume and policy.backoff is Backoff.LINEAR


def test_only_the_sign_in_race_and_an_unconfirmed_sign_in_refresh_the_login_first() -> None:
    assert {c for c, p in rf.POLICY.items() if p.refresh_login} == {Cause.AUTH_RACE, Cause.AUTH_UNCONFIRMED}


def test_an_unconfirmed_sign_in_failure_is_retried_but_bounded() -> None:
    """The mixed case (#937 review): a bounded retry, never past the cap, and still the ledger's sign-in class."""
    c = rf.classify("Failed to authenticate.\nAPI Error: Unable to connect to API (ECONNRESET)", 1)

    assert c.failure_class == "oauth_expired"
    assert rf.decide(c, attempt=1, max_attempts=2, commits=0).action is Action.RETRY
    assert (rf.decide(c, attempt=2, max_attempts=2, commits=0).reason) == "exhausted"


@pytest.mark.parametrize("cause", [Cause.CRASH, Cause.NETWORK_HINT])
def test_a_failure_nothing_explains_is_never_restarted_but_may_be_resumed(cause: Cause) -> None:
    policy = rf.POLICY[cause]

    assert not policy.restart and policy.resume


# ---------- the decision ----------


def _c(cause: Cause) -> rf.Classification:
    return rf.Classification(cause, "detail")


def test_a_transient_failure_without_commits_starts_again() -> None:
    d = rf.decide(_c(Cause.NETWORK), attempt=1, max_attempts=2, commits=0)

    assert (d.action, d.reason) == (Action.RETRY, "retry")


def test_a_transient_failure_on_the_last_attempt_is_exhausted() -> None:
    d = rf.decide(_c(Cause.NETWORK), attempt=2, max_attempts=2, commits=0)

    assert (d.action, d.reason) == (Action.STOP, "exhausted")


def test_no_commits_so_no_resume() -> None:
    d = rf.decide(_c(Cause.CRASH), attempt=1, max_attempts=2, commits=0)

    assert (d.action, d.reason) == (Action.STOP, "not_retryable")


def test_commits_that_cannot_be_counted_never_resume() -> None:
    assert rf.decide(_c(Cause.CRASH), attempt=1, max_attempts=2, commits=None).action is Action.STOP
    assert rf.decide(_c(Cause.NETWORK), attempt=1, max_attempts=2, commits=None).action is Action.RETRY


@pytest.mark.parametrize("cause", [Cause.CRASH, Cause.NETWORK, Cause.NETWORK_HINT, Cause.AUTH_RACE])
def test_a_run_with_commits_is_resumed_never_restarted(cause: Cause) -> None:
    d = rf.decide(_c(cause), attempt=1, max_attempts=2, commits=3)

    assert (d.action, d.reason) == (Action.RESUME, "resume")


def test_already_resumed_once_so_stop() -> None:
    d = rf.decide(_c(Cause.NETWORK), attempt=2, max_attempts=3, commits=3, resumed=1)

    assert (d.action, d.reason) == (Action.STOP, "resumed_once")


def test_the_one_resume_may_go_one_attempt_past_the_retry_budget() -> None:
    # Attempt 1 dropped its connection before any commit and was restarted; attempt 2 committed, then died.
    d = rf.decide(_c(Cause.CRASH), attempt=2, max_attempts=2, commits=2)

    assert d.action is Action.RESUME


def test_no_resume_when_retries_or_resuming_are_off() -> None:
    assert rf.decide(_c(Cause.CRASH), attempt=1, max_attempts=1, commits=2).reason == "retries_off"
    assert rf.decide(_c(Cause.CRASH), attempt=1, max_attempts=2, commits=2, resume_allowed=False).reason == "resume_off"


@pytest.mark.parametrize("cause", [Cause.AUTH_REJECTED, Cause.USAGE_LIMIT, Cause.RATE_LIMIT])
def test_a_rejected_login_or_a_limit_stops_whatever_is_left(cause: Cause) -> None:
    for commits in (0, 4):
        d = rf.decide(_c(cause), attempt=1, max_attempts=3, commits=commits)
        assert (d.action, d.reason) == (Action.STOP, str(cause))


@pytest.mark.parametrize("cause", [Cause.RUN_TIMEOUT, Cause.SIGNALLED, Cause.BUDGET, Cause.GIT_LOCK])
def test_what_ended_the_run_on_purpose_is_never_resumed_even_with_commits(cause: Cause) -> None:
    assert rf.decide(_c(cause), attempt=1, max_attempts=3, commits=5).action is Action.STOP


# ---------- commits and the resume prompt ----------


def _git(repo: Path, *args: str, when: int | None = None) -> None:
    env = None
    if when is not None:
        import os

        stamp = f"@{when} +0000"
        env = {**os.environ, "GIT_AUTHOR_DATE": stamp, "GIT_COMMITTER_DATE": stamp}
    subprocess.run(["git", "-C", str(repo), *args], check=True, capture_output=True, env=env)


@pytest.fixture
def repo(tmp_path: Path) -> Path:
    r = tmp_path / "Scout"
    (r / ".scout-logs").mkdir(parents=True)
    _git(r, "init", "-q")
    _git(r, "config", "user.email", "test@example.com")
    _git(r, "config", "user.name", "Test")
    old = int(time.time()) - 86_400
    _git(r, "commit", "-q", "--allow-empty", "-m", "before the run", when=old)
    return r


def test_commits_since_lists_the_runs_window_newest_first(repo: Path) -> None:
    started = int(time.time()) - 600
    _git(repo, "commit", "-q", "--allow-empty", "-m", "kb: first update", when=started + 10)
    _git(repo, "commit", "-q", "--allow-empty", "-m", "action items: second", when=started + 20)

    found = rf.commits_since(repo, started)

    assert found is not None and [s for _, s in found] == ["action items: second", "kb: first update"]


def test_commits_since_is_unmeasured_without_a_repo_or_a_sane_start(tmp_path: Path, repo: Path) -> None:
    assert rf.commits_since(tmp_path / "nowhere", int(time.time()) - 60) is None
    assert rf.commits_since(repo, 5) is None
    assert rf.commits_since(repo, int(time.time()) + 3600) is None
    assert rf.commits_since(repo, int(time.time()) - 60) == []


def test_the_resume_prompt_keeps_the_runs_prompt_first_and_lists_its_commits() -> None:
    prompt = rf.resume_prompt("/scout run the briefing\n", [("abc1234", "kb: first update")], Cause.NETWORK)

    assert prompt.startswith("/scout run the briefing\n\n---\nRESUMING THIS RUN.")
    assert "- abc1234 kb: first update" in prompt and "cause: network" in prompt
    assert "Do not redo, revert or re-commit it." in prompt


def test_the_resume_prompt_caps_its_commit_list() -> None:
    commits = [(f"{i:07x}", f"commit {i}") for i in range(rf.MAX_LISTED_COMMITS + 5)]

    prompt = rf.resume_prompt("go", commits, Cause.CRASH)

    assert prompt.count("\n- ") == rf.MAX_LISTED_COMMITS + 1 and "and 5 older commit(s)" in prompt


# ---------- scoutctl run-failure ----------


def _fields(output: str) -> dict[str, str]:
    return dict(line.split("=", 1) for line in output.splitlines() if "=" in line)


def test_decide_reads_only_the_attempts_own_output(tmp_path: Path) -> None:
    log = tmp_path / "run.log"
    hooks = "pre-session hook: API Error: 401 from another service\n"
    log.write_text(hooks + f"{TRANSIENT}\n", encoding="utf-8")

    res = CliRunner().invoke(
        app,
        [
            "run-failure",
            "decide",
            str(log),
            "--exit-code",
            "1",
            "--attempt",
            "1",
            "--max-attempts",
            "2",
            "--from-byte",
            str(len(hooks)),
        ],
    )

    assert res.exit_code == 0, res.output
    fields = _fields(res.output)
    assert (fields["action"], fields["cause"], fields["failure_class"], fields["backoff"]) == (
        "retry",
        "network",
        "network",
        "linear",
    )
    assert fields["commits"] == "" and fields["detail"] == TRANSIENT


def test_decide_resumes_a_run_with_commits_and_records_it(repo: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("SCOUT_RUN_ID", "run-20261222-0800-abcd")
    started = int(time.time()) - 600
    _git(repo, "commit", "-q", "--allow-empty", "-m", "kb: first update", when=started + 10)
    log = repo / ".scout-logs" / "run.log"
    log.write_text("something else broke\n", encoding="utf-8")

    res = CliRunner().invoke(
        app,
        [
            "run-failure",
            "decide",
            str(log),
            "--exit-code",
            "1",
            "--attempt",
            "1",
            "--max-attempts",
            "2",
            "--vault",
            str(repo),
            "--started",
            str(started),
            "--record",
        ],
    )

    assert res.exit_code == 0, res.output
    fields = _fields(res.output)
    assert (fields["action"], fields["cause"], fields["commits"]) == ("resume", "crash", "1")
    events = [r for r in run_steps.read(repo) if r.get("step") == rf.RETRY_STEP]
    assert [e["event"] for e in events] == ["start", "end"]
    assert events[0]["action"] == "resume" and events[0]["commits"] == 1 and events[0]["attempt"] == 1


def test_decide_stops_after_one_resume(repo: Path) -> None:
    started = int(time.time()) - 600
    _git(repo, "commit", "-q", "--allow-empty", "-m", "kb: first update", when=started + 10)
    log = repo / ".scout-logs" / "run.log"
    log.write_text(f"{TRANSIENT}\n", encoding="utf-8")

    res = CliRunner().invoke(
        app,
        [
            "run-failure",
            "decide",
            str(log),
            "--exit-code",
            "1",
            "--attempt",
            "2",
            "--max-attempts",
            "2",
            "--vault",
            str(repo),
            "--started",
            str(started),
            "--resumed",
            "1",
        ],
    )

    assert _fields(res.output)["reason"] == "resumed_once"


def test_decide_cant_read_the_log(tmp_path: Path) -> None:
    res = CliRunner().invoke(
        app,
        ["run-failure", "decide", str(tmp_path / "x.log"), "--exit-code", "1", "--attempt", "1", "--max-attempts", "2"],
    )

    assert res.exit_code == 2


def test_classify_run_prints_the_ledger_class(tmp_path: Path) -> None:
    log = tmp_path / "run.log"
    log.write_text(
        f"{CLOUDFLARE}\n=== Claude retry attempt 2/2 ===\nError: something unrelated broke\n", encoding="utf-8"
    )

    res = CliRunner().invoke(app, ["run-failure", "classify", "--run", "--exit-code", "1", str(log)])
    as_json = CliRunner().invoke(app, ["run-failure", "classify", "--run", "--exit-code", "1", "--json", str(log)])

    assert res.output.strip() == "network"
    assert json.loads(as_json.output)["cause"] == "edge_challenge"


def test_resume_prompt_command_extends_the_prompt(repo: Path) -> None:
    started = int(time.time()) - 600
    _git(repo, "commit", "-q", "--allow-empty", "-m", "kb: first update", when=started + 10)

    res = CliRunner().invoke(
        app,
        ["run-failure", "resume-prompt", "--vault", str(repo), "--started", str(started), "--cause", "network"],
        input="You are Scout.",
    )

    assert res.exit_code == 0 and res.output.startswith("You are Scout.\n\n---\nRESUMING THIS RUN.")
    assert "kb: first update" in res.output


def test_resume_prompt_command_refuses_without_commits(repo: Path) -> None:
    res = CliRunner().invoke(
        app, ["run-failure", "resume-prompt", "--vault", str(repo), "--started", str(int(time.time()) - 60)], input="x"
    )

    assert res.exit_code == 3
