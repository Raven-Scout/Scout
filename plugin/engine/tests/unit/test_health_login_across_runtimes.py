"""Only a run that signs in to Claude says anything about the Claude login: ``auth.expired`` outlives a run on another
agent runtime, whether that run succeeds or fails."""

from __future__ import annotations

import json
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest

from scout import health, health_notify
from scout.schedule import load_schedule

NOW = datetime(2026, 11, 16, 12, 0, tzinfo=UTC)
LOCAL = "claude-code-local"
CLAUDE = "claude-code"
LOGIN = "oauth_expired"


def _row(
    hours_ago: float, runtime: str | None = CLAUDE, klass: str = "ok", *, slot: str = "briefing", **extra: object
) -> dict[str, object]:
    at = NOW - timedelta(hours=hours_ago)
    started = int((at - timedelta(minutes=5)).timestamp())
    row: dict[str, object] = {
        "slot": slot,
        "mode": "scout",
        "started_at": started,
        "finished_at": int(at.timestamp()),
        "duration_s": 300,
        "exit_code": 0 if klass == "ok" else 1,
        "failure_class": klass,
        "log": f"scout-{started}.log",
        **extra,
    }
    if runtime is not None:
        row["agent_runtime"] = runtime
    return row


def _schedule(vault: Path, runtimes: dict[str, str | None]) -> None:
    lines = ["schema_version: 1", "slots:"]
    for key, runtime in runtimes.items():
        lines += [f"  {key}:", "    type: briefing", '    fires_at_local: "08:00"', "    runner: run-scout.sh"]
        lines += ["    weekdays: [Mon, Tue, Wed, Thu, Fri, Sat, Sun]"]
        lines += ["    missed_window_hours: 4", "    on_miss: fire", "    cooldown_minutes: 60"]
        lines += [f"    agent_runtime: {runtime}"] if runtime else []
    (vault / ".scout-state").mkdir(parents=True, exist_ok=True)
    (vault / ".scout-state" / "schedule.yaml").write_text("\n".join(lines) + "\n", encoding="utf-8")


def _found(tmp_path: Path, *rows: dict[str, object]) -> dict[str, health.Finding]:
    """The findings about how runs ended, by id."""
    logs = tmp_path / ".scout-logs"
    logs.mkdir(parents=True, exist_ok=True)
    (logs / "run-outcomes.jsonl").write_text("".join(json.dumps(r) + "\n" for r in rows), encoding="utf-8")
    found = health.ledger_findings(health.read_outcomes(tmp_path), vault=tmp_path, now=NOW)
    ids = [f.id for f in found]
    assert len(ids) == len(set(ids)), ids
    return {f.id: f for f in found}


@pytest.mark.parametrize("other", [LOCAL, "codex", "gemini", "antigravity"])
def test_another_runtimes_success_leaves_the_login_alert(tmp_path: Path, other: str) -> None:
    found = _found(tmp_path, _row(9), _row(5, klass=LOGIN), _row(3, klass=LOGIN), _row(1, other, slot="research"))
    assert set(found) == {"auth.expired"}
    alert = found["auth.expired"]
    assert alert.severity == "red"
    assert alert.since == NOW - timedelta(hours=9)  # Claude's last success, not the other runtime's
    assert "your Claude login expired" in alert.summary  # token_findings rewords this phrase
    assert "2 failed runs since the last success" in alert.summary
    assert not alert.summary.startswith("Scout can't run")  # some of its runs do


def test_another_runtimes_failure_leaves_the_login_alert_and_is_reported_beside_it(tmp_path: Path) -> None:
    found = _found(tmp_path, _row(9), _row(5, klass=LOGIN), _row(1, LOCAL, "unknown", slot="research"))
    assert {k: f.severity for k, f in found.items()} == {"auth.expired": "red", "runs.failing": "yellow"}
    assert "1 failed run since" in found["auth.expired"].summary
    assert "The last scheduled run failed (unknown)" in found["runs.failing"].summary


@pytest.mark.parametrize("runtime", [CLAUDE, None])
def test_a_claude_success_clears_it(tmp_path: Path, runtime: str | None) -> None:
    """A row that names no runtime is from a runner that only knew Claude Code."""
    rows = [_row(5, klass=LOGIN), _row(3, LOCAL, slot="research"), _row(1, runtime, slot="dreaming")]
    assert "auth.expired" not in _found(tmp_path, *rows)


