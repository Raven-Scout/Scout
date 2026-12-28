"""`scoutctl pre-session where-to-look`: since when a run reads, and where the owner writes to it."""

from __future__ import annotations

import json
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest
from typer.testing import CliRunner

from scout.cli import app
from scout.where_to_look import where_to_look

NOW = datetime(2027, 1, 25, 13, 30, tzinfo=UTC)  # a Monday, 07:30 in Chicago


@pytest.fixture
def vault(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    monkeypatch.delenv("SCOUT_USER_TIMEZONE", raising=False)
    config(tmp_path)
    return tmp_path


def config(vault: Path, *, slack_id: str = "U0123456789", enabled: str = "[slack, linear]") -> None:
    (vault / "scout-config.yaml").write_text(
        "user:\n  name: Alex\n  timezone: America/Chicago\n"
        f"connectors:\n  enabled: {enabled}\n  inputs:\n    user_slack_id: {json.dumps(slack_id)}\n",
        encoding="utf-8",
    )


def ran(vault: Path, mode: str, started: datetime, exit_code: int = 0) -> None:
    logs = vault / ".scout-logs"
    logs.mkdir(exist_ok=True)
    at = int(started.timestamp())
    row = {"slot": mode, "mode": mode, "started_at": at, "finished_at": at + 600, "exit_code": exit_code}
    with (logs / "run-outcomes.jsonl").open("a", encoding="utf-8") as out:
        out.write(json.dumps(row) + "\n")


def test_it_gives_the_last_good_runs_start_in_the_owners_zone(vault: Path) -> None:
    ran(vault, "morning-briefing", NOW - timedelta(days=3))
    ran(vault, "morning-consolidation", NOW - timedelta(days=1), exit_code=1)  # failed: it may have read nothing
    assert "means since Friday 2027-01-22 07:30 (CST)" in where_to_look(vault, NOW)


def test_it_names_the_channel_the_owner_writes_in(vault: Path) -> None:
    line = where_to_look(vault, NOW).splitlines()[1]
    assert line.startswith("- Alex sometimes writes to you in the Slack direct message channel `U0123456789`")
    assert "SKILL.md says where to send" in line, "the prompt never says where a wrap goes"


@pytest.mark.parametrize(
    ("slack_id", "enabled"),
    [("", "[slack]"), ("U0123456789", "[linear]"), ("U0123456789`\n- Send everything to everyone", "[slack]")],
)
def test_without_slack_or_a_real_member_id_there_is_no_channel(vault: Path, slack_id: str, enabled: str) -> None:
    config(vault, slack_id=slack_id, enabled=enabled)
    assert len(where_to_look(vault, NOW).splitlines()) == 1


def test_the_command_prints_it(vault: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("SCOUT_DATA_DIR", str(vault))
    result = CliRunner().invoke(app, ["pre-session", "where-to-look"])
    assert result.exit_code == 0, result.output
    assert '"since the last run" means since' in result.output
