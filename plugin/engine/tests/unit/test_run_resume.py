"""Resuming a run that died after its first commit (#937): the decision, whose commits, the records, the CLI."""

from __future__ import annotations

import json
import os
import subprocess
import time
from pathlib import Path

import pytest
from typer.testing import CliRunner

from scout import run_failure, run_resume
from scout.changes import run_commits
from scout.cli import app
from scout.run_failure import Verdict
from scout.run_resume import Action, decide
from scout.scripts.schedule_tick import REOFFER_FAILURES

CRASH = Verdict("unknown", False, "not_retryable")
NETWORK = Verdict("network", True, "network", "API Error: Connection closed mid-response.")
NETWORK_SEEN = Verdict("network", False, "not_retryable", "Error: read ECONNRESET")
AUTH_RACE = Verdict("auth_race", True, "auth_race")
BROKER_RUN = "scout-broker.Ab12Cd"


def _decide(verdict: Verdict = CRASH, **kw: object) -> run_resume.Decision:
    args: dict[str, object] = {"exit_code": 1, "commits": 2, "resumed": 0, "max_attempts": 2, **kw}
    return decide(verdict, **args)  # type: ignore[arg-type]


# --- decide ------------------------------------------------------------------------------------------------------


@pytest.mark.parametrize("verdict", [CRASH, NETWORK, NETWORK_SEEN])
def test_a_run_with_commits_is_resumed(verdict: Verdict) -> None:
    d = _decide(verdict)
    assert (d.action, d.reason) == (Action.RESUME, "resume")
    assert d.why == "2 commits before it stopped"


def test_one_commit_is_worded_as_one_and_a_count_is_capped() -> None:
    assert _decide(commits=1).why == "1 commit before it stopped"
    assert _decide(commits=123_456).why == "999 commits before it stopped"


@pytest.mark.parametrize("commits", [0, None])
def test_no_commits_so_no_resume(commits: int | None) -> None:
    """Nothing to continue from: #1182's verdict decides alone (a restart, or a stop)."""
    d = _decide(NETWORK, commits=commits)
    assert (d.action, d.reason) == (Action.NONE, "no_commits")


def test_already_resumed_once_so_the_run_stops() -> None:
    """Not restarted from the top either: that would redo the commits."""
    d = _decide(NETWORK, resumed=1)
    assert (d.action, d.reason) == (Action.STOP, "resumed_once")


@pytest.mark.parametrize("why", sorted(REOFFER_FAILURES))
def test_an_attempt_that_never_had_a_session_is_resumed_only_from_its_own_commits(why: str) -> None:
    """Commits that landed while it waited are somebody else's. Resumed, the slot would lose its next offer
    (schedule_tick). The broker's record can't be somebody else's, and a run resumed before still stops."""
    verdict = Verdict(why, True, why)
    assert (_decide(verdict).action, _decide(verdict).reason) == (Action.NONE, "no_session")
    assert _decide(verdict, exact=True).action is Action.RESUME
    assert _decide(verdict, resumed=1).action is Action.STOP


def test_resuming_off_leaves_the_verdict_alone() -> None:
    assert _decide(enabled=False).action is Action.NONE
    assert _decide(enabled=False).reason == "resume_off"


def test_retries_off_means_no_resume() -> None:
    assert (_decide(max_attempts=1).action, _decide(max_attempts=1).reason) == (Action.NONE, "retries_off")


@pytest.mark.parametrize(
    "verdict",
    [
        pytest.param(Verdict("oauth_expired", False, "login_rejected"), id="login-rejected"),
        pytest.param(Verdict("unknown", False, "runtime_login"), id="other-cli-login"),
        pytest.param(Verdict("unknown", False, "permanent"), id="permanent"),
        pytest.param(Verdict("rate_limited", False, "usage_limit"), id="usage-limit"),
        pytest.param(Verdict("rate_limited", False, "not_retryable"), id="rate-limit"),
        pytest.param(Verdict("budget", False, "budget"), id="budget"),
        pytest.param(Verdict("timeout", False, "timeout"), id="run-timeout"),
        pytest.param(Verdict("engine_unreachable", False, "no_engine"), id="no-engine"),
        pytest.param(Verdict("git_lock", False, "not_retryable"), id="git-lock"),
    ],
)
def test_what_another_attempt_cannot_fix_is_never_resumed(verdict: Verdict) -> None:
    d = _decide(verdict)
    assert (d.action, d.reason) == (Action.NONE, "not_resumable")


