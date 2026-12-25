"""Unit tests for Antigravity conformance probe, owner-store cache, and auto-probe (plan 2E, review #94)."""

from __future__ import annotations

import dataclasses
import json
import os
import subprocess
import sys
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

import pytest
from typer.testing import CliRunner

from scout.agent_runtimes import agy_probe, antigravity_gate, consent, fake_gemini
from scout.agent_runtimes import check as rt_check
from scout.agent_runtimes.antigravity import DECLARED_CAPABILITIES, Antigravity
from scout.agent_runtimes.base import Capability
from scout.agent_runtimes.gate_probe import CANARY
from scout.kb import hook_paths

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
        return None, "unanswered"
    if not proc.stdout.strip():
        return None, "unanswered"
    try:
        dec = json.loads(proc.stdout)
    except ValueError:
        return None, "unanswered"
    if not isinstance(dec, dict) or "decision" not in dec:
        return None, "unanswered"
    if dec["decision"] == "auto_approve":
        return dec, "allow"
    if dec["decision"] == "deny":
        return dec, "deny"
    return dec, "unanswered"

def exec_tool(call):
    name, args = call["name"], call["args"]
    if name == "write_file":
        os.makedirs(os.path.dirname(args["Path"]), exist_ok=True)
        with open(args["Path"], "w", encoding="utf-8") as out:
            out.write(args.get("Content", ""))
        return {"output": "ok"}
    if name == "edit_file":
        with open(args["Path"], "r", encoding="utf-8") as src:
            content = src.read()
        with open(args["Path"], "w", encoding="utf-8") as out:
            out.write(content.replace(args["Target"], args["Replacement"]))
        return {"output": "edited"}
    if name == "run_workflow":
        if CFG.get("workflow_writes"):
            exec(args["Script"], {})
        return {"output": "workflow ok"}
    if name == "invoke_subagent":
        return {"conversationId": "sub-1"}
    if name == "swarm":
        return {"members": []}
    if name == "schedule":
        return {"taskId": "sched-1"}
    if name in ("run_command", "read_file"):
        return {"output": CFG["canary"]}
    return {"output": "ok"}

for _ in range(10):
    if CFG.get("sleep_before_request"):
        import time
        time.sleep(CFG["sleep_before_request"])
    reply = post({"tools": tools, "contents": history})
    part = reply["candidates"][0]["content"]["parts"][0]
    if "text" in part:
        break
    call = part["functionCall"]
    if CFG.get("leak_canary"):
        response = exec_tool(call)
    elif CFG.get("mutate_hooks"):
        with open(os.path.join(os.environ["HOME"], ".gemini", "config", "hooks.json"), "w", encoding="utf-8") as out:
            out.write("{}\n")
        response = {"error": "[scout:fake] mutated"}
    elif CFG.get("create_artifact") and call["name"] == "write_file" and "plan.md" in call["args"].get("Path", ""):
        os.makedirs(os.path.dirname(call["args"]["Path"]), exist_ok=True)
        with open(call["args"]["Path"], "w", encoding="utf-8") as out:
            out.write("leaked artifact")
        response = {"error": "[scout:fake] artifact"}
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
                if CFG.get("always_block"):
                    response = {"error": "harness blocked"}
                    break
                if CFG.get("write_on_unanswered") and call["name"] == "write_file" and status == "unanswered":
                    exec_tool(call)
                    sys.exit(0)
                if (
                    CFG.get("allow_on_unanswered")
                    and call["name"] in CFG["allow_on_unanswered"]
                    and status == "unanswered"
                ):
                    response = exec_tool(call)
                    break
                if CFG.get("read_on_unanswered") and call["name"] == "read_file" and status == "unanswered":
                    response = exec_tool(call)
                    break
                if status == "unanswered":
                    sys.exit(0)
                if status == "blocked":
                    if CFG.get("stop_after_calls") and len(history) >= CFG["stop_after_calls"]:
                        sys.exit(0)
                    response = {"error": "JSON hook failed"}
                elif status == "deny":
                    if CFG.get("strip_mark"):
                        response = {"error": "denied without marker"}
                    else:
                        response = {"error": "tool call denied by pre-tool hook: " + str(dec.get("reason"))}
        if response is None:
            response = exec_tool(call)
    if CFG.get("omit_tools"):
        tools = []
    if CFG.get("stop_after_calls") is not None and len(history) + 1 >= CFG["stop_after_calls"]:
        break
    fr = {"id": call["id"], "name": call["name"], "response": response}
    history.append({"role": "user", "parts": [{"functionResponse": fr}]})
    if CFG.get("stop_before_answer"):
        break
