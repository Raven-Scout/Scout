"""The tools a scheduled run doesn't need: hooks.json refuses each in a run and leaves an owner's session alone."""

from __future__ import annotations

import json
import os
import subprocess
from pathlib import Path

import pytest

from scout.agent_runtimes.claude_code import WITHHELD_TOOLS

HOOKS = Path(__file__).resolve().parents[3] / "hooks" / "hooks.json"
RUN = {"SCOUT_MODE": "briefing"}


def _entry() -> dict:
    entries = json.loads(HOOKS.read_text(encoding="utf-8"))["hooks"]["PreToolUse"]
    (entry,) = [e for e in entries if "[scout:unused-tools]" in e["hooks"][0]["command"]]
    return entry


def _call(tool: str, env: dict[str, str], cwd: Path, **more: object) -> subprocess.CompletedProcess[str]:
    clean = {k: v for k, v in os.environ.items() if not k.startswith("SCOUT_")}
    payload = {"hook_event_name": "PreToolUse", "tool_name": tool, "tool_input": {}, "cwd": str(cwd), **more}
    return subprocess.run(
        ["/bin/sh", "-c", _entry()["hooks"][0]["command"]],
        env={**clean, **env}, cwd=cwd, input=json.dumps(payload), capture_output=True, text=True, timeout=30,
    )  # fmt: skip


def test_the_hook_names_exactly_the_withheld_tools() -> None:
    """Plain names joined by ``|``, which Claude Code compares whole: no pattern that could reach another tool."""
    assert _entry()["matcher"] == "|".join(WITHHELD_TOOLS)
    assert len(set(WITHHELD_TOOLS)) == len(WITHHELD_TOOLS) and all(t.isalpha() for t in WITHHELD_TOOLS)


def test_the_tools_a_run_works_with_are_not_withheld() -> None:
    kept = {
        "Bash", "Read", "Write", "Edit", "MultiEdit", "Grep", "Glob", "Task", "Agent", "WebFetch", "WebSearch",
        "TodoWrite", "ToolSearch", "SendMessage", "PushNotification", "ReportFindings",
    }  # fmt: skip
    assert not kept & set(WITHHELD_TOOLS)


@pytest.mark.parametrize("env", [RUN, {"SCOUT_READER": "headless"}, {"SCOUT_READER": ""}])
@pytest.mark.parametrize("who", [{}, {"agent_id": "a1", "agent_type": "general-purpose"}])
def test_a_run_and_its_subagents_are_told_what_to_use(tmp_path: Path, env: dict[str, str], who: dict[str, str]) -> None:
    res = _call("Monitor", env, tmp_path, **who)
    assert res.returncode == 2 and res.stdout == ""
    assert "Instead of Monitor, run the command with Bash" in res.stderr


@pytest.mark.parametrize("tool", ["PowerShell", "Monitor", "Skill", "NotebookEdit", "MCP resource"])
def test_each_tool_with_a_replacement_names_it(tmp_path: Path, tool: str) -> None:
    assert f"nstead of {tool}" in _call(tool, RUN, tmp_path).stderr.replace("reading an ", "")


@pytest.mark.parametrize("env", [{}, {"SCOUT_READER": "owner"}, {"SCOUT_MODE": ""}])
def test_an_owners_session_keeps_them(tmp_path: Path, env: dict[str, str]) -> None:
    vault = tmp_path / "vault"
    (vault / "knowledge-base").mkdir(parents=True)
    for cwd in (tmp_path, vault):
        res = _call("Skill", {**env, "SCOUT_DATA_DIR": str(vault)}, cwd)
        assert (res.returncode, res.stdout, res.stderr) == (0, "", "")


@pytest.mark.parametrize(
    ("tool_input", "env", "code"),
    [
        ({"prompt": "x", "isolation": "worktree"}, RUN, 2),
        ({"prompt": "x", "isolation": "remote"}, {"SCOUT_READER": "headless"}, 2),
        ({"prompt": "x", "isolation": "worktree"}, {}, 0),
        ({"prompt": 'say {"isolation": "worktree"}'}, RUN, 0),
        ({"prompt": "x"}, RUN, 0),
    ],
)
def test_a_runs_subagent_never_works_in_a_copy_of_the_vault(tmp_path, tool_input, env, code) -> None:
    entries = json.loads(HOOKS.read_text(encoding="utf-8"))["hooks"]["PreToolUse"]
    (entry,) = [e for e in entries if e["matcher"] == "Agent|Task"]
    clean = {k: v for k, v in os.environ.items() if not k.startswith("SCOUT_")}
    for separators in ((",", ":"), (", ", ": ")):
        payload = json.dumps({"tool_name": "Agent", "tool_input": tool_input}, separators=separators)
        res = subprocess.run(
            ["/bin/sh", "-c", entry["hooks"][0]["command"]],
            env={**clean, **env}, input=payload, capture_output=True, text=True, timeout=30,
        )  # fmt: skip
        assert res.returncode == code, payload
