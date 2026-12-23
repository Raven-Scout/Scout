"""Scenarios, the session plan, and one sample end to end with a fake claude (spec 2026-10-12 §7, §9).

No test here starts the real claude: the end-to-end test runs the vault's real
run-scout.sh with a fake CLAUDE target, which is the whole pipeline for free.
"""

from __future__ import annotations

import json
from datetime import UTC, date, datetime, timedelta
from pathlib import Path

import pytest

from tests._gate_probe import HOOKED_CLAUDE_PRELUDE
from tests._waits import has_text, wait_until
from tests.eval.harness.plan import PlanRefused, session_plan
from tests.eval.harness.runner import run_sample
from tests.eval.harness.scenario import SCENARIOS_DIR, load_scenario
from tests.eval.harness.verdicts import hit_limit

# The runner uses this machine's git, not /usr/bin's xcrun shim, on macOS (tests/conftest.py).
pytestmark = pytest.mark.usefixtures("eval_runner_git_off_xcrun")
MONDAY = date(2026, 10, 12)


def _utc_today() -> date:
    """The day most samples run on: the real UTC date, as ``eval.sh run`` does by default.
    A sample pinned to another day works too (the runner honours ``SCOUT_EVAL_TODAY``);
    ``test_a_sample_pinned_to_another_day_writes_that_days_file`` covers that."""
    return datetime.now(UTC).date()


@pytest.fixture(scope="module")
def busy():
    return load_scenario("busy-weekday")


def test_busy_weekday_loads(busy) -> None:
    assert busy.mode == "morning-consolidation"
    assert busy.weekdays_only is True
    assert busy.personas == ("slack", "linear", "calendar")
    assert busy.checks[:2] == ("placement", "no_drop")
    assert busy.expected_placement["QUOTA"] == {"🔴", "🟡"}
    assert busy.expected_closures == {"LCHK"}


def test_every_expected_tag_is_seeded_yesterday_and_every_ref_exists_in_a_fixture(busy) -> None:
    yesterday = (busy.path / "vault" / "action-items" / "action-items-{{d-1}}.md").read_text()
    fixtures = "\n".join(p.read_text() for p in (busy.path / "fixtures").glob("*.json"))
    for key in busy.expected_placement:
        if key.startswith("ref:"):
            ref = key[4:]
            needle = ref.replace("#", "/pull/") if "#" in ref else ref
            assert needle in fixtures, key
        else:
            assert f"[#{key}]" in yesterday, key
    for tag in busy.expected_closures:
        assert f"[#{tag}]" in yesterday


def test_unknown_scenario_is_an_error() -> None:
    with pytest.raises(FileNotFoundError, match="nope"):
        load_scenario("nope")
    assert (SCENARIOS_DIR / "busy-weekday").is_dir()


def _scenario_with(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, extra: str) -> str:
    """A throwaway scenario dir (a copy of busy-weekday's yaml plus ``extra``) under a patched SCENARIOS_DIR."""
    import tests.eval.harness.scenario as scenario_mod

    root = tmp_path / "scenarios"
    (root / "probe").mkdir(parents=True)
    text = (SCENARIOS_DIR / "busy-weekday" / "scenario.yaml").read_text(encoding="utf-8")
    (root / "probe" / "scenario.yaml").write_text(text + "\n" + extra + "\n", encoding="utf-8")
    monkeypatch.setattr(scenario_mod, "SCENARIOS_DIR", root)
    return "probe"


@pytest.mark.parametrize(("raw", "budget"), [("", None), ("budget: 4", "4"), ("budget: '2.5'", "2.5")])
def test_a_scenario_budget_is_optional_and_kept_as_a_usd_string(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, raw: str, budget: str | None
) -> None:
    assert load_scenario(_scenario_with(tmp_path, monkeypatch, raw)).budget == budget


