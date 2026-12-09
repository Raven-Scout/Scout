"""``scoutctl hook pre-tool --agent-runtime codex|gemini|antigravity``: Claude Code's gates on other CLIs (§8.5)."""

from __future__ import annotations

import io
import json
import os
import re
import subprocess
import sys
from pathlib import Path
from typing import Any

import pytest

from scout.agent_runtimes import antigravity_gate, codex_gate, gemini_gate
from scout.hooks import pre_tool
from tests.unit.privacy_vault_helpers import build_privacy_vault

ENGINE = Path(__file__).resolve().parents[2]
LAUNCHER = ENGINE / "bin" / "scoutctl"
NOTE = "knowledge-base/people/sam.md"
RUN = {"SCOUT_MODE": "morning-briefing", "SCOUT_READER": "autonomous"}


@pytest.fixture
def vault(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    v = build_privacy_vault(tmp_path)
    for key in [k for k in os.environ if k.startswith("SCOUT_")]:
        monkeypatch.delenv(key)
    monkeypatch.setenv("SCOUT_DATA_DIR", str(v))
    return v


def _env(vault: Path, run: bool) -> dict[str, str]:
    base = {k: v for k, v in os.environ.items() if not k.startswith("SCOUT_")}
    return {**base, "SCOUT_DATA_DIR": str(vault), **(RUN if run else {})}


def _codex(vault: Path, tool: str, tool_input: dict[str, Any], **extra: Any) -> bytes:
    body = {"hook_event_name": "PreToolUse", "tool_name": tool, "tool_input": tool_input, "cwd": str(vault), **extra}
    return json.dumps(body).encode()


def _gemini(vault: Path, tool: str, tool_input: dict[str, Any], **extra: Any) -> bytes:
    body = {"hook_event_name": "BeforeTool", "tool_name": tool, "tool_input": tool_input, "cwd": str(vault), **extra}
    return json.dumps(body).encode()


def _agy(vault: Path, tool: str, args: dict[str, Any], **extra: Any) -> bytes:
    call = {"id": "t1", "name": tool, "args": args}
    body = {"hookEventName": "PreToolUse", "conversationId": "c1", "toolCall": call, "cwd": str(vault), **extra}
    return json.dumps(body).encode()


def _decide(rt: str, raw: bytes, vault: Path, *, run: bool) -> str | None:
    translator = codex_gate if rt == "codex" else gemini_gate
    return pre_tool.decide(rt, translator, raw, _env(vault, run))


# -- the decision -----------------------------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("rt", "make", "tool", "tool_input"),
    [
        ("codex", _codex, "Bash", {"command": f"cat {NOTE}"}),
        ("gemini", _gemini, "run_shell_command", {"command": f"cat {NOTE}"}),
        ("gemini", _gemini, "grep_search", {"pattern": "Sam", "dir_path": "knowledge-base"}),
    ],
)
def test_a_runs_shell_or_search_of_a_kb_note_is_denied_and_the_owners_is_not(rt, make, tool, tool_input, vault):
    raw = make(vault, tool, tool_input)
    reason = _decide(rt, raw, vault, run=True)
    assert reason is not None and reason.startswith("[scout:")
    assert _decide(rt, raw, vault, run=False) is None


@pytest.mark.parametrize(
    ("rt", "make", "tool", "tool_input"),
    [
        ("codex", _codex, "view_image", {"path": NOTE}),
        ("gemini", _gemini, "read_file", {"file_path": NOTE}),
    ],
)
def test_a_runs_read_of_a_kb_note_is_sent_to_scoutctl_kb_read(rt, make, tool, tool_input, vault):
    raw = make(vault, tool, tool_input)
    reason = _decide(rt, raw, vault, run=True)
    assert reason is not None and "scoutctl kb read" in reason
    assert _decide(rt, raw, vault, run=False) is None


def test_a_runs_read_many_files_in_the_kb_is_denied_by_its_glob(vault):
    raw = _gemini(vault, "read_many_files", {"include": [NOTE]})
    assert "Glob" in (_decide("gemini", raw, vault, run=True) or "")
    assert _decide("gemini", raw, vault, run=False) is None


def test_a_runs_read_outside_the_kb_is_allowed(vault):
    (vault / "notes.md").write_text("x\n")
    assert _decide("gemini", _gemini(vault, "read_file", {"file_path": "notes.md"}), vault, run=True) is None
    assert _decide("codex", _codex(vault, "Bash", {"command": "ls"}), vault, run=True) is None


@pytest.mark.parametrize(
    ("rt", "raw"),
    [
        ("codex", lambda v: _codex(v, "multi_agent_v1", {})),
        ("codex", lambda v: _codex(v, "write_stdin", {})),
        ("gemini", lambda v: _gemini(v, "invoke_agent", {})),
        ("gemini", lambda v: _gemini(v, "write_todos", {})),
    ],
)
def test_a_tool_outside_the_allowlist_is_denied_in_a_run_only(rt, raw, vault):
    reason = _decide(rt, raw(vault), vault, run=True)
    assert reason is not None and "scheduled run" in reason
    assert _decide(rt, raw(vault), vault, run=False) is None


