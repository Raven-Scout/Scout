"""Unit tests for scout.sessions.settings."""

from __future__ import annotations

from pathlib import Path

import pytest

from scout.config import load_config
from scout.sessions.settings import AgentSessionsSettings, load_settings


def test_defaults_match_spec() -> None:
    s = AgentSessionsSettings()
    assert (s.stale_after_days, s.running_window_seconds, s.pr_refresh_minutes) == (3, 120, 10)
    assert (s.pr_fetch_cap, s.transcript_window_days, s.done_visible_hours) == (25, 14, 24)
    assert s.render_max_per_bucket == 15
    assert s.use_gh is True
    assert s.desktop_support_dir is None and s.claude_home is None


def test_packaged_defaults_carry_agent_sessions_block(fake_data_dir: Path) -> None:
    cfg = load_config(fake_data_dir)
    block = cfg["agent_sessions"]
    assert block["stale_after_days"] == 3
    assert block["use_gh"] is True
    assert block["desktop_support_dir"] is None


def _settings(vault: Path, block: str) -> AgentSessionsSettings:
    (vault / "scout-config.yaml").write_text(block, encoding="utf-8")
    return load_settings(vault)


def test_settings_come_from_the_vault(fake_data_dir: Path, capsys: pytest.CaptureFixture[str]) -> None:
    s = _settings(
        fake_data_dir, "agent_sessions:\n  stale_after_days: 5\n  use_gh: false\n  claude_home: ' /tmp/ch '\n"
    )
    assert s.stale_after_days == 5
    assert s.use_gh is False
    assert s.claude_home == "/tmp/ch"
    assert s.pr_refresh_minutes == 10  # untouched default
    assert capsys.readouterr().err == ""


@pytest.mark.parametrize(
    ("line", "default"),
    [
        ("stale_after_days: soon", "using 3"),
        ('stale_after_days: "5 days"', "using 3"),
        ("pr_fetch_cap: -4", "using 25"),
        ('use_gh: "false"', "using true"),
        ("claude_home: 5", "using unset"),
    ],
)
def test_a_bad_value_is_the_default_with_a_warning(
    fake_data_dir: Path, capsys: pytest.CaptureFixture[str], line: str, default: str
) -> None:
    assert _settings(fake_data_dir, f"agent_sessions:\n  {line}\n") == AgentSessionsSettings()
    (warning,) = capsys.readouterr().err.splitlines()
    assert f"agent_sessions.{line.split(':')[0]}: want" in warning and default in warning


def test_a_block_that_isnt_a_mapping_is_the_defaults(fake_data_dir: Path, capsys: pytest.CaptureFixture[str]) -> None:
    assert _settings(fake_data_dir, "agent_sessions: nope\n") == AgentSessionsSettings()
    assert "agent_sessions: want a mapping" in capsys.readouterr().err


def test_a_file_that_doesnt_load_is_the_defaults(fake_data_dir: Path, capsys: pytest.CaptureFixture[str]) -> None:
    assert _settings(fake_data_dir, "agent_sessions: [\n") == AgentSessionsSettings()
    assert "can't be read" in capsys.readouterr().err


def test_an_unknown_key_isnt_printed_into_a_runs_log(fake_data_dir: Path, capsys: pytest.CaptureFixture[str]) -> None:
    assert _settings(fake_data_dir, "agent_sessions:\n  rate_limit: 5\n") == AgentSessionsSettings()
    assert capsys.readouterr().err == ""


def test_a_blank_folder_or_a_missing_file_is_unset(tmp_path: Path) -> None:
    assert load_settings(tmp_path) == AgentSessionsSettings()
    assert _settings(tmp_path, "agent_sessions:\n  claude_home: ' '\n").claude_home is None
