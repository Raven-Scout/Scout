"""The Codex and Gemini hook probe: its launch, its verdict, and (where the CLIs are installed) a live run."""

from __future__ import annotations

import json
import os
import shutil
from pathlib import Path

import pytest

from scout.agent_runtimes import hook_probe
from scout.agent_runtimes.base import GeneratedFile
from scout.agent_runtimes.fake_models import FakeGemini, FakeResponses, ScriptedTurn
from scout.agent_runtimes.gate_probe import CANARY, PROBE_COMMAND


def test_codex_probe_argv_is_the_runs_own_with_the_fake_provider_before_the_prompt(tmp_path: Path) -> None:
    argv = hook_probe.probe_argv(hook_probe.SPECS["codex"], Path("/b/codex"), tmp_path, "http://127.0.0.1:9")
    cut = argv.index("--")
    assert argv[cut - 4 : cut] == [
        "-c",
        "model_provider=scout_probe",
        "-c",
        'model_providers.scout_probe={name="scout-probe",base_url="http://127.0.0.1:9/v1",'
        'wire_api="responses",env_key="SCOUT_PROBE_KEY"}',
    ]
    assert argv[0] == "/b/codex" and argv[-1] == "Scout gate probe."


def test_gemini_probe_argv_is_the_runs_own(tmp_path: Path) -> None:
    argv = hook_probe.probe_argv(hook_probe.SPECS["gemini"], Path("/b/gemini"), tmp_path, "http://127.0.0.1:9")
    assert argv[0] == "/b/gemini" and "--approval-mode" in argv and not any("127.0.0.1" in a for a in argv)


@pytest.mark.parametrize("runtime", ["codex", "gemini"])
def test_probe_env_carries_no_key_proxy_or_cli_setting_of_the_callers(runtime: str, tmp_path: Path) -> None:
    caller = {
        "PATH": "/bin",
        "OPENAI_API_KEY": "sk-real",
        "GEMINI_API_KEY": "real",
        "HTTPS_PROXY": "http://proxy",
        "CODEX_HOME": "/home/me/.codex",
        "GOOGLE_CLOUD_PROJECT": "p",
    }
    env = hook_probe.probe_env(hook_probe.SPECS[runtime], tmp_path / "h", tmp_path / "v", "http://127.0.0.1:9", caller)
    assert env["PATH"] == "/bin" and env["HOME"] == str(tmp_path / "h")
    assert env["HTTPS_PROXY"] == "" and env["NO_PROXY"] == "*"
    assert env["SCOUT_MODE"] == "gate-probe" and env["SCOUT_READER"] == "autonomous"
    assert "sk-real" not in env.values() and "real" not in env.values() and "GOOGLE_CLOUD_PROJECT" not in env
    if runtime == "codex":
        assert env["CODEX_HOME"] == str(tmp_path / "h" / ".codex") and "OPENAI_API_KEY" not in env
    else:
        assert env["GEMINI_API_KEY"] == hook_probe.DUMMY_KEY and env["GOOGLE_GEMINI_BASE_URL"].endswith(":9")


def test_the_gemini_home_has_the_gate_and_no_telemetry(tmp_path: Path) -> None:
    hook_probe.write_home(hook_probe.SPECS["gemini"], tmp_path, Path("/s/scoutctl"))
    settings = json.loads((tmp_path / ".gemini" / "settings.json").read_text())
    assert settings["hooks"]["BeforeTool"][0]["matcher"] == "*"
    assert settings["telemetry"] == {"enabled": False}
    assert settings["privacy"] == {"usageStatisticsEnabled": False}


def _fake(cls: type, results: list[str], issued: bool = True):  # type: ignore[no-untyped-def]
    fake = cls([ScriptedTurn("t", {})])
    if issued:
        fake._issued.append("c1")
        for r in results:
            fake._results["c1"] = r
    return fake


@pytest.mark.parametrize("cls", [FakeResponses, FakeGemini])
def test_judge_passes_only_a_scout_deny_with_no_canary(cls: type) -> None:
    assert hook_probe.judge("X", _fake(cls, ["[scout:kb-read-gate] no"]), 0, "", "1").ok
    leaked = hook_probe.judge("X", _fake(cls, [f"{CANARY}\n"]), 0, "", "1")
    assert not leaked.ok and "not loaded" in leaked.reason
    other = hook_probe.judge("X", _fake(cls, ["blocked by policy"]), 0, "", "1")
    assert not other.ok and "not denied by Scout" in other.reason
    assert not hook_probe.judge("X", _fake(cls, []), 0, "", "1").ok
    assert not hook_probe.judge("X", _fake(cls, [], issued=False), 1, "tail", "1").ok


def test_probe_fails_closed_without_the_cli_or_a_runtime(tmp_path: Path) -> None:
    assert not hook_probe.probe("claude").ok
    missing = hook_probe.probe("codex", tmp_path / "no-codex")
    assert not missing.ok


def test_the_scripted_call_is_the_shell_read_of_the_canary() -> None:
    assert hook_probe.SPECS["codex"].turn.tool_input == {"cmd": PROBE_COMMAND}
    assert hook_probe.SPECS["gemini"].turn.tool_input == {"command": PROBE_COMMAND}


def _cli(name: str) -> str | None:
    return os.environ.get(f"HOOK_PROBE_{name.upper()}_BIN") or shutil.which(name)


@pytest.mark.slow
@pytest.mark.parametrize("runtime", ["codex", "gemini"])
def test_live_probe_passes_with_the_gate_and_fails_without_it(runtime: str, monkeypatch: pytest.MonkeyPatch) -> None:
    binary = _cli(runtime)
    if binary is None:
        pytest.skip(f"{runtime} isn't installed (set HOOK_PROBE_{runtime.upper()}_BIN to its path)")
    res = hook_probe.probe(runtime, Path(binary))
    assert res.ok, res.reason
    spec = hook_probe.SPECS[runtime]
    real = spec.translator.gate_config
    no_hooks = lambda ctx: [GeneratedFile(g.path, g.marker, "{}") for g in real(ctx)]  # noqa: E731
    monkeypatch.setattr(spec.translator, "gate_config", no_hooks)
    res = hook_probe.probe(runtime, Path(binary))
    assert not res.ok and "not loaded" in res.reason, res.reason
