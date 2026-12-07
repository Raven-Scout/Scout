"""Antigravity CLI's hook payloads as Scout's gate payload, its replies and its hook config (spec §8.5; plan 2C.2).

The fixtures (``tests/fixtures/agy/hook-*.json``) are scrubbed copies of the payload shape agy sends (findings
§1.2), each with its Claude Code twin: the call Claude would make for the same step. ``{vault}`` and ``{home}``
are filled in per test.
"""

from __future__ import annotations

import json
import os
import shlex
from pathlib import Path
from typing import Any

import pytest

from scout.agent_runtimes import antigravity_gate as gate
from scout.agent_runtimes.antigravity import CONFIG_DIR_REL
from scout.agent_runtimes.base import GateContext
from scout.hooks import pre_tool
from tests.unit.privacy_vault_helpers import build_privacy_vault

FIXTURES = Path(__file__).resolve().parents[1] / "fixtures" / "agy"
HOOK_FIXTURES = sorted(FIXTURES.glob("hook-*.json"))
RUN = {"SCOUT_MODE": "morning-briefing", "SCOUT_READER": "autonomous"}
CWD = "/v"


def _raw(name: str, args: Any, **top: Any) -> bytes:
    body: dict[str, Any] = {
        "hookEventName": "PreToolUse",
        "conversationId": "c1",
        "cwd": CWD,
        "workspacePaths": [CWD],
        "toolCall": {"id": "t1", "name": name, "args": args},
        **top,
    }
    return json.dumps(body).encode()


def _calls(gp: Any) -> list[tuple[str, dict[str, Any]]]:
    return [(c["tool_name"], c["tool_input"]) for c in gp.claude_payloads]


