"""Run health reports runs skipped because their agent runtime was refused (spec 2026-11-13 §8.3 rule 5)."""

from __future__ import annotations

import json
from datetime import UTC, datetime, timedelta
from pathlib import Path

from scout import health
from scout.agent_runtimes import check as rt_check

NOW = datetime(2026, 11, 16, 12, 0, tzinfo=UTC)


def _row(
    at: datetime,
    *,
    outcome: str | None = None,
    code: int = 0,
    slot: str = "dreaming-nightly",
    extra: dict[str, object] | None = None,
) -> dict[str, object]:
    started = int((at - timedelta(minutes=5)).timestamp())
    row: dict[str, object] = {
        **(extra or {}),
        "slot": slot,
        "mode": "dreaming",
        "started_at": started,
        "finished_at": int(at.timestamp()),
        "duration_s": 300,
        "exit_code": code,
        "failure_class": "ok",
        "log": f"dreaming-{started}.log",
    }
    if outcome:
        row["outcome"] = outcome
    return row


def _findings(tmp_path: Path, rows: list[dict[str, object]]) -> dict[str, str]:
    v = tmp_path / "Scout"
    (v / ".scout-logs").mkdir(parents=True)
    (v / ".scout-logs" / "run-outcomes.jsonl").write_text("\n".join(json.dumps(r) for r in rows) + "\n")
    return {f.id: f.severity for f in health.evaluate(v, now=NOW).findings}


def test_a_refused_runtime_is_red(tmp_path: Path) -> None:
    rows = [_row(NOW - timedelta(hours=3)), _row(NOW - timedelta(hours=1), outcome="skipped_runtime")]
    assert _findings(tmp_path, rows).get("agent_runtime.refused") == "red"


def test_a_refused_runtime_says_why_when_the_row_does(tmp_path: Path) -> None:
    def summary(name: str, refusal: object) -> str:
        rows = [_row(NOW - timedelta(hours=1), outcome="skipped_runtime", extra={"runtime_refusal": refusal})]
        logs = tmp_path / name / ".scout-logs"
        logs.mkdir(parents=True)
        (logs / "run-outcomes.jsonl").write_text("\n".join(json.dumps(r) for r in rows) + "\n")
        found = health.evaluate(tmp_path / name, now=NOW).findings
        return next(f.summary for f in found if f.id == "agent_runtime.refused")

    assert "didn't confirm that it runs the model itself" in summary("a", "model_not_local")
    # A code without words, or anything else in a hand-edited row, gets the general sentence.
    assert "its privacy gates aren't proven" in summary("b", "tier_too_low")
    assert "its privacy gates aren't proven" in summary("c", ["model_not_local"])


def test_a_refused_runtime_carries_its_code_for_the_app(tmp_path: Path) -> None:
    def cause(name: str, refusal: object) -> str | None:
        older = _row(NOW - timedelta(hours=2), outcome="skipped_runtime", extra={"runtime_refusal": "tier_too_low"})
        extra = {} if refusal is None else {"runtime_refusal": refusal}
        rows = [older, _row(NOW - timedelta(hours=1), outcome="skipped_runtime", extra=extra)]
        logs = tmp_path / name / ".scout-logs"
        logs.mkdir(parents=True)
        (logs / "run-outcomes.jsonl").write_text("\n".join(json.dumps(r) for r in rows) + "\n")
        found = health.evaluate(tmp_path / name, now=NOW).findings
        return next(f.to_dict()["cause"] for f in found if f.id == "agent_runtime.refused")

    for code in (*rt_check.REFUSAL_CODES, "local_unresolved"):
        assert cause(code, code) == code  # the newest refusal's, not the first one's
    # A row from an older runner has none, and a hand-edited one gives the app no free text.
    assert cause("none", None) is None
    assert cause("text", "Free text, not a code") is None
    assert cause("list", ["tier_too_low"]) is None


def test_a_run_after_the_refusal_clears_it(tmp_path: Path) -> None:
    rows = [_row(NOW - timedelta(hours=3), outcome="skipped_runtime"), _row(NOW - timedelta(hours=1))]
    assert "agent_runtime.refused" not in _findings(tmp_path, rows)


def test_other_skips_dont_end_the_streak(tmp_path: Path) -> None:
    rows = [
        _row(NOW - timedelta(hours=3), outcome="skipped_runtime"),
        _row(NOW - timedelta(hours=1), outcome="skipped_lock"),
    ]
    assert _findings(tmp_path, rows).get("agent_runtime.refused") == "red"
    assert "skipped_runtime" in health.SKIP_OUTCOMES


# -- agent_runtime.fallback (#652 S7) -----------------------------------------------------------------------------

_FELL: dict[str, object] = {"agent_runtime": "claude-code", "agent_runtime_fallback": "resolve_failed"}


def test_a_run_that_fell_back_to_claude_code_is_yellow(tmp_path: Path) -> None:
    rows = [_row(NOW - timedelta(hours=1), extra=_FELL)]
    assert _findings(tmp_path, rows).get("agent_runtime.fallback") == "yellow"


