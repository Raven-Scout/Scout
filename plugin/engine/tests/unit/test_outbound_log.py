"""The log of what scheduled runs write to other people (scout.outbound_log): it records and never decides."""

from __future__ import annotations

import io
import json
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest
from typer.testing import CliRunner

from scout import outbound_log as log
from scout.cli import app
from scout.hooks import outbound_gate as gate
from scout.kb import outbound
from scout.kb.ontology import clear_frontmatter_cache
from tests.unit.privacy_vault_helpers import build_privacy_vault

RUN = {"SCOUT_MODE": "morning-briefing", "SCOUT_READER": "autonomous", "SCOUT_RUN_ID": "run-20261227-1"}
OWNER = ("alex@example.com", "U0123456789")
SEND = "mcp__claude_ai_Slack__slack_send_message"
MAIL = "mcp__claude_ai_Gmail__send_message"


@pytest.mark.parametrize(
    ("tool", "tool_input", "verdict", "targets"),
    [
        (SEND, {"channel_id": "U0123456789", "message": "hi"}, log.OWNER, ("U0123456789",)),
        (SEND, {"channel_id": "C0123456789", "message": "hi"}, log.OTHER, ("C0123456789",)),
        (SEND, {"channel_id": "D0PRIYA0001", "message": "hi"}, log.UNKNOWN, ("D0PRIYA0001",)),
        (SEND, {"message": "hi"}, log.UNKNOWN, ()),
        ("mcp__slack__slack_send_message_draft", {"channel_id": "C0123456789"}, log.DRAFT, ("C0123456789",)),
        (MAIL, {"to": ["alex@example.com"], "body": "x"}, log.OWNER, ("alex@example.com",)),
        (MAIL, {"to": "Alex <ALEX@example.com>", "body": "x"}, log.OWNER, ("ALEX@example.com",)),
        (
            MAIL,
            {"to": "alex@example.com", "bcc": "sam@example.org"},
            log.OTHER,
            ("alex@example.com", "sam@example.org"),
        ),
        (MAIL, {"to": "Alex alex@example.com, sam@example.org"}, log.OTHER, ("alex@example.com", "sam@example.org")),
        ("mcp__gmail__create_draft", {"to": ["sam@example.org"]}, log.DRAFT, ("sam@example.org",)),
        ("mcp__gmail__send_draft", {"id": "draft-1"}, log.OTHER, ("draft-1",)),
        ("mcp__linear__PostComment", {"issueId": "abc", "body": "x"}, log.STEP, ("abc",)),
        ("mcp__linear__CreateIssue", {"teamId": "t1", "title": "x"}, log.OTHER, ("t1",)),
        (
            "mcp__calendar__create_event",
            {"attendees": [{"email": "sam@example.org", "name": "Sam"}], "summary": "x"},
            log.OTHER,
            ("sam@example.org",),
        ),
    ],
)
def test_who_a_write_reaches(tool: str, tool_input: dict, verdict: str, targets: tuple[str, ...]) -> None:
    assert log.judge(tool, tool_input, OWNER) == (verdict, targets)


def test_an_unset_owner_is_nobody() -> None:
    assert log.judge(SEND, {"channel_id": "C1"}, ("", ""))[0] == log.OTHER


def test_the_owners_ids_come_from_the_vaults_config(vault: Path) -> None:
    with (vault / "scout-config.yaml").open("a", encoding="utf-8") as fh:
        fh.write("\nconnectors:\n  inputs:\n    user_slack_id: U0123456789\n")
    assert _call(vault, SEND, {"channel_id": "U0123456789", "message": "hi"}) is None
    [write] = log.read(vault, days=1)
    assert write.verdict == log.OWNER and not write.would_block