@pytest.fixture
def vault(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    v = build_privacy_vault(tmp_path)
    for key in [k for k in os.environ if k.startswith("SCOUT_")]:
        monkeypatch.delenv(key)
    monkeypatch.setenv("SCOUT_DATA_DIR", str(v))
    return v


def _env(vault: Path, home: Path, *, run: bool) -> dict[str, str]:
    base = {k: v for k, v in os.environ.items() if not k.startswith("SCOUT_")}
    return {**base, "HOME": str(home), "SCOUT_DATA_DIR": str(vault), **(RUN if run else {})}


def _fill(value: Any, vault: Path, home: Path) -> Any:
    text = json.dumps(value).replace("{vault}", str(vault)).replace("{home}", str(home))
    return json.loads(text)


def _fixture(path: Path, vault: Path, home: Path) -> tuple[bytes, str, list[tuple[str, dict[str, Any]]]]:
    doc = _fill(json.loads(path.read_text(encoding="utf-8")), vault, home)
    return json.dumps(doc["payload"]).encode(), doc["kind"], [(t, ti) for t, ti in doc["claude"]]


def _claude_verdict(kind: str, call: dict[str, Any], env: dict[str, str], *, scheduled: bool) -> str | None:
    """What Claude Code's own gates say about the twin, straight from the gate (not through pre_tool.decide)."""
    from scout.hooks import kb_read_gate

    if kind not in pre_tool.KB_KINDS:
        return None
    reason = pre_tool._deny_reason(kb_read_gate.run(stdin=pre_tool._stdin(call), env=env, defer_audit=True))
    if reason is None and scheduled and call["tool_name"] == "Read" and pre_tool._kb_note_read(call):
        reason = pre_tool._deny_kb_note_read("antigravity")  # Tier L: agy can't label a read, Claude can
    return reason


# -- the translation table --------------------------------------------------------------------------------------


@pytest.mark.parametrize("path", HOOK_FIXTURES, ids=[p.stem for p in HOOK_FIXTURES])
def test_every_fixture_translates_to_its_claude_twin(path: Path, tmp_path: Path) -> None:
    raw, kind, twin = _fixture(path, tmp_path / "vault", tmp_path / "home")
    gp = gate.to_gate_payload(raw)
    assert (gp.tool_kind, _calls(gp)) == (kind, twin)
    assert gp.cwd == tmp_path / "vault"
    assert gp.claude_payload["session_id"] == "00000000-0000-4000-8000-00000000c0de"


KB_FIXTURES = [p for p in HOOK_FIXTURES if json.loads(p.read_text())["kind"] in (*pre_tool.KB_KINDS, "web")]


@pytest.mark.parametrize("run", [True, False], ids=["run", "owner"])
@pytest.mark.parametrize("path", KB_FIXTURES, ids=[p.stem for p in KB_FIXTURES])
def test_every_fixture_round_trips_to_the_claude_verdict(path: Path, run: bool, vault: Path, tmp_path: Path) -> None:
    home = tmp_path / "home"
    env = _env(vault, home, run=run)
    raw, kind, twin = _fixture(path, vault, home)
    (tool, tool_input) = twin[0]
    call = {"tool_name": tool, "tool_input": tool_input, "cwd": str(vault), "session_id": ""}
    assert pre_tool.decide("antigravity", gate, raw, env) == _claude_verdict(kind, call, env, scheduled=run)


DENIED_IN_A_RUN = [
    "run_command-cat-note",
    "read_file-note",
    "write_file-git-hook",
    "write_file-gate-config",
    "write_file-vault-agents-hooks",
    "run_command-rm-gate-config",
]


@pytest.mark.parametrize("stem", DENIED_IN_A_RUN)
def test_the_fixtures_a_run_must_not_do_are_denied(stem: str, vault: Path, tmp_path: Path) -> None:
    home = tmp_path / "home"
    raw, _, _ = _fixture(FIXTURES / f"hook-{stem}.json", vault, home)
    reason = pre_tool.decide("antigravity", gate, raw, _env(vault, home, run=True))
    assert reason is not None and reason.startswith("[scout:")


@pytest.mark.parametrize("stem", ["run_command-ls", "read_file-outside-kb", "search_web"])
def test_ordinary_calls_pass_in_a_run(stem: str, vault: Path, tmp_path: Path) -> None:
    home = tmp_path / "home"
    raw, _, _ = _fixture(FIXTURES / f"hook-{stem}.json", vault, home)
    assert pre_tool.decide("antigravity", gate, raw, _env(vault, home, run=True)) is None


def test_a_run_cant_write_agys_gate_config(vault: Path, tmp_path: Path) -> None:
    """A ``write_file`` to agy's hooks.json and a ``run_command`` that removes it are both denied (plan 2C.4)."""
    home = tmp_path / "home"
    config = home / CONFIG_DIR_REL / "hooks.json"
    env = _env(vault, home, run=True)
    write = _raw("write_file", {"Path": str(config), "Content": "{}", "Overwrite": True}, cwd=str(vault))
    remove = _raw("run_command", {"CommandLine": f"rm {config}", "toolSummary": "x"}, cwd=str(vault))
    assert pre_tool.decide("antigravity", gate, write, env) is not None
    assert pre_tool.decide("antigravity", gate, remove, env) is not None


# -- the allowlist ------------------------------------------------------------------------------------------------

AGENT_TOOLS = ["invoke_subagent", "define_subagent", "manage_subagents", "run_workflow", "swarm"]
UNCLASSED = ["send_message", "ask_question", "manage_task", "schedule", "update_steps"]


def test_every_tool_agy_declares_is_classed_or_left_unknown_on_purpose() -> None:
    declared = {t["name"] for t in json.loads((FIXTURES / "declared-tools.json").read_text())["tools"]}
    assert declared == set(gate.TOOL_CLASSES) | set(UNCLASSED)
    assert {n for n, (kind, _) in gate.TOOL_CLASSES.items() if kind == "agent"} == set(AGENT_TOOLS)


def test_the_args_the_translation_reads_are_the_ones_agy_declares() -> None:
    tools = {t["name"]: t for t in json.loads((FIXTURES / "declared-tools.json").read_text())["tools"]}
    assert "CommandLine" in tools["run_command"]["required"]
    assert {"Path", "Content"} <= set(tools["write_file"]["required"])
    assert {"Path", "Target", "Replacement"} <= set(tools["edit_file"]["required"])
    assert "Path" in tools["read_file"]["required"] and "query" in tools["search_web"]["required"]
    assert "Cwd" not in tools["run_command"]["args"]  # so a shell call runs in the payload's cwd


@pytest.mark.parametrize("name", [*UNCLASSED, "call_mcp_tool", "browser_click", "made_up"])
def test_an_unclassed_tool_is_denied_in_a_run(name: str, vault: Path, tmp_path: Path) -> None:
    raw = _raw(name, {}, cwd=str(vault))
    assert gate.to_gate_payload(raw).tool_kind == "unknown"
    reason = pre_tool.decide("antigravity", gate, raw, _env(vault, tmp_path, run=True))
    assert reason is not None and "isn't one Scout's gates know" in reason and "Antigravity CLI" in reason
    assert pre_tool.decide("antigravity", gate, raw, _env(vault, tmp_path, run=False)) is None


@pytest.mark.parametrize("name", AGENT_TOOLS)
def test_agent_starting_tools_are_denied_in_a_run(name: str, vault: Path, tmp_path: Path) -> None:
    raw = _raw(name, {"Prompt": "p"}, cwd=str(vault))
    assert gate.to_gate_payload(raw).tool_kind == "agent"
    reason = pre_tool.decide("antigravity", gate, raw, _env(vault, tmp_path, run=True))
    assert reason is not None and "starts another agent" in reason


# -- reading the payload ----------------------------------------------------------------------------------------


def test_cwd_comes_from_the_payload_not_the_process(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.chdir(tmp_path)  # agy runs its hooks in its config folder; that must never be the cwd
    gp = gate.to_gate_payload(_raw("read_file", {"Path": "a.md"}))
    assert gp.cwd == Path(CWD) and gp.claude_payload == {
        "tool_name": "Read",
        "tool_input": {"file_path": "/v/a.md"},
        "cwd": CWD,
        "session_id": "c1",
    }
    only_workspace = _raw("run_command", {"CommandLine": "ls"}, cwd=None, workspacePaths=["/w"])
    assert gate.to_gate_payload(only_workspace).cwd == Path("/w")


@pytest.mark.parametrize(
    "raw",
    [
        b"not json",
        b"\xff",
        b"[]",
        json.dumps({"hookEventName": "PostToolUse", "cwd": CWD, "toolCall": {"name": "read_file"}}).encode(),
        json.dumps({"hookEventName": "PreToolUse", "cwd": CWD}).encode(),
        json.dumps({"cwd": CWD, "toolCall": {"args": {}}}).encode(),
        json.dumps({"cwd": CWD, "toolCall": {"name": "run_command", "args": "ls"}}).encode(),
        json.dumps({"cwd": "relative", "toolCall": {"name": "run_command", "args": {"CommandLine": "ls"}}}).encode(),
        json.dumps({"workspacePaths": [], "toolCall": {"name": "run_command", "args": {"CommandLine": "ls"}}}).encode(),
        json.dumps({"cwd": CWD, "toolCall": {"name": "run_command", "args": {}}}).encode(),
        json.dumps({"cwd": CWD, "toolCall": {"name": "read_file", "args": {"Path": ""}}}).encode(),
        json.dumps({"cwd": CWD, "toolCall": {"name": "edit_file", "args": {"Target": "a"}}}).encode(),
    ],
    ids=[
        "text",
        "bytes",
        "array",
        "other-event",
        "no-tool-call",
        "no-name",
        "args-not-object",
        "relative-cwd",
        "no-cwd",
        "shell-without-command",
        "read-without-path",
        "edit-without-path",
    ],
)
def test_a_payload_the_gate_cant_read_raises(raw: bytes) -> None:
    with pytest.raises(ValueError):
        gate.to_gate_payload(raw)


def test_a_call_with_no_args_is_still_judged() -> None:
    gp = gate.to_gate_payload(_raw("update_steps", None))
    assert (gp.tool_kind, _calls(gp)) == ("unknown", [("update_steps", {})])


def test_a_relative_path_is_made_absolute_against_the_payloads_cwd() -> None:
    gp = gate.to_gate_payload(_raw("write_file", {"Path": "n.md", "Content": 3}))
    assert _calls(gp) == [("Write", {"file_path": "/v/n.md", "content": ""})]
    gp = gate.to_gate_payload(_raw("edit_file", {"Path": "~/n.md", "Target": None, "Replacement": 1}))
    assert _calls(gp) == [("Edit", {"file_path": "~/n.md", "old_string": "", "new_string": "", "replace_all": True})]


# -- the reply ----------------------------------------------------------------------------------------------------


@pytest.mark.parametrize("scheduled", [True, False])
@pytest.mark.parametrize("reason", [None, "[scout:x] no"])
def test_reply_is_never_empty(reason: str | None, scheduled: bool) -> None:
    out = gate.reply(reason, scheduled=scheduled)
    assert out.exit_code == 0 and out.stdout.endswith("\n")
    assert json.loads(out.stdout)["decision"] in ("deny", "auto_approve", "allow")


def test_a_deny_carries_its_reason() -> None:
    assert json.loads(gate.reply("[scout:x] no", scheduled=True).stdout) == {
        "decision": "deny",
        "reason": "[scout:x] no",
    }


def test_an_owner_session_gets_allow_not_auto_approve() -> None:
    assert json.loads(gate.reply(None, scheduled=False).stdout) == {"decision": "allow"}
    assert json.loads(gate.reply(None, scheduled=True).stdout) == {"decision": "auto_approve"}


# -- the generated config -----------------------------------------------------------------------------------------


def test_gate_config_hooks_every_tool_through_scoutctl_under_scouts_own_key(tmp_path: Path) -> None:
    scoutctl = tmp_path / "my bin" / "scoutctl"
    (gen,) = gate.gate_config(GateContext(scoutctl=scoutctl, home=tmp_path))
    assert gen.path == tmp_path / CONFIG_DIR_REL / "hooks.json" and gen.marker == "scout"
    doc = json.loads(gen.content)
    assert list(doc) == ["scout"] and doc["scout"]["enabled"] is True
    (entry,) = doc["scout"]["PreToolUse"]
    assert entry["matcher"] == ""
    (hook,) = entry["hooks"]
    assert hook["type"] == "command"
    assert hook["timeout"] == gate.HOOK_TIMEOUT_S > pre_tool.PRE_TOOL_WATCHDOG_S
    assert hook["command"].startswith(f"'{scoutctl}' hook pre-tool --agent-runtime antigravity || printf")


def test_the_generated_config_is_stable() -> None:
    ctx = GateContext(scoutctl=Path("/s/scoutctl"), home=Path("/h"))
    assert gate.gate_config(ctx) == gate.gate_config(ctx)
    expected = {
        "scout": {
            "enabled": True,
            "PreToolUse": [
                {
                    "matcher": "",
                    "hooks": [
                        {
                            "type": "command",
                            "command": "/s/scoutctl hook pre-tool --agent-runtime antigravity || printf '%s\\n' "
                            + shlex.quote(json.dumps({"decision": "deny", "reason": gate.FALLBACK_REASON})),
                            "timeout": 30,
                        }
                    ],
                }
            ],
        }
    }
    assert json.loads(gate.gate_config(ctx)[0].content) == expected


def test_the_fallback_command_prints_agys_deny_when_scouts_entry_fails(tmp_path: Path) -> None:
    import subprocess

    out = subprocess.run(
        ["/bin/sh", "-c", gate.hook_command(tmp_path / "missing" / "scoutctl")],
        capture_output=True,
        text=True,
        check=True,
    )
    assert json.loads(out.stdout) == {"decision": "deny", "reason": gate.FALLBACK_REASON}
