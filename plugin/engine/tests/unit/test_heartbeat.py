"""Unit tests for scout.scripts.heartbeat.

Closes #79: heartbeat now does one tracker walk instead of three, and folds
all gates into a pure decide() function for testability.
"""

from __future__ import annotations

import json
import os
import shutil
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest

from scout.lab import migration, ops, paths, summary
from scout.scripts.heartbeat import (
    DEFAULT_OFF_PEAK_END,
    DEFAULT_OFF_PEAK_START,
    HeartbeatConfig,
    TrackerStats,
    decide,
    in_off_peak,
    load_config,
    read_tracker_stats,
    research_wanted,
)
from scout.typed_config import int_default
from tests.unit.lab_vouch_helpers import vouch_owner_comments

# ----- helpers ------------------------------------------------------------


def _now() -> datetime:
    return datetime(2026, 5, 28, 14, 0, tzinfo=UTC)


def _row(ts: datetime, **fields: object) -> str:
    return json.dumps({"ts": ts.isoformat().replace("+00:00", "Z"), **fields}) + "\n"


def _executable_runner(tmp_path: Path, name: str) -> Path:
    runner = tmp_path / name
    runner.write_text("#!/bin/sh\nexit 0\n")
    runner.chmod(0o755)
    return runner


# ----- config -------------------------------------------------------------


def test_load_config_returns_defaults_when_file_missing(tmp_path: Path) -> None:
    cfg = load_config(tmp_path / "nope.yaml")
    assert cfg.off_peak_start == DEFAULT_OFF_PEAK_START
    assert cfg.off_peak_end == DEFAULT_OFF_PEAK_END


def test_load_config_overrides_off_peak_window(tmp_path: Path) -> None:
    path = tmp_path / "config.yaml"
    path.write_text("off_peak_start: 22\noff_peak_end: 8\n")
    cfg = load_config(path)
    assert cfg.off_peak_start == 22
    assert cfg.off_peak_end == 8


def test_load_config_ignores_malformed_values(tmp_path: Path) -> None:
    path = tmp_path / "config.yaml"
    path.write_text("off_peak_start: not-a-number\n")
    cfg = load_config(path)
    assert cfg.off_peak_start == DEFAULT_OFF_PEAK_START


# ----- tracker stats -----------------------------------------------------


def test_read_tracker_stats_empty_when_missing(tmp_path: Path) -> None:
    stats = read_tracker_stats(tmp_path / "absent.jsonl", now=_now())
    assert stats == TrackerStats.empty()


def test_read_tracker_stats_picks_latest_per_type(tmp_path: Path) -> None:
    tracker = tmp_path / "tracker.jsonl"
    tracker.write_text(
        _row(_now() - timedelta(hours=10), type="dreaming")
        + _row(_now() - timedelta(hours=5), type="dreaming")  # newer
        + _row(_now() - timedelta(hours=30), type="research")
        + _row(_now() - timedelta(minutes=45), type="briefing")  # last-any
    )
    stats = read_tracker_stats(tracker, now=_now())
    assert stats.minutes_since_last_session == 45
    assert stats.hours_since_dreaming == 5
    assert stats.hours_since_research == 30


def test_read_tracker_stats_skips_malformed_rows(tmp_path: Path) -> None:
    tracker = tmp_path / "tracker.jsonl"
    tracker.write_text(
        "not json\n"
        + _row(_now() - timedelta(minutes=10), type="dreaming")
        + '{"ts": "bad-date", "type": "dreaming"}\n'
    )
    stats = read_tracker_stats(tracker, now=_now())
    assert stats.minutes_since_last_session == 10
    assert stats.hours_since_dreaming == 0


