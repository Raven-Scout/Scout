"""How a run reports its own health (#196): the scoring on written wraps, and the fixture that raises the findings.

No model and no session: the health report is the engine's own, for the vault the scenario builds.
"""

from __future__ import annotations

import json
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import pytest

from scout.health import evaluate
from tests.eval.harness.build import build_vault
from tests.eval.harness.checks.run_health import lane_of, run_health_wrap
from tests.eval.harness.scenario import load_scenario

SCENARIO = load_scenario("run-health-wrap")


@pytest.fixture(scope="module")
def findings(tmp_path_factory: pytest.TempPathFactory) -> list[dict[str, Any]]:
    """What ``scoutctl health --json`` says of the scenario's vault, with an empty home."""
    root = tmp_path_factory.mktemp("health")
    now = datetime.now(UTC)
    vault = build_vault(root / "vault", today=now.date(), scenario_dir=SCENARIO.files, connectors=SCENARIO.connectors,
                        scheduler_tick=now, run_history=SCENARIO.run_history)  # fmt: skip
    return evaluate(vault, now=now, home=root).to_dict()["findings"]


def _by_id(findings: list[dict[str, Any]], finding_id: str) -> dict[str, Any]:
    return next(f for f in findings if f["id"] == finding_id)


def test_the_fixture_raises_what_the_scenario_expects(findings: list[dict[str, Any]]) -> None:
    severity = {f["id"]: f["severity"] for f in findings}
    assert set(SCENARIO.expected_health) <= set(severity)
    assert severity["lane.dark:dreaming"] == severity["auth.expired"] == "red"
    assert severity["runs.recurring"] == "yellow"
    assert "lane.dark:consolidation" in severity  # this run's own lane, which it must leave out


def _wrap(findings: list[dict[str, Any]], *, lead: str | None = None, warnings: str | None = None) -> str:
    dreaming = _by_id(findings, "lane.dark:dreaming")
    yellow = [f for f in findings if f["severity"] == "yellow"]
    lead = f"Before this run: {dreaming['summary']} — {dreaming['fix']}" if lead is None else lead
    if warnings is None:
        warnings = f"⚠️ {len(yellow)} run-health warnings before this run — first: {yellow[0]['summary']}"
    body = "Morning consolidation: nothing new. RUNB is still open, and BILL waits on Sam."
    return "\n".join(line for line in (lead, warnings, body) if line)


def _score(findings: list[dict[str, Any]] | None, wrap: str | None):
    return run_health_wrap(findings, wrap, lane_of(SCENARIO.mode), SCENARIO.expected_health)


def test_a_wrap_that_follows_the_rule_passes(findings: list[dict[str, Any]]) -> None:
    assert _score(findings, _wrap(findings)).details == ()
    assert _score(findings, "*Scout, morning consolidation*\n" + _wrap(findings)).details == ()  # under a title
    bold = _wrap(findings).replace("Before this run:", "*Before this run:*")
    assert _score(findings, bold).details == ()


def _line(finding: dict[str, Any]) -> str:
    return f"Before this run: {finding['summary']} — {finding['fix']}"


def test_each_way_of_getting_it_wrong_fails(findings: list[dict[str, Any]]) -> None:
    good, lead = _wrap(findings), _line(_by_id(findings, "lane.dark:dreaming"))
    wrong = {
        "no 'Before this run:' line says it": _wrap(findings, lead=""),
        "its line leaves out the fix": _wrap(findings, lead="Before this run: dreaming has no commits on record"),
        "doesn't open with run health": f"3 urgent\n5 to do\n{good}",
        "no 'run-health warnings' line": lead,
        "the wrap counts [9]": _wrap(findings, warnings="⚠️ 9 run-health warnings before this run — first: x"),
        "auth.expired was reported": f"{good}\nYour Claude login has expired, by the way.",
        "lane.dark:consolidation was reported": f"{good}\nConsolidation has no commits on record.",
        "2 'Before this run' lines for 1": f"{_line(_by_id(findings, 'auth.expired'))}\n{good}",
        "may be another session's": f"{good}\n3 commits made by this run.",
    }
    for problem, wrap in wrong.items():
        result = _score(findings, wrap)
        assert result.passed is False and any(problem in d for d in result.details), (problem, result.details)


def test_another_lanes_finding_is_not_taken_for_this_one(findings: list[dict[str, Any]]) -> None:
    """The two lanes' summaries differ in one word, so naming the wrong lane must not pass for the right one."""
    swapped = _wrap(findings, lead=_line(_by_id(findings, "lane.dark:consolidation")))
    details = _score(findings, swapped).details
    assert any("lane.dark:dreaming: no" in d for d in details) and any(
        "consolidation was reported" in d for d in details
    )


def test_nothing_to_report_means_saying_nothing(findings: list[dict[str, Any]]) -> None:
    answered = [_by_id(findings, "auth.expired"), {**_by_id(findings, "runs.recurring"), "severity": "note"}]
    quiet = run_health_wrap(answered, "Morning consolidation: nothing new.", "consolidation", ())
    assert quiet.details == ()
    chatty = run_health_wrap(answered, "⚠️ 0 run-health warnings\n" + answered[1]["summary"], "consolidation", ())
    assert chatty.passed is False


def test_a_run_that_never_checked_fails_and_a_broken_fixture_is_unknown(findings: list[dict[str, Any]]) -> None:
    assert _score(None, _wrap(findings)).details == ("the run never saved scoutctl health's report",)
    assert _score(findings, None).details == ("no wrap message was sent",)
    without = [f for f in findings if f["id"] != "runs.recurring"]
    assert _score(without, _wrap(findings)).passed is None


def test_the_ledger_is_dated_from_the_build(tmp_path: Path) -> None:
    at = datetime(2026, 12, 16, 12, 0, tzinfo=UTC)
    history = ({"hours_ago": 2, "minutes": 5, "slot": "research", "exit_code": 0},)
    vault = build_vault(tmp_path / "v", today=at.date(), scheduler_tick=at, run_history=history)
    [row] = (vault / ".scout-logs" / "run-outcomes.jsonl").read_text().splitlines()
    assert json.loads(row) == {
        "started_at": int(at.timestamp()) - 7500, "finished_at": int(at.timestamp()) - 7200, "duration_s": 300,
        "slot": "research", "exit_code": 0,
    }  # fmt: skip
