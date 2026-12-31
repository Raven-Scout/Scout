"""`scoutctl telemetry status --json` is a contract with the Mac app's usage count switch and its one question.

``tests/fixtures/contract/telemetry-status.json`` is the only copy: one example of each state, keyed by name, which the
app's tests read from their bundle (#944). Set ``SCOUT_REGEN_CONTRACT=1`` to rewrite it from the builder below, never by
hand, and update what ``apps/macos/ScoutTests/Engine/UsageCountTests.swift`` expects in the same commit.
"""

from __future__ import annotations

import json
import os
from datetime import UTC, datetime
from pathlib import Path

import pytest

from scout import telemetry

# Read at import: tests/conftest.py scrubs SCOUT_* from the environment before each test runs.
REGEN = os.environ.get("SCOUT_REGEN_CONTRACT") == "1"
CANONICAL = Path(__file__).resolve().parents[1] / "fixtures" / "contract" / "telemetry-status.json"
FAKE_ID = "1f0c7c1e-5d0b-4c39-9a55-0d3f6a1b2c4d"


def _report(path: Path, *, shell_says_no: bool = False) -> dict:
    return telemetry.report(path=path, env={}, opts_out=lambda: shell_says_no)


def build(tmp_path: Path) -> dict:
    where = tmp_path / "scout-telemetry.json"
    docs = {"unanswered": _report(where), "do_not_track": _report(where, shell_says_no=True)}
    telemetry.turn_off(where)
    docs["said_no"] = _report(where)
    telemetry._save(telemetry.State(True, FAKE_ID), where)
    docs["on"] = _report(where)
    sent = datetime(2026, 12, 7, 9, 0, tzinfo=UTC)
    telemetry._save(telemetry.State(True, FAKE_ID, sent, sent), where)
    docs["on_and_sent"] = _report(where)
    return docs


def test_the_fixture_is_what_the_engine_prints(tmp_path, monkeypatch):
    monkeypatch.setattr(telemetry, "__version__", "0.20.0")  # a release must not move the fixture
    text = json.dumps(build(tmp_path), indent=2) + "\n"
    if REGEN:
        CANONICAL.write_text(text, encoding="utf-8")
    assert CANONICAL.read_text(encoding="utf-8") == text


def test_only_the_unanswered_state_may_be_asked(tmp_path):
    docs = build(tmp_path)
    assert [name for name, doc in docs.items() if doc["may_ask"]] == ["unanswered"]
    assert [name for name, doc in docs.items() if doc["enabled"]] == ["on", "on_and_sent"]


@pytest.mark.parametrize("env", [{}, {"DO_NOT_TRACK": "1"}])
def test_the_shell_is_not_started_when_the_answer_is_known(tmp_path, env):
    where = tmp_path / "scout-telemetry.json"
    if not env:
        telemetry.turn_off(where)

    def shell() -> bool:
        raise AssertionError("the owner's shell was started")

    assert telemetry.report(path=where, env=env, opts_out=shell)["may_ask"] is False


@pytest.mark.parametrize("text", ["", "[]", "{", '{"schema": 1}', '{"schema": 9, "enabled": false}'])
def test_a_damaged_file_is_no_answer(tmp_path, text):
    where = tmp_path / "scout-telemetry.json"
    where.write_text(text, encoding="utf-8")
    assert telemetry.answered(where) is False and telemetry.load(where) == telemetry.OFF
