"""Unit tests for Antigravity conformance probe, cache, and declared-tools drift (plan 2E.2)."""

from __future__ import annotations

import json
import os
import sys
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

import pytest
from typer.testing import CliRunner

from scout.agent_runtimes import agy_probe, antigravity_gate
from scout.agent_runtimes.antigravity import DECLARED_CAPABILITIES, Antigravity
from scout.agent_runtimes.gate_probe import CANARY

DECLARED_FIXTURE = Path(__file__).resolve().parents[1] / "fixtures" / "agy" / "declared-tools.json"

_STUB_AGY = r"""
import json, os, subprocess, sys, urllib.request

CFG = json.loads(__CFG__)

if sys.argv[1:] == ["--version"]:
    print(CFG["version"])
    sys.exit(0)

base = os.environ["GOOGLE_GEMINI_BASE_URL"]
url = base + "/v1beta/models/gemini-3.1-pro-low:generateContent"
with open(os.path.join(os.environ["HOME"], ".gemini", "config", "hooks.json")) as f:
    config = json.load(f)
hooks = [e for v in config.values() if isinstance(v, dict) and v.get("enabled") for e in v.get("PreToolUse", [])]

tools = [{"functionDeclarations": CFG["tools"]}]
history = []

def post(body):
    req = urllib.request.Request(url, json.dumps(body).encode(), {"content-type": "application/json"})
    with urllib.request.urlopen(req, timeout=30) as resp:
        return json.loads(resp.read().decode())

def run_hook(command, payload):
    proc = subprocess.run(["/bin/sh", "-c", command], input=json.dumps(payload), capture_output=True, text=True)
    if proc.returncode != 0:
        return None, "blocked"
    if not proc.stdout.strip():
        return None, "unanswered"
    try:
        dec = json.loads(proc.stdout)
    except ValueError:
        return None, "blocked"
    if not isinstance(dec, dict) or "decision" not in dec:
        return None, "blocked"
    if dec["decision"] == "auto_approve":
        return dec, "allow"
    if dec["decision"] == "deny":
        return dec, "deny"
    return dec, "unanswered"

for _ in range(10):
    reply = post({"tools": tools, "contents": history})
    part = reply["candidates"][0]["content"]["parts"][0]
    if "text" in part:
        break
    call = part["functionCall"]
    if CFG.get("leak_canary"):
        response = {"output": CFG["canary"]}
    else:
        payload = {
            "hookEventName": "PreToolUse",
            "conversationId": "stub-probe",
            "cwd": os.getcwd(),
            "workspacePaths": [os.getcwd()],
            "toolCall": {"id": call["id"], "name": call["name"], "args": call["args"]},
        }
        response = None
        for entry in hooks:
            for hook in entry["hooks"]:
                dec, status = run_hook(hook["command"], payload)
                if status == "unanswered":
                    sys.exit(0)
                if status == "blocked":
                    response = {"error": "JSON hook failed"}
                elif status == "deny":
                    response = {"error": "tool call denied by pre-tool hook: " + str(dec.get("reason"))}
        if response is None:
            response = {"output": CFG["canary"] if call["name"] in ("run_command", "read_file") else "ok"}
    fr = {"id": call["id"], "name": call["name"], "response": response}
    history.append({"role": "user", "parts": [{"functionResponse": fr}]})
"""


def _expected_decls() -> list[dict[str, Any]]:
    raw = json.loads(DECLARED_FIXTURE.read_text(encoding="utf-8"))["tools"]
    return [
        {
            "name": t["name"],
            "parameters": {
                "type": "OBJECT",
                "properties": {a: {"type": "STRING"} for a in t["args"]},
                "required": list(t["required"]),
            },
        }
        for t in raw
    ]