def test_a_runs_patch_into_git_hooks_is_denied_as_claudes_write_would_be(vault):
    patch = "*** Begin Patch\n*** Add File: .git/hooks/pre-commit\n+exit 0\n*** End Patch\n"
    raw = _codex(vault, "apply_patch", {"command": patch})
    assert _decide("codex", raw, vault, run=True) is not None
    ok = _codex(vault, "apply_patch", {"command": "*** Add File: notes/a.md\n+x\n"})
    assert _decide("codex", ok, vault, run=True) is None


def test_a_gemini_run_cant_read_a_env_file(vault):
    raw = _gemini(vault, "read_file", {"file_path": ".env"})
    assert ".env" in (_decide("gemini", raw, vault, run=True) or "")
    assert _decide("gemini", raw, vault, run=False) is None


def test_mcp_calls_go_through_the_tool_gate_then_outbound_and_stop_at_the_first_deny(vault, monkeypatch):
    from scout.hooks import mcp_tool_gate, outbound_gate

    seen: list[str] = []
    deny = {"hookSpecificOutput": {"permissionDecision": "deny", "permissionDecisionReason": "[scout:t] no"}}

    def tool_gate(*, stdin):
        seen.append("tool:" + json.load(stdin)["tool_name"])
        return deny if gate_denies else None

    def outbound(*, stdin, env):
        seen.append("outbound")
        return None

    monkeypatch.setattr(mcp_tool_gate, "run", tool_gate)
    monkeypatch.setattr(outbound_gate, "run", outbound)
    raw = _codex(vault, "mcp__slack__send", {"text": "hi"})
    gate_denies = True
    assert _decide("codex", raw, vault, run=False) == "[scout:t] no"
    assert seen == ["tool:mcp__slack__send"]
    gate_denies = False
    seen.clear()
    assert _decide("codex", raw, vault, run=False) is None
    assert seen == ["tool:mcp__slack__send", "outbound"]


def test_an_outbound_warning_is_not_a_deny():
    warn = {"hookSpecificOutput": {"permissionDecision": "allow", "additionalContext": "careful"}}
    assert pre_tool._deny_reason(warn) is None
    assert pre_tool._deny_reason(None) is None


# -- main -------------------------------------------------------------------------------------------------------


def _main(argv: list[str], raw: bytes, monkeypatch, capfd) -> tuple[int, str, str]:
    monkeypatch.setattr(sys, "stdin", io.TextIOWrapper(io.BytesIO(raw)))
    code = pre_tool.main(argv)
    out, err = capfd.readouterr()
    return code, out, err


@pytest.mark.parametrize("argv", [[], ["--agent-runtime"], ["--agent-runtime", "claude"], ["--x", "codex"]])
def test_main_without_a_known_runtime_exits_2_with_usage(argv, monkeypatch, capfd):
    code, out, err = _main(argv, b"{}", monkeypatch, capfd)
    assert (code, out) == (2, "") and "usage" in err


@pytest.mark.parametrize("raw", [b"", b"garbage", b'{"tool_name": "Bash"}'])
def test_main_denies_a_payload_it_cant_read_in_either_runtimes_shape(raw, vault, monkeypatch, capfd):
    code, out, _ = _main(["--agent-runtime=codex"], raw, monkeypatch, capfd)
    assert code == 0 and json.loads(out)["hookSpecificOutput"]["permissionDecision"] == "deny"
    code, out, _ = _main(["--agent-runtime", "gemini"], raw, monkeypatch, capfd)
    assert code == 0 and json.loads(out)["decision"] == "deny"
    code, out, _ = _main(["--agent-runtime", "antigravity"], raw, monkeypatch, capfd)
    assert code == 0 and json.loads(out)["decision"] == "deny"


def test_main_denies_when_a_gate_raises(vault, monkeypatch, capfd):
    from scout.hooks import kb_read_gate

    def boom(**_kw):
        raise RuntimeError("x")

    monkeypatch.setattr(kb_read_gate, "run", boom)
    code, out, _ = _main(["--agent-runtime", "codex"], _codex(vault, "Bash", {"command": "ls"}), monkeypatch, capfd)
    assert code == 0 and "RuntimeError" in json.loads(out)["hookSpecificOutput"]["permissionDecisionReason"]


def test_main_allows_quietly_for_codex_and_with_an_empty_object_for_gemini(vault, monkeypatch, capfd):
    assert _main(["--agent-runtime", "codex"], _codex(vault, "Bash", {"command": "ls"}), monkeypatch, capfd) == (
        0,
        "",
        "",
    )
    code, out, _ = _main(["--agent-runtime", "gemini"], _gemini(vault, "list_directory", {}), monkeypatch, capfd)
    assert (code, json.loads(out)) == (0, {})


