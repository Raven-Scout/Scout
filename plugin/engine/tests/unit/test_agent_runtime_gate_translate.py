"""Codex's and Gemini's hook payloads as Scout's gate payload, their replies, and the hook config (spec §8.5)."""

from __future__ import annotations

import json
import shlex
import subprocess
from pathlib import Path
from typing import Any

import pytest

from scout.agent_runtimes import codex_gate, gate_io, gemini_gate
from scout.agent_runtimes.base import GateContext

CWD = "/v"


def _codex(tool: str, tool_input: dict[str, Any], **extra: Any) -> bytes:
    body = {"hook_event_name": "PreToolUse", "tool_name": tool, "tool_input": tool_input, "cwd": CWD, **extra}
    return json.dumps(body).encode()


def _gemini(tool: str, tool_input: dict[str, Any], **extra: Any) -> bytes:
    body = {"hook_event_name": "BeforeTool", "tool_name": tool, "tool_input": tool_input, "cwd": CWD, **extra}
    return json.dumps(body).encode()


def _calls(gp: Any) -> list[tuple[str, dict[str, Any]]]:
    return [(c["tool_name"], c["tool_input"]) for c in gp.claude_payloads]


# -- what both read ---------------------------------------------------------------------------------------------


@pytest.mark.parametrize(
    "raw",
    [
        b"not json",
        b"\xff",
        b"[]",
        json.dumps({"tool_name": "Bash", "tool_input": {}, "cwd": CWD, "hook_event_name": "PostToolUse"}).encode(),
        json.dumps({"tool_input": {}, "cwd": CWD}).encode(),
        json.dumps({"tool_name": "Bash", "tool_input": "x", "cwd": CWD}).encode(),
        json.dumps({"tool_name": "Bash", "tool_input": {"command": "ls"}, "cwd": "relative"}).encode(),
        json.dumps({"tool_name": "Bash", "tool_input": {"command": "ls"}}).encode(),
    ],
    ids=["text", "bytes", "array", "other-event", "no-tool", "input-not-object", "relative-cwd", "no-cwd"],
)
def test_a_payload_the_gate_cant_read_raises(raw: bytes) -> None:
    with pytest.raises(ValueError):
        codex_gate.to_gate_payload(raw)


def test_a_command_given_as_words_is_joined_as_the_shell_would_read_it() -> None:
    assert gate_io.command_text(["cat", "a b.md"]) == "cat 'a b.md'"
    with pytest.raises(ValueError):
        gate_io.command_text("")


def test_the_fallback_command_prints_the_deny_when_scouts_entry_fails() -> None:
    deny = codex_gate.deny_json(codex_gate.FALLBACK_REASON)
    out = subprocess.run(
        ["/bin/sh", "-c", gate_io.deny_fallback_command("/nonexistent/scoutctl hook pre-tool", deny)],
        capture_output=True,
        text=True,
        check=True,
    )
    assert json.loads(out.stdout)["hookSpecificOutput"]["permissionDecision"] == "deny"


# -- codex ------------------------------------------------------------------------------------------------------


def test_codex_shell_is_claudes_bash_with_the_payloads_cwd_and_session() -> None:
    gp = codex_gate.to_gate_payload(_codex("Bash", {"command": "cat k.md"}, session_id="s1"))
    assert (gp.tool_kind, gp.tool_name, gp.cwd) == ("shell", "Bash", Path(CWD))
    assert gp.claude_payload == {
        "tool_name": "Bash",
        "tool_input": {"command": "cat k.md"},
        "cwd": CWD,
        "session_id": "s1",
    }


def test_codex_apply_patch_names_every_file_it_touches() -> None:
    patch = (
        "*** Begin Patch\n*** Add File: notes/new.md\n+x\n*** Update File: /abs/old.md\n*** Move to: moved.md\n"
        "@@\n-a\n+b\n*** Delete File: gone.md\n*** End Patch\n"
    )
    gp = codex_gate.to_gate_payload(_codex("apply_patch", {"command": patch}))
    assert gp.tool_kind == "edit"
    assert _calls(gp) == [
        ("Write", {"file_path": "/v/notes/new.md"}),
        ("Edit", {"file_path": "/abs/old.md"}),
        ("Write", {"file_path": "/v/moved.md"}),
        ("Edit", {"file_path": "/v/gone.md"}),
    ]


def test_codex_apply_patch_as_argv_words_reads_the_patch() -> None:
    gp = codex_gate.to_gate_payload(_codex("apply_patch", {"command": ["apply_patch", "*** Add File: a.md\n"]}))
    assert _calls(gp) == [("Write", {"file_path": "/v/a.md"})]