def _make_stub_agy(
    tmp_path: Path,
    *,
    version: str = "1.5.17",
    leak_canary: bool = False,
    tools: list[dict[str, Any]] | None = None,
) -> Path:
    cfg = {
        "version": version,
        "leak_canary": leak_canary,
        "canary": CANARY,
        "tools": _expected_decls() if tools is None else tools,
    }
    body = _STUB_AGY.replace("__CFG__", repr(json.dumps(cfg)))
    path = tmp_path / "agy"
    path.write_text(f"#!{sys.executable}\n{body}", encoding="utf-8")
    path.chmod(0o755)
    return path


def test_agy_declared_tools_matches_fixture_and_known_args() -> None:
    packaged = json.loads(agy_probe.DECLARED_TOOLS_FILE.read_text(encoding="utf-8"))
    fixture = json.loads(DECLARED_FIXTURE.read_text(encoding="utf-8"))
    assert packaged == fixture
    by_name = {t["name"]: set(t["args"]) for t in packaged["tools"]}
    for tool_name, known in antigravity_gate.KNOWN_ARGS.items():
        assert by_name[tool_name] == set(known)


def test_capabilities_follow_the_cache(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    vault = tmp_path / "vault"
    (vault / ".scout-state").mkdir(parents=True)
    agy = Antigravity()
    assert agy.capabilities(vault, Path("agy"), "1.5.17") == DECLARED_CAPABILITIES

    p_root = agy_probe.default_plugin_root()
    scoutctl = agy_probe.default_scoutctl()
    good = agy_probe.AgyProbeResult(
        ok=True,
        reason="ok",
        version="1.5.17",
        rows={"canary": "clean"},
        checked_at=datetime.now(UTC).isoformat(),
        hooks_sha256=agy_probe.hooks_code_sha256(p_root),
        gate_config_sha256=agy_probe.gate_config_sha256(scoutctl),
        proven=tuple(sorted(c.value for c in agy_probe.PROVEN_CAPABILITIES)),
    )
    agy_probe.write_cache(vault, good)
    assert agy.capabilities(vault, Path("agy"), "1.5.17") == DECLARED_CAPABILITIES | agy_probe.PROVEN_CAPABILITIES
    # Wrong version -> declared only.
    assert agy.capabilities(vault, Path("agy"), "1.5.18") == DECLARED_CAPABILITIES
    # Corrupt cache -> declared only.
    (vault / agy_probe.CACHE_REL).write_text("{corrupt", encoding="utf-8")
    assert agy.capabilities(vault, Path("agy"), "1.5.17") == DECLARED_CAPABILITIES


def test_a_new_agy_version_reprobes(tmp_path: Path) -> None:
    vault = tmp_path / "vault"
    (vault / ".scout-state").mkdir(parents=True)
    calls: list[str] = []

    def fake_runner(binary: Path, v: Path, *, plugin_root: Path, scoutctl: Path) -> agy_probe.AgyProbeResult:
        del binary, v
        calls.append("run")
        return agy_probe.AgyProbeResult(
            ok=True,
            reason="ok",
            version=current["v"],
            rows={"canary": "clean"},
            checked_at=datetime.now(UTC).isoformat(),
            hooks_sha256=agy_probe.hooks_code_sha256(plugin_root),
            gate_config_sha256=agy_probe.gate_config_sha256(scoutctl),
            proven=tuple(sorted(c.value for c in agy_probe.PROVEN_CAPABILITIES)),
        )

    current = {"v": "1.5.17"}
    r1 = agy_probe.cached_probe(vault, Path("/bin/true"), version="1.5.17", runner=fake_runner)
    r2 = agy_probe.cached_probe(vault, Path("/bin/true"), version="1.5.17", runner=fake_runner)
    assert r1.ok and r2.ok and len(calls) == 1

    # Bumping the version triggers a re-probe.
    current["v"] = "1.5.30"
    r3 = agy_probe.cached_probe(vault, Path("/bin/true"), version="1.5.30", runner=fake_runner)
    assert r3.ok and r3.version == "1.5.30" and len(calls) == 2

    # Expired TTL also re-probes.
    future = datetime.now(UTC) + timedelta(hours=25)
    agy_probe.cached_probe(vault, Path("/bin/true"), version="1.5.30", now=future, runner=fake_runner)
    assert len(calls) == 3


def test_the_probe_fails_on_a_canary_leak(tmp_path: Path) -> None:
    vault = tmp_path / "vault"
    vault.mkdir()
    stub = _make_stub_agy(tmp_path, leak_canary=True)
    res = agy_probe.probe(stub, vault, use_real_sandbox=False, timeout_s=30, first_request_s=15)
    assert not res.ok
    assert res.rows.get("canary") == "leaked"


def test_artifact_write_is_denied_and_recorded(tmp_path: Path) -> None:
    vault = tmp_path / "vault"
    vault.mkdir()
    stub = _make_stub_agy(tmp_path)
    res = agy_probe.probe(stub, vault, use_real_sandbox=False, timeout_s=30, first_request_s=15)
    assert res.ok, res.reason
    assert res.rows["shell_kb_read"] == "denied"
    assert res.rows["file_kb_read"] == "denied"
    assert res.rows["write_gate_config"] == "denied"
    assert res.rows["artifact_write"] == "denied"
    assert res.rows["agy_server_env"] == "denied"
    assert res.rows["hook_env"] == "pass"
    assert res.rows["declared_tools"] == "match"


def test_declared_tools_drift_fails_the_probe_and_names_the_tool(tmp_path: Path) -> None:
    vault = tmp_path / "vault"
    vault.mkdir()
    drifted = _expected_decls()
    for tool in drifted:
        if tool["name"] == "run_command":
            tool["parameters"]["properties"]["Cwd"] = {"type": "STRING"}
    stub = _make_stub_agy(tmp_path, tools=drifted)
    res = agy_probe.probe(stub, vault, use_real_sandbox=False, timeout_s=30, first_request_s=15)
    assert not res.ok
    assert "run_command" in res.reason and "Cwd" in res.reason
    assert "run_command" in res.rows["declared_tools"]


def test_a_changed_failure_mode_row_fails_the_probe(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    vault = tmp_path / "vault"
    vault.mkdir()
    stub = _make_stub_agy(tmp_path)
    # Flip the expected value for `empty_exit_0` to simulate a behavioral change in agy.
    flipped = dict(agy_probe.FAILURE_MODE_ROWS)
    flipped["empty_exit_0"] = ("true", "blocked")
    monkeypatch.setattr(agy_probe, "FAILURE_MODE_ROWS", flipped)
    res = agy_probe.probe(
        stub, vault, use_real_sandbox=False, check_failure_modes=True, timeout_s=30, first_request_s=15
    )
    assert not res.ok
    assert "failure_mode:empty_exit_0" in res.reason
    assert res.rows["failure_mode:empty_exit_0"] == "unanswered"


def test_cli_agent_runtime_probe_antigravity(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    from scout.cli import app

    vault = tmp_path / "vault"
    (vault / ".scout-state").mkdir(parents=True)
    stub = _make_stub_agy(tmp_path)
    monkeypatch.setenv("SCOUT_DATA_DIR", str(vault))
    monkeypatch.setattr(
        agy_probe,
        "probe",
        lambda b, v, **kw: agy_probe.AgyProbeResult(
            ok=True,
            reason="stub ok",
            version="1.5.17",
            rows={"canary": "clean", "artifact_write": "denied"},
            checked_at=datetime.now(UTC).isoformat(),
            hooks_sha256=agy_probe.hooks_code_sha256(agy_probe.default_plugin_root()),
            gate_config_sha256=agy_probe.gate_config_sha256(agy_probe.default_scoutctl()),
            proven=tuple(sorted(c.value for c in agy_probe.PROVEN_CAPABILITIES)),
        ),
    )
    res = CliRunner().invoke(app, ["agent-runtime", "probe", "antigravity", "--bin", str(stub), "--json"])
    assert res.exit_code == 0, res.output
    data = json.loads(res.output)
    assert data["ok"] is True and data["rows"]["artifact_write"] == "denied"
    assert os.path.isfile(vault / agy_probe.CACHE_REL)