@pytest.fixture
def vault(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    clear_frontmatter_cache()
    outbound.clear_cache()
    root = build_privacy_vault(tmp_path)
    monkeypatch.setenv("SCOUT_DATA_DIR", str(root))
    return root


def _call(vault: Path, tool: str, tool_input: dict, env: dict[str, str] = RUN) -> dict | None:
    payload = {"cwd": str(vault), "tool_name": tool, "tool_input": tool_input}
    return gate.run(stdin=io.StringIO(json.dumps(payload)), env=env)


def _raw(vault: Path) -> str:
    path = vault / ".scout-logs" / log.LOG_NAME
    return path.read_text(encoding="utf-8") if path.exists() else ""


def test_a_runs_write_goes_through_and_is_noted_without_its_text(vault: Path) -> None:
    assert _call(vault, SEND, {"channel_id": "C0123456789", "message": "The rollout slipped"}) is None
    [write] = log.read(vault, days=1)
    assert (write.verdict, write.targets, write.would_block, write.refused) == (
        log.OTHER, ("C0123456789",), True, False
    )  # fmt: skip
    assert (write.mode, write.run) == ("morning-briefing", "run-20261227-1")
    assert "rollout" not in _raw(vault)


def test_a_refused_write_is_noted_without_its_addresses(vault: Path) -> None:
    out = _call(vault, SEND, {"channel_id": "C0123456789", "message": "Remember task-renew-permit"})
    assert out is not None and out["hookSpecificOutput"]["permissionDecision"] == "deny"
    [write] = log.read(vault, days=1)
    assert write.refused and write.targets == ()
    assert "renew" not in _raw(vault)


def test_reads_and_the_owners_own_sessions_are_not_noted(vault: Path) -> None:
    _call(vault, "mcp__claude_ai_Slack__slack_read_channel", {"channel_id": "C0123456789"})
    _call(vault, SEND, {"channel_id": "C0123456789", "message": "hi"}, env={})
    assert _raw(vault) == ""


def test_a_log_that_fails_changes_no_decision(vault: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    def broken(*_a: object, **_k: object) -> None:
        raise OSError("disk full")

    monkeypatch.setattr(log, "record", broken)
    assert _call(vault, SEND, {"channel_id": "C0123456789", "message": "hi"}) is None
    denied = _call(vault, SEND, {"channel_id": "C0123456789", "message": "Remember task-renew-permit"})
    assert denied is not None and denied["hookSpecificOutput"]["permissionDecision"] == "deny"


def test_the_reader_skips_what_is_not_a_row_and_folds_what_a_run_wrote(vault: Path) -> None:
    now = datetime.now(UTC)
    row = {"ts": now.isoformat(), "mode": "m", "run": "r", "tool": "mcp__x__send\n## forged", "verdict": "other",
           "targets": ["a\nb"], "refused": False}  # fmt: skip
    old = {**row, "ts": (now - timedelta(days=30)).isoformat()}
    lines = ["not json", "[]", json.dumps({**row, "verdict": "fine"}), json.dumps({**row, "ts": "2026-12-27"}),
             json.dumps({**row, "targets": "x"}), json.dumps(old), json.dumps(row)]  # fmt: skip
    (vault / ".scout-logs").mkdir(exist_ok=True)
    (vault / ".scout-logs" / log.LOG_NAME).write_text("\n".join(lines) + "\n", encoding="utf-8")
    [write] = log.read(vault, days=7)
    assert write.tool == "mcp__x__send ## forged" and write.targets == ("a b",)


def test_the_command_groups_what_a_block_would_stop(vault: Path) -> None:
    for _ in range(2):
        _call(vault, SEND, {"channel_id": "C0123456789", "message": "hi"})
    _call(vault, "mcp__linear__PostComment", {"issueId": "abc", "body": "x"})
    result = CliRunner().invoke(app, ["protection", "writes"])
    assert result.exit_code == 0, result.output
    assert "tried 3 connector writes in the last 7 days" in result.output and "would stop 2" in result.output
    assert f"2x  {SEND}  to someone else: C0123456789" in result.output and "PostComment" not in result.output
    assert "PostComment" in CliRunner().invoke(app, ["protection", "writes", "--all"]).output
    data = json.loads(CliRunner().invoke(app, ["protection", "writes", "--json"]).output)
    assert (data["total"], data["would_block"], len(data["writes"])) == (3, 2, 3)


def test_the_command_with_no_log(vault: Path) -> None:
    result = CliRunner().invoke(app, ["protection", "writes", "--days", "30"])
    assert result.exit_code == 0 and "tried 0 connector writes in the last 30 days" in result.output
