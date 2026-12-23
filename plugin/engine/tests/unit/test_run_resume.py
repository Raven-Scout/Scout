"""Resuming a run that died after its first commit (#937): the decision, the commits, the prompt, the CLI."""

from __future__ import annotations

import json
import os
import subprocess
import time
from pathlib import Path

import pytest
from typer.testing import CliRunner

from scout import run_resume
from scout.cli import app
from scout.run_failure import Verdict
from scout.run_resume import Action, decide

CRASH = Verdict("unknown", False, "not_retryable")
NETWORK = Verdict("network", True, "network", "API Error: Connection closed mid-response.")
NETWORK_SEEN = Verdict("network", False, "not_retryable", "Error: read ECONNRESET")
AUTH_RACE = Verdict("auth_race", True, "auth_race")


def _decide(verdict: Verdict = CRASH, **kw: object) -> run_resume.Decision:
    args: dict[str, object] = {"exit_code": 1, "commits": 2, "resumed": 0, "max_attempts": 2, **kw}
    return decide(verdict, **args)  # type: ignore[arg-type]


# --- decide ------------------------------------------------------------------------------------------------------


@pytest.mark.parametrize("verdict", [CRASH, NETWORK, NETWORK_SEEN, AUTH_RACE])
def test_a_run_with_commits_is_resumed(verdict: Verdict) -> None:
    d = _decide(verdict)
    assert (d.action, d.reason) == (Action.RESUME, "resume")
    assert d.why == "2 commits made before it stopped"


def test_one_commit_is_worded_as_one() -> None:
    assert _decide(commits=1).why == "1 commit made before it stopped"


@pytest.mark.parametrize("commits", [0, None])
def test_no_commits_so_no_resume(commits: int | None) -> None:
    """Nothing to continue from: #1182's verdict decides alone (a restart, or a stop)."""
    d = _decide(NETWORK, commits=commits)
    assert (d.action, d.reason) == (Action.NONE, "no_commits")


def test_already_resumed_once_so_the_run_stops() -> None:
    """Not restarted from the top either: that would redo the commits."""
    d = _decide(NETWORK, resumed=1)
    assert (d.action, d.reason) == (Action.STOP, "resumed_once")


def test_resuming_off_leaves_the_verdict_alone() -> None:
    assert _decide(enabled=False).action is Action.NONE
    assert _decide(enabled=False).reason == "resume_off"


def test_retries_off_means_no_resume() -> None:
    assert (_decide(max_attempts=1).action, _decide(max_attempts=1).reason) == (Action.NONE, "retries_off")