def test_the_finding_names_each_slot_whose_last_run_fell_back(tmp_path: Path) -> None:
    rows = [
        _row(NOW - timedelta(hours=3), slot="night", extra=_FELL),
        _row(NOW - timedelta(hours=2), slot="noon", extra=_FELL),
        _row(NOW - timedelta(hours=1), slot="dawn", extra={"agent_runtime": "claude-code"}),
    ]
    v = tmp_path / "Scout"
    (v / ".scout-logs").mkdir(parents=True)
    (v / ".scout-logs" / "run-outcomes.jsonl").write_text("\n".join(json.dumps(r) for r in rows) + "\n")
    found = {f.id: f for f in health.evaluate(v, now=NOW).findings}["agent_runtime.fallback"]
    assert "night, noon" in found.summary and "dawn" not in found.summary
    assert found.since == datetime.fromtimestamp(rows[0]["finished_at"], UTC)  # type: ignore[arg-type]


def test_a_later_run_on_the_set_runtime_clears_it(tmp_path: Path) -> None:
    rows = [
        _row(NOW - timedelta(hours=3), extra=_FELL),
        _row(NOW - timedelta(hours=1), extra={"agent_runtime": "claude-code"}),
    ]
    assert "agent_runtime.fallback" not in _findings(tmp_path, rows)


def test_a_skip_before_the_runtime_was_resolved_doesnt_clear_it(tmp_path: Path) -> None:
    rows = [_row(NOW - timedelta(hours=3), extra=_FELL), _row(NOW - timedelta(hours=1), outcome="skipped_lock")]
    assert _findings(tmp_path, rows).get("agent_runtime.fallback") == "yellow"


def test_an_unknown_fallback_value_is_ignored(tmp_path: Path) -> None:
    rows = [_row(NOW - timedelta(hours=1), extra={"agent_runtime": "claude-code", "agent_runtime_fallback": "because"})]
    assert "agent_runtime.fallback" not in _findings(tmp_path, rows)


def test_the_protection_card_leaves_the_fallback_to_the_health_panel(tmp_path: Path) -> None:
    from scout import run_protection

    v = tmp_path / "Scout"
    rows = [health._parse_row(_row(NOW - timedelta(hours=1), extra=_FELL))]
    assert [r for r in rows if r] and not run_protection.ledger_problems(v, [r for r in rows if r], now=NOW)


# -- agent_runtime.denied_calls (plan 2F.1) ------------------------------------------------------------------------

_AGY: dict[str, object] = {"agent_runtime": "antigravity"}


def _denied_finding(tmp_path: Path, rows: list[dict[str, object]]) -> health.Finding | None:
    v = tmp_path / "Scout"
    (v / ".scout-logs").mkdir(parents=True)
    (v / ".scout-logs" / "run-outcomes.jsonl").write_text("\n".join(json.dumps(r) for r in rows) + "\n")
    return {f.id: f for f in health.evaluate(v, now=NOW).findings}.get("agent_runtime.denied_calls")


def test_a_run_with_denied_calls_is_yellow(tmp_path: Path) -> None:
    rows = [_row(NOW - timedelta(hours=1), extra={**_AGY, "denied_actions": 2})]
    found = _denied_finding(tmp_path, rows)
    assert found is not None and (found.severity, found.group) == ("note", "guarded")
    assert found.summary.startswith("Slot dreaming-nightly's last run had 2 tool calls denied")
    assert found.source == "ledger" and "`scoutctl agent-runtime check --slot dreaming-nightly`" in (found.fix or "")
    assert "<slot>" not in (found.fix or "")


def test_only_each_slots_newest_run_counts(tmp_path: Path) -> None:
    rows = [
        _row(NOW - timedelta(hours=3), slot="night", extra={**_AGY, "denied_actions": 1}),
        _row(NOW - timedelta(hours=2), slot="noon", extra={**_AGY, "denied_actions": 4}),
        _row(NOW - timedelta(hours=1), slot="night", extra=_AGY),
    ]
    found = _denied_finding(tmp_path, rows)
    assert found is not None
    assert found.summary.startswith("Slot noon's last run had 4 tool calls denied")


def test_no_denied_calls_no_finding(tmp_path: Path) -> None:
    rows = [
        _row(NOW - timedelta(hours=2), extra={**_AGY, "denied_actions": 0}),
        _row(NOW - timedelta(hours=1), slot="other", extra={**_AGY, "denied_actions": "three"}),
    ]
    assert _denied_finding(tmp_path, rows) is None


def test_the_ledger_row_carries_denied_actions(tmp_path: Path) -> None:
    row = health._parse_row(_row(NOW - timedelta(hours=1), extra={**_AGY, "denied_actions": 5}))
    assert row is not None and row.denied_actions == 5
    bare = health._parse_row(_row(NOW - timedelta(hours=1), extra={**_AGY, "denied_actions": 0}))
    assert bare is not None and bare.denied_actions is None
