"""The doctor on the owner's spending limit: values the budget check can't use, and runs it held back."""

from __future__ import annotations

import json
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest

from scout.scripts.bootstrap_doctor import _check_budget_limits

NOW = datetime(2026, 12, 26, 14, 0, tzinfo=UTC)


def _config(vault: Path, text: str) -> None:
    (vault / "scout-config.yaml").write_text(text, encoding="utf-8")


def _skips(vault: Path, reason: str, *days_ago: int) -> None:
    logs = vault / ".scout-logs"
    logs.mkdir(exist_ok=True)
    with (logs / "run-outcomes.jsonl").open("a", encoding="utf-8") as fh:
        for days in days_ago:
            at = int((NOW - timedelta(days=days)).timestamp())
            row = {"slot": "dreaming-nightly", "mode": "dreaming-nightly", "started_at": at, "finished_at": at}
            row |= {"exit_code": 0, "failure_class": "ok", "outcome": "skipped_budget", "skip_reason": reason}
            fh.write(json.dumps(row) + "\n")


@pytest.mark.parametrize("text", ["user: {name: Alex}\n", "budget:\n  daily_usd:\n"])
def test_nothing_to_say_without_a_limit_in_the_file(tmp_path: Path, text: str) -> None:
    _config(tmp_path, text)
    assert _check_budget_limits(vault=tmp_path, now=NOW) == ([], [])


def test_no_config_is_reported_elsewhere(tmp_path: Path) -> None:
    assert _check_budget_limits(vault=tmp_path, now=NOW) == ([], [])


@pytest.mark.parametrize("value", ["7,50", "$20", '"1,500"', "-4", "20 dollars"])
def test_a_value_the_check_cannot_use_is_named_and_never_quoted(tmp_path: Path, value: str) -> None:
    _config(tmp_path, f"budget:\n  daily_usd: {value}\n")
    warnings, notes = _check_budget_limits(vault=tmp_path, now=NOW)
    assert notes == []
    assert len(warnings) == 1
    assert "budget.daily_usd" in warnings[0] and "default (50) applies" in warnings[0]
    assert value.strip('"') not in warnings[0]


@pytest.mark.parametrize("text", ["budget:\n  daily_usd: 4\n", 'budget: {daily_usd: "4"}\n'])
def test_a_limit_in_the_file_is_spelled_out(tmp_path: Path, text: str) -> None:
    _config(tmp_path, text)
    warnings, notes = _check_budget_limits(vault=tmp_path, now=NOW)
    assert warnings == []
    assert len(notes) == 1
    assert "$4.00 a day, which is $0.83 for any 5 hours" in notes[0] and "$0.66" in notes[0]


def test_runs_skipped_for_the_limit_are_counted(tmp_path: Path) -> None:
    _config(tmp_path, "budget: {daily_usd: 4}\n")
    _skips(tmp_path, "cost_cap", 9, 2, 1)
    _skips(tmp_path, "rate_limit", 1)
    warnings, notes = _check_budget_limits(vault=tmp_path, now=NOW)
    assert notes == []
    assert len(warnings) == 1
    assert warnings[0].startswith("2 scheduled runs in the last 7 days were skipped")
    assert "scoutctl budget set --daily-usd" in warnings[0]


def test_a_limit_of_nothing_says_no_run_starts(tmp_path: Path) -> None:
    _config(tmp_path, "budget: {daily_usd: 0}\n")
    (warning,), notes = _check_budget_limits(vault=tmp_path, now=NOW)
    assert notes == []
    assert "stops every scheduled run" in warning