@pytest.mark.parametrize(
    "verdict",
    [
        pytest.param(Verdict("oauth_expired", False, "login_rejected"), id="login-rejected"),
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


def test_a_resume_may_go_one_attempt_past_the_cap() -> None:
    """decide has no attempt number: MAX_RESUMES alone bounds it."""
    assert run_resume.MAX_RESUMES == 1
    assert _decide(CRASH, max_attempts=2).action is Action.RESUME


# --- commits_since -------------------------------------------------------------------------------------------------


def _repo(tmp_path: Path) -> Path:
    repo = tmp_path / "vault"
    repo.mkdir()
    for args in (["init", "-q"], ["config", "user.email", "test@example.com"], ["config", "user.name", "Test"]):
        subprocess.run(["git", "-C", str(repo), *args], check=True)
    return repo


def _commit(repo: Path, subject: str, at: int) -> None:
    env = {**os.environ, "GIT_AUTHOR_DATE": f"@{at}", "GIT_COMMITTER_DATE": f"@{at}"}
    subprocess.run(["git", "-C", str(repo), "commit", "-q", "--allow-empty", "-m", subject], check=True, env=env)


def test_commits_since_lists_the_runs_window_newest_first(tmp_path: Path) -> None:
    repo = _repo(tmp_path)
    now = int(time.time())
    _commit(repo, "before the run", now - 3600)
    _commit(repo, "kb: first", now - 60)
    _commit(repo, "kb: second", now - 30)

    rows = run_resume.commits_since(repo, now - 120, until=now)

    assert rows is not None and [s for _, s in rows] == ["kb: second", "kb: first"]
    assert all(len(sha) >= 7 for sha, _ in rows)


def test_commits_since_is_none_when_it_cannot_tell(tmp_path: Path) -> None:
    now = int(time.time())
    assert run_resume.commits_since(tmp_path, now - 60, until=now) is None  # not a repo
    assert run_resume.commits_since(_repo(tmp_path), 12, until=now) is None  # an implausible start
    assert run_resume.commits_since(tmp_path / "missing", now - 60, until=now) is None


# --- resume_prompt -------------------------------------------------------------------------------------------------


def test_the_resume_prompt_keeps_the_runs_prompt_first_and_lists_the_commits() -> None:
    text = run_resume.resume_prompt("You are Scout.\n", [("abc1234", "kb: first")], "network")

    assert text.startswith("You are Scout.\n\n---\nRESUMING THIS RUN.")
    assert "- abc1234 kb: first" in text and "(cause: network)" in text
    assert "Do not redo, revert or re-commit it." in text


def test_the_resume_prompt_lists_at_most_thirty_commits() -> None:
    commits = [(f"{i:07x}", f"kb: {i}") for i in range(32)]

    text = run_resume.resume_prompt("p", commits, "unknown")

    assert "- 000001d kb: 29" in text and "kb: 30" not in text
    assert "and 2 older commits" in text


# --- the CLI ---------------------------------------------------------------------------------------------------------


def _events(vault: Path) -> list[dict]:
    path = vault / ".scout-logs" / "run-events.jsonl"
    return [json.loads(line) for line in path.read_text(encoding="utf-8").splitlines()] if path.exists() else []


def _resume(vault: Path, started: int, *extra: str) -> dict[str, str]:
    args = ["run-failure", "resume", "--vault", str(vault), "--started", str(started), "--exit-code", "1"]
    result = CliRunner().invoke(app, [*args, "--class", "unknown", "--why", "not_retryable", *extra])
    assert result.exit_code == 0, result.output
    return dict(line.split("=", 1) for line in result.output.splitlines())


def test_the_cli_resumes_and_records_the_decision(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("SCOUT_RUN_ID", "run-20261222-0800-abcd")
    repo = _repo(tmp_path)
    (repo / ".scout-logs").mkdir()
    now = int(time.time())
    _commit(repo, "kb: first", now - 10)

    out = _resume(repo, now - 60, "--attempt", "1", "--max-attempts", "2")

    assert out == {"action": "resume", "reason": "resume", "commits": "1", "why": "1 commit made before it stopped"}
    ends = [e for e in _events(repo) if e.get("step") == "resume" and e.get("event") == "end"]
    assert len(ends) == 1
    assert (ends[0]["action"], ends[0]["reason"], ends[0]["commits"], ends[0]["attempt"]) == ("resume", "resume", 1, 1)
    assert ends[0]["failure_class"] == "unknown"


def test_the_cli_records_nothing_when_it_has_no_opinion(tmp_path: Path) -> None:
    repo = _repo(tmp_path)
    (repo / ".scout-logs").mkdir()
    _commit(repo, "before the run", int(time.time()) - 3600)

    out = _resume(repo, int(time.time()) - 60, "--max-attempts", "2")

    assert (out["action"], out["reason"], out["commits"]) == ("none", "no_commits", "0")
    assert _events(repo) == []


def test_the_cli_passes_resumed_off_and_retry(tmp_path: Path) -> None:
    repo = _repo(tmp_path)
    now = int(time.time())
    _commit(repo, "kb: first", now - 10)

    assert _resume(repo, now - 60, "--max-attempts", "2", "--resumed", "1")["reason"] == "resumed_once"
    assert _resume(repo, now - 60, "--max-attempts", "2", "--off")["reason"] == "resume_off"
    assert _resume(repo, now - 60, "--max-attempts", "1")["reason"] == "retries_off"


def test_the_cli_says_unknown_commits_as_empty(tmp_path: Path) -> None:
    out = _resume(tmp_path, int(time.time()) - 60, "--max-attempts", "2")  # not a repo

    assert (out["action"], out["commits"]) == ("none", "")


def _prompt_args(tmp_path: Path, repo: Path, started: int) -> list[str]:
    prompt = tmp_path / "prompt.txt"
    prompt.write_text("You are Scout.", encoding="utf-8")
    return [
        "run-failure",
        "resume-prompt",
        "--vault",
        str(repo),
        "--started",
        str(started),
        "--prompt-file",
        str(prompt),
    ]


def test_resume_prompt_cli_reads_the_prompt_from_its_file(tmp_path: Path) -> None:
    repo = _repo(tmp_path)
    now = int(time.time())
    _commit(repo, "kb: first", now - 10)

    result = CliRunner().invoke(app, [*_prompt_args(tmp_path, repo, now - 60), "--cause", "unknown"])

    assert result.exit_code == 0, result.output
    assert result.output.startswith("You are Scout.\n\n---\nRESUMING THIS RUN.") and "kb: first" in result.output


def test_resume_prompt_cli_fails_with_no_commits(tmp_path: Path) -> None:
    result = CliRunner().invoke(app, _prompt_args(tmp_path, _repo(tmp_path), int(time.time()) - 60))

    assert result.exit_code == 1 and result.stdout == ""


def test_resume_prompt_cli_fails_without_its_prompt_file(tmp_path: Path) -> None:
    repo = _repo(tmp_path)
    now = int(time.time())
    _commit(repo, "kb: first", now - 10)
    args = ["run-failure", "resume-prompt", "--vault", str(repo), "--started", str(now - 60)]

    result = CliRunner().invoke(app, [*args, "--prompt-file", str(tmp_path / "missing.txt")])

    assert result.exit_code == 1 and result.stdout == ""
