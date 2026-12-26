"""``scoutctl runs --json`` is a contract with the macOS app's Health panel.

``tests/fixtures/contract/run-ledger.json`` is the only copy; the app's tests read it from their bundle
(#944). Set ``SCOUT_REGEN_CONTRACT=1`` to rewrite it from the deterministic vault below — never edit
it by hand. The vault holds one row per outcome family the app must name: a clean run, a timeout, a
usage limit with its reset, an integrity restore, and every skip (privacy checks, write protection,
agent runtime, writer lease, lock, budget, redundant) plus a run queued after losing its lock wait. One lock skip
started in the same minute as the run it was skipped for, so it logs to the seconds+PID name
(``<runner>-YYYY-MM-DD_HH-MM-SS-PID.log``) and its row never shares a log with that run's.
"""

from __future__ import annotations

import json
import os
from datetime import UTC, datetime, timedelta
from pathlib import Path

from scout import health, run_ledger
from scout.health import SKIP_OUTCOMES

NOW = datetime(2026, 11, 16, 12, 0, tzinfo=UTC)
# Read at import: tests/conftest.py scrubs SCOUT_* from the environment before each test runs.
REGEN = os.environ.get("SCOUT_REGEN_CONTRACT") == "1"
CANONICAL = Path(__file__).resolve().parents[1] / "fixtures" / "contract" / "run-ledger.json"
SCHEDULE = """\
schema_version: 1
slots:
  morning-briefing:
    type: briefing
    runner: run-scout.sh
    fires_at_local: "08:00"
    weekdays: [Mon, Tue, Wed, Thu, Fri, Sat, Sun]
    missed_window_hours: 4
    on_miss: fire
    cooldown_minutes: 0
  evening-consolidation:
    type: consolidation
    runner: run-scout.sh
    fires_at_local: "18:00"
    weekdays: [Mon, Tue, Wed, Thu, Fri, Sat, Sun]
    missed_window_hours: 4
    on_miss: fire
    cooldown_minutes: 0
  weekly-research:
    type: research
    runner: run-research.sh
    fires_at_local: "14:00"
    weekdays: [Sun]
    missed_window_hours: 4
    on_miss: skip
    cooldown_minutes: 0
"""
PROTECTED = {"sandbox": "enforced", "integrity": "clean", "agent_runtime": "claude-code", "trigger": "schedule"}

# (hours before NOW it finished, minutes it took, slot, runner, row fields). Oldest first, as the ledger is.
RUNS: list[tuple[float, int, str, str, dict]] = [
    # Its first attempt crashed after two commits; the retry wrapper resumed it from them, once (#937).
    (
        75,
        6,
        "morning-briefing",
        "scout",
        {"outcome": "ok", "model": "sonnet", **PROTECTED, "resumed": True, "resume_commits": 2},
    ),
    (
        70.5,
        90,
        "weekly-research",
        "research",
        {"outcome": "failed", "exit_code": 124, "failure_class": "timeout", "model": "opus", **PROTECTED},
    ),
    # Started 30 s into the minute the next row's run started in, while it held the lock.
    (66 + 2.5 / 60, 0, "evening-consolidation", "scout", {"outcome": "skipped_lock", "log_pid": 48213}),
    # On Antigravity, which keeps an events file: Scout's gate denied three of its tool calls (plan 2F.1). It is
    # the slot's newest run that names a runtime, so health shows agent_runtime.denied_calls.
    (
        66,
        3,
        "evening-consolidation",
        "scout",
        {
            "outcome": "ok",
            "model": "gemini-4-neon-medium",
            **PROTECTED,
            "agent_runtime": "antigravity",
            "denied_actions": 3,
        },
    ),
    (
        51,
        4,
        "morning-briefing",
        "scout",
        {"outcome": "ok", "model": "sonnet", **PROTECTED, "integrity": "restored", "newest_commit": "3f9c2a1"},
    ),
    # Another Claude Code process was refreshing the shared sign-in: the run died in seconds.
    (
        45,
        0,
        "morning-briefing",
        "scout",
        {"outcome": "failed", "exit_code": 1, "failure_class": "auth_race", **PROTECTED},
    ),
    (42, 0, "evening-consolidation", "scout", {"outcome": "skipped_lock"}),
    (
        27,
        2,
        "morning-briefing",
        "scout",
        {"outcome": "failed", "exit_code": 1, "failure_class": "rate_limited", "resets_hours": 30, **PROTECTED},
    ),
    (18, 0, "evening-consolidation", "scout", {"outcome": "skipped_budget", "skip_reason": "cost_cap"}),
    (9, 0, "evening-consolidation", "scout", {"outcome": "skipped_redundant"}),
    (8, 0, "evening-consolidation", "scout", {"outcome": "skipped_lease", "failure_class": "lease_held"}),
    # Failed today, and its schedule hasn't finished a run since; a later briefing did (runs.failed_today, R1).
    (
        7,
        2,
        "weekly-research",
        "research",
        {
            "outcome": "failed",
            "exit_code": 1,
            "failure_class": "network",
            "model": "opus",
            # Signed in with the stored token: none of the claude.ai connectors (spec 2026-12-08 §7).
            "sign_in": "token",
            "claude_ai_tools": 0,
            "claude_ai_servers": 0,
            **PROTECTED,
        },
    ),
    (6, 0, "evening-consolidation", "scout", {"outcome": "skipped_runtime"}),
    # Lost its wait for the session lock and went into the run queue (#936); the tick starts it later.
    (5.5, 0, "evening-consolidation", "scout", {"outcome": "queued"}),
    (5, 0, "evening-consolidation", "scout", {"outcome": "skipped_sandbox", "sandbox": "failed"}),
    (
        4,
        5,
        "morning-briefing",
        "scout",
        {
            "outcome": "ok",
            "model": "sonnet",
            **PROTECTED,
            "sandbox": "off",
            "sandbox_source": "switch",
            "sign_in": "login",
            "claude_ai_tools": 335,
            "claude_ai_servers": 2,
            # Which brain file it was given, and the plugin version (#930).
            "brain_sha256": "5f" * 32,
            "brain_bytes": 189996,
            "plugin_version": "0.19.0",
        },
    ),
    (3.5, 0, "morning-briefing", "scout", {"outcome": "skipped_gates", "failure_class": "gates_unsafe_endpoint"}),
]


