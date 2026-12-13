"""Bounded logs (#939): the ``logs.max_mb`` setting, the tracker's capped append, session-tokens.jsonl's cut, and
the doctor's check on the size of every JSONL log under ``.scout-logs`` and ``.scout-state``."""

from __future__ import annotations

import io
import json
import os
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest

from scout import doctor_items, jsonl_log, log_retention
from scout import health_groups as hg
from scout.hooks import session_tokens
from scout.scripts import schedule_tick

MB = 1024 * 1024


def _config(vault: Path, text: str) -> None:
    vault.mkdir(parents=True, exist_ok=True)
    (vault / "scout-config.yaml").write_text(text, encoding="utf-8")


def _sized(path: Path, size: int) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("wb") as f:
        f.truncate(size)
    return path


# ----- the setting ------------------------------------------------------------------------------------------------


def test_the_default_cap_with_no_config(tmp_path: Path) -> None:
    assert log_retention.max_bytes(tmp_path) == log_retention.DEFAULT_MB * MB


@pytest.mark.parametrize(
    ("text", "mb"),
    [
        ("logs:\n  max_mb: 32\n", 32),
        ("logs:\n  max_mb: '8'  # quoted\n", 8),
        ("logs:\n  max_mb: 0\n", log_retention.DEFAULT_MB),  # out of range
        ("logs:\n  max_mb: 5000\n", log_retention.DEFAULT_MB),
        ("logs:\n  max_mb: lots\n", log_retention.DEFAULT_MB),
        ("max_mb: 32\n", log_retention.DEFAULT_MB),  # not under logs:
        ("other:\n  max_mb: 32\n", log_retention.DEFAULT_MB),
    ],
)
def test_logs_max_mb(tmp_path: Path, text: str, mb: int) -> None:
    _config(tmp_path, text)
    assert log_retention.max_bytes(tmp_path) == mb * MB


def test_a_config_that_isnt_a_file_gives_the_default(tmp_path: Path) -> None:
    os.mkfifo(tmp_path / "scout-config.yaml")  # never waited on
    assert log_retention.max_bytes(tmp_path) == log_retention.DEFAULT_MB * MB


def test_the_tracker_append_moves_the_file_aside_at_the_cap(tmp_path: Path) -> None:
    _config(tmp_path, "logs:\n  max_mb: 1\n")
    tracker = _sized(tmp_path / ".scout-logs" / "usage-tracker.jsonl", MB)
    log_retention.append_tracker(tmp_path, {"ts": "2026-12-01T00:00:00Z", "type": "briefing"})
    assert jsonl_log.rotated(tracker).stat().st_size == MB
    assert [json.loads(line)["type"] for line in tracker.read_text().splitlines()] == ["briefing"]


# ----- session-tokens.jsonl -----------------------------------------------------------------------------------------


def _row(session: str, mode: str, minute: int, pad: int = 0) -> bytes:
    ts = (datetime(2026, 11, 1, tzinfo=UTC) + timedelta(minutes=minute)).strftime("%Y-%m-%dT%H:%M:%SZ")
    row = {"ts": ts, "session_id": session, "scout_mode": mode, "num_turns": 1, "pad": "x" * pad}
    return json.dumps(row, separators=(",", ":")).encode() + b"\n"


def test_the_cut_drops_the_oldest_sessions_and_keeps_each_modes_newest() -> None:
    data = (
        _row("old-research", "research", 0, 200)
        + b"not a row\n"
        + b"".join(_row(f"m-{i}", "manual", 10 + i, 200) for i in range(20))
        + _row("new-briefing", "briefing", 100, 200)
    )
    record = json.loads(_row("me", "manual", 200, 200))
    content, written = session_tokens._merged_rows(data, record, 2000)
    rows = [json.loads(line) for line in content.splitlines()]
    ids = [r["session_id"] for r in rows]
    assert written == record
    assert ids[-1] == "me"  # this Stop's row
    assert "old-research" in ids and "new-briefing" in ids  # the newest row of each mode, however old
    assert "m-0" not in ids and "m-19" in ids  # the manual sessions that stopped longest ago go first
    assert b"not a row" not in content
    assert len(content) <= 2000 + 400  # within the cap, but for the rows that always stay


def test_under_the_cap_nothing_is_cut() -> None:
    data = _row("a", "manual", 0) + b"not a row\n" + _row("b", "manual", 1)
    record = json.loads(_row("c", "manual", 2))
    assert session_tokens._merged_rows(data, record, 10 * MB)[0] == session_tokens._merged_rows(data, record)[0]


