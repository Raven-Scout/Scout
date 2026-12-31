"""outbound-gate: what its answers must carry for Claude Code to act on them, and which vault it checks against.

More of ``tests/unit/test_hooks_outbound_gate.py``, over the same privacy fixture vault.
"""

from __future__ import annotations

import io
import json
from pathlib import Path

import pytest

from scout.hooks import outbound_gate as gate
from tests.unit.test_hooks_outbound_gate import (  # noqa: F401 - pytest finds the fixtures by name
    PRIVATE,
    RUN,
    SEND,
    _decide,
    _reason,
    _rows,
    shared_vault,
    vault,
)


def test_a_lint_marker_never_lets_a_send_through(vault: Path) -> None:  # noqa: F811
    # The marker allows a line in a note (kb-lint). In a message, that line still names the private note.
    text = "- Remember task-renew-permit %%privacy:allow task-renew-permit%%"
    assert "`text` line 1" in _reason(_decide(vault, SEND, {"text": text}))


@pytest.mark.parametrize("env", [RUN, {}])
def test_the_answer_names_its_event(vault: Path, env: dict[str, str]) -> None:  # noqa: F811
    # Claude Code ignores a hook answer that doesn't say which event it is for, so a deny without it denies nothing.
    out = _decide(vault, SEND, {"text": PRIVATE}, env=env)
    assert out is not None
    assert out["hookSpecificOutput"]["hookEventName"] == "PreToolUse"


def test_the_vault_a_run_names_is_checked_wherever_its_session_stands(vault: Path, tmp_path: Path) -> None:  # noqa: F811
    payload = {"cwd": str(tmp_path), "tool_name": SEND, "tool_input": {"text": PRIVATE}}
    out = gate.run(stdin=io.StringIO(json.dumps(payload)), env=RUN)
    assert "name a private note" in _reason(out)


@pytest.mark.parametrize("cwd", [None, "", 7])
def test_a_payload_with_no_usable_folder_is_checked_against_the_sessions_own(
    vault: Path,  # noqa: F811
    monkeypatch: pytest.MonkeyPatch,
    cwd: object,
) -> None:
    monkeypatch.delenv("SCOUT_DATA_DIR")
    monkeypatch.chdir(vault)
    payload = {"cwd": cwd, "tool_name": SEND, "tool_input": {"text": PRIVATE}}
    out = gate.run(stdin=io.StringIO(json.dumps(payload)), env=RUN)
    assert "name a private note" in _reason(out)


def test_only_a_block_is_recorded_as_one(vault: Path) -> None:  # noqa: F811
    logs = vault / ".scout-logs"

    def blocks() -> int:
        text = "".join(p.read_text(encoding="utf-8") for p in logs.glob("schedule-events-*.jsonl"))
        return text.count('"privacy.outbound_blocked"')

    assert _decide(vault, SEND, {"text": PRIVATE}, env={}) is not None
    assert [row.get("event") for row in _rows(vault)] == ["privacy.outbound_warned"]
    assert blocks() == 0
    assert _decide(vault, SEND, {"text": PRIVATE}) is not None
    assert _rows(vault)[-1].get("event") != "privacy.outbound_warned"
    assert blocks() == 1
