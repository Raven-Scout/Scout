"""The usage tracker's readers read it from the end, back to what they need, across ``usage-tracker.1.jsonl``
(#939): what each one answers is the same whether the rows sit in the file, in the copy the writer moved aside,
or behind months of older rows it no longer reads."""

from __future__ import annotations

import json
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest

from scout import jsonl_log
from scout.agent_runtimes import limits
from scout.hooks import session_tokens
from scout.scripts import budget_check, heartbeat, run_cost, schedule_tick, usage_summary

NOW = datetime(2026, 12, 2, 15, 0, tzinfo=UTC)  # a Wednesday


def _ts(when: datetime) -> str:
    return when.strftime("%Y-%m-%dT%H:%M:%SZ")


def _row(hours_ago: float, **fields: object) -> str:
    return json.dumps({"ts": _ts(NOW - timedelta(hours=hours_ago)), **fields}) + "\n"


def _old_history(n: int = 300) -> list[str]:
    """Months of rows nobody asks about any more: runs that cost a lot, long ago."""
    return [_row(2000 + i, type="briefing", source="session", budget_spent=50.0, exit_code=0) for i in range(n)]


@pytest.fixture
def logs(tmp_path: Path) -> Path:
    d = tmp_path / ".scout-logs"
    d.mkdir()
    return d


def _split(logs: Path, older: list[str], newer: list[str]) -> Path:
    """The rows as the writer leaves them after a move: ``older`` in the copy, ``newer`` in the file."""
    tracker = logs / "usage-tracker.jsonl"
    jsonl_log.rotated(tracker).write_text("".join(older), encoding="utf-8")
    tracker.write_text("".join(newer), encoding="utf-8")
    return tracker


# ----- budget check -------------------------------------------------------------------------------------------------


def test_the_window_counts_rows_on_both_sides_of_a_move(logs: Path) -> None:
    window = [_row(h, type="briefing", source="session", budget_spent=1.0, exit_code=0) for h in (3, 2)]
    tracker = _split(logs, [*_old_history(), window[0]], [window[1]])
    config = budget_check.BudgetConfig()
    assert budget_check.window_cost(tracker, config, now=NOW) == 2.0
    # The move changes nothing: the same rows in one file give the same figure.
    one = logs / "one.jsonl"
    one.write_text("".join([*_old_history(), *window]), encoding="utf-8")
    assert budget_check.window_cost(one, config, now=NOW) == 2.0


def test_decide_reads_a_usage_limit_named_days_ago(logs: Path) -> None:
    """A weekly limit's row, written six days ago, still holds the gate: decide reads back that far."""
    resets = _ts(NOW + timedelta(hours=20))
    limit = _row(6 * 24, type="rate_limit", resets_at=resets)
    later = [_row(100 - i, type="briefing", source="session", budget_spent=0.0, exit_code=0) for i in range(80)]
    tracker = _split(logs, [*_old_history(), limit], later)
    decision = budget_check.decide(tracker, budget_check.BudgetConfig(), now=NOW)
    assert not decision.should_proceed
    assert decision.code == budget_check.USAGE_LIMIT


def test_decide_with_only_the_copy_is_not_a_first_run(logs: Path) -> None:
    tracker = logs / "usage-tracker.jsonl"
    jsonl_log.rotated(tracker).write_text(_row(1, type="briefing", exit_code=1), encoding="utf-8")
    decision = budget_check.decide(tracker, budget_check.BudgetConfig(), now=NOW)
    assert "first run" not in decision.reason


def test_backdated_rows_appended_at_the_end_never_blind_the_gates(tmp_path: Path, logs: Path) -> None:
    """The review's repro (#1052 N1): a normal tracker, then 70 rows dated 20 days ago appended after it (a clock
    that went back, or a run, which may write .scout-logs). Every gate still sees the window."""
    spend = {"type": "briefing", "source": "session", "budget_spent": 40.0, "exit_code": 0}
    runner = {"agent_runtime": "codex", "source": "runner", "tokens": 1000}
    recent = [_row(h, session_id=f"s{h}", **spend) for h in (3, 2, 1)] + [_row(1, **runner)]
    backdated = [_row(20 * 24, type="briefing", exit_code=0)] * 70
    tracker = logs / "usage-tracker.jsonl"
    tracker.write_text("".join([*_old_history(), *recent, *backdated]), encoding="utf-8")
    config = budget_check.BudgetConfig()

    assert budget_check.window_cost(tracker, config, now=NOW) == 120.0
    decision = budget_check.decide(tracker, config, now=NOW)
    assert not decision.should_proceed and decision.code == budget_check.COST_CAP
    assert limits.tokens_used(tmp_path, "codex", now=NOW) == 1000


# ----- heartbeat ----------------------------------------------------------------------------------------------------


def test_heartbeat_finds_each_last_row_across_a_move(logs: Path) -> None:
    tracker = _split(
        logs,
        [_row(300, type="research"), _row(50, type="dreaming")],
        [_row(2, type="briefing")],
    )
    stats = heartbeat.read_tracker_stats(tracker, now=NOW)
    assert (stats.minutes_since_last_session, stats.hours_since_dreaming, stats.hours_since_research) == (
        120,
        50,
        300,
    )