def test_a_stop_cuts_a_file_past_the_cap(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """End to end: a 1 MB cap, a file past it, one Stop. The schedule's last-fire index is the same after."""
    vault = tmp_path / "vault"
    _config(vault, "logs:\n  max_mb: 1\n")
    tracker = vault / ".scout-logs" / "session-tokens.jsonl"
    tracker.parent.mkdir(parents=True)
    tracker.write_bytes(
        _row("first-dreaming", "dreaming", 0, 300) + b"".join(_row(f"s-{i}", "manual", 1 + i, 300) for i in range(4000))
    )
    assert tracker.stat().st_size > MB
    index_before = schedule_tick._read_last_fire_index(vault / ".scout-logs" / "usage-tracker.jsonl")
    monkeypatch.setenv("SCOUT_MODE", "manual")
    monkeypatch.setenv("SESSION_TOKENS_TRACKER", str(tracker))
    monkeypatch.setattr(session_tokens, "_POLL_ATTEMPTS", 1)
    monkeypatch.setattr(session_tokens, "_POLL_INTERVAL_S", 0.0)
    transcript = tmp_path / "t.jsonl"
    transcript.write_text("", encoding="utf-8")

    body = {"session_id": "me", "transcript_path": str(transcript), "cwd": "/work"}
    session_tokens.run(stdin=io.StringIO(json.dumps(body)))

    assert tracker.stat().st_size <= MB
    ids = [json.loads(line)["session_id"] for line in tracker.read_text().splitlines()]
    assert ids[0] == "first-dreaming" and ids[-1] == "me" and "s-0" not in ids and "s-3999" in ids
    index_after = schedule_tick._read_last_fire_index(vault / ".scout-logs" / "usage-tracker.jsonl")
    others = {k: v for k, v in index_before.items() if k != "manual"}
    assert others and {k: v for k, v in index_after.items() if k != "manual"} == others


# ----- the doctor -------------------------------------------------------------------------------------------------


def test_no_warning_for_logs_under_the_threshold(tmp_path: Path) -> None:
    _sized(tmp_path / ".scout-logs" / "usage-tracker.jsonl", 2 * MB)
    _sized(tmp_path / ".scout-logs" / "run.log", 100 * MB)  # not a JSONL log
    _sized(tmp_path / ".scout-logs" / "connector-calls-2026-12-01.jsonl", 40 * MB)  # under its own daily cap
    assert log_retention.doctor_warnings(tmp_path) == []


def test_a_warning_per_log_past_the_threshold(tmp_path: Path) -> None:
    logs = tmp_path / ".scout-logs"
    _sized(logs / "usage-tracker.jsonl", 20 * MB)
    _sized(logs / "usage-tracker.1.jsonl", 40 * MB)
    _sized(logs / "session-tokens.jsonl", 17 * MB)
    _sized(tmp_path / ".scout-state" / "deep" / "ledger.jsonl", 70 * MB)
    _sized(logs / "connector-calls-2026-12-01.jsonl", 70 * MB)
    outside = _sized(tmp_path / "outside.jsonl", 100 * MB)
    (logs / "linked.jsonl").symlink_to(outside)  # a link is not counted

    found = log_retention.doctor_warnings(tmp_path)

    assert found == [
        ".scout-logs/connector-calls-2026-12-01.jsonl is past 64.0 MB, the log size threshold: nothing caps this log "
        "yet: report it, with `ls -l` of the folder",
        ".scout-logs/session-tokens.jsonl is past 16.0 MB, the log size threshold: the next session's Stop cuts it "
        "back to logs.max_mb (now 4.0 MB)",
        ".scout-logs/usage-tracker.1.jsonl is past 32.0 MB, the log size threshold: it is the older copy a capped "
        "log moved aside, and it goes at the next move; until then nothing reads more of it than recent rows, and "
        "deleting it loses only old rows",
        ".scout-logs/usage-tracker.jsonl is past 16.0 MB, the log size threshold: it moves aside to "
        "usage-tracker.1.jsonl at its next row, and a new one starts",
        ".scout-state/deep/ledger.jsonl is past 64.0 MB, the log size threshold: nothing caps this log yet: report "
        "it, with `ls -l` of the folder",
    ]
    for line in found:
        check, group, _action = doctor_items.classify_line(line, doctor_items.WARNING)
        assert (check, group) == ("logs.size", hg.FIX)


def test_the_threshold_follows_a_larger_cap(tmp_path: Path) -> None:
    _config(tmp_path, "logs:\n  max_mb: 32\n")
    _sized(tmp_path / ".scout-logs" / "usage-tracker.jsonl", 40 * MB)
    assert log_retention.doctor_warnings(tmp_path) == []


def test_a_file_that_vanishes_mid_walk_is_skipped(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    _sized(tmp_path / ".scout-logs" / "usage-tracker.jsonl", 20 * MB)
    real = Path.lstat

    def gone(self: Path) -> os.stat_result:
        if self.name == "usage-tracker.jsonl":
            raise FileNotFoundError(self)
        return real(self)

    monkeypatch.setattr(Path, "lstat", gone)
    assert log_retention.doctor_warnings(tmp_path) == []


def test_the_doctor_runs_the_check_and_survives_it_crashing(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    from scout.scripts.bootstrap_doctor import run_doctor
    from tests.unit.test_bootstrap_doctor_jobs import _populate_minimal_vault

    _populate_minimal_vault(tmp_path)
    _sized(tmp_path / ".scout-logs" / "usage-tracker.jsonl", 20 * MB)
    report = run_doctor(vault=tmp_path, check_jobs=False)
    assert any(w.startswith(".scout-logs/usage-tracker.jsonl is past 16.0 MB") for w in report.warnings)

    def broken(vault: Path) -> list[str]:
        raise RuntimeError("boom")

    monkeypatch.setattr(log_retention, "doctor_warnings", broken)
    report = run_doctor(vault=tmp_path, check_jobs=False)
    assert "could not check the size of Scout's logs: boom" in report.notes