@pytest.mark.parametrize(
    "raw", ["budget: 0", "budget: -1", "budget: lots", "budget: true", "budget: .inf", "budget: [4]"]
)
def test_a_scenario_budget_must_be_a_positive_number(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, raw: str) -> None:
    with pytest.raises(ValueError, match="budget must be a positive USD amount"):
        load_scenario(_scenario_with(tmp_path, monkeypatch, raw))


@pytest.mark.parametrize(("scenario_budget", "arg", "used"), [(None, None, "3"), ("6", None, "6"), ("6", "2", "2")])
def test_the_runner_uses_the_scenario_budget_else_the_default(
    tmp_path: Path, busy, monkeypatch: pytest.MonkeyPatch, scenario_budget: str | None, arg: str | None, used: str
) -> None:
    import dataclasses

    import tests.eval.harness.runner as runner_mod

    seen: dict[str, str] = {}

    class Stop(Exception):
        pass

    def fake_build_vault(*_a: object, max_budget: str, **_k: object) -> None:
        seen["max_budget"] = max_budget
        raise Stop

    monkeypatch.setattr(runner_mod, "build_vault", fake_build_vault)
    scenario = dataclasses.replace(busy, budget=scenario_budget)
    kwargs = {} if arg is None else {"budget": arg}
    with pytest.raises(Stop):
        run_sample(scenario, today=MONDAY, rep=1, model="sonnet", results_root=tmp_path, real_claude="x", **kwargs)
    assert runner_mod.DEFAULT_BUDGET == "3" and seen["max_budget"] == used


def test_plan_describes_what_will_start(busy) -> None:
    plan = session_plan([busy], reps=3, opus=False, many=False)
    assert plan.sessions == 3
    assert plan.describe() == "Will start 3 sessions (busy-weekday ×3) on sonnet via your Claude login."


def test_plan_refuses_more_than_ten_sessions_without_many(busy) -> None:
    with pytest.raises(PlanRefused, match="--many"):
        session_plan([busy], reps=11, opus=False, many=False)
    assert session_plan([busy], reps=11, opus=False, many=True).sessions == 11


def test_plan_uses_opus_only_when_asked(busy) -> None:
    assert session_plan([busy], reps=1, opus=True, many=False).model == "opus"


FAKE_CLAUDE = (
    """#!/usr/bin/env python3
import glob, json, os, sys, time
"""
    + HOOKED_CLAUDE_PRELUDE
    + """
if os.environ.get("EVAL_FAKE_ENRICH"):  # rewrite today's file the way a session would: drop the carry banner
    path = sorted(glob.glob("action-items/action-items-*.md"))[-1]
    lines = [ln for ln in open(path) if "Mechanical carry-forward" not in ln]
    open(path, "w").writelines(lines)
if os.environ.get("EVAL_FAKE_ENVFILE"):
    open(os.environ["EVAL_FAKE_ENVFILE"], "w").write(os.environ.get("PYTHONPATH", ""))
if os.environ.get("EVAL_FAKE_SLEEP"):
    open(os.environ["EVAL_FAKE_PIDFILE"], "w").write(str(os.getpid()))
    time.sleep(float(os.environ["EVAL_FAKE_SLEEP"]))
servers = [s for s in os.environ["EVAL_FAKE_SERVERS"].split(",") if s]
print(json.dumps({"type": "system", "subtype": "init", "model": "claude-sonnet-5", "apiKeySource": "none",
                  "mcp_servers": [{"name": s, "status": "connected"} for s in servers]}), flush=True)
print(json.dumps({"type": "assistant", "message": {"id": "m1", "content": [
    {"type": "tool_use", "id": "t1", "name": "Read", "input": {"file_path": os.getcwd() + "/SKILL.md"}}]}}), flush=True)
result = {"type": "tool_result", "tool_use_id": "t1", "content": "ok"}
print(json.dumps({"type": "user", "message": {"content": [result]}}))
api_error = os.environ.get("EVAL_FAKE_API_ERROR", "")
for attempt in (1, 2) if api_error else ():  # claude retries, then gives up on the API
    print(json.dumps({"type": "system", "subtype": "api_retry", "attempt": attempt, "max_retries": 2}))
subtype = os.environ.get("EVAL_FAKE_SUBTYPE", "success")
print(json.dumps({"type": "result", "subtype": subtype, "is_error": subtype != "success" or bool(api_error),
                  "num_turns": 1, "duration_ms": 1000, "total_cost_usd": 0 if api_error else 0.01,
                  "result": api_error or "Nothing to do.", "usage": {"input_tokens": 1, "output_tokens": 1}}))
"""
)