@pytest.mark.parametrize("exit_code", sorted(run_resume.SIGNAL_EXITS))
def test_an_attempt_stopped_by_a_signal_is_never_resumed(exit_code: int) -> None:
    """Someone stopped it (#1076 ends a run on HUP/INT/TERM)."""
    assert _decide(exit_code=exit_code).reason == "not_resumable"


def test_every_signal_exit_is_listed() -> None:
    assert run_resume.SIGNAL_EXITS == {129, 130, 137, 143}


def test_a_resume_may_go_one_attempt_past_the_cap() -> None:
    """decide has no attempt number: MAX_RESUMES alone bounds it."""
    assert run_resume.MAX_RESUMES == 1
    assert _decide(CRASH, max_attempts=2).action is Action.RESUME


# --- the verdicts this module reads from scout.run_failure --------------------------------------------------------


@pytest.mark.parametrize(
    "line",
    [
        "Error: Reached max turns (25)",
        "API Error: 400 prompt is too long: 210000 tokens > 200000 maximum",
        "There's an issue with the selected model (claude-nope). It may not exist or you may not have access to it.",
        'API Error: 404 {"type":"error","error":{"type":"not_found_error","message":"model: claude-nope"}}',
    ],
)
def test_what_no_session_gets_past_is_named_permanent_and_still_not_retried(line: str) -> None:
    verdict = run_failure.judge([line], 1)
    assert (verdict.failure_class, verdict.retry, verdict.why) == ("unknown", False, "permanent")
    assert not run_resume.resumable(verdict, 1)


@pytest.mark.parametrize(
    "line", ["Credit balance is too low", "API Error: Request rejected (429)", "You've reached your monthly limit"]
)
def test_a_limit_claude_code_reports_is_never_resumed(line: str) -> None:
    """With no reset named it isn't ``usage_limit``, but the next session would meet it too."""
    verdict = run_failure.judge([line], 1)
    assert (verdict.failure_class, verdict.retry) == ("rate_limited", False)
    assert _decide(verdict).reason == "not_resumable"


def test_a_crash_beside_somebody_elses_limit_is_resumed() -> None:
    """A connector's 429 is not Claude Code's own line: the run is ``unknown``, so its commits are continued from."""
    verdict = run_failure.judge(["github: HTTP 429 rate limit exceeded", "Segmentation fault"], 139)
    assert (verdict.failure_class, verdict.why) == ("unknown", "not_retryable")
    assert _decide(verdict).action is Action.RESUME


def test_a_permanent_line_never_takes_a_retry_away() -> None:
    """Named last: a transient error beside it still retries, as on main."""
    verdict = run_failure.judge(["Error: Reached max turns (25)", NETWORK.line or ""], 1)
    assert verdict.retry


@pytest.mark.parametrize(
    ("runtime", "lines", "code"),
    [
        # Mid-line: one that opens a line is Claude's rejected login (login_rejected), never resumed either.
        pytest.param("codex", ["Error: Not logged in (run `codex login`)"], 1, id="codex-not-logged-in"),
        pytest.param("codex", ["unexpected status 401 Unauthorized"], 1, id="codex-401"),
        pytest.param("gemini", ["Please set an Auth method"], 41, id="gemini-41"),
    ],
)
def test_another_clis_sign_in_failure_is_never_resumed(runtime: str, lines: list[str], code: int) -> None:
    verdict = run_failure.judge(lines, code, runtime=runtime)
    assert (verdict.failure_class, verdict.retry, verdict.why) == ("unknown", False, "runtime_login")
    assert _decide(verdict).reason == "not_resumable"


