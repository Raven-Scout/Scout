"""A row whose amount isn't one never switches the spending limit off (scout.scripts.budget_check)."""

from __future__ import annotations

import json
import math
from datetime import UTC, datetime
from pathlib import Path

import pytest

from scout.hooks.session_tokens import record_run_cost
from scout.scripts.budget_check import COST_CAP, BudgetConfig, decide, window_cost

BAD = ["NaN", "-1e9", "-Infinity", '"nan"', '"-5"', "[]", "1" + "0" * 400]


def _tracker(vault: Path, *amounts: str) -> Path:
    ts = datetime.now(UTC).isoformat()
    path = vault / ".scout-logs" / "usage-tracker.jsonl"
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text("".join(f'{{"ts": "{ts}", "type": "dreaming", "budget_spent": {a}}}\n' for a in amounts))
    return path


@pytest.mark.parametrize("bad", BAD)
def test_a_bad_amount_counts_as_nothing_and_the_rest_still_counts(tmp_path: Path, bad: str) -> None:
    config = BudgetConfig()
    tracker = _tracker(tmp_path, "400", bad, "600")
    assert window_cost(tracker, config) == 1000
    assert decide(tracker, config).code == COST_CAP


@pytest.mark.parametrize("bad", ["NaN", "-1e9"])
def test_a_sessions_own_bad_row_doesnt_spoil_its_next_one(tmp_path: Path, bad: str) -> None:
    path = tmp_path / ".scout-logs" / "usage-tracker.jsonl"
    assert record_run_cost(tmp_path, mode="dreaming", session_id="s1", cost_usd=2.0, model="m") == 2.0
    row = json.loads(path.read_text())
    path.write_text(path.read_text() + json.dumps({**row, "budget_spent": float(bad)}) + "\n")
    assert record_run_cost(tmp_path, mode="dreaming", session_id="s1", cost_usd=5.0, model="m") == 3.0
    assert record_run_cost(tmp_path, mode="dreaming", session_id="s2", cost_usd=math.nan, model="m") == 0.0
