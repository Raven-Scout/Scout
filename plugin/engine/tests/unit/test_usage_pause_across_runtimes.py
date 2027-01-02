"""A usage limit pauses the runs on the agent runtime that hit it: a run on another runtime neither ends the pause nor
is held by it."""

from __future__ import annotations

import json
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest

from scout import health
from scout.scripts import schedule_tick

NOW = datetime(2026, 11, 16, 12, 0, tzinfo=UTC)
LIFTS = NOW + timedelta(hours=3)
LOCAL = "claude-code-local"
CLAUDE = "claude-code"
LIMIT = "rate_limited"


def _row(
    hours_ago: float,
    runtime: str | None = CLAUDE,
    klass: str = "ok",
    *,
    slot: str = "briefing",
    lifts: datetime | None = LIFTS,
    **extra: object,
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
    if klass == LIMIT and lifts is not None:
        row["resets_at"] = int(lifts.timestamp())
    if runtime is not None:
        row["agent_runtime"] = runtime
    return row


def _write(vault: Path, *rows: dict[str, object]) -> list[health.OutcomeRow]:
    logs = vault / ".scout-logs"
    logs.mkdir(parents=True, exist_ok=True)
    (logs / "run-outcomes.jsonl").write_text("".join(json.dumps(r) + "\n" for r in rows), encoding="utf-8")
    return health.read_outcomes(vault)


def _found(vault: Path, *rows: dict[str, object]) -> dict[str, health.Finding]:
    found = health.ledger_findings(_write(vault, *rows), vault=vault, now=NOW)
    ids = [f.id for f in found]
    assert len(ids) == len(set(ids)), ids
    return {f.id: f for f in found}


def _schedule(vault: Path, runtimes: dict[str, str | None], *, kind: str = "briefing") -> None:
    lines = ["schema_version: 1", "slots:"]
    for key, runtime in runtimes.items():
        lines += [f"  {key}:", f"    type: {kind}", '    fires_at_local: "08:00"', "    runner: run-scout.sh"]
        lines += ["    weekdays: [Mon, Tue, Wed, Thu, Fri, Sat, Sun]"]
        lines += ["    missed_window_hours: 4", "    on_miss: fire", "    cooldown_minutes: 60"]
        lines += [f"    agent_runtime: {runtime}"] if runtime else []
    (vault / ".scout-state").mkdir(parents=True, exist_ok=True)
    (vault / ".scout-state" / "schedule.yaml").write_text("\n".join(lines) + "\n", encoding="utf-8")


# --- the pause itself ----------


@pytest.mark.parametrize("other", [LOCAL, "codex", "gemini", "antigravity"])
@pytest.mark.parametrize("klass", ["ok", "unknown"])
@pytest.mark.parametrize("claude", [CLAUDE, None])
def test_another_runtimes_run_leaves_the_pause(tmp_path: Path, other: str, klass: str, claude: str | None) -> None:
    rows = _write(tmp_path, _row(4, claude, LIMIT), _row(3, claude, LIMIT), _row(1, other, klass, slot="research"))
    pause = health.usage_pause(rows, now=NOW)
    assert pause is not None
    assert (pause.began, pause.lifts, pause.failed_runs) == (NOW - timedelta(hours=4), LIFTS, 2)


@pytest.mark.parametrize("klass", ["ok", "network"])
@pytest.mark.parametrize("claude", [CLAUDE, None])
def test_a_later_claude_run_ends_it(tmp_path: Path, klass: str, claude: str | None) -> None:
    rows = _write(tmp_path, _row(4, klass=LIMIT), _row(2, claude, klass), _row(1, LOCAL))
    assert health.usage_pause(rows, now=NOW) is None


def test_it_ends_at_the_reset(tmp_path: Path) -> None:
    rows = _write(tmp_path, _row(4, klass=LIMIT), _row(1, LOCAL))
    assert health.usage_pause(rows, now=LIFTS - timedelta(seconds=1)) is not None
    assert health.usage_pause(rows, now=LIFTS) is None


def test_another_runtimes_limit_is_its_own(tmp_path: Path) -> None:
    rows = _write(tmp_path, _row(4, "codex", LIMIT), _row(1))
    assert health.usage_pause(rows, now=NOW) is None
    pause = health.usage_pause(rows, now=NOW, runtime="codex")
    assert pause is not None and pause.lifts == LIFTS


def test_a_reset_only_the_log_names_is_found_behind_another_runtimes_run(tmp_path: Path) -> None:
    limited = _row(4, klass=LIMIT, lifts=None)
    rows = _write(tmp_path, limited, _row(1, LOCAL))
    log = tmp_path / ".scout-logs" / str(limited["log"])
    log.write_text("You've hit your session limit · resets 3pm (UTC)\n", encoding="utf-8")
    pause = health.usage_pause(health.with_log_reset(rows, tmp_path), now=NOW)
    assert pause is not None and pause.lifts == LIFTS


# --- run health ----------


def test_run_health_still_says_the_claude_runs_are_paused(tmp_path: Path) -> None:
    found = _found(tmp_path, _row(9), _row(4, klass=LIMIT), _row(3, klass=LIMIT), _row(1, LOCAL, slot="research"))
    assert set(found) == {"runs.paused"}
    paused = found["runs.paused"]
    assert paused.until == LIFTS
    assert paused.since == NOW - timedelta(hours=9)  # Claude's last success, not the other runtime's
    assert paused.summary == (
        "Claude usage limit — runs on Claude paused until 2026-11-16T15:00:00Z. "
        "The last 2 scheduled runs on Claude failed on the limit."
    )


def test_another_runtimes_failure_is_reported_beside_the_pause(tmp_path: Path) -> None:
    rows = [
        _row(4, klass=LIMIT),
        _row(2, LOCAL, "unknown", slot="research"),
        _row(1, LOCAL, "unknown", slot="research"),
    ]
    found = _found(tmp_path, *rows)
    assert {k: f.severity for k, f in found.items()} == {"runs.paused": "yellow", "runs.failing": "red"}
    assert "The last 2 scheduled runs failed (unknown)" in found["runs.failing"].summary


def test_paused_runs_are_not_counted_as_recurring_or_failed_today_too(tmp_path: Path) -> None:
    rows = [_row(h, LOCAL if h % 2 else CLAUDE, "ok" if h % 2 else LIMIT) for h in (8, 7, 6, 5, 4, 3)]
    assert set(_found(tmp_path, *rows)) == {"runs.paused"}


def test_an_earlier_claude_failure_is_part_of_the_paused_streak(tmp_path: Path) -> None:
    """As on Claude alone: the pause speaks for the whole streak behind it."""
    rows = [_row(6, klass="network"), _row(4, klass=LIMIT), _row(1, LOCAL, slot="research")]
    assert set(_found(tmp_path, *rows)) == {"runs.paused"}


def test_another_runtimes_limit_is_named_as_its_own(tmp_path: Path) -> None:
    found = _found(tmp_path, _row(4), _row(1, "codex", LIMIT, slot="research"))
    assert set(found) == {"runs.paused"}
    summary = found["runs.paused"].summary
    assert summary.startswith("Codex CLI usage limit — runs on Codex CLI paused until 2026-11-16T15:00:00Z.")
    assert "Claude" not in summary


def test_two_limits_are_one_finding(tmp_path: Path) -> None:
    later = LIFTS + timedelta(hours=2)
    found = _found(tmp_path, _row(4, klass=LIMIT), _row(1, "codex", LIMIT, slot="research", lifts=later))
    assert set(found) == {"runs.paused"}
    paused = found["runs.paused"]
    assert paused.until == LIFTS  # Claude's
    assert "runs on Claude paused until 2026-11-16T15:00:00Z" in paused.summary
    assert "runs on Codex CLI paused until 2026-11-16T17:00:00Z" in paused.summary


@pytest.mark.parametrize(
    ("runtimes", "held_back"),
    [
        ({"briefing": None}, True),  # the default is claude-code
        ({"briefing": CLAUDE}, True),
        ({"briefing": LOCAL}, False),  # this lane's runs weren't paused, so its silence is its own
        ({"briefing": LOCAL, "second": CLAUDE}, False),
    ],
)
def test_only_a_paused_lanes_silence_is_the_pauses(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, runtimes: dict[str, str | None], held_back: bool
) -> None:
    monkeypatch.setenv("SCOUT_AGENT_RUNTIME", LOCAL)  # this process's own runtime, not the slots'
    _schedule(tmp_path, runtimes)
    _write(tmp_path, _row(24 * 20), _row(24 * 5, klass=LIMIT), _row(1, LOCAL, slot="other"))
    commits = [(NOW - timedelta(days=6), "briefing [08:00]: done")]
    monkeypatch.setattr(health, "recent_commits", lambda _vault: commits)
    report = health.evaluate(tmp_path, now=NOW, home=tmp_path)
    assert any(f.id == "runs.paused" for f in report.findings)
    assert (not [f for f in report.findings if f.id.startswith("lane.")]) is held_back


# --- the scheduler ----------


@pytest.mark.parametrize(
    ("slot_runtime", "limited", "waits_for_reset"),
    [(CLAUDE, CLAUDE, True), ("codex", "codex", True), ("codex", CLAUDE, False), (CLAUDE, "codex", False)],
)
def test_a_skipped_slot_waits_for_its_own_runtimes_limit(
    tmp_path: Path, slot_runtime: str, limited: str, waits_for_reset: bool
) -> None:
    """Offered before the reset, it is skipped again until its offers run out, and the day's run is lost. The budget
    check runs before the runner resolves its runtime, so the skip's row names none."""
    skip = _row(1, None, outcome="skipped_budget", skip_reason="usage_limit")
    rows = _write(tmp_path, _row(4, limited, LIMIT), _row(3, LOCAL, slot="research"), skip)
    backoff = timedelta(minutes=30)
    clears = schedule_tick._clears_at(rows[-1], rows[:-1], budget_backoff=lambda: backoff, runtime=lambda: slot_runtime)
    assert clears == (LIFTS if waits_for_reset else rows[-1].finished_at + 2 * backoff)


@pytest.mark.parametrize(("default", "held"), [(None, True), (CLAUDE, True), (LOCAL, False)])
def test_a_run_started_by_hand_is_held_only_by_its_own_runtimes_limit(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, default: str | None, held: bool
) -> None:
    monkeypatch.delenv("SCOUT_AGENT_RUNTIME", raising=False)
    monkeypatch.setattr(schedule_tick, "_slot_runtime", lambda _vault, _slot: default or CLAUDE)
    _write(tmp_path, _row(4, klass=LIMIT), _row(1, LOCAL))
    until = schedule_tick._usage_hold_until(tmp_path, NOW, runtime=schedule_tick._slot_runtime(tmp_path, "x"))
    assert until == (LIFTS if held else None)


def test_the_slots_runtime_comes_from_its_schedule_and_falls_back_to_claude(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.delenv("SCOUT_AGENT_RUNTIME", raising=False)
    _schedule(tmp_path, {"briefing": "codex", "second": None})
    assert schedule_tick._slot_runtime(tmp_path, "briefing") == "codex"
    assert schedule_tick._slot_runtime(tmp_path, "second") == CLAUDE
    assert schedule_tick._slot_runtime(tmp_path, "briefing-oneoff") == CLAUDE
    (tmp_path / ".scout-state" / "schedule.yaml").write_text("slots: [\n", encoding="utf-8")
    assert schedule_tick._slot_runtime(tmp_path, "briefing") == CLAUDE


def test_explain_names_the_slots_each_limit_holds(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("SCOUT_AGENT_RUNTIME", raising=False)
    monkeypatch.setenv("SCOUT_DATA_DIR", str(tmp_path))
    monkeypatch.setattr(schedule_tick, "_now", lambda: NOW)
    _schedule(tmp_path, {"briefing": CLAUDE, "research": "codex", "second": None})
    _write(tmp_path, _row(4, klass=LIMIT), _row(1, "codex"))
    said = [ln for ln in schedule_tick.explain().splitlines() if "usage limit" in ln]
    assert len(said) == 1
    assert said[0].startswith("A Claude usage limit holds runs of briefing, second until ")


def test_a_one_off_run_is_refused_only_by_the_limit_on_its_own_runtime(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("SCOUT_DATA_DIR", str(tmp_path))
    monkeypatch.setattr(schedule_tick, "_now", lambda: NOW)
    monkeypatch.setattr(schedule_tick, "_spawn", lambda *_a, **_k: 4242)
    (tmp_path / ".scout-state").mkdir()
    _write(tmp_path, _row(4, klass=LIMIT), _row(1, LOCAL))
    monkeypatch.setenv("SCOUT_AGENT_RUNTIME", CLAUDE)
    refused = schedule_tick.run_once("briefing").payload
    assert refused["reason"] == "usage_limit"
    assert refused["error"].startswith("a Claude usage limit is holding Scout's runs until ")
    monkeypatch.setenv("SCOUT_AGENT_RUNTIME", LOCAL)
    assert schedule_tick.run_once("briefing").payload["pid_spawned"] == 4242
    _write(tmp_path, _row(4, "codex", LIMIT), _row(1))
    monkeypatch.setenv("SCOUT_AGENT_RUNTIME", "codex")
    held = schedule_tick.run_once("briefing").payload["error"]
    assert held.startswith("a usage limit on Codex CLI is holding Scout's runs until ")