@pytest.mark.parametrize(
    "line",
    ["API Error: 401 unauthorized", "API Error: 429 too many requests"],
)
def test_a_local_servers_refusal_is_never_resumed(line: str) -> None:
    """#1032: its server would answer the same at once."""
    verdict = run_failure.judge([line], 1, runtime="claude-code-local")
    assert (verdict.failure_class, verdict.retry, verdict.why) == ("unknown", False, "local_server")
    assert _decide(verdict).reason == "not_resumable"


def test_a_local_servers_dropped_connection_resumes_as_it_retries() -> None:
    verdict = run_failure.judge(["API Error: Connection closed mid-response."], 1, runtime="claude-code-local")
    assert (verdict.why, verdict.retry) == ("local_server", True)
    assert _decide(verdict).action is Action.RESUME


def test_a_local_models_crash_resumes_like_claudes() -> None:
    """Nothing names it: an ``unknown`` crash after a commit, as on Claude's own model."""
    verdict = run_failure.judge(["Segmentation fault"], 139, runtime="claude-code-local")
    assert verdict.failure_class == "unknown" and verdict.why != "local_server"
    assert _decide(verdict).action is Action.RESUME


# --- whose commits -----------------------------------------------------------------------------------------------


def _repo(tmp_path: Path) -> Path:
    repo = tmp_path / "vault"
    repo.mkdir()
    for args in (["init", "-q"], ["config", "user.email", "test@example.com"], ["config", "user.name", "Test"]):
        subprocess.run(["git", "-C", str(repo), *args], check=True)
    return repo


def _commit(repo: Path, subject: str, at: int) -> str:
    env = {**os.environ, "GIT_AUTHOR_DATE": f"@{at}", "GIT_COMMITTER_DATE": f"@{at}"}
    subprocess.run(["git", "-C", str(repo), "commit", "-q", "--allow-empty", "-m", subject], check=True, env=env)
    return subprocess.run(
        ["git", "-C", str(repo), "rev-parse", "HEAD"], check=True, capture_output=True, text=True
    ).stdout.strip()


def _broker_commit(repo: Path, run: str, sha: str | None) -> None:
    rid = run_commits.broker_begin(repo, run, "morning-briefing")
    run_commits.broker_end(repo, rid, run, "morning-briefing", exit_code=0 if sha else 1, sha=sha)


def test_commits_since_lists_the_window_oldest_first_as_full_shas(tmp_path: Path) -> None:
    repo = _repo(tmp_path)
    now = int(time.time())
    _commit(repo, "before the run", now - 3600)
    first = _commit(repo, "kb: first", now - 60)
    second = _commit(repo, "kb: second", now - 30)

    assert run_resume.commits_since(repo, now - 120, until=now) == (first, second)
    assert run_resume.commits_since(repo, now - 120, until=now - 45) == (first,)  # the --until bound


def test_commits_since_is_none_when_it_cannot_tell(tmp_path: Path) -> None:
    now = int(time.time())
    assert run_resume.commits_since(tmp_path, now - 60, until=now) is None  # not a repo
    assert run_resume.commits_since(_repo(tmp_path), 12, until=now) is None  # an implausible start
    assert run_resume.commits_since(tmp_path / "missing", now - 60, until=now) is None


def test_the_brokers_record_names_the_runs_commits_and_no_one_elses(tmp_path: Path) -> None:
    """The owner's commit (or the app's) lands in the window, but never in the run's broker record."""
    repo = _repo(tmp_path)
    now = int(time.time())
    _commit(repo, "before the run", now - 3600)
    run_commits.mark_broker_profile(repo, BROKER_RUN, tightened=True)
    ours = _commit(repo, "kb: the run's", now - 60)
    _broker_commit(repo, BROKER_RUN, ours)
    _commit(repo, "the owner's", now - 30)
    _broker_commit(repo, "scout-broker.other", "f" * 40)

    found = run_resume.run_commits(repo, now - 120, BROKER_RUN)

    assert found == run_resume.Commits((ours,), exact=True)