def _build_vault(root: Path) -> Path:
    v = root / "Scout"
    state, logs = v / ".scout-state", v / ".scout-logs"
    state.mkdir(parents=True)
    logs.mkdir()
    (state / "schedule.yaml").write_text(SCHEDULE, encoding="utf-8")
    # The vault's day is UTC's, so "today" (runs.failed_today) is the same on every host.
    (v / "scout-config.yaml").write_text("user:\n  timezone: UTC\n", encoding="utf-8")
    old = (NOW - timedelta(days=60)).timestamp()
    os.utime(state / "schedule.yaml", (old, old))
    rows, fires = [], {}
    for hours_ago, minutes, slot, runner, fields in RUNS:
        fields = dict(fields)
        finished = NOW - timedelta(hours=hours_ago)
        started = finished - timedelta(minutes=minutes)
        outcome = fields.pop("outcome")
        resets = fields.pop("resets_hours", None)
        pid = fields.pop("log_pid", None)
        log = (
            f"{runner}-{started.strftime('%Y-%m-%d_%H-%M-%S')}-{pid}.log"
            if pid
            else f"{runner}-{started.strftime('%Y-%m-%d_%H-%M')}.log"
        )
        row = {
            "slot": slot,
            "mode": runner if runner != "scout" else "scout",
            "runner": runner,
            "started_at": int(started.timestamp()),
            "finished_at": int(finished.timestamp()),
            "duration_s": minutes * 60,
            "exit_code": fields.pop("exit_code", 0),
            "failure_class": fields.pop("failure_class", "ok"),
            "outcome": outcome,
            "log": log,
            "commits_in_window": 1 if outcome == "ok" else 0,
            "newest_commit": fields.pop("newest_commit", "a1b2c3d" if outcome == "ok" else None),
            **fields,
        }
        if outcome not in SKIP_OUTCOMES:
            row["awake_s"] = minutes * 60
        if resets is not None:
            row["resets_at"] = int((NOW + timedelta(hours=resets - hours_ago)).timestamp())
        rows.append(row)
        (logs / log).write_text("=== Scout run starting ===\n", encoding="utf-8")
        fires[slot] = finished.isoformat().replace("+00:00", "Z")
    (logs / "run-outcomes.jsonl").write_text("\n".join(json.dumps(r) for r in rows) + "\n", encoding="utf-8")
    (state / "last-fire.json").write_text(json.dumps({"schema_version": 1, "last_fire": fires}), encoding="utf-8")
    tick = {"id": "x", "ts": "2026-11-16T11:55:00Z", "kind": "schedule.tick.completed", "source": "t", "payload": {}}
    (logs / "schedule-events-2026-11-16.jsonl").write_text(json.dumps(tick) + "\n", encoding="utf-8")
    return v


def _render(tmp_path: Path, monkeypatch) -> str:
    monkeypatch.setattr(health, "vault_birth", lambda _v: NOW - timedelta(days=60))
    monkeypatch.setattr(health, "tick_job_installed", lambda home=None: True)
    monkeypatch.setattr(health, "recent_commits", lambda *a, **k: [])
    v = _build_vault(tmp_path)
    doc = run_ledger.ledger_report(v, now=NOW, home=tmp_path / "home")
    text = json.dumps(doc, indent=2, sort_keys=True) + "\n"
    return text.replace(str(v), "/Users/alex/Scout").replace(str(tmp_path), "/Users/alex")