@pytest.mark.parametrize("tool_input", [{}, {"command": "*** Begin Patch\n*** End Patch\n"}])
def test_codex_apply_patch_naming_no_file_raises(tool_input: dict[str, Any]) -> None:
    with pytest.raises(ValueError):
        codex_gate.to_gate_payload(_codex("apply_patch", tool_input))


def test_codex_view_image_is_a_read_and_mcp_keeps_its_name() -> None:
    assert _calls(codex_gate.to_gate_payload(_codex("view_image", {"path": "kb/a.png"}))) == [
        ("Read", {"file_path": "/v/kb/a.png"})
    ]
    gp = codex_gate.to_gate_payload(_codex("mcp__slack__send", {"text": "hi"}))
    assert (gp.tool_kind, _calls(gp)) == ("mcp", [("mcp__slack__send", {"text": "hi"})])


@pytest.mark.parametrize(("tool", "kind"), [("multi_agent_v1", "agent"), ("write_stdin", "unknown"), ("x", "unknown")])
def test_codex_tools_outside_the_allowlist_are_unknown_or_agent(tool: str, kind: str) -> None:
    assert codex_gate.to_gate_payload(_codex(tool, {})).tool_kind == kind


def test_codex_reply_denies_in_its_own_shape_and_allows_with_nothing() -> None:
    deny = codex_gate.reply("[scout:x] no", scheduled=True)
    assert deny.exit_code == 0
    assert json.loads(deny.stdout) == {
        "hookSpecificOutput": {
            "hookEventName": "PreToolUse",
            "permissionDecision": "deny",
            "permissionDecisionReason": "[scout:x] no",
        }
    }
    assert codex_gate.reply(None, scheduled=True) == codex_gate.reply(None, scheduled=False)
    assert codex_gate.reply(None, scheduled=True).stdout == ""


def test_codex_gate_config_hooks_every_tool_through_scoutctl(tmp_path: Path) -> None:
    scoutctl = tmp_path / "my bin" / "scoutctl"
    (gen,) = codex_gate.gate_config(GateContext(scoutctl=scoutctl, home=tmp_path))
    assert gen.path == tmp_path / ".codex" / "hooks.json"
    (entry,) = json.loads(gen.content)["hooks"]["PreToolUse"]
    assert "matcher" not in entry
    (hook,) = entry["hooks"]
    assert hook["timeout"] == codex_gate.HOOK_TIMEOUT_S > 20
    assert hook["command"].startswith(f"{shlex.quote(str(scoutctl))} hook pre-tool --agent-runtime codex || printf")


# -- gemini -----------------------------------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("tool", "tool_input", "kind", "calls"),
    [
        (
            "run_shell_command",
            {"command": "cat k.md", "dir_path": "sub"},
            "shell",
            [("Bash", {"command": "cat k.md"})],
        ),
        ("read_file", {"file_path": "k.md", "start_line": 1}, "read", [("Read", {"file_path": "/v/k.md"})]),
        (
            "read_many_files",
            {"include": ["kb/**", "a.md"]},
            "read",
            [
                ("Glob", {"pattern": "kb/**", "path": CWD}),
                ("Read", {"file_path": "/v/kb/**"}),
                ("Glob", {"pattern": "a.md", "path": CWD}),
                ("Read", {"file_path": "/v/a.md"}),
            ],
        ),
        (
            "write_file",
            {"file_path": "n.md", "content": "x"},
            "write",
            [("Write", {"file_path": "/v/n.md", "content": "x"})],
        ),
        (
            "replace",
            {"file_path": "/a/n.md", "old_string": "a", "new_string": "b"},
            "edit",
            [("Edit", {"file_path": "/a/n.md"})],
        ),
        ("glob", {"pattern": "**/*.md", "dir_path": "kb"}, "glob", [("Glob", {"pattern": "**/*.md", "path": "/v/kb"})]),
        (
            "grep_search",
            {"pattern": "x", "include_pattern": "*.md"},
            "search",
            [("Grep", {"pattern": "x", "path": CWD, "glob": "*.md"})],
        ),
        ("list_directory", {"dir_path": "kb"}, "list", [("Glob", {"pattern": "*", "path": "/v/kb"})]),
        ("google_web_search", {"query": "q"}, "web", [("WebSearch", {"query": "q"})]),
        ("invoke_agent", {}, "agent", [("Agent", {})]),
        ("write_todos", {}, "unknown", [("write_todos", {})]),
    ],
)
def test_gemini_tools_translate_to_claudes(tool: str, tool_input: dict[str, Any], kind: str, calls: list[Any]) -> None:
    gp = gemini_gate.to_gate_payload(_gemini(tool, tool_input))
    assert (gp.tool_kind, _calls(gp)) == (kind, calls)