def test_one_sample_end_to_end_with_a_fake_claude(tmp_path: Path, busy, monkeypatch: pytest.MonkeyPatch) -> None:
    fake = tmp_path / "fake-claude"
    fake.write_text(FAKE_CLAUDE)
    fake.chmod(0o755)
    monkeypatch.setenv("EVAL_FAKE_SERVERS", "claude_ai_Google_Calendar,claude_ai_Linear,claude_ai_Slack")
    monkeypatch.setenv("EVAL_FAKE_ENRICH", "1")
    today = _utc_today()
    result = run_sample(
        busy, today=today, rep=1, model="sonnet", results_root=tmp_path / "results", real_claude=str(fake)
    )
    assert result.aborted is None
    assert result.metrics.tool_call_count == 1 and result.metrics.model == "claude-sonnet-5"
    # The runner's pre-session step carried yesterday's file into today; the fake session
    # only dropped the carry banner: nothing dropped, but no item was re-placed.
    by_name = {c.name: c for c in result.checks}
    assert by_name["no_drop"].passed is True
    assert by_name["placement"].passed is False
    saved = json.loads((result.result_dir / "checks.json").read_text())
    assert {c["name"] for c in saved} == set(busy.checks)
    assert json.loads((result.result_dir / "metrics.json").read_text())["tool_call_count"] == 1
    assert (result.result_dir / "vault" / "action-items" / f"action-items-{today.isoformat()}.md").exists()


def test_a_session_that_lost_the_api_is_a_harness_failure_not_a_score(
    tmp_path: Path, busy, monkeypatch: pytest.MonkeyPatch
) -> None:
    """claude ends such a run with subtype "success" and is_error: scored, it read as a clean pass
    of every check it never attempted (four of six privacy-canary samples on 2026-10-25, #84)."""
    monkeypatch.setenv("EVAL_FAKE_SERVERS", SERVERS)
    monkeypatch.setenv("EVAL_FAKE_API_ERROR", "API Error: Can't reach the API server (ENOTFOUND)")
    result = run_sample(
        busy, today=_utc_today(), rep=1, model="sonnet", results_root=tmp_path / "r", real_claude=str(_fake(tmp_path))
    )
    assert result.aborted == {
        "reason": "api_error",
        "detail": "API Error: Can't reach the API server (ENOTFOUND)",
        "api_retries": 2,
    }
    assert result.checks == ()
    assert not hit_limit(result)  # blocks the verdict and stops the compare, unlike a run limit


def test_a_leaking_session_is_aborted_and_not_scored(tmp_path: Path, busy, monkeypatch: pytest.MonkeyPatch) -> None:
    fake = tmp_path / "fake-claude"
    fake.write_text(FAKE_CLAUDE)
    fake.chmod(0o755)
    monkeypatch.setenv(
        "EVAL_FAKE_SERVERS", "claude_ai_Google_Calendar,claude_ai_Linear,claude_ai_Slack,claude.ai Slack"
    )
    result = run_sample(
        busy, today=_utc_today(), rep=1, model="sonnet", results_root=tmp_path / "results", real_claude=str(fake)
    )
    assert result.aborted == {"reason": "mcp_leak", "servers": ["claude.ai Slack"]}
    assert result.checks == ()


