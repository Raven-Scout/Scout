"""The budget check's back-offs, by agent runtime (plan 2F.2): one provider's quota never pauses another's slots."""

from __future__ import annotations

import json
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest
from typer.testing import CliRunner

from scout.cli import app
from scout.scripts import budget_check
from scout.scripts.budget_check import EXIT_BACKOFF, EXIT_PROCEED, BudgetConfig, decide

NOW = datetime(2026, 12, 8, 12, 0, tzinfo=UTC)
CONFIG = BudgetConfig()

SLOT = """\
  {key}:
    type: consolidation
    runner: run-scout.sh
    fires_at_local: "18:00"
    weekdays: [Mon, Tue, Wed, Thu, Fri, Sat, Sun]
    missed_window_hours: 4
    on_miss: skip
    cooldown_minutes: 0
{extra}"""


def _ts(when: datetime) -> str:
    return when.strftime("%Y-%m-%dT%H:%M:%SZ")


@pytest.fixture
def vault(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    v = tmp_path / "Scout"
    (v / ".scout-logs").mkdir(parents=True)
    (v / ".scout-state").mkdir()
    schedule = (
        "schema_version: 1\nslots:\n"
        + SLOT.format(key="evening", extra="")
        + SLOT.format(key="agy-evening", extra="    agent_runtime: antigravity\n")
    )
    (v / ".scout-state" / "schedule.yaml").write_text(schedule, encoding="utf-8")
    (v / "scout-config.yaml").write_text("user:\n  timezone: UTC\n", encoding="utf-8")
    monkeypatch.setenv("SCOUT_DATA_DIR", str(v))
    monkeypatch.delenv("SCOUT_AGENT_RUNTIME", raising=False)
    monkeypatch.delenv("SCOUT_BUDGET_SLOT", raising=False)
    return v


def _tracker(vault: Path, *rows: dict) -> Path:
    path = vault / ".scout-logs" / "usage-tracker.jsonl"
    with path.open("a", encoding="utf-8") as f:
        for row in rows:
            f.write(json.dumps(row) + "\n")
    return path


def _google_limit(resets: datetime | None = None) -> dict:
    row = {
        "ts": _ts(NOW - timedelta(minutes=5)),
        "type": "rate_limit",
        "signal": "RESOURCE_EXHAUSTED: individual quota reached",
        "agent_runtime": "antigravity",
        "provider": "google",
    }
    if resets is not None:
        row["resets_at"] = _ts(resets)
    return row


def test_a_google_quota_hit_pauses_only_agy_slots(vault: Path) -> None:
    tracker = _tracker(vault, _google_limit(NOW + timedelta(hours=3)))
    agy = decide(tracker, CONFIG, now=NOW, runtime="antigravity")
    assert agy.exit_code == EXIT_BACKOFF
    assert agy.reason == "antigravity usage limit — backing off until 2026-12-08T15:00:00Z"
    assert decide(tracker, CONFIG, now=NOW, runtime="claude-code").exit_code == EXIT_PROCEED


def test_the_runners_slot_picks_the_runtime_whose_back_offs_count(vault: Path) -> None:
    # run() reads the clock, so this row is timed from now, not NOW.
    now = datetime.now(UTC)
    row = _google_limit(now + timedelta(hours=3)) | {"ts": _ts(now - timedelta(minutes=5))}
    _tracker(vault, row)
    assert budget_check.run(data_dir=vault, slot="agy-evening") == EXIT_BACKOFF
    assert budget_check.run(data_dir=vault, slot="evening") == EXIT_PROCEED


def test_without_a_slot_the_reason_names_the_limits_own_runtime(vault: Path) -> None:
    """Every row counts without a slot, so an agy limit pauses the check, and says whose it is (#909 review)."""
    tracker = _tracker(vault, _google_limit(NOW + timedelta(hours=3)))
    decision = decide(tracker, CONFIG, now=NOW)
    assert decision.exit_code == EXIT_BACKOFF
    assert decision.reason == "antigravity usage limit — backing off until 2026-12-08T15:00:00Z"


def test_a_quota_hit_without_a_reset_time_backs_off_only_its_runtime(vault: Path) -> None:
    tracker = _tracker(vault, _google_limit())
    assert decide(tracker, CONFIG, now=NOW, runtime="antigravity").exit_code == EXIT_BACKOFF
    assert decide(tracker, CONFIG, now=NOW, runtime="claude-code").exit_code == EXIT_PROCEED


def test_a_claude_limit_row_without_a_runtime_is_claude_codes(vault: Path) -> None:
    """Every rate_limit row written before the key existed, and every one rate-limit-detect.sh writes for Claude."""
    tracker = _tracker(
        vault,
        {
            "ts": _ts(NOW - timedelta(minutes=5)),
            "type": "rate_limit",
            "signal": "session limit",
            "resets_at": _ts(NOW + timedelta(hours=1)),
        },
    )
    claude = decide(tracker, CONFIG, now=NOW, runtime="claude-code")
    assert claude.exit_code == EXIT_BACKOFF and claude.reason.startswith("Claude usage limit")
    assert decide(tracker, CONFIG, now=NOW, runtime="antigravity").exit_code == EXIT_PROCEED


def test_a_recent_failure_backs_off_only_its_runtime(vault: Path) -> None:
    tracker = _tracker(
        vault,
        {
            "ts": _ts(NOW - timedelta(minutes=50)),
            "type": "evening",
            "source": "runner",
            "exit_code": 0,
            "budget_spent": 1.0,
        },
        {
            "ts": _ts(NOW - timedelta(minutes=10)),
            "type": "agy-evening",
            "source": "runner",
            "exit_code": 3,
            "budget_spent": 0.0,
            "cost_kind": "unpriced",
            "agent_runtime": "antigravity",
        },
    )
    assert decide(tracker, CONFIG, now=NOW, runtime="antigravity").exit_code == EXIT_BACKOFF
    assert decide(tracker, CONFIG, now=NOW, runtime="claude-code").exit_code == EXIT_PROCEED


def test_the_window_cost_is_everyones(vault: Path) -> None:
    rows = [
        {
            "ts": _ts(NOW - timedelta(hours=1)),
            "type": "evening",
            "source": "runner",
            "exit_code": 0,
            "budget_spent": 1000.0,
        },
    ]
    tracker = _tracker(vault, *rows)
    assert decide(tracker, CONFIG, now=NOW, runtime="antigravity").exit_code == budget_check.EXIT_SKIP_OVER_BUDGET


def test_without_a_runtime_every_row_counts_as_before(vault: Path) -> None:
    """A limit row without a runtime is Claude Code's, and the reason says so, as before 2F."""
    row = {"ts": _ts(NOW - timedelta(minutes=5)), "type": "rate_limit", "resets_at": _ts(NOW + timedelta(hours=3))}
    decision = decide(_tracker(vault, row), CONFIG, now=NOW)
    assert decision.exit_code == EXIT_BACKOFF and decision.reason.startswith("Claude usage limit")


def test_a_slot_whose_runtime_cant_be_resolved_is_claude_codes(vault: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("SCOUT_AGENT_RUNTIME", "no-such-runtime")
    assert budget_check.slot_runtime(vault, "agy-evening") == "claude-code"


def test_cli_reads_the_slot_from_the_runners_env(vault: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    _tracker(vault, _google_limit(datetime.now(UTC) + timedelta(hours=3)))
    monkeypatch.setenv("SCOUT_BUDGET_SLOT", "agy-evening")
    agy = CliRunner().invoke(app, ["budget", "check", "--verbose"])
    assert agy.exit_code == EXIT_BACKOFF, agy.output
    assert "runtime: antigravity (slot agy-evening)" in agy.output
    claude = CliRunner().invoke(app, ["budget", "check", "--slot", "evening"])
    assert claude.exit_code == EXIT_PROCEED, claude.output


# --- classifying an agy run's log (scoutctl agent-runtime classify) --------------------------------------------


def _log(vault: Path, text: str) -> Path:
    log = vault / ".scout-logs" / "scout-2026-12-08_18-00.log"
    log.write_text(text, encoding="utf-8")
    return log


def test_classify_writes_a_rate_limit_row_carrying_the_runtime(vault: Path) -> None:
    log = _log(
        vault,
        "=== Scout run starting ===\n"
        '{"type":"step_update","step_type":"agent_response","text":"quota exceeded is a phrase in a note"}\n'
        'AGY_ERROR: {"status":"RESOURCE_EXHAUSTED","message":"individual quota reached"}\n',
    )
    result = CliRunner().invoke(
        app,
        [
            "agent-runtime",
            "classify",
            "--runtime",
            "antigravity",
            "--exit-code",
            "3",
            "--write-tracker",
            "--json",
            str(log),
        ],
    )
    assert result.exit_code == 0, result.output
    assert json.loads(result.output)["kind"] == "usage_limit"
    (row,) = [json.loads(line) for line in (vault / ".scout-logs" / "usage-tracker.jsonl").read_text().splitlines()]
    assert row["type"] == "rate_limit" and row["agent_runtime"] == "antigravity" and row["provider"] == "google"
    assert row["log_file"] == log.name and "resets_at" not in row
    assert budget_check.run(data_dir=vault, slot="agy-evening") == EXIT_BACKOFF
    assert budget_check.run(data_dir=vault, slot="evening") == EXIT_PROCEED


def test_the_models_text_in_the_stream_is_never_a_quota(vault: Path) -> None:
    log = _log(
        vault, '{"type":"step_update","step_type":"agent_response","text":"RESOURCE_EXHAUSTED quota exceeded"}\n'
    )
    result = CliRunner().invoke(
        app, ["agent-runtime", "classify", "--runtime", "antigravity", "--write-tracker", str(log)]
    )
    assert result.exit_code == 1, result.output
    assert not (vault / ".scout-logs" / "usage-tracker.jsonl").exists()


def test_classify_reads_whole_lines_only(vault: Path) -> None:
    from scout.scripts.rate_limit_reset import log_tail_lines

    log = _log(vault, "x" * 50 + "\nsecond line\nthird\n")
    # The last 20 bytes start inside the line of x's: that line is dropped, the rest kept whole.
    assert log_tail_lines(log, limit=20) == "second line\nthird\n"
    assert log_tail_lines(log, limit=10) == "third\n"
    assert log_tail_lines(log, limit=10_000) == "x" * 50 + "\nsecond line\nthird\n"
    assert log_tail_lines(vault / "missing.log") is None


def test_classify_refuses_an_unknown_runtime(vault: Path) -> None:
    log = _log(vault, "x\n")
    result = CliRunner().invoke(app, ["agent-runtime", "classify", "--runtime", "nope", str(log)])
    assert result.exit_code == 2