def test_read_tracker_stats_walks_file_exactly_once(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    """Regression guard: the previous bash version opened tracker 3x per tick."""
    tracker = tmp_path / "tracker.jsonl"
    tracker.write_text(_row(_now() - timedelta(minutes=5), type="dreaming"))

    open_calls = {"count": 0}
    original_open = os.open

    def counting_open(path, *args, **kwargs):  # type: ignore[no-untyped-def]
        if Path(path) == tracker:
            open_calls["count"] += 1
        return original_open(path, *args, **kwargs)

    monkeypatch.setattr(os, "open", counting_open)
    read_tracker_stats(tracker, now=_now())
    assert open_calls["count"] == 1


# ----- off-peak detection ------------------------------------------------


def test_in_off_peak_default_window() -> None:
    cfg = HeartbeatConfig()  # default 23..6
    assert in_off_peak(23, cfg)
    assert in_off_peak(0, cfg)
    assert in_off_peak(5, cfg)
    assert not in_off_peak(6, cfg)
    assert not in_off_peak(12, cfg)
    assert not in_off_peak(22, cfg)


# ----- research_wanted (lab state) ----------------------------------------

LAB_FIXTURES = Path(__file__).parent.parent / "fixtures" / "lab"


def _proposal(vault: Path, slug: str, *, status: str = "proposed", visibility: str = "normal") -> None:
    """A thread with no comments or experiments, in the given status."""
    ops.propose(vault, slug, f"Thread {slug}", "Does it hold?", ["Why?"], [("a.md", "why")], visibility)
    if status != "proposed":
        front = paths.front_page(vault, slug)
        front.write_text(front.read_text(encoding="utf-8").replace("status: proposed", f"status: {status}", 1))


def _full_proposal_queue(vault: Path) -> None:
    """As many open proposals as the default ``lab.max_open_proposals`` allows."""
    for n in range(int_default("lab.max_open_proposals")):
        _proposal(vault, f"idea-{n}")


def test_research_wanted_without_a_lab_dir(tmp_path: Path) -> None:
    assert research_wanted(tmp_path) is True


def test_research_not_wanted_with_a_full_proposal_queue_and_nothing_else(tmp_path: Path) -> None:
    _full_proposal_queue(tmp_path)
    assert research_wanted(tmp_path) is False


def test_research_wanted_below_the_proposal_limit(tmp_path: Path) -> None:
    for n in range(int_default("lab.max_open_proposals") - 1):
        _proposal(tmp_path, f"idea-{n}")
    assert research_wanted(tmp_path) is True


def test_research_wanted_for_a_normal_active_thread(tmp_path: Path) -> None:
    _proposal(tmp_path, "running", status="active")
    _full_proposal_queue(tmp_path)
    assert research_wanted(tmp_path) is True


def test_research_wanted_for_an_unanswered_comment_in_a_private_paused_thread(tmp_path: Path) -> None:
    _full_proposal_queue(tmp_path)
    shutil.copytree(LAB_FIXTURES / "summary-drift", paths.thread_dir(tmp_path, "summary-drift"))
    front = paths.front_page(tmp_path, "summary-drift")
    text = front.read_text(encoding="utf-8")
    front.write_text(
        text.replace("status: active", "status: paused", 1).replace("visibility: normal", "visibility: private", 1)
    )
    assert research_wanted(tmp_path) is False  # its owner comments were never vouched for: plain text
    vouch_owner_comments(tmp_path, "summary-drift")
    assert research_wanted(tmp_path) is True


def test_a_comment_attributed_to_the_owner_by_hand_does_not_want_research(tmp_path: Path) -> None:
    """A line a run wrote into a front page can't make the heartbeat start another run (review of #831)."""
    _full_proposal_queue(tmp_path)
    shutil.copytree(LAB_FIXTURES / "summary-drift", paths.thread_dir(tmp_path, "summary-drift"))
    front = paths.front_page(tmp_path, "summary-drift")
    front.write_text(front.read_text(encoding="utf-8").replace("status: active", "status: paused", 1))
    assert research_wanted(tmp_path) is False
    ops.comment(tmp_path, "summary-drift", "thread", "alex", "one more pass on Q5, please")
    assert research_wanted(tmp_path) is True


def test_private_active_thread_alone_does_not_want_research(tmp_path: Path) -> None:
    _proposal(tmp_path, "quiet", status="active", visibility="private")
    _full_proposal_queue(tmp_path)
    assert research_wanted(tmp_path) is False


def test_research_wanted_honours_the_configured_proposal_limit(tmp_path: Path) -> None:
    _full_proposal_queue(tmp_path)
    (tmp_path / "scout-config.yaml").write_text("lab:\n  max_open_proposals: 11\n")
    assert research_wanted(tmp_path) is True


def test_research_wanted_uses_the_default_for_a_bad_proposal_limit(tmp_path: Path) -> None:
    _full_proposal_queue(tmp_path)
    (tmp_path / "scout-config.yaml").write_text("lab:\n  max_open_proposals: ten\n")
    assert research_wanted(tmp_path) is False


def test_lab_read_error_allows_research(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    def boom(*_a: object, **_k: object) -> dict:
        raise ValueError("unreadable")

    monkeypatch.setattr(summary, "lab_list", boom)
    assert research_wanted(tmp_path) is True
    assert capsys.readouterr().err == "heartbeat: lab unreadable (ValueError); research allowed\n"


# ----- decide() ----------------------------------------------------------


def _base_decide_args(tmp_path: Path) -> dict:
    return {
        "stats": TrackerStats(
            minutes_since_last_session=300,
            hours_since_dreaming=5,
            hours_since_research=2,
        ),
        "config": HeartbeatConfig(),
        "now_hour": 14,  # mid-afternoon, not off-peak
        "budget_ok": True,
        "session_already_running": False,
        "uncommitted_vault_changes": False,
        "research_wanted": False,
        "research_runner": _executable_runner(tmp_path, "run-research.sh"),
        "dreaming_runner": _executable_runner(tmp_path, "run-dreaming.sh"),
    }


def test_decide_skips_when_session_already_running(tmp_path: Path) -> None:
    args = _base_decide_args(tmp_path)
    args["session_already_running"] = True
    decision = decide(**args)
    assert decision.action == "skip"
    assert decision.reason == "session_already_running"


def test_decide_skips_when_budget_exhausted(tmp_path: Path) -> None:
    args = _base_decide_args(tmp_path)
    args["budget_ok"] = False
    decision = decide(**args)
    assert decision.action == "skip"
    assert decision.reason == "budget_exhausted"


def test_decide_skips_when_under_min_gap(tmp_path: Path) -> None:
    args = _base_decide_args(tmp_path)
    args["stats"] = TrackerStats(
        minutes_since_last_session=60,
        hours_since_dreaming=5,
        hours_since_research=2,
    )
    decision = decide(**args)
    assert decision.action == "skip"
    assert "last_session_60m_ago" in decision.reason


def test_decide_off_peak_conservatism_blocks_recent_session(tmp_path: Path) -> None:
    args = _base_decide_args(tmp_path)
    args["now_hour"] = 2  # off-peak
    args["stats"] = TrackerStats(
        minutes_since_last_session=180,  # under off-peak 240 min gap
        hours_since_dreaming=5,
        hours_since_research=2,
    )
    decision = decide(**args)
    assert decision.action == "skip"
    assert "off_peak_conservatism" in decision.reason


def test_decide_skips_when_no_work_signals(tmp_path: Path) -> None:
    args = _base_decide_args(tmp_path)
    args["stats"] = TrackerStats(
        minutes_since_last_session=300,
        hours_since_dreaming=2,  # under signal threshold
        hours_since_research=2,
    )
    args["uncommitted_vault_changes"] = False
    decision = decide(**args)
    assert decision.action == "skip"
    assert decision.reason == "no_pending_work_signals"


def test_decide_fires_dreaming_when_signals_present(tmp_path: Path) -> None:
    args = _base_decide_args(tmp_path)
    decision = decide(**args)  # hours_since_dreaming=5 >= 4 trigger
    assert decision.action == "launch"
    assert decision.session_type == "dreaming"
    assert decision.runner == args["dreaming_runner"]


def test_decide_picks_research_when_eligible(tmp_path: Path) -> None:
    args = _base_decide_args(tmp_path)
    args["stats"] = TrackerStats(
        minutes_since_last_session=300,
        hours_since_dreaming=5,
        hours_since_research=30,  # >= 24 trigger
    )
    args["research_wanted"] = True
    decision = decide(**args)
    assert decision.action == "launch"
    assert decision.session_type == "research"


def test_decide_skips_when_runners_missing(tmp_path: Path) -> None:
    args = _base_decide_args(tmp_path)
    # Remove both runners.
    args["research_runner"].unlink()
    args["dreaming_runner"].unlink()
    decision = decide(**args)
    assert decision.action == "skip"
    assert decision.reason == "no_runner_executable"


def test_decide_fires_dreaming_on_uncommitted_changes_alone(tmp_path: Path) -> None:
    args = _base_decide_args(tmp_path)
    args["stats"] = TrackerStats(
        minutes_since_last_session=300,
        hours_since_dreaming=1,  # under signal threshold
        hours_since_research=2,
    )
    args["uncommitted_vault_changes"] = True
    decision = decide(**args)
    assert decision.action == "launch"
    assert decision.session_type == "dreaming"


# ----- end-to-end via run() ---------------------------------------------


def test_run_skips_cleanly_with_no_tracker(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """A fresh vault has no tracker, no runners — decide() returns skip and we exit 0."""
    from scout.scripts import heartbeat as hb

    vault = tmp_path / "vault"
    (vault / ".scout-logs").mkdir(parents=True)
    monkeypatch.setenv("SCOUT_DATA_DIR", str(vault))
    # Stub side-effect helpers so the test stays hermetic.
    monkeypatch.setattr(hb, "scout_session_running", lambda *_, **__: False)
    monkeypatch.setattr(hb, "vault_has_uncommitted_changes", lambda *_: False)
    monkeypatch.setattr(hb, "run_budget_check", lambda *_, **__: 0)
    assert hb.run() == 0


def _marker(vault: Path, state: migration.State) -> None:
    migration.write_state(vault, migration.MigrationState(state, "2026-11-29T09:00:00Z", None, [], []))


def test_research_is_wanted_while_the_grouping_is_pending(tmp_path: Path) -> None:
    _full_proposal_queue(tmp_path)
    assert research_wanted(tmp_path) is False
    _marker(tmp_path, "grouping-pending")
    assert research_wanted(tmp_path) is True


def test_a_finished_migration_leaves_the_lab_rules_alone(tmp_path: Path) -> None:
    _full_proposal_queue(tmp_path)
    _marker(tmp_path, "done")
    assert research_wanted(tmp_path) is False


def test_a_corrupt_migration_marker_allows_research(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    _full_proposal_queue(tmp_path)
    marker = tmp_path / migration.MARKER
    marker.parent.mkdir(parents=True, exist_ok=True)
    marker.write_text("{not json", encoding="utf-8")
    assert research_wanted(tmp_path) is True
    assert capsys.readouterr().err == "heartbeat: lab migration marker unreadable (LabError); research allowed\n"
