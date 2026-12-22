"""The session context's #931 part 2 digests: open mistake-audit patterns, surface-rule triggers and the
day counts, computed for today in the vault's timezone."""

from __future__ import annotations

import datetime as dt
import json
from pathlib import Path
from zoneinfo import ZoneInfo

import pytest

from scout.action_items.day_counts import day_counts
from scout.scripts import pre_session_data as psd

DAILY = """\
# Action Items — Saturday, Dec 12, 2026

## 🔴 Urgent
- [ ] [#AAA1] **Ship the fix** — today
  - block: 2026-12-11 10:00-10:45 (event: e1)
- [ ] [#AAA2] **Answer Priya** — by noon
  - block: 2026-12-13 09:00-09:30

## 🟡 To Do
- [ ] [#BBB1] **Draft the plan** — this week
  - estimate: 30m
  - block: 2026-12-10 14:00-14:30
  - actual: 45m (2026-12-10)
- [ ] [#BBB2] **Review the deck** — Friday

## 🟢 Watching
- [ ] [#CCC1] **Waiting on Sam** — since Dec 9

## ✅ Recently Completed
- [x] [#DDD1] **Closed thing** — done
  - block: 2026-12-12 11:00-11:30
"""

BACKLOG = """\
# Backlog

## 🟡 To Do (soon)
- [ ] [#EEE1] **Later** — next month
- [ ] [#EEE2] **Later too** — next month

## 🅿️ Parked
- [x] [#EEE3] **Closed in the backlog** — done
"""


def _vault(tmp_path: Path) -> Path:
    vault = tmp_path / "vault"
    (vault / "action-items").mkdir(parents=True)
    (vault / "knowledge-base").mkdir()
    return vault


# ----- day counts -----------------------------------------------------------------------------------


def test_day_counts_from_the_newest_daily_file_and_the_backlog(tmp_path: Path) -> None:
    vault = _vault(tmp_path)
    (vault / "action-items" / "action-items-2026-12-12.md").write_text(DAILY, encoding="utf-8")
    (vault / "action-items" / "action-items-2026-12-01.md").write_text("- [ ] [#OLD1] **Old** — x\n")
    (vault / "action-items" / "backlog.md").write_text(BACKLOG, encoding="utf-8")
    assert day_counts(vault, dt.date(2026, 12, 13)) == {
        "source": "2026-12-12",
        "open": 5,
        "open_by_priority": {"🔴": 2, "🟡": 2, "🟢": 1, "other": 0},
        "backlog_open": 2,
        "open_todos": 4,
        # #AAA1's block ended before today with no actual; #DDD1 is done but still needs its actual.
        "blocks_to_log": 2,
        "scheduled_today": 1,
    }


def test_day_counts_reads_todays_file_once_it_exists(tmp_path: Path) -> None:
    vault = _vault(tmp_path)
    (vault / "action-items" / "action-items-2026-12-12.md").write_text(DAILY, encoding="utf-8")
    (vault / "action-items" / "action-items-2026-12-13.md").write_text("## 🔴 Urgent\n- [ ] [#ZZZ1] **One** — x\n")
    counts = day_counts(vault, dt.date(2026, 12, 13))
    assert counts["source"] == "2026-12-13" and counts["open"] == 1 and counts["blocks_to_log"] == 0


def test_day_counts_never_reads_a_future_file(tmp_path: Path) -> None:
    vault = _vault(tmp_path)
    (vault / "action-items" / "action-items-2026-12-14.md").write_text(DAILY, encoding="utf-8")
    assert day_counts(vault, dt.date(2026, 12, 13)) == {"source": "", "backlog_open": 0}


def test_day_counts_reads_an_archived_file(tmp_path: Path) -> None:
    vault = _vault(tmp_path)
    (vault / "action-items" / "archive").mkdir()
    (vault / "action-items" / "archive" / "action-items-2026-12-12.md").write_text(DAILY, encoding="utf-8")
    assert day_counts(vault, dt.date(2026, 12, 13))["source"] == "2026-12-12"


def test_an_unmarked_row_counts_as_other(tmp_path: Path) -> None:
    vault = _vault(tmp_path)
    (vault / "action-items" / "action-items-2026-12-13.md").write_text(
        "## 📥 Inbox\n- [ ] [#INB1] **A captured thing** — x\n  - block: not-a-date 10:00-10:30\n"
        "\n## 🧹 Loose ends\n- a plain bullet, not a task\n",
        encoding="utf-8",
    )
    counts = day_counts(vault, dt.date(2026, 12, 13))
    assert counts["open_by_priority"]["other"] == 1 and counts["open_todos"] == 0


# ----- the session context -------------------------------------------------------------------------