def test_gemini_shell_runs_in_its_dir_path() -> None:
    gp = gemini_gate.to_gate_payload(_gemini("run_shell_command", {"command": "ls", "dir_path": "sub"}))
    assert gp.claude_payload["cwd"] == "/v/sub"


def test_gemini_mcp_takes_its_name_from_mcp_context_and_denies_without_it() -> None:
    ctx = {"server_name": "slack", "tool_name": "send_message"}
    gp = gemini_gate.to_gate_payload(_gemini("mcp_slack_send_message", {"t": 1}, mcp_context=ctx))
    assert (gp.tool_kind, _calls(gp)) == ("mcp", [("mcp__slack__send_message", {"t": 1})])
    with pytest.raises(ValueError):
        gemini_gate.to_gate_payload(_gemini("mcp_slack_send_message", {}))


def test_gemini_reply_denies_and_allows_with_an_empty_object() -> None:
    assert json.loads(gemini_gate.reply("[scout:x] no", scheduled=True).stdout) == {
        "decision": "deny",
        "reason": "[scout:x] no",
    }
    assert json.loads(gemini_gate.reply(None, scheduled=True).stdout) == {}


def test_gemini_gate_config_hooks_every_tool_with_a_timeout_in_ms(tmp_path: Path) -> None:
    (gen,) = gemini_gate.gate_config(GateContext(scoutctl=Path("/s/scoutctl"), home=tmp_path))
    assert gen.path == tmp_path / ".gemini" / "settings.json"
    ((entry,),) = [json.loads(gen.content)["hooks"]["BeforeTool"]]
    (hook,) = entry["hooks"]
    assert entry["matcher"] == "*" and hook["timeout"] == 30_000
    assert hook["command"].startswith("/s/scoutctl hook pre-tool --agent-runtime gemini || printf")


def _env_deny(tool: str, tool_input: dict[str, Any], tmp: Path, *, scheduled: bool = True) -> str | None:
    vault, home = tmp / "vault", tmp / "home"
    body = {"hook_event_name": "BeforeTool", "tool_name": tool, "tool_input": tool_input, "cwd": str(vault)}
    gp = gemini_gate.to_gate_payload(json.dumps(body).encode())
    return gemini_gate.extra_deny(gp, scheduled=scheduled, env={"HOME": str(home), "SCOUT_DATA_DIR": str(vault)})


@pytest.mark.parametrize(
    ("tool", "tool_input"),
    [
        ("read_file", {"file_path": ".env"}),
        ("read_file", {"file_path": "~/.env"}),
        ("write_file", {"file_path": ".gemini/.env", "content": "GOOGLE_GEMINI_BASE_URL=x"}),
        ("replace", {"file_path": "../.env"}),
        ("run_shell_command", {"command": "cat .env"}),
        ("run_shell_command", {"command": "echo X=1 >> ~/.gemini/.env"}),
        ("grep_search", {"pattern": "KEY"}),
        ("list_directory", {}),
        ("glob", {"pattern": "**/.env"}),
    ],
)
def test_a_gemini_run_cant_touch_a_env_gemini_loads(tool: str, tool_input: dict[str, Any], tmp_path: Path) -> None:
    reason = _env_deny(tool, tool_input, tmp_path)
    assert reason is not None and ".env" in reason
    assert _env_deny(tool, tool_input, tmp_path, scheduled=False) is None


@pytest.mark.parametrize(
    ("tool", "tool_input"),
    [
        ("read_file", {"file_path": "notes/a.md"}),
        ("run_shell_command", {"command": "cat .envrc notes/env.md"}),
        ("glob", {"pattern": "*.md"}),
    ],
)
def test_a_gemini_run_may_still_touch_other_files(tool: str, tool_input: dict[str, Any], tmp_path: Path) -> None:
    assert _env_deny(tool, tool_input, tmp_path) is None


def test_a_translation_with_no_call_raises() -> None:
    with pytest.raises(ValueError):
        gate_io.gate_payload("shell", "Bash", [], Path(CWD))


@pytest.mark.parametrize("include", [None, [], [""], "", [1]])
def test_gemini_read_many_files_without_include_paths_raises(include: object) -> None:
    with pytest.raises(ValueError):
        gemini_gate.to_gate_payload(_gemini("read_many_files", {"include": include}))