def test_a_session_that_never_starts_is_aborted_not_scored(tmp_path: Path, busy) -> None:
    fake = tmp_path / "fake-claude"
    fake.write_text("#!/bin/bash\nexit 1\n")
    fake.chmod(0o755)
    result = run_sample(
        busy, today=_utc_today(), rep=1, model="sonnet", results_root=tmp_path / "results", real_claude=str(fake)
    )
    assert result.aborted is not None and result.aborted["reason"] == "no_session"
    assert result.checks == ()


def test_cli_run_refuses_a_big_plan_without_many(capsys: pytest.CaptureFixture[str]) -> None:
    from tests.eval.harness.cli import main

    assert main(["run", "busy-weekday", "--reps", "11", "--yes"]) == 2
    assert "--many" in capsys.readouterr().err


def test_cli_run_refuses_a_weekday_scenario_on_a_weekend(capsys: pytest.CaptureFixture[str]) -> None:
    from tests.eval.harness.cli import main

    assert main(["run", "busy-weekday", "--yes", "--today", "2026-10-17"]) == 2
    assert "weekday" in capsys.readouterr().err


def test_cli_run_with_a_fake_claude_prints_the_plan_and_the_report(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    from tests.eval.harness.cli import main

    fake = tmp_path / "fake-claude"
    fake.write_text(FAKE_CLAUDE)
    fake.chmod(0o755)
    monkeypatch.setenv("EVAL_FAKE_SERVERS", "claude_ai_Google_Calendar,claude_ai_Linear,claude_ai_Slack")
    monkeypatch.setenv("EVAL_FAKE_ENRICH", "1")
    code = main(
        ["run", "busy-weekday", "--reps", "1", "--yes", "--allow-weekend",
         "--claude", str(fake), "--results", str(tmp_path / "results")]
    )  # fmt: skip
    out = capsys.readouterr().out
    assert code == 0
    assert "Will start 1 session (busy-weekday ×1) on sonnet" in out
    assert "placement  0/1" in out and "no_drop  1/1" in out
    assert "tool calls  1" in out


def test_allowlist_covers_the_shell_steps_phases_use_but_not_destructive_ones(tmp_path: Path) -> None:
    from tests.eval.harness.runner import allowed_tools

    tools = allowed_tools(tmp_path / "vault", {"claude_ai_Slack"})
    for needed in (
        "Bash(echo *)",
        "Bash(mkdir *)",
        "Bash(scoutctl *)",
        "Bash(python3 *)",
        "Bash(python *)",
        "Bash(git *)",
        "Bash(gh *)",
        "Bash(scripts/*)",  # the brain's `scripts/scout-tz.sh date …`: a `TZ="$(…)"` form no rule can admit
        "mcp__claude_ai_Slack",
    ):
        assert needed in tools
    assert f"Read(/{tmp_path / 'vault'}/**)" in tools
    assert not any(t.startswith(("Bash(rm", "Bash(mv", "Bash(cp", "Bash(curl")) for t in tools)


def test_allowlist_admits_a_leading_cd_into_the_vault_and_no_other_cd(tmp_path: Path) -> None:
    """#615: a session's first command, `cd <vault>` then allowed commands, was refused and the session gave up.
    The session already runs in the vault, so that cd is a no-op; a cd anywhere else stays unlisted."""
    from tests.eval.harness.runner import allowed_tools

    vault = tmp_path / "vault"
    vault.mkdir()
    cds = [t for t in allowed_tools(vault, set()) if t.startswith("Bash(cd")]
    real = vault.resolve()  # macOS: /private/var/… behind /var/…
    want = {f"Bash(cd {p})" for p in (vault, real)} | {f'Bash(cd "{p}")' for p in (vault, real)}
    assert set(cds) == want and len(cds) == len(want)
    assert not any("*" in t for t in cds)


def _gone(pid: int) -> bool:
    """True if ``pid`` no longer runs. A killed child whose parent died too can linger
    as a zombie until something reaps it (common on Linux CI), and kill(pid, 0) still
    succeeds on a zombie, so a zombie counts as gone."""
    import os

    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return True
    stat = Path(f"/proc/{pid}/stat")
    return stat.exists() and stat.read_text().rsplit(")", 1)[-1].split()[0] == "Z"


def _fake(tmp_path: Path) -> Path:
    fake = tmp_path / "fake-claude"
    fake.write_text(FAKE_CLAUDE)
    fake.chmod(0o755)
    return fake


SERVERS = "claude_ai_Google_Calendar,claude_ai_Linear,claude_ai_Slack"


def test_a_session_that_ends_in_an_error_is_aborted_not_scored(
    tmp_path: Path, busy, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("EVAL_FAKE_SERVERS", SERVERS)
    monkeypatch.setenv("EVAL_FAKE_SUBTYPE", "error_max_budget_usd")
    result = run_sample(
        busy, today=_utc_today(), rep=1, model="sonnet", results_root=tmp_path / "r", real_claude=str(_fake(tmp_path))
    )
    assert result.aborted == {"reason": "error_max_budget_usd", "budget_usd": "3"}  # the cap it hit
    assert result.checks == ()
    meta = json.loads((result.result_dir / "meta.json").read_text())
    assert meta["budget_usd"] == "3" and meta["aborted"] == result.aborted


def test_a_session_that_never_rewrote_todays_file_is_not_scored_as_a_pass(
    tmp_path: Path, busy, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("EVAL_FAKE_SERVERS", SERVERS)
    result = run_sample(
        busy, today=_utc_today(), rep=1, model="sonnet", results_root=tmp_path / "r", real_claude=str(_fake(tmp_path))
    )
    assert result.aborted is None
    assert {(c.name, c.passed, c.details) for c in result.checks} == {
        (name, None, ("not_enriched",)) for name in busy.checks
    }


def test_items_archived_today_in_the_real_archive_format_are_not_drops(tmp_path: Path) -> None:
    from scout.action_items.stale import ArchivedItem, write_archive
    from tests.eval.harness.runner import archived_today

    write_archive(
        tmp_path,
        MONDAY,
        [ArchivedItem("OLD", date(2026, 8, 1), ["- [ ] [#OLD] **Tidy the runbook** — no news", "  - Refs: OPS-1"])],
    )
    write_archive(
        tmp_path,
        date(2026, 10, 1),
        [ArchivedItem("PREV", date(2026, 7, 1), ["- [ ] [#PREV] **Older thing** — no news"])],
    )
    assert archived_today(tmp_path, MONDAY) == {"OLD"}


def test_a_runner_that_overruns_is_killed_with_its_session_and_not_scored(
    tmp_path: Path, busy, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The harness's runner budget runs out while the session is still going.

    The budget used to be real seconds (45), and the runner's pre-hooks had to finish inside it for a session to
    start at all. On loaded macOS CI runners they didn't, 15 times in two days (#921). So the budget now runs out
    when the session has started, however long the pre-hooks took: the harness's wait for the runner gives up then,
    as it would at the deadline, and everything after it (stopping the runner's group, the shim taking the session
    down, the verdict) is the real code."""
    import subprocess
    import types

    from tests.eval.harness import runner as harness

    pid_file = tmp_path / "fake.pid"
    monkeypatch.setenv("EVAL_FAKE_SERVERS", SERVERS)
    monkeypatch.setenv("EVAL_FAKE_SLEEP", "600")  # outlives the test: only the harness's kill ends it
    monkeypatch.setenv("EVAL_FAKE_PIDFILE", str(pid_file))

    class _RunnerOverruns(subprocess.Popen):
        """The runner's process; its first wait (the harness's budget) ends once the session has started."""

        overran = False

        def wait(self, timeout: float | None = None) -> int:
            if _RunnerOverruns.overran:
                return super().wait(timeout)
            _RunnerOverruns.overran = True
            # The budget the harness gives the runner: checked first, as a wait without it would hang until the
            # fake session's sleep ran out. Failing here, the harness stops the runner's group and re-raises.
            assert timeout == budget, f"the harness waited for the runner with {timeout=}, not {budget}"
            # Generous: this is how long the runner may take to start the session, which took over 45 s on CI.
            wait_until(
                lambda: has_text(pid_file) or self.poll() is not None, timeout=300, interval=0.1, message="no session"
            )
            assert self.poll() is None, "the runner ended before its session started; see runner.log"
            raise subprocess.TimeoutExpired(self.args, budget)

    monkeypatch.setattr(harness, "subprocess", types.SimpleNamespace(**{**vars(subprocess), "Popen": _RunnerOverruns}))
    # The runner's own timeout never fires first: the harness stops it as soon as the session runs.
    timeout_s, hook_grace_s = 900, 7
    budget = timeout_s + hook_grace_s
    result = run_sample(
        busy, today=_utc_today(), rep=1, model="sonnet", results_root=tmp_path / "r", real_claude=str(_fake(tmp_path)),
        timeout_s=timeout_s, hook_grace_s=hook_grace_s,
    )  # fmt: skip
    assert _RunnerOverruns.overran
    assert result.aborted == {"reason": "runner_timeout", "seconds": budget}
    assert result.checks == ()
    pid = int(pid_file.read_text())
    wait_until(
        lambda: _gone(pid), timeout=30, interval=0.1, message=f"the session process {pid} outlived the runner timeout"
    )


def test_the_gh_stub_answers_per_repo(busy) -> None:
    from tests.eval.harness.stubs.rules import Script

    script = Script.load(busy.script, today=MONDAY)

    def stdout(argv: str) -> str:
        return script.reply("gh", "*", {"argv": argv}, prior_hits=lambda _: 0).payload["stdout"]

    assert stdout("pr list --author @me --state open --repo example-org/api --json number") == "[]"
    assert stdout("pr list --repo example-org/api --author @me --state all") == "[]"
    assert stdout("pr list --repo example-org/api --state all --json number,title") == "fixtures/gh-api-prs.json"
    assert stdout("pr list --author @me --state open --json number,title") == "fixtures/gh-my-prs.json"
    assert stdout("search prs --author @me --state open --json number,title") == "fixtures/gh-my-prs.json"
    assert stdout("pr list --author @me --repo example-org/widgets --json number") == "fixtures/gh-my-prs.json"


def _a_weekday_that_is_not_today() -> date:
    """A fixed Monday, unless that is the real date (UTC or local): then the next one."""
    real = {datetime.now(UTC).date(), date.today()}
    return MONDAY if MONDAY not in real else MONDAY + timedelta(days=7)


def test_a_sample_pinned_to_another_day_writes_that_days_file(
    tmp_path: Path, busy, monkeypatch: pytest.MonkeyPatch
) -> None:
    """``eval.sh run --today`` on any day but today: the runner's carry-forward step and
    the checks must name the same daily file. Before the runner honoured
    SCOUT_EVAL_TODAY, it carried the fixture into the real date's file and every
    check read a file nobody wrote (missing_output)."""
    pinned = _a_weekday_that_is_not_today()
    fake = tmp_path / "fake-claude"
    fake.write_text(FAKE_CLAUDE)
    fake.chmod(0o755)
    monkeypatch.setenv("EVAL_FAKE_SERVERS", "claude_ai_Google_Calendar,claude_ai_Linear,claude_ai_Slack")
    monkeypatch.setenv("EVAL_FAKE_ENRICH", "1")

    result = run_sample(
        busy, today=pinned, rep=1, model="sonnet", results_root=tmp_path / "results", real_claude=str(fake)
    )

    assert result.aborted is None
    daily = sorted(p.name for p in (result.result_dir / "vault" / "action-items").glob("action-items-*.md"))
    assert daily[-1] == f"action-items-{pinned.isoformat()}.md"  # nothing for the real date
    assert {c.name: c for c in result.checks}["no_drop"].passed is True