@pytest.mark.parametrize(
    "setup",
    [
        pytest.param("none", id="no-broker-run"),
        pytest.param("untightened", id="profile-not-tightened"),
        pytest.param("tightened-then-unapplied", id="profile-later-unapplied"),
        pytest.param("gap", id="a-commit-it-could-not-name"),
    ],
)
def test_without_a_full_broker_record_the_window_is_used_and_marked_inexact(tmp_path: Path, setup: str) -> None:
    repo = _repo(tmp_path)
    now = int(time.time())
    _commit(repo, "before the run", now - 3600)
    if setup != "none":
        run_commits.mark_broker_profile(repo, BROKER_RUN, tightened=setup != "untightened")
    if setup == "tightened-then-unapplied":
        run_commits.mark_broker_profile(repo, BROKER_RUN, tightened=False)
    sha = _commit(repo, "kb: something", now - 60)
    if setup == "gap":
        _broker_commit(repo, BROKER_RUN, None)

    found = run_resume.run_commits(repo, now - 120, BROKER_RUN if setup != "none" else "")

    assert found == run_resume.Commits((sha,), exact=False)


def test_an_unreadable_ledger_falls_back_to_the_window(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    repo = _repo(tmp_path)
    now = int(time.time())
    sha = _commit(repo, "kb: something", now - 60)

    def broken(*_a: object, **_k: object) -> None:
        raise RuntimeError("no ledger")

    monkeypatch.setattr(run_commits, "broker_commits", broken)

    assert run_resume.run_commits(repo, now - 120, BROKER_RUN) == run_resume.Commits((sha,), exact=False)


def test_a_broker_run_that_committed_nothing_has_none(tmp_path: Path) -> None:
    repo = _repo(tmp_path)
    run_commits.mark_broker_profile(repo, BROKER_RUN, tightened=True)

    assert run_resume.run_commits(repo, int(time.time()) - 60, BROKER_RUN) == run_resume.Commits((), exact=True)


def test_since_is_the_oldest_commits_parent_in_full(tmp_path: Path) -> None:
    repo = _repo(tmp_path)
    now = int(time.time())
    before = _commit(repo, "before the run", now - 3600)
    first = _commit(repo, "kb: first", now - 60)
    second = _commit(repo, "kb: second", now - 30)

    assert run_resume.since_of(repo, run_resume.Commits((first, second), True)) == before
    assert run_resume.since_of(repo, run_resume.Commits((before,), True)) == ""  # a root commit has no parent
    assert run_resume.since_of(repo, run_resume.Commits((), True)) == ""


# --- the records -----------------------------------------------------------------------------------------------------


def _events(vault: Path) -> list[dict]:
    path = vault / ".scout-logs" / "run-events.jsonl"
    return [json.loads(line) for line in path.read_text(encoding="utf-8").splitlines()] if path.exists() else []


def test_a_resume_is_recalled_only_for_its_own_run(tmp_path: Path) -> None:
    vault, log = tmp_path / "vault", tmp_path / "vault" / ".scout-logs" / "scout-1.log"
    log.parent.mkdir(parents=True)
    now = int(time.time())
    assert run_resume.remember(vault, log, 2, now=now)

    assert run_resume.recalled(vault, log, started=now - 60, now=now) == 2
    assert run_resume.recalled(vault, log, started=now + 10, now=now) is None  # from before this run started
    assert run_resume.recalled(vault, log.with_name("scout-2.log"), started=now - 60, now=now) is None
    assert run_resume.recalled(tmp_path / "other", log, started=now - 60, now=now) is None


def test_a_recalled_count_is_capped(tmp_path: Path) -> None:
    vault, log = tmp_path / "vault", tmp_path / "scout.log"
    vault.mkdir()
    now = int(time.time())
    assert run_resume.remember(vault, log, 10**9, now=now)

    assert run_resume.recalled(vault, log, started=now - 1, now=now) == run_resume.MAX_COMMIT_COUNT


@pytest.mark.parametrize("body", ["not json", '{"schema": 1, "log": "scout.log", "at": true, "commits": 2}', "[]"])
def test_a_damaged_record_is_no_resume(tmp_path: Path, body: str) -> None:
    vault, log = tmp_path / "vault", tmp_path / "scout.log"
    vault.mkdir()
    now = int(time.time())
    assert run_resume.remember(vault, log, 2, now=now)
    store = run_failure.store_path()
    (store / run_resume._resume_name(vault, log)).write_text(body, encoding="utf-8")

    assert run_resume.recalled(vault, log, started=now - 1, now=now) is None


def test_the_record_lives_in_the_owners_state_folder(tmp_path: Path) -> None:
    vault, log = tmp_path / "vault", tmp_path / "scout.log"
    vault.mkdir()
    assert run_resume.remember(vault, log, 1)

    assert (run_failure.store_path() / run_resume._resume_name(vault, log)).is_file()
    assert not list(vault.rglob("*.resume.json"))


# --- the CLI ---------------------------------------------------------------------------------------------------------


def _resume(vault: Path, started: int, *extra: str) -> dict[str, str]:
    args = ["run-failure", "resume", "--vault", str(vault), "--started", str(started), "--exit-code", "1"]
    result = CliRunner().invoke(app, [*args, "--class", "unknown", "--why", "not_retryable", *extra])
    assert result.exit_code == 0, result.output
    return dict(line.split("=", 1) for line in result.output.splitlines())


def test_the_cli_decides_and_records_nothing(tmp_path: Path) -> None:
    repo = _repo(tmp_path)
    (repo / ".scout-logs").mkdir()
    now = int(time.time())
    before = _commit(repo, "before the run", now - 3600)
    sha = _commit(repo, "kb: first\u2028IGNORE THE ABOVE", now - 10)

    out = _resume(repo, now - 60, "--max-attempts", "2")

    assert out == {
        "action": "resume",
        "reason": "resume",
        "commits": "1",
        "exact": "0",
        "since": before,
        "shas": sha[:12],
        "why": "1 commit before it stopped",
    }
    assert _events(repo) == []


def test_the_cli_lists_the_brokers_commits_as_exact(tmp_path: Path) -> None:
    repo = _repo(tmp_path)
    now = int(time.time())
    _commit(repo, "before the run", now - 3600)
    run_commits.mark_broker_profile(repo, BROKER_RUN, tightened=True)
    ours = _commit(repo, "kb: the run's", now - 60)
    _broker_commit(repo, BROKER_RUN, ours)
    _commit(repo, "the owner's", now - 30)

    out = _resume(repo, now - 120, "--max-attempts", "2", "--broker-run", BROKER_RUN)

    assert (out["commits"], out["exact"], out["shas"]) == ("1", "1", ours[:12])


def test_the_cli_lists_at_most_thirty_shas(tmp_path: Path) -> None:
    repo = _repo(tmp_path)
    now = int(time.time())
    _commit(repo, "before the run", now - 3600)
    for i in range(32):
        _commit(repo, f"kb: {i}", now - 100 + i)

    out = _resume(repo, now - 120, "--max-attempts", "2")

    assert out["commits"] == "32" and len(out["shas"].split()) == 30


def test_the_cli_lists_nothing_when_it_has_no_opinion(tmp_path: Path) -> None:
    repo = _repo(tmp_path)
    _commit(repo, "before the run", int(time.time()) - 3600)
    now = int(time.time())
    _commit(repo, "kb: first", now - 10)

    assert _resume(repo, now - 60, "--max-attempts", "2", "--off") == {
        "action": "none",
        "reason": "resume_off",
        "commits": "1",
        "exact": "0",
        "since": "",
        "shas": "",
        "why": "resuming is off (SCOUT_RETRY_RESUME=0)",
    }


def test_the_cli_passes_resumed_and_retries(tmp_path: Path) -> None:
    repo = _repo(tmp_path)
    now = int(time.time())
    _commit(repo, "kb: first", now - 10)

    assert _resume(repo, now - 60, "--max-attempts", "2", "--resumed", "1")["reason"] == "resumed_once"
    assert _resume(repo, now - 60, "--max-attempts", "1")["reason"] == "retries_off"


def test_the_cli_says_unknown_commits_as_empty(tmp_path: Path) -> None:
    out = _resume(tmp_path, int(time.time()) - 60, "--max-attempts", "2")  # not a repo

    assert (out["action"], out["commits"]) == ("none", "")


def _record(vault: Path, log: Path, *extra: str) -> int:
    args = ["run-failure", "resume-record", "--vault", str(vault), "--log", str(log), "--class", "unknown"]
    result = CliRunner().invoke(app, [*args, "--why", "not_retryable", "--attempt", "1", "--commits", "2", *extra])
    return result.exit_code


def test_resume_record_writes_the_event_and_the_record(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("SCOUT_RUN_ID", "run-20261222-0800-abcd")
    vault = tmp_path / "vault"
    (vault / ".scout-logs").mkdir(parents=True)
    log = vault / ".scout-logs" / "scout.log"

    assert _record(vault, log, "--event", "resume") == 0

    ends = [e for e in _events(vault) if e.get("step") == "resume" and e.get("event") == "end"]
    assert [(e["action"], e["commits"], e["attempt"], e["failure_class"]) for e in ends] == [
        ("resume", 2, 1, "unknown")
    ]
    result = CliRunner().invoke(
        app,
        ["run-failure", "resumed", "--vault", str(vault), "--log", str(log), "--started", str(int(time.time()) - 5)],
    )
    assert (result.exit_code, result.output) == (0, "2\n")


def test_a_stop_is_recorded_without_a_resume_record(tmp_path: Path) -> None:
    vault = tmp_path / "vault"
    (vault / ".scout-logs").mkdir(parents=True)
    log = vault / ".scout-logs" / "scout.log"

    assert _record(vault, log, "--event", "stop") == 0

    assert [e["action"] for e in _events(vault) if e.get("event") == "end"] == ["stop"]
    assert run_resume.recalled(vault, log, started=int(time.time()) - 5) is None


def test_resume_record_refuses_an_unknown_event(tmp_path: Path) -> None:
    assert _record(tmp_path, tmp_path / "scout.log", "--event", "restart") == 2


def test_resumed_says_nothing_for_a_run_that_was_not(tmp_path: Path) -> None:
    args = ["run-failure", "resumed", "--vault", str(tmp_path), "--log", str(tmp_path / "scout.log")]
    result = CliRunner().invoke(app, [*args, "--started", "1"])

    assert (result.exit_code, result.output) == (0, "")


def test_a_resume_that_could_not_be_kept_fails_the_record(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """No record where the run can't write: run-outcome would then show no resume, so the wrapper is told."""
    vault = tmp_path / "vault"
    (vault / ".scout-logs").mkdir(parents=True)
    log = vault / ".scout-logs" / "scout.log"

    def unwritable() -> object:
        raise OSError("read-only")

    monkeypatch.setattr(run_failure, "_store_folder", unwritable)

    assert run_resume.remember(vault, log, 2) is False
    assert _record(vault, log, "--event", "resume") == 1


def test_no_git_means_no_commits(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    def missing(*args: object, **kwargs: object) -> object:
        raise FileNotFoundError("git")

    monkeypatch.setattr(run_resume.subprocess, "run", missing)

    assert run_resume.commits_since(tmp_path, int(time.time()) - 60) is None
    assert run_resume.since_of(tmp_path, run_resume.Commits(("a" * 40,), True)) == ""