def test_run_ledger_matches_the_shared_fixture(tmp_path, monkeypatch):
    text = _render(tmp_path, monkeypatch)
    if REGEN:
        CANONICAL.write_text(text, encoding="utf-8")
    assert CANONICAL.read_text(encoding="utf-8") == text, "regenerate it with SCOUT_REGEN_CONTRACT=1 (never by hand)"


def test_the_fixture_covers_every_outcome_the_app_names(tmp_path, monkeypatch):
    doc = json.loads(_render(tmp_path, monkeypatch))
    assert doc["schema_version"] == 1
    runs = doc["runs"]
    assert {r["outcome"] for r in runs} == {"ok", "failed"} | SKIP_OUTCOMES
    assert {r["failure_class"] for r in runs if r["outcome"] == "failed"} == {
        "timeout",
        "rate_limited",
        "auth_race",
        "network",
    }
    assert {r["sandbox"] for r in runs} >= {"enforced", "off", "failed", None}
    assert {r["integrity"] for r in runs} >= {"clean", "restored", None}
    assert any(r["resets_at"] for r in runs) and any(r["awake_s"] for r in runs)
    # How each run signed in and how many claude.ai connector tools it got; null for older runners.
    signed = {(r["sign_in"], r["claude_ai_tools"], r["claude_ai_servers"]) for r in runs}
    assert signed == {("login", 335, 2), ("token", 0, 0), (None, None, None)}
    assert all(r["sign_in_reason"] is None for r in runs)
    # Only the budget skip says why, and it is the owner's own cap: the app offers to raise the budget for it (#291).
    assert {(r["outcome"], r["skip_reason"]) for r in runs if r["skip_reason"]} == {("skipped_budget", "cost_cap")}
    # Which brain each run was given; null for a skip and for older runners.
    stamps = {(r["brain_sha256"], r["brain_bytes"], r["plugin_version"]) for r in runs}
    assert stamps == {("5f" * 32, 189996, "0.19.0"), (None, None, None)}
    finished = [r["finished_at"] for r in runs]
    assert finished == sorted(finished, reverse=True)
    # Two runs started in one minute, each with its own log.
    logs = [r["log"] for r in runs]
    assert len(set(logs)) == len(logs)
    assert {"scout-2026-11-13_17-57.log", "scout-2026-11-13_17-57-30-48213.log"} <= set(logs)


def test_the_fixture_carries_findings_with_fixes(tmp_path, monkeypatch):
    rh = json.loads(_render(tmp_path, monkeypatch))["health"]
    ids = {f["id"] for f in rh["findings"]}
    assert rh["severity"] == "red"
    # The integrity restore and the privacy-check skip are both on the panel, each with a fix.
    assert any(i.startswith("run.integrity") for i in ids), ids
    assert any(i.startswith("gates.") for i in ids), ids
    # Today's failed research run stays on the panel after the later briefing finished (R1).
    today = next(f for f in rh["findings"] if f["id"] == "runs.failed_today")
    assert today["group"] == "fyi" and today["summary"].startswith("weekly-research (at 05:00, network)")
    assert all(f["fix"] for f in rh["findings"] if f["severity"] != "note")
    assert all({"detail", "log", "until"} <= set(f) for f in rh["findings"])


def test_the_fixture_carries_an_agy_run_with_denied_calls(tmp_path, monkeypatch):
    doc = json.loads(_render(tmp_path, monkeypatch))
    (agy,) = [r for r in doc["runs"] if r["agent_runtime"] == "antigravity"]
    assert agy["denied_actions"] == 3
    # Every other run is Claude Code's or a skip: null, never 0.
    assert all(r["denied_actions"] is None for r in doc["runs"] if r is not agy)
    denied = next(f for f in doc["health"]["findings"] if f["id"] == "agent_runtime.denied_calls")
    assert denied["group"] == "guarded" and "3 tool calls denied" in denied["summary"]
    assert denied["log"] == f".scout-logs/{agy['log']}"


def test_the_fixture_carries_a_resumed_run(tmp_path, monkeypatch):
    doc = json.loads(_render(tmp_path, monkeypatch))
    (resumed,) = [r for r in doc["runs"] if r["resumed"]]
    assert resumed["resume_commits"] == 2 and resumed["outcome"] == "ok"
    # Every other run was not resumed: false and null, never a count.
    assert all(r["resume_commits"] is None for r in doc["runs"] if r is not resumed)


def test_no_machine_or_vault_content_leaks(tmp_path, monkeypatch):
    text = _render(tmp_path, monkeypatch)
    assert "pytest" not in text and str(Path.home()) not in text
    doc = json.loads(text)
    assert "/Users/" not in text, "finding logs are vault-relative, never absolute"
    for run in doc["runs"]:
        assert run["log"] is None or "/" not in run["log"]
    finding_logs = [f["log"] for f in doc["health"]["findings"] if f["log"]]
    assert finding_logs and all(log.startswith(".scout-logs/") for log in finding_logs)