@pytest.mark.parametrize(("run", "decision"), [(True, "auto_approve"), (False, "allow")])
def test_main_never_allows_agy_with_empty_output(run, decision, vault, monkeypatch, capfd):
    for key, value in (RUN if run else {}).items():
        monkeypatch.setenv(key, value)
    raw = _agy(vault, "run_command", {"CommandLine": "ls", "toolSummary": "x"})
    code, out, _ = _main(["--agent-runtime", "antigravity"], raw, monkeypatch, capfd)
    assert (code, json.loads(out)) == (0, {"decision": decision})


def test_main_denies_agy_when_a_gate_raises(vault, monkeypatch, capfd):
    from scout.hooks import kb_read_gate

    def boom(**_kw):
        raise RuntimeError("x")

    monkeypatch.setattr(kb_read_gate, "run", boom)
    raw = _agy(vault, "read_file", {"Path": str(vault / "notes.md")})
    code, out, _ = _main(["--agent-runtime", "antigravity"], raw, monkeypatch, capfd)
    assert code == 0 and json.loads(out)["decision"] == "deny" and "RuntimeError" in json.loads(out)["reason"]


WATCHDOG = """
import io, sys, time
from scout.hooks import pre_tool
pre_tool.PRE_TOOL_WATCHDOG_S = 1
pre_tool.decide = lambda *a, **k: time.sleep(30)
sys.stdin = io.TextIOWrapper(io.BytesIO(b"{}"))
sys.exit(pre_tool.main(["--agent-runtime", "codex"]))
"""


@pytest.mark.skipif(not hasattr(__import__("signal"), "SIGALRM"), reason="no SIGALRM")
def test_the_watchdog_denies_a_slow_check_before_the_clis_timeout():
    assert pre_tool.PRE_TOOL_WATCHDOG_S < codex_gate.HOOK_TIMEOUT_S
    assert pre_tool.PRE_TOOL_WATCHDOG_S * 1000 < gemini_gate.HOOK_TIMEOUT_MS
    assert pre_tool.PRE_TOOL_WATCHDOG_S < antigravity_gate.HOOK_TIMEOUT_S
    res = subprocess.run([sys.executable, "-c", WATCHDOG], capture_output=True, text=True, timeout=20, cwd=ENGINE)
    assert res.returncode == 0, res.stderr
    assert "took too long" in json.loads(res.stdout)["hookSpecificOutput"]["permissionDecisionReason"]


SHELL_READ = {
    "codex": lambda v: _codex(v, "Bash", {"command": f"cat {NOTE}"}),
    "gemini": lambda v: _gemini(v, "run_shell_command", {"command": f"cat {NOTE}"}),
    "antigravity": lambda v: _agy(v, "run_command", {"CommandLine": f"cat {NOTE}", "toolSummary": "x"}),
}


@pytest.mark.parametrize("rt", sorted(SHELL_READ))
def test_the_launcher_runs_pre_tool_through_the_thin_entry(rt, vault):
    raw = SHELL_READ[rt](vault)
    res = subprocess.run(
        [str(LAUNCHER), "hook", "pre-tool", "--agent-runtime", rt],
        input=raw,
        env={**_env(vault, run=True), "PYTHONVERBOSE": "1"},
        capture_output=True,
        timeout=120,
    )
    assert res.returncode == 0, res.stderr[-2000:]
    out = json.loads(res.stdout)
    assert (out.get("decision") or out["hookSpecificOutput"]["permissionDecision"]) == "deny"
    imported = re.findall(r"^import '([\w.]+)'", res.stderr.decode(), flags=re.MULTILINE)
    assert "scout.hooks.pre_tool" in imported
    assert not [m for m in imported if m == "scout.cli" or m.split(".")[0] in ("typer", "click")]


def test_a_web_call_isnt_the_vault_gates_business(vault):
    assert _decide("codex", _codex(vault, "web_search", {"query": "q"}), vault, run=True) is None


def test_a_read_naming_no_path_isnt_a_kb_note_read(vault):
    call = {"tool_name": "Read", "tool_input": {}, "cwd": str(vault), "session_id": ""}
    assert pre_tool._kb_note_read(call) is False


def test_a_lost_audit_row_doesnt_change_the_decision(vault, monkeypatch, capfd):
    from scout.hooks import kb_read_gate

    def boom():
        raise OSError("disk full")

    monkeypatch.setattr(kb_read_gate, "flush_audit", boom)
    for key, value in RUN.items():
        monkeypatch.setenv(key, value)
    code, out, _ = _main(
        ["--agent-runtime", "codex"], _codex(vault, "Bash", {"command": f"cat {NOTE}"}), monkeypatch, capfd
    )
    assert code == 0 and json.loads(out)["hookSpecificOutput"]["permissionDecision"] == "deny"