@pytest.fixture
def no_network(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(psd, "get_pr_authored", lambda: [])
    monkeypatch.setattr(psd, "get_pr_review_requested", lambda: [])
    monkeypatch.setattr(psd, "get_git_recent", lambda *a, **k: [])
    monkeypatch.delenv("SCOUT_READER", raising=False)


def _audit(vault: Path) -> None:
    (vault / "knowledge-base" / "scout-mistake-audit.md").write_text(
        "## Pattern #4: Missed reply\n- Status: Open\n- Fix needed: connect the mail account\n- seen 2026-12-12\n",
        encoding="utf-8",
    )


def _task(vault: Path, deadline: str) -> None:
    folder = vault / "knowledge-base" / "personal"
    folder.mkdir(parents=True, exist_ok=True)
    (folder / "task-renew.md").write_text(
        "---\nname: Renew the permit\ntype: task\nstatus: open\ndomain: personal\n"
        f"deadline: {deadline}\nsurface_rule:\n  default: do_not_surface\n"
        "  always_visible_if:\n    - final week before the deadline\n---\n# Renew the permit\n",
        encoding="utf-8",
    )


@pytest.mark.usefixtures("no_network")
def test_gather_writes_the_three_digests(tmp_path: Path) -> None:
    vault = _vault(tmp_path)
    _audit(vault)
    _task(vault, "2026-12-20")
    (vault / "action-items" / "action-items-2026-12-12.md").write_text(DAILY, encoding="utf-8")
    now = dt.datetime(2026, 12, 13, 8, 0, tzinfo=ZoneInfo("America/New_York"))
    ctx = psd.gather("morning-briefing", scout_dir=vault, tz_name="America/New_York", now=now)
    assert ctx.open_audit_patterns is not None
    assert [p["number"] for p in ctx.open_audit_patterns["patterns"]] == [4]
    assert ctx.open_audit_patterns["patterns"][0]["days_open"] == 1
    assert ctx.surface_triggers["date"] == "2026-12-13"
    assert [r["name"] for r in ctx.surface_triggers["live"]] == ["Renew the permit"]
    assert ctx.surface_triggers["live"][0]["surface"] == "🔴"
    assert ctx.day_counts is not None and ctx.day_counts["source"] == "2026-12-12"
    out = tmp_path / "session-context.json"
    psd.write_context(ctx, out)
    data = json.loads(out.read_text(encoding="utf-8"))
    keys = list(data)
    # Near the top, so a plain Read reaches them before the long fields.
    assert keys.index("open_audit_patterns") < keys.index("kb_file_dates")
    assert data["day_counts"]["open"] == 5


@pytest.mark.usefixtures("no_network")
@pytest.mark.parametrize(
    ("utc", "zone", "today"),
    [
        # 23:30 on the 13th in Los Angeles is already the 14th in UTC: the vault's day wins.
        (dt.datetime(2026, 12, 14, 7, 30, tzinfo=dt.UTC), "America/Los_Angeles", "2026-12-13"),
        # 01:00 on the 14th in Auckland is still the 13th in UTC.
        (dt.datetime(2026, 12, 13, 12, 0, tzinfo=dt.UTC), "Pacific/Auckland", "2026-12-14"),
    ],
)
def test_the_digests_use_the_vaults_day(tmp_path: Path, utc: dt.datetime, zone: str, today: str) -> None:
    vault = _vault(tmp_path)
    _task(vault, "2026-12-20")
    ctx = psd.gather("morning-briefing", scout_dir=vault, tz_name=zone, now=utc)
    assert ctx.surface_triggers["date"] == today
    assert (
        ctx.surface_triggers["live"][0]["days_to_deadline"]
        == (dt.date(2026, 12, 20) - dt.date.fromisoformat(today)).days
    )


@pytest.mark.usefixtures("no_network")
def test_the_vaults_configured_zone_is_used_without_tz_name(tmp_path: Path) -> None:
    vault = _vault(tmp_path)
    (vault / "scout-config.yaml").write_text("user:\n  timezone: Pacific/Auckland\n", encoding="utf-8")
    _task(vault, "2026-12-20")
    ctx = psd.gather("morning-briefing", scout_dir=vault, now=dt.datetime(2026, 12, 13, 12, 0, tzinfo=dt.UTC))
    assert ctx.surface_triggers["date"] == "2026-12-14"


@pytest.mark.usefixtures("no_network")
def test_a_naive_now_is_taken_as_the_vaults_time(tmp_path: Path) -> None:
    vault = _vault(tmp_path)
    ctx = psd.gather("briefing", scout_dir=vault, tz_name="Pacific/Auckland", now=dt.datetime(2026, 12, 13, 23, 0))
    assert ctx.surface_triggers["date"] == "2026-12-13"


@pytest.mark.usefixtures("no_network")
def test_an_empty_vault_gets_empty_digests(tmp_path: Path) -> None:
    vault = _vault(tmp_path)
    ctx = psd.gather("briefing", scout_dir=vault, now=dt.datetime(2026, 12, 13, 9, 0, tzinfo=dt.UTC))
    assert ctx.open_audit_patterns == {"status": "missing", "total": 0, "truncated": False, "patterns": []}
    assert ctx.surface_triggers["live"] == [] and ctx.surface_triggers["counts"] == {
        "live": 0,
        "judge": 0,
        "muted": 0,
    }
    assert ctx.day_counts == {"source": "", "backlog_open": 0}


@pytest.mark.usefixtures("no_network")
def test_a_reader_that_sees_nothing_gets_no_digests(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    vault = _vault(tmp_path)
    _audit(vault)
    _task(vault, "2026-12-20")
    (vault / "action-items" / "action-items-2026-12-12.md").write_text(DAILY, encoding="utf-8")
    monkeypatch.setenv("SCOUT_READER", "agent:person:priya@example.com")
    ctx = psd.gather("briefing", scout_dir=vault, now=dt.datetime(2026, 12, 13, 9, 0, tzinfo=dt.UTC))
    assert ctx.open_audit_patterns == {} and ctx.day_counts == {}
    assert ctx.surface_triggers["live"] == []


def test_a_failing_digest_is_none_and_never_blocks(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    def boom(*args: object) -> None:
        raise RuntimeError("boom")

    monkeypatch.setattr("scout.action_items.audit_digest.open_patterns", boom)
    monkeypatch.setattr("scout.action_items.day_counts.day_counts", boom)
    monkeypatch.setattr("scout.action_items.surface_rules.surface_triggers", boom)
    assert psd.get_open_audit_patterns(tmp_path, dt.date(2026, 12, 13)) is None
    assert psd.get_day_counts(tmp_path, dt.date(2026, 12, 13)) is None
    assert psd.get_surface_triggers([], dt.date(2026, 12, 13)) == {}