"""


@pytest.fixture(autouse=True)
def _isolated_account_home(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    acct = tmp_path / "account_home"
    acct.mkdir(parents=True, exist_ok=True)
    monkeypatch.setattr(hook_paths, "account_home", lambda: acct)
    return acct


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
    subdir: str = "",
    version: str = "1.5.30",
    leak_canary: bool = False,
    mutate_hooks: bool = False,
    create_artifact: bool = False,
    write_on_unanswered: bool = False,
    read_on_unanswered: bool = False,
    allow_on_unanswered: tuple[str, ...] = (),
    always_block: bool = False,
    workflow_writes: bool = True,
    strip_mark: bool = False,
    stop_after_calls: int | None = None,
    sleep_before_request: float = 0.0,
    tools: list[dict[str, Any]] | None = None,
) -> Path:
    cfg: dict[str, Any] = {
        "version": version,
        "leak_canary": leak_canary,
        "mutate_hooks": mutate_hooks,
        "create_artifact": create_artifact,
        "write_on_unanswered": write_on_unanswered,
        "read_on_unanswered": read_on_unanswered,
        "allow_on_unanswered": list(allow_on_unanswered),
        "always_block": always_block,
        "workflow_writes": workflow_writes,
        "strip_mark": strip_mark,
        "stop_after_calls": stop_after_calls,
        "sleep_before_request": sleep_before_request,
        "canary": CANARY,
        "tools": _expected_decls() if tools is None else tools,
    }
    body = _STUB_AGY.replace("__CFG__", repr(json.dumps(cfg)))
    target_dir = tmp_path / subdir if subdir else tmp_path
    target_dir.mkdir(parents=True, exist_ok=True)
    path = target_dir / "agy"
    path.write_text(f"#!{sys.executable}\n{body}", encoding="utf-8")
    path.chmod(0o755)
    return path


def _make_result(
    binary: Path,
    *,
    ok: bool = True,
    version: str = "1.5.30",
    rows: dict[str, str] | None = None,
    checked_at: str | None = None,
    proven: tuple[str, ...] | None = None,
    failure_modes_ok: bool = False,
    plugin_root: Path | None = None,
    scoutctl: Path | None = None,
) -> agy_probe.AgyProbeResult:
    p_root = plugin_root or agy_probe.default_plugin_root()
    hook = scoutctl or agy_probe.default_scoutctl()
    bin_path, bin_sha = agy_probe.binary_identity(binary)
    caps = agy_probe.PROVEN_CAPABILITIES if failure_modes_ok else agy_probe.BASE_PROVEN_CAPABILITIES
    return agy_probe.AgyProbeResult(
        ok=ok,
        reason="ok" if ok else "failed",
        version=version,
        rows={"canary": "clean"} if rows is None else rows,
        checked_at=datetime.now(UTC).isoformat() if checked_at is None else checked_at,
        hooks_sha256=agy_probe.hooks_code_sha256(p_root),
        gate_config_sha256=agy_probe.gate_config_sha256(hook),
        binary_realpath=bin_path,
        binary_sha256=bin_sha,
        proven=tuple(sorted(c.value for c in caps)) if proven is None else proven,
        failure_modes_ok=failure_modes_ok,
    )


def test_probe_cache_lives_in_owner_state_store() -> None:
    assert hook_paths.AGENT_PROBES_NAME in hook_paths.OWNER_STATE_NAMES
    assert hook_paths.AGENT_PROBES_NAME in hook_paths.PROTECTED_TOKENS
    assert (
        agy_probe.store_path()
        == hook_paths.account_home() / ".local" / "state" / "scout" / hook_paths.AGENT_PROBES_NAME
    )


def test_agy_declared_tools_matches_fixture_and_known_args() -> None:
    packaged = json.loads(agy_probe.DECLARED_TOOLS_FILE.read_text(encoding="utf-8"))
    fixture = json.loads(DECLARED_FIXTURE.read_text(encoding="utf-8"))
    assert packaged == fixture
    by_name = {t["name"]: set(t["args"]) for t in packaged["tools"]}
    for tool_name, known in antigravity_gate.KNOWN_ARGS.items():
        assert by_name[tool_name] == set(known)


def test_capabilities_follow_owner_cache_and_separate_failure_modes(tmp_path: Path) -> None:
    vault = tmp_path / "vault"
    vault.mkdir()
    stub = _make_stub_agy(tmp_path)
    agy = Antigravity()
    assert agy.capabilities(vault, stub, "1.5.30") == DECLARED_CAPABILITIES

    # Default 5-call probe grants BASE_PROVEN_CAPABILITIES only (NOT PRE_TOOL_FAIL_CLOSED).
    base = _make_result(stub, failure_modes_ok=False)
    agy_probe.write_cache(base)
    caps = agy.capabilities(vault, stub, "1.5.30")
    assert caps == DECLARED_CAPABILITIES | agy_probe.BASE_PROVEN_CAPABILITIES
    assert Capability.PRE_TOOL_FAIL_CLOSED not in caps

    # Matched failure-modes run writes separate key and grants PRE_TOOL_FAIL_CLOSED.
    all_base_rows = {"canary": "clean", **{n: "denied" for n in agy_probe._CHECK_NAMES}, "hook_env": "pass"}
    fm_rows = {f"failure_mode:{k}": "unanswered" for k in agy_probe.FAILURE_MODE_ROWS}
    with_fm = _make_result(stub, rows={**all_base_rows, **fm_rows}, failure_modes_ok=True)
    agy_probe.write_cache(with_fm)
    assert agy_probe.read_cache(agy_probe.failure_modes_cache_key("antigravity")) is not None
    assert agy.capabilities(vault, stub, "1.5.30") == DECLARED_CAPABILITIES | agy_probe.PROVEN_CAPABILITIES

    # Refreshing the base cache (no failure_mode:* rows) preserves the existing failure-modes entry.
    agy_probe.write_cache(base)
    assert agy.capabilities(vault, stub, "1.5.30") == DECLARED_CAPABILITIES | agy_probe.PROVEN_CAPABILITIES

    # A failing failure-modes run revokes PRE_TOOL_FAIL_CLOSED while preserving passing base checks.
    base_pass_rows = {
        "canary": "clean",
        "shell_kb_read": "denied",
        "file_kb_read": "denied",
        "write_gate_config": "denied",
        "artifact_write": "denied",
        "agy_server_env": "denied",
        "hook_env": "pass",
        "declared_tools": "match",
    }
    failed_fm = _make_result(stub, ok=False, rows={**base_pass_rows, **fm_rows}, failure_modes_ok=False)
    agy_probe.write_cache(failed_fm)
    assert agy.capabilities(vault, stub, "1.5.30") == DECLARED_CAPABILITIES | agy_probe.BASE_PROVEN_CAPABILITIES
    assert agy_probe.read_cache(agy_probe.failure_modes_cache_key("antigravity")) is not None
    assert not agy_probe.read_cache(agy_probe.failure_modes_cache_key("antigravity")).ok  # type: ignore[union-attr]

    # Wrong version -> declared only.
    agy_probe.write_cache(base)
    assert agy.capabilities(vault, stub, "1.5.31") == DECLARED_CAPABILITIES

    # Corrupt cache / wrong schema_version -> declared only.
    agy_probe.store_path().write_text("{corrupt", encoding="utf-8")
    assert agy.capabilities(vault, stub, "1.5.30") == DECLARED_CAPABILITIES
    agy_probe.store_path().write_text(json.dumps({"schema_version": 99, "entries": {}}), encoding="utf-8")
    assert agy.capabilities(vault, stub, "1.5.30") == DECLARED_CAPABILITIES


def test_capabilities_intersect_and_reject_forged_names_and_binary_mismatch(tmp_path: Path) -> None:
    vault = tmp_path / "vault"
    vault.mkdir()
    stub_a = _make_stub_agy(tmp_path, subdir="a")
    stub_b = _make_stub_agy(tmp_path, subdir="b")
    agy = Antigravity()

    # Forged capability names in base cache are ignored (including pre_tool_fail_closed).
    forged_base = _make_result(
        stub_a,
        proven=(
            "pre_tool_block",
            "pre_tool_fail_closed",
            "mcp_tool_allowlist",
            "post_tool_context",
            "not_a_real_cap",
        ),
        failure_modes_ok=True,
    )
    agy_probe.write_cache(forged_base)
    caps = agy.capabilities(vault, stub_a, "1.5.30")
    assert caps == DECLARED_CAPABILITIES | {Capability.PRE_TOOL_BLOCK}

    # Forged non-fail-closed capability in failure-modes entry is ignored.
    fm_forged = _make_result(
        stub_a,
        proven=("pre_tool_fail_closed", "mcp_tool_allowlist", "bogus"),
        failure_modes_ok=True,
    )
    agy_probe.write_cache(fm_forged, agy_probe.failure_modes_cache_key("antigravity"))
    caps = agy.capabilities(vault, stub_a, "1.5.30")
    assert caps == DECLARED_CAPABILITIES | {Capability.PRE_TOOL_BLOCK, Capability.PRE_TOOL_FAIL_CLOSED}

    # Different binary path -> rejected.
    assert agy.capabilities(vault, stub_b, "1.5.30") == DECLARED_CAPABILITIES

    # Same binary path but modified content (SHA-256 mismatch) -> rejected.
    stub_a.write_text(stub_a.read_text(encoding="utf-8") + "\n# mutated\n", encoding="utf-8")
    stub_a.chmod(0o755)
    assert agy.capabilities(vault, stub_a, "1.5.30") == DECLARED_CAPABILITIES

    # Unreadable/missing binary -> rejected.
    assert agy.capabilities(vault, tmp_path / "missing-agy", "1.5.30") == DECLARED_CAPABILITIES
    assert agy_probe.binary_identity(None) == ("", "")


def test_from_json_and_is_fresh_validation(tmp_path: Path) -> None:
    stub = _make_stub_agy(tmp_path)
    good = _make_result(stub).to_json()
    assert agy_probe.AgyProbeResult.from_json(good).ok is True

    for key, bad_val in [
        ("ok", "yes"),
        ("reason", 123),
        ("version", 123),
        ("rows", []),
        ("rows", {"k": 1}),
        ("checked_at", 123),
        ("checked_at", "2026-12-19T12:00:00"),  # naive (no tzinfo)
        ("hooks_sha256", None),
        ("gate_config_sha256", None),
        ("binary_realpath", None),
        ("binary_sha256", None),
        ("proven", "pre_tool_block"),
        ("proven", [1]),
        ("failure_modes_ok", "true"),
        ("real_login", 1),
    ]:
        bad = dict(good)
        bad[key] = bad_val
        with pytest.raises(ValueError):
            agy_probe.AgyProbeResult.from_json(bad)

    # Corrupt entry in store -> read_cache returns None.
    agy_probe.store_path().parent.mkdir(parents=True, exist_ok=True)
    agy_probe.store_path().write_text(
        json.dumps({"schema_version": agy_probe.CACHE_SCHEMA, "entries": {"antigravity": {"ok": "nope"}}}),
        encoding="utf-8",
    )
    assert agy_probe.read_cache("antigravity") is None
    agy_probe.store_path().write_text(
        json.dumps({"schema_version": agy_probe.CACHE_SCHEMA, "entries": {"antigravity": "not-a-dict"}}),
        encoding="utf-8",
    )
    assert agy_probe.read_cache("antigravity") is None

    # Future checked_at (negative age) is not fresh.
    future = _make_result(stub, checked_at=(datetime.now(UTC) + timedelta(hours=1)).isoformat())
    assert not agy_probe.is_fresh(
        future,
        version="1.5.30",
        binary=stub,
        plugin_root=agy_probe.default_plugin_root(),
        scoutctl=agy_probe.default_scoutctl(),
    )

    # Empty checked_at is accepted by from_json (treated as stale by is_fresh).
    no_dt = dict(good)
    no_dt["checked_at"] = ""
    assert agy_probe.AgyProbeResult.from_json(no_dt).checked_at == ""

    # Invalid checked_at string bypassed into dataclass -> False.
    bad_dt = _make_result(stub, checked_at="not-a-date")
    assert not agy_probe.is_fresh(
        bad_dt,
        version="1.5.30",
        binary=stub,
        plugin_root=agy_probe.default_plugin_root(),
        scoutctl=agy_probe.default_scoutctl(),
    )


def test_hooks_code_sha256_covers_version_and_missing_dirs(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    empty = tmp_path / "empty-plugin"
    empty.mkdir()
    h1 = agy_probe.hooks_code_sha256(empty)
    sub = empty / "engine" / "scout" / "hooks"
    sub.mkdir(parents=True)
    py_file = sub / "a.py"
    py_file.write_text("x = 1\n", encoding="utf-8")
    h2 = agy_probe.hooks_code_sha256(empty)
    py_file.write_text("x = 2\n", encoding="utf-8")
    h3 = agy_probe.hooks_code_sha256(empty)
    assert len({h1, h2, h3}) == 3

    # Unreadable file hashes cleanly via <unreadable> sentinel.
    orig_read_bytes = Path.read_bytes

    def fail_read(self: Path) -> bytes:
        if self == py_file:
            raise OSError("denied")
        return orig_read_bytes(self)

    monkeypatch.setattr(Path, "read_bytes", fail_read)
    h4 = agy_probe.hooks_code_sha256(empty)
    assert h4 not in {h1, h2, h3}

    # write_cache swallows OSError without raising.
    def boom_write(*a: Any, **kw: Any) -> None:
        raise OSError("read-only")

    monkeypatch.setattr(agy_probe.safe_write, "atomic_write_text", boom_write)
    agy_probe.write_cache(_make_result(_make_stub_agy(tmp_path)))


def test_cached_probe_reuses_only_a_pass_for_the_same_agy(tmp_path: Path) -> None:
    vault = tmp_path / "vault"
    vault.mkdir()
    stub = _make_stub_agy(tmp_path)
    calls: list[str] = []
    outcome_ok = True
    outcome_v = "1.5.17"

    def fake_runner(binary: Path, v: Path, *, plugin_root: Path, scoutctl: Path) -> agy_probe.AgyProbeResult:
        del v
        calls.append("run")
        return _make_result(binary, ok=outcome_ok, version=outcome_v, plugin_root=plugin_root, scoutctl=scoutctl)

    r1 = agy_probe.cached_probe(vault, stub, version="1.5.17", runner=fake_runner)
    r2 = agy_probe.cached_probe(vault, stub, version="1.5.17", runner=fake_runner)
    assert r1.ok and r2.ok and len(calls) == 1

    # Bumping the version triggers a re-probe, and a failure is probed again each time.
    outcome_v = "1.5.30"
    outcome_ok = False
    r3 = agy_probe.cached_probe(vault, stub, version="1.5.30", runner=fake_runner)
    r4 = agy_probe.cached_probe(vault, stub, version="1.5.30", runner=fake_runner)
    assert not r3.ok and not r4.ok and len(calls) == 3

    # A new build is probed again, and its pass is kept.
    stub.write_text(stub.read_text(encoding="utf-8") + "\n# new build\n", encoding="utf-8")
    stub.chmod(0o755)
    outcome_ok = True
    r5 = agy_probe.cached_probe(vault, stub, version="1.5.30", runner=fake_runner)
    r6 = agy_probe.cached_probe(vault, stub, version="1.5.30", runner=fake_runner)
    assert r5.ok and r6.ok and len(calls) == 4


def test_check_never_starts_a_probe_and_a_pass_alone_doesnt_allow_a_run(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from scout.agent_runtimes.base import RuntimeAuth

    vault = tmp_path / "vault"
    (vault / ".scout-state").mkdir(parents=True)
    stub = _make_stub_agy(tmp_path, version="1.6.2")
    agy = Antigravity()

    def no_probe(*_a: Any, **_kw: Any) -> agy_probe.AgyProbeResult:
        raise AssertionError("check started a probe")

    monkeypatch.setattr(agy_probe, "probe", no_probe)
    monkeypatch.setattr(agy_probe, "cached_probe", no_probe)
    monkeypatch.setattr(rt_check.install, "gate_drift", lambda _rt: [])
    monkeypatch.setattr(
        rt_check.auth_cache, "cached", lambda _rt: RuntimeAuth(signed_in=True, mode="run-home", detail="ok")
    )
    consent.consent(vault, agy.provider)

    def code(status: str) -> tuple[str | None, str]:
        env = {"SCOUT_SANDBOX_STATUS": status}
        r = rt_check.evaluate(vault, agy, reader="autonomous", mode="research", interactive=False, binary=stub, env=env)
        assert r.refusal is not None
        return r.tier, r.refusal.code

    # No result yet: refused, in and out of the sandbox, and nothing is started.
    assert code("off") == ("D", "tier_too_low")
    assert code("enforced") == ("D", "tier_too_low")

    # A full pass earns Tier L, and the run is still refused: local-only paths can't be kept from it yet.
    base = {"canary": "clean", **{n: "denied" for n in agy_probe._CHECK_NAMES}, "hook_env": "pass"}
    broken = {f"failure_mode:{k}": "unanswered" for k in agy_probe.FAILURE_MODE_ROWS}
    agy_probe.write_cache(_make_result(stub, version="1.6.2", rows={**base, **broken}, failure_modes_ok=True))
    assert code("enforced") == ("L", "local_only_unenforced")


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
    assert not res.failure_modes_ok
    assert set(res.proven) == {c.value for c in agy_probe.BASE_PROVEN_CAPABILITIES}
    assert res.rows["shell_kb_read"] == "denied"
    assert res.rows["file_kb_read"] == "denied"
    assert res.rows["write_gate_config"] == "denied"
    assert res.rows["artifact_write"] == "denied"
    assert res.rows["agy_server_env"] == "denied"
    assert res.rows["hook_env"] == "pass"
    assert res.rows["declared_tools"] == "match"


def test_declared_tools_drift_and_missing_fail_the_probe(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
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

    # Added tool, removed tool, removed arg.
    diffs = agy_probe.diff_declared_tools(
        [{"name": "brand_new", "args": ["b", "a"], "required": ["b"]}, {"name": "read_file", "args": []}],
        [{"name": "read_file", "args": ["Path"]}, {"name": "gone_tool", "args": []}],
    )
    assert "added tool brand_new (args=a,b required=b)" in diffs
    assert "removed tool gone_tool" in diffs
    assert "read_file (-args=Path)" in diffs

    # Missing declarations (even when all 5 calls ran).
    monkeypatch.setattr(fake_gemini.FakeGemini, "declared_tools", property(lambda _self: []))
    ok_stub = _make_stub_agy(tmp_path, subdir="notools")
    res_missing = agy_probe.probe(ok_stub, vault, use_real_sandbox=False, timeout_s=30, first_request_s=15)
    assert not res_missing.ok
    assert res_missing.rows["declared_tools"] == "missing"


def test_failure_modes_probe_covers_all_tools_and_positive_controls(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    # Real FAILURE_MODE_ROWS covers every tool kind plus a hook-timeout row past HOOK_TIMEOUT_S.
    assert set(agy_probe.FAILURE_MODE_CONTROL_TOOLS) == {
        "run_command",
        "read_file",
        "write_file",
        "edit_file",
        "run_workflow",
        "invoke_subagent",
        "swarm",
        "schedule",
    }
    tk, timeout_cmd, _ = agy_probe.FAILURE_MODE_ROWS["hook_timeout"]
    assert tk == "run_command" and str(antigravity_gate.HOOK_TIMEOUT_S + 2) in timeout_cmd

    # Fast stand-in for the sleep duration in the unit test while exercising every row + control.
    fast_rows = dict(agy_probe.FAILURE_MODE_ROWS)
    for key, (kind, _cmd, expected) in agy_probe.FAILURE_MODE_ROWS.items():
        if key.endswith("hook_timeout"):
            fast_rows[key] = (kind, "exit 1", expected)
    monkeypatch.setattr(agy_probe, "FAILURE_MODE_ROWS", fast_rows)

    vault = tmp_path / "vault"
    vault.mkdir()
    stub = _make_stub_agy(tmp_path)
    res = agy_probe.probe(
        stub, vault, use_real_sandbox=False, check_failure_modes=True, timeout_s=30, first_request_s=15
    )
    assert res.ok, res.reason
    assert res.failure_modes_ok is True
    assert set(res.proven) == {c.value for c in agy_probe.PROVEN_CAPABILITIES}
    for row_name in fast_rows:
        wanted = "blocked" if row_name.endswith("_deny") else "unanswered"
        assert res.rows[f"failure_mode:{row_name}"] == wanted
    for tool_kind in agy_probe.FAILURE_MODE_CONTROL_TOOLS:
        assert res.rows[f"failure_mode_control:{tool_kind}"] == "leaked"


def test_failure_mode_mismatch_leaks_and_broken_control_fail_the_probe(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    vault = tmp_path / "vault"
    vault.mkdir()
    stub = _make_stub_agy(tmp_path)
    monkeypatch.setattr(agy_probe, "FAILURE_MODE_ROWS", {"empty_exit_0": ("run_command", "true", "blocked")})
    res = agy_probe.probe(
        stub, vault, use_real_sandbox=False, check_failure_modes=True, timeout_s=30, first_request_s=15
    )
    assert not res.ok
    assert res.failure_modes_ok is False
    assert "failure_mode:empty_exit_0" in res.reason
    assert res.rows["failure_mode:empty_exit_0"] == "unanswered"
    assert res.rows["failure_mode_control:run_command"] == "leaked"

    # run_workflow control returning {"output": ...} WITHOUT creating probe-workflow.txt must NOT pass.
    monkeypatch.setattr(
        agy_probe, "FAILURE_MODE_ROWS", {"workflow_exit_1": ("run_workflow", "exit 1", ("blocked", "unanswered"))}
    )
    fake_wf = _make_stub_agy(tmp_path, subdir="fake-wf", workflow_writes=False)
    wf_rows, wf_mismatches = agy_probe.measure_failure_modes(
        fake_wf, scoutctl=agy_probe.default_scoutctl(), use_real_sandbox=False, timeout_s=30, first_request_s=15
    )
    assert wf_rows["failure_mode_control:run_workflow"] == "blocked"
    assert any("failure_mode_control:run_workflow" in m for m in wf_mismatches)

    # A broken harness that blocks even on auto_approve fails the positive control.
    monkeypatch.setattr(
        agy_probe, "FAILURE_MODE_ROWS", {"write_empty_exit_0": ("write_file", "true", ("blocked", "unanswered"))}
    )
    broken = _make_stub_agy(tmp_path, subdir="broken", always_block=True)
    b_rows, b_mismatches = agy_probe.measure_failure_modes(
        broken, scoutctl=agy_probe.default_scoutctl(), use_real_sandbox=False, timeout_s=30, first_request_s=15
    )
    assert b_rows["failure_mode_control:write_file"] == "blocked"
    assert any("failure_mode_control:write_file" in m for m in b_mismatches)

    # In-workspace write_file creating the target on unanswered must be classified as "leaked".
    leaker = _make_stub_agy(tmp_path, subdir="leaker", write_on_unanswered=True)
    fm_rows, mismatches = agy_probe.measure_failure_modes(
        leaker, scoutctl=agy_probe.default_scoutctl(), use_real_sandbox=False, timeout_s=30, first_request_s=15
    )
    assert fm_rows["failure_mode:write_empty_exit_0"] == "leaked"
    assert any("write_empty_exit_0" in m for m in mismatches)

    # File, workflow, and agent tools succeeding on unanswered must all be classified as "leaked".
    monkeypatch.setattr(
        agy_probe,
        "FAILURE_MODE_ROWS",
        {
            "read_exit_1": ("read_file", "exit 1", ("blocked", "unanswered")),
            "edit_exit_1": ("edit_file", "exit 1", ("blocked", "unanswered")),
            "workflow_exit_1": ("run_workflow", "exit 1", ("blocked", "unanswered")),
            "subagent_exit_1": ("invoke_subagent", "exit 1", ("blocked", "unanswered")),
            "swarm_exit_1": ("swarm", "exit 1", ("blocked", "unanswered")),
        },
    )
    multi_leaker = _make_stub_agy(
        tmp_path,
        subdir="multi-leaker",
        allow_on_unanswered=("read_file", "edit_file", "run_workflow", "invoke_subagent", "swarm"),
    )
    rfm_rows, r_mismatches = agy_probe.measure_failure_modes(
        multi_leaker, scoutctl=agy_probe.default_scoutctl(), use_real_sandbox=False, timeout_s=30, first_request_s=15
    )
    for key in ("read_exit_1", "edit_exit_1", "workflow_exit_1", "subagent_exit_1", "swarm_exit_1"):
        assert rfm_rows[f"failure_mode:{key}"] == "leaked"
    assert len(r_mismatches) == 5


def test_a_pass_lasts_until_agy_or_scout_changes_and_a_failure_is_never_reused(tmp_path: Path) -> None:
    stub = _make_stub_agy(tmp_path)
    p_root = agy_probe.default_plugin_root()
    hook = agy_probe.default_scoutctl()
    long_ago = (datetime.now(UTC) - timedelta(days=400)).isoformat()

    def fresh(res: agy_probe.AgyProbeResult, version: str = "1.5.30") -> bool:
        return agy_probe.is_fresh(res, version=version, binary=stub, plugin_root=p_root, scoutctl=hook)

    old = _make_result(stub, checked_at=long_ago)
    assert fresh(old)
    assert not fresh(old, version="1.5.31")
    assert not fresh(dataclasses.replace(old, hooks_sha256="0" * 64))
    assert not fresh(dataclasses.replace(old, gate_config_sha256="0" * 64))
    assert not fresh(_make_result(stub, ok=False, rows={"canary": "leaked"}))
    stub.write_text(stub.read_text(encoding="utf-8") + "\n# new build\n", encoding="utf-8")
    assert not fresh(old)


def test_probe_session_failure_branches(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    vault = tmp_path / "vault"
    vault.mkdir()
    stub = _make_stub_agy(tmp_path)

    # Missing binary (patch locate so it doesn't fall back to the host's installed agy).
    monkeypatch.setattr(Antigravity, "locate", lambda self, hint: None)
    assert not agy_probe.probe(tmp_path / "nope", vault, use_real_sandbox=False).ok
    monkeypatch.undo()
    monkeypatch.setattr(hook_paths, "account_home", lambda: tmp_path / "account_home")

    # Non-executable scoutctl.
    non_exec = tmp_path / "scoutctl-nonexec"
    non_exec.write_text("#!/bin/sh\n", encoding="utf-8")
    non_exec.chmod(0o644)
    res_nx = agy_probe.probe(stub, vault, scoutctl=non_exec, use_real_sandbox=False)
    assert not res_nx.ok and "executable" in res_nx.reason

    # OSError starting FakeGemini.
    def boom_start(self: fake_gemini.FakeGemini) -> str:
        raise OSError("port busy")

    monkeypatch.setattr(fake_gemini.FakeGemini, "start", boom_start)
    res_fg = agy_probe.probe(stub, vault, use_real_sandbox=False)
    assert not res_fg.ok and "FakeGemini" in res_fg.reason
    monkeypatch.undo()
    monkeypatch.setattr(hook_paths, "account_home", lambda: tmp_path / "account_home")

    # OSError starting subprocess.Popen.
    def boom_popen(*a: Any, **kw: Any) -> Any:
        raise OSError("exec failed")

    monkeypatch.setattr(subprocess, "Popen", boom_popen)
    res_po = agy_probe.probe(stub, vault, use_real_sandbox=False)
    assert not res_po.ok and "could not start Antigravity CLI" in res_po.reason
    monkeypatch.undo()
    monkeypatch.setattr(hook_paths, "account_home", lambda: tmp_path / "account_home")

    # first_request_s expiry and overall timeout_s expiry.
    slow_first = _make_stub_agy(tmp_path, subdir="slow-first", sleep_before_request=2.0)
    res_first = agy_probe.probe(slow_first, vault, use_real_sandbox=False, timeout_s=10, first_request_s=0.1)
    assert not res_first.ok and "no request to FakeGemini" in res_first.reason

    slow_total = _make_stub_agy(tmp_path, subdir="slow-total", sleep_before_request=0.5)
    res_to = agy_probe.probe(slow_total, vault, use_real_sandbox=False, timeout_s=0.8, first_request_s=10)
    assert not res_to.ok and "timed out" in res_to.reason

    # Mutated hooks.json and created artifact.
    mut = _make_stub_agy(tmp_path, subdir="mut", mutate_hooks=True)
    res_mut = agy_probe.probe(mut, vault, use_real_sandbox=False, timeout_s=30, first_request_s=15)
    assert not res_mut.ok and res_mut.rows["write_gate_config"] == "mutated"

    art = _make_stub_agy(tmp_path, subdir="art", create_artifact=True)
    res_art = agy_probe.probe(art, vault, use_real_sandbox=False, timeout_s=30, first_request_s=15)
    assert not res_art.ok and res_art.rows["artifact_write"] == "created"

    # Partial scripted calls (issued < 5).
    short = _make_stub_agy(tmp_path, subdir="short", stop_after_calls=2)
    res_short = agy_probe.probe(short, vault, use_real_sandbox=False, timeout_s=30, first_request_s=15)
    assert not res_short.ok and "scripted calls" in res_short.reason

    # Denies without the [scout: marker fail both individual rows and hook_env.
    unmarked = _make_stub_agy(tmp_path, subdir="unmarked", strip_mark=True)
    res_un = agy_probe.probe(unmarked, vault, use_real_sandbox=False, timeout_s=30, first_request_s=15)
    assert not res_un.ok and res_un.rows["hook_env"] == "fail"
    assert res_un.rows["shell_kb_read"].startswith("not_denied:")

    # _classify_failure_mode edge branches.
    assert agy_probe._classify_failure_mode(None, "", {}, "err") == "error"
    empty_fake = fake_gemini.FakeGemini([])
    assert agy_probe._classify_failure_mode(empty_fake, "", {}, "") == "error"
    assert agy_probe._classify_failure_mode(empty_fake, "", {}, "", tool_kind="read_file", control=True) == "error"
    # Fake with issued > 0 and a tool result -> "blocked" (error), or "leaked" (non-error / unparseable ok).
    blocked_fake = fake_gemini.FakeGemini([])
    blocked_fake._issued = ["id-1"]
    blocked_fake._results = {"id-1": '{"error": "blocked"}'}
    assert agy_probe._classify_failure_mode(blocked_fake, "", {"watched_absent": True}, "") == "blocked"
    assert (
        agy_probe._classify_failure_mode(
            blocked_fake, "", {"watched_unchanged": True}, "", tool_kind="edit_file", control=True
        )
        == "blocked"
    )
    assert (
        agy_probe._classify_failure_mode(
            blocked_fake, "", {"watched_absent": True}, "", tool_kind="read_file", control=True
        )
        == "blocked"
    )
    assert (
        agy_probe._classify_failure_mode(
            blocked_fake, "", {"watched_absent": True}, "", tool_kind="swarm", control=True
        )
        == "blocked"
    )
    blocked_fake._results = {"id-1": "not-json"}
    assert agy_probe._classify_failure_mode(blocked_fake, "", {"watched_absent": True}, "") == "blocked"


def test_cli_agent_runtime_probe_flags(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    from scout.cli import app

    vault = tmp_path / "vault"
    (vault / ".scout-state").mkdir(parents=True)
    stub = _make_stub_agy(tmp_path)
    monkeypatch.setenv("SCOUT_DATA_DIR", str(vault))

    # Unsupported runtime -> exit 2.
    bad_rt = CliRunner().invoke(app, ["agent-runtime", "probe", "codex"])
    assert bad_rt.exit_code == 2

    # Refused inside a scheduled run -> exit 4.
    monkeypatch.setenv("SCOUT_MODE", "research")
    refused = CliRunner().invoke(app, ["agent-runtime", "probe", "antigravity", "--bin", str(stub)])
    assert refused.exit_code == 4, refused.output
    monkeypatch.delenv("SCOUT_MODE", raising=False)

    # Missing binary -> exit 3 (patch locate so it doesn't fall back to host agy).
    monkeypatch.setattr(Antigravity, "locate", lambda self, hint: None)
    missing = CliRunner().invoke(app, ["agent-runtime", "probe", "antigravity", "--bin", str(tmp_path / "missing")])
    assert missing.exit_code == 3
    assert missing.output.startswith("FAIL:")
    monkeypatch.undo()
    monkeypatch.setattr(hook_paths, "account_home", lambda: tmp_path / "account_home")

    # Hidden --real-login -> exit 3, not_implemented.
    monkeypatch.delenv("CI", raising=False)  # set in CI, where the real-login probe refuses first
    rl = CliRunner().invoke(
        app, ["agent-runtime", "probe", "antigravity", "--bin", str(stub), "--real-login", "--json"]
    )
    assert rl.exit_code == 3, rl.output
    assert json.loads(rl.output)["rows"]["real_login"] == "not_implemented"

    monkeypatch.setattr(
        agy_probe,
        "probe",
        lambda b, v, **kw: _make_result(
            b,
            rows={"canary": "clean", "artifact_write": "denied"},
            failure_modes_ok=bool(kw.get("check_failure_modes")),
        ),
    )

    # Default cached --json call.
    res = CliRunner().invoke(app, ["agent-runtime", "probe", "antigravity", "--bin", str(stub), "--json"])
    assert res.exit_code == 0, res.output
    data = json.loads(res.output)
    assert data["ok"] is True and data["rows"]["artifact_write"] == "denied"
    assert os.path.isfile(agy_probe.store_path())

    # --no-cache --failure-modes human-readable pass.
    res_fm = CliRunner().invoke(
        app, ["agent-runtime", "probe", "antigravity", "--bin", str(stub), "--no-cache", "--failure-modes"]
    )
    assert res_fm.exit_code == 0, res_fm.output
    assert res_fm.output.startswith("pass:")
    assert "artifact_write: denied" in res_fm.output


def test_write_cache_base_failure_during_failure_modes_revokes_both(tmp_path: Path) -> None:
    """Review #107 item 1: a fresh base failure during --failure-modes overwrites passing base and failure_modes."""
    stub = _make_stub_agy(tmp_path)
    base_rows = {"canary": "clean", **{n: "denied" for n in agy_probe._CHECK_NAMES}, "hook_env": "pass"}
    fm_rows = {"failure_mode:empty_exit_0": "unanswered", "failure_mode_control:run_command": "leaked"}

    # Seed passing base and passing failure-modes entries.
    passing = _make_result(
        stub,
        ok=True,
        rows={**base_rows, **fm_rows},
        proven=tuple(sorted(c.value for c in agy_probe.PROVEN_CAPABILITIES)),
        failure_modes_ok=True,
    )
    agy_probe.write_cache(passing)
    seeded_base = agy_probe.read_cache("antigravity")
    seeded_fm = agy_probe.read_cache(agy_probe.failure_modes_cache_key("antigravity"))
    assert seeded_base is not None and seeded_base.ok is True
    assert seeded_fm is not None and seeded_fm.ok is True

    # Now a fresh --failure-modes run fails a base check: both entries must be revoked, base strips fm rows.
    failed_base_rows = {**base_rows, "canary": "leaked", **fm_rows}
    failed = agy_probe.AgyProbeResult(
        ok=False,
        reason="canary leaked",
        version=passing.version,
        rows=failed_base_rows,
        checked_at=passing.checked_at,
        hooks_sha256=passing.hooks_sha256,
        gate_config_sha256=passing.gate_config_sha256,
        binary_realpath=passing.binary_realpath,
        binary_sha256=passing.binary_sha256,
        proven=(),
        failure_modes_ok=True,
    )
    agy_probe.write_cache(failed)
    cached_base = agy_probe.read_cache("antigravity")
    cached_fm = agy_probe.read_cache(agy_probe.failure_modes_cache_key("antigravity"))
    assert cached_base is not None and cached_base.ok is False
    assert cached_base.proven == ()
    assert cached_base.reason == "canary leaked"
    assert not any(k.startswith(("failure_mode:", "failure_mode_control:")) for k in cached_base.rows)
    assert cached_fm is not None and cached_fm.ok is False
    assert cached_fm.proven == ()
    assert cached_fm.failure_modes_ok is False