def test_a_row_without_a_runtime_raises_it(tmp_path: Path) -> None:
    assert "auth.expired" in _found(tmp_path, _row(5, None, LOGIN), _row(1, LOCAL, slot="research"))


def test_a_later_claude_failure_of_another_kind_speaks_for_the_login(tmp_path: Path) -> None:
    """As on Claude alone: the newest Claude run got past the sign-in."""
    found = _found(tmp_path, _row(5, klass=LOGIN), _row(3, klass="network"), _row(1, LOCAL, slot="research"))
    assert "auth.expired" not in found


def test_a_claude_skip_says_nothing(tmp_path: Path) -> None:
    rows = [_row(5, klass=LOGIN), _row(3, outcome="skipped_lock"), _row(1, LOCAL, slot="research")]
    assert "auth.expired" in _found(tmp_path, *rows)


def test_a_slot_moved_to_another_runtime_reports_its_own_failure(tmp_path: Path) -> None:
    rows = [_row(4, klass=LOGIN), _row(3, LOCAL, "unknown"), _row(1, LOCAL, slot="research")]
    found = _found(tmp_path, *rows)
    assert set(found) == {"auth.expired", "runs.failed_today"}
    assert "unknown" in found["runs.failed_today"].summary


def test_login_failures_are_not_counted_as_recurring_too(tmp_path: Path) -> None:
    rows = [_row(h, LOCAL if h % 2 else CLAUDE, "ok" if h % 2 else LOGIN) for h in (8, 7, 6, 5, 4, 3)]
    assert set(_found(tmp_path, *rows)) == {"auth.expired"}


@pytest.mark.parametrize(
    ("slots", "stays"),
    [
        ({"briefing": LOCAL, "research": "codex"}, False),
        ({"briefing": LOCAL, "research": None}, True),  # the default is claude-code
        ({"briefing": CLAUDE, "research": LOCAL}, True),
    ],
)
def test_it_ends_with_another_runtimes_success_only_when_no_slot_uses_claude(
    tmp_path: Path, slots: dict[str, str | None], stays: bool
) -> None:
    """Nothing would ever clear it on a vault whose runs all moved off Claude."""
    _schedule(tmp_path, slots)
    assert set(load_schedule(tmp_path / ".scout-state" / "schedule.yaml")) == set(slots)  # one it can't read keeps it
    found = _found(tmp_path, _row(5, klass=LOGIN), _row(1, LOCAL, slot="research"))
    assert ("auth.expired" in found) is stays


def test_settings_that_cannot_be_read_keep_it(tmp_path: Path) -> None:
    (tmp_path / ".scout-state").mkdir()
    (tmp_path / ".scout-state" / "schedule.yaml").write_text("slots: [\n", encoding="utf-8")
    assert "auth.expired" in _found(tmp_path, _row(5, klass=LOGIN), _row(1, LOCAL, slot="research"))


def test_nobody_is_told_the_runs_recovered(tmp_path: Path) -> None:
    _found(tmp_path, _row(5, klass=LOGIN))
    before = health.evaluate(tmp_path, now=NOW, home=tmp_path)
    _, state = health_notify.plan(before, {}, now=NOW)
    _found(tmp_path, _row(5, klass=LOGIN), _row(1, LOCAL, slot="research"))
    after = health.evaluate(tmp_path, now=NOW, home=tmp_path)
    assert after.severity == "red"
    assert health_notify.plan(after, state, now=NOW + timedelta(minutes=5))[0] == []


@pytest.mark.parametrize(("runtime", "reminded"), [(LOCAL, False), (CLAUDE, True), (None, True)])
def test_only_a_claude_failure_brings_the_login_reminder_forward(runtime: str | None, reminded: bool) -> None:
    def report(hours_ago: float, name: str | None, klass: str) -> health.RunHealth:
        row = health._parse_row(_row(hours_ago, name, klass))
        slot = health.SlotStatus(key="briefing", type="briefing", last_fire=None, last_outcome=row)
        alert = health.Finding(id="auth.expired", severity="red", since=None, summary="s", fix="f", source="ledger")
        return health.build_report([alert], now=NOW, last_ok_at=None, slots=(slot,))

    _, state = health_notify.plan(report(4, CLAUDE, LOGIN), {}, now=NOW - timedelta(hours=4))
    pushes, _ = health_notify.plan(report(1, runtime, "unknown"), state, now=NOW)
    assert bool(pushes) is reminded