def test_heartbeat_is_not_cut_short_by_backdated_rows_at_the_end(logs: Path) -> None:
    rows = [_row(40, type="research"), _row(30, type="dreaming"), _row(1, type="briefing")]
    rows += [_row(20 * 24, type=kind) for kind in ("dreaming", "research")] + [_row(20 * 24)] * 70
    tracker = logs / "usage-tracker.jsonl"
    tracker.write_text("".join(rows), encoding="utf-8")
    stats = heartbeat.read_tracker_stats(tracker, now=NOW)
    assert (stats.minutes_since_last_session, stats.hours_since_dreaming, stats.hours_since_research) == (60, 30, 40)


def test_heartbeat_with_no_dreaming_reads_everything(logs: Path) -> None:
    tracker = logs / "usage-tracker.jsonl"
    tracker.write_text("".join(_row(1000 - i, type="research") for i in range(200)), encoding="utf-8")
    stats = heartbeat.read_tracker_stats(tracker, now=NOW)
    assert stats.hours_since_dreaming == 99 and stats.hours_since_research == 801


# ----- usage summary --------------------------------------------------------------------------------------------------


def test_the_usage_summary_counts_this_weeks_runs_across_a_move(tmp_path: Path, logs: Path) -> None:
    runner = {"source": "runner", "type": "briefing", "budget_spent": 1.0, "cost_source": "transcript"}
    monday = 2 * 24 + 15 - 1  # hours from NOW back to Monday 00:00 UTC, less one
    _split(logs, [*_old_history(), _row(monday, **runner)], [_row(1, **runner)])
    (tmp_path / "scout-config.yaml").write_text("user:\n  timezone: UTC\n", encoding="utf-8")
    summary = usage_summary.summarize(tmp_path, now=NOW, home=tmp_path)
    assert summary["week"]["runs"] == 2
    assert summary["today"]["runs"] == 1


# ----- token ceiling --------------------------------------------------------------------------------------------------


def test_tokens_used_counts_the_last_day_across_a_move(tmp_path: Path, logs: Path) -> None:
    tokens = {"agent_runtime": "codex", "source": "runner", "tokens": 1000}
    _split(logs, [*_old_history(), _row(30, **tokens), _row(20, **tokens)], [_row(1, **tokens)])
    assert limits.tokens_used(tmp_path, "codex", now=NOW) == 2000


def test_tokens_used_with_only_the_copy(tmp_path: Path, logs: Path) -> None:
    jsonl_log.rotated(logs / "usage-tracker.jsonl").write_text(
        _row(1, agent_runtime="codex", source="runner", tokens=5), encoding="utf-8"
    )
    assert limits.tokens_used(tmp_path, "codex", now=NOW) == 5
    assert limits.future_rows(tmp_path, now=NOW) == 0


def test_future_rows_reads_both_files_whole(tmp_path: Path, logs: Path) -> None:
    ahead = _row(-48, source="runner")
    _split(logs, [ahead, *_old_history()], [_row(1, source="runner"), ahead])
    assert limits.future_rows(tmp_path, now=NOW) == 2


# ----- run cost -------------------------------------------------------------------------------------------------------


def test_recorded_attempts_reads_both_files(logs: Path) -> None:
    attempt = {"source": run_cost.SOURCE_ATTEMPT}
    tracker = _split(
        logs,
        [*_old_history(), _row(3, session_id="earlier-run", **attempt), _row(1, session_id="a", **attempt)],
        [_row(0.5, session_id="b", **attempt)],
    )
    assert run_cost._recorded_attempts(tracker) == {"earlier-run", "a", "b"}


# ----- session-tokens hook --------------------------------------------------------------------------------------------


def test_a_prompt_named_runs_earlier_rows_in_the_copy_still_count(tmp_path: Path, logs: Path) -> None:
    mine = {"source": session_tokens.USAGE_SOURCE, "session_id": "sess-a"}
    _split(logs, [_row(2, budget_spent=0.25, **mine)], [_row(1, budget_spent=0.25, **mine)])
    added = session_tokens.record_run_cost(tmp_path, mode="research", session_id="sess-a", cost_usd=1.0, model="")
    assert added == 0.5


def test_a_prompt_named_run_adds_nothing_twice(tmp_path: Path, logs: Path) -> None:
    mine = {"source": session_tokens.USAGE_SOURCE, "session_id": "sess-a"}
    _split(logs, [_row(2, budget_spent=0.5, **mine)], [_row(1, budget_spent=0.5, **mine)])
    assert session_tokens.record_run_cost(tmp_path, mode="research", session_id="sess-a", cost_usd=1.0, model="") == 0


def test_an_earlier_spend_that_isnt_a_number_counts_as_no_earlier_rows(tmp_path: Path, logs: Path) -> None:
    mine = {"source": session_tokens.USAGE_SOURCE, "session_id": "sess-a"}
    _split(logs, [_row(2, budget_spent=0.5, **mine)], [_row(1, budget_spent="lots", **mine)])
    added = session_tokens.record_run_cost(tmp_path, mode="research", session_id="sess-a", cost_usd=1.0, model="m")
    assert added == 1.0
    assert json.loads((logs / "usage-tracker.jsonl").read_text().splitlines()[-1])["model"] == "m"


# ----- schedule tick --------------------------------------------------------------------------------------------------


def test_the_last_fire_index_reads_the_copy(logs: Path) -> None:
    tracker = _split(logs, [_row(200, slot_key="weekly-research")], [_row(1, slot_key="morning-briefing")])
    index = schedule_tick._read_last_fire_index(tracker)
    assert index["weekly-research"] == NOW - timedelta(hours=200)
    assert index["morning-briefing"] == NOW - timedelta(hours=1)
