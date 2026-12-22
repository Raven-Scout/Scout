"""The doctor flags a Lab migration grouping that can never finish (Lab plan 4 review, nit 1)."""

from __future__ import annotations

import datetime as dt
import json
from pathlib import Path

from scout.scripts.bootstrap_doctor import _check_lab_migration

NOW = dt.datetime(2026, 12, 10, 9, 0, tzinfo=dt.UTC)
WITH_SECTION = "# Research\n\n## Lab migration check (before Step 1a)\n\nRun it.\n"


def _marker(vault: Path, state: str = "grouping-pending", started: str = "2026-12-09T09:00") -> None:
    (vault / ".scout-state").mkdir(parents=True, exist_ok=True)
    data = {
        "state": state,
        "started": started,
        "finished": None if state == "grouping-pending" else started,
        "proposals": [],
        "queue_items": [],
    }
    (vault / ".scout-state" / "lab-migration.json").write_text(json.dumps(data), encoding="utf-8")


def test_silent_without_a_marker_or_when_done(tmp_path: Path) -> None:
    assert _check_lab_migration(vault=tmp_path, now=NOW) == []
    _marker(tmp_path, "done", "2026-11-01T09:00")
    (tmp_path / "RESEARCH.md").write_text("# Research\n", encoding="utf-8")
    assert _check_lab_migration(vault=tmp_path, now=NOW) == []


def test_silent_for_a_recent_pending_grouping_with_the_section(tmp_path: Path) -> None:
    _marker(tmp_path, started="2026-12-08T09:00")
    (tmp_path / "RESEARCH.md").write_text(WITH_SECTION, encoding="utf-8")
    assert _check_lab_migration(vault=tmp_path, now=NOW) == []


def test_warns_on_a_corrupt_marker(tmp_path: Path) -> None:
    (tmp_path / ".scout-state").mkdir()
    (tmp_path / ".scout-state" / "lab-migration.json").write_text("{nope", encoding="utf-8")
    (warning,) = _check_lab_migration(vault=tmp_path, now=NOW)
    assert "lab-migration.json is corrupt" in warning
    assert "delete it" in warning


def test_warns_when_the_grouping_has_been_pending_for_more_than_three_days(tmp_path: Path) -> None:
    (tmp_path / "RESEARCH.md").write_text(WITH_SECTION, encoding="utf-8")
    _marker(tmp_path, started="2026-12-07T09:00")  # exactly three days: not yet
    assert _check_lab_migration(vault=tmp_path, now=NOW) == []
    _marker(tmp_path, started="2026-12-06T09:00")
    (warning,) = _check_lab_migration(vault=tmp_path, now=NOW)
    assert "pending for 4 days (since 2026-12-06)" in warning
    assert "scoutctl lab migration finish" in warning
    assert "Lab migration check" in warning


def test_a_pending_grouping_says_when_research_md_lacks_the_section(tmp_path: Path) -> None:
    _marker(tmp_path, started="2026-12-09T09:00")
    (tmp_path / "RESEARCH.md").write_text("# Research\n\n## Step 1a\n", encoding="utf-8")
    (warning,) = _check_lab_migration(vault=tmp_path, now=NOW)
    assert 'RESEARCH.md has no "Lab migration check" section' in warning
    assert "since 2026-12-09" in warning
    assert "scoutctl lab migration finish" in warning


def test_a_pending_grouping_warns_at_once_when_research_md_is_missing(tmp_path: Path) -> None:
    _marker(tmp_path, started="2026-12-09T09:00")
    (warning,) = _check_lab_migration(vault=tmp_path, now=NOW)
    assert "RESEARCH.md is missing" in warning
    assert "since 2026-12-09" in warning
    assert "scoutctl lab migration finish" in warning
    _marker(tmp_path, "done")
    assert _check_lab_migration(vault=tmp_path, now=NOW) == []