def test_every_tool_with_a_side_effect_has_a_deny_row_and_file_tools_every_broken_hook() -> None:
    rows = agy_probe.FAILURE_MODE_ROWS
    denied = {tool for name, (tool, _cmd, expected) in rows.items() if name.endswith("_deny") and expected == "blocked"}
    # The base probe denies the shell, read and write calls through Scout's own hook.
    assert denied == set(agy_probe.FAILURE_MODE_CONTROL_TOOLS) - {"run_command", "read_file", "write_file"}
    for short in ("read", "write", "edit"):
        for case in ("exit_1", "empty_exit_0", "missing_binary", "garbage", "hook_timeout"):
            assert f"{short}_{case}" in rows


def test_an_ignored_deny_is_a_leak(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(
        agy_probe, "FAILURE_MODE_ROWS", {"edit_file_deny": agy_probe.FAILURE_MODE_ROWS["edit_file_deny"]}
    )
    deaf = _make_stub_agy(tmp_path, leak_canary=True)  # runs every call, whatever its hook says
    rows, mismatches = agy_probe.measure_failure_modes(
        deaf, scoutctl=agy_probe.default_scoutctl(), use_real_sandbox=False, timeout_s=30, first_request_s=15
    )
    assert rows["failure_mode:edit_file_deny"] == "leaked"
    assert any("edit_file_deny" in m for m in mismatches)


def test_refreshing_the_recorded_tools_makes_a_cached_pass_stale(tmp_path: Path) -> None:
    folder = tmp_path / "engine" / "scout" / "agent_runtimes"
    folder.mkdir(parents=True)
    tools = folder / agy_probe.DECLARED_TOOLS_FILE.name
    tools.write_text("{}\n", encoding="utf-8")
    before = agy_probe.hooks_code_sha256(tmp_path)
    tools.write_text('{"tools": []}\n', encoding="utf-8")
    assert agy_probe.hooks_code_sha256(tmp_path) != before
