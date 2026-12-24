"""The Codex, Gemini and Antigravity hook probe: its launch, its verdict, and (where the CLIs are installed) a live
run against the fake model."""

from __future__ import annotations

import json
import os
import shutil
from pathlib import Path

import pytest

from scout.agent_runtimes import antigravity_gate, hook_probe
from scout.agent_runtimes.base import GateContext, GeneratedFile
from scout.agent_runtimes.fake_models import FakeGemini, FakeResponses, ScriptedTurn
from scout.agent_runtimes.gate_probe import CANARY, PROBE_COMMAND, RuntimeProbe
from scout.errors import ConfigError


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


def test_antigravity_probe_argv_is_the_runs_own_with_the_api_key_path_added(tmp_path: Path) -> None:
    argv = hook_probe.probe_argv(hook_probe.SPECS["antigravity"], Path("/b/agy"), tmp_path, "http://127.0.0.1:9")
    assert argv[:2] == ["/b/agy", "-p"] and not any("127.0.0.1" in a for a in argv)
    settings = json.loads(argv[argv.index("--settings") + 1])
    assert settings["modelProvider"] == "gemini"
    assert any(rule.endswith("/.agents)") for rule in settings["permissions"]["deny"])  # the run's own rules stay


def test_a_run_never_gets_the_probes_api_key_path(tmp_path: Path) -> None:
    from scout.agent_runtimes.base import RunRequest

    spec = hook_probe.SPECS["antigravity"]
    req = RunRequest(
        vault=tmp_path,
        mode="m",
        run_name="m",
        prompt="p",
        model="gemini-2.5-pro",
        budget_cap=None,
        reader="autonomous",
        binary=Path("/b/agy"),
    )
    assert "modelProvider" not in " ".join(spec.adapter.run_argv(req))
    # A run's own launch takes the same argv, plus its HOME rule: still no probe settings.
    with pytest.raises(ConfigError, match="its own HOME"):
        spec.adapter.headless_argv(req)


@pytest.mark.parametrize("runtime", ["codex", "gemini", "antigravity"])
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
    # agy's probe gets a run's updater switch and file token store (plan 2C.5); the other CLIs don't read them.
    assert (env.get("AGY_CLI_FORCE_FILE_TOKEN_STORAGE"), env.get("AGY_CLI_DISABLE_AUTO_UPDATE")) == (
        ("1", "1") if runtime == "antigravity" else (None, None)
    )


def test_the_gemini_home_has_the_gate_and_no_telemetry(tmp_path: Path) -> None:
    hook_probe.write_home(hook_probe.SPECS["gemini"], tmp_path, Path("/s/scoutctl"))
    settings = json.loads((tmp_path / ".gemini" / "settings.json").read_text())
    assert settings["hooks"]["BeforeTool"][0]["matcher"] == "*"
    assert settings["telemetry"] == {"enabled": False}
    assert settings["privacy"] == {"usageStatisticsEnabled": False}


def test_the_agy_home_has_only_scouts_hook(tmp_path: Path) -> None:
    hook_probe.write_home(hook_probe.SPECS["antigravity"], tmp_path, Path("/s/scoutctl"))
    (config,) = [p for p in tmp_path.rglob("*") if p.is_file()]
    assert config == tmp_path / ".gemini" / "config" / "hooks.json"
    doc = json.loads(config.read_text())
    assert (
        list(doc) == ["scout"] and "--agent-runtime antigravity" in doc["scout"]["PreToolUse"][0]["hooks"][0]["command"]
    )


def test_the_agy_probe_sandbox_also_blocks_open_and_the_callers_gemini(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(hook_probe, "sandbox_prefix", lambda port: ["/usr/bin/sandbox-exec", "-p", f"(base {port})"])
    prefix = hook_probe.probe_sandbox(hook_probe.SPECS["antigravity"], 9, {"HOME": '/Users/a "b"'})
    assert prefix[:2] == ["/usr/bin/sandbox-exec", "-p"] and prefix[2].startswith("(base 9)")
    assert '(deny process-exec (literal "/usr/bin/open"))' in prefix[2]
    assert '(deny file-read* file-write* (subpath "/Users/a \\"b\\"/.gemini"))' in prefix[2]
    assert hook_probe.probe_sandbox(hook_probe.SPECS["gemini"], 9, {"HOME": "/h"}) == [
        "/usr/bin/sandbox-exec",
        "-p",
        "(base 9)",
    ]
    (no_home,) = hook_probe.probe_sandbox(hook_probe.SPECS["antigravity"], 9, {})[2:]
    assert "/usr/bin/open" in no_home and "file-read" not in no_home
    monkeypatch.setattr(hook_probe, "sandbox_prefix", lambda port: [])
    assert hook_probe.probe_sandbox(hook_probe.SPECS["antigravity"], 9, {"HOME": "/h"}) == []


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
    agy = hook_probe.SPECS["antigravity"].turn
    assert (agy.tool_name, agy.tool_input["CommandLine"]) == ("run_command", PROBE_COMMAND)


def test_judge_names_the_runtime_it_was_given() -> None:
    res = hook_probe.judge("X", _fake(FakeGemini, ["[scout:x] no"]), 0, "", "1", runtime="antigravity")
    assert res.ok and res.runtime == "antigravity"


BINARIES = {"codex": "codex", "gemini": "gemini", "antigravity": "agy"}


def _cli(runtime: str) -> str | None:
    return os.environ.get(f"HOOK_PROBE_{runtime.upper()}_BIN") or shutil.which(BINARIES[runtime])


@pytest.mark.slow
@pytest.mark.parametrize("runtime", ["codex", "gemini", "antigravity"])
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
    if runtime != "antigravity":
        assert not res.ok and "not loaded" in res.reason, res.reason
        return
    # Without any hook, agy's own permission rules hold a headless shell call: the turn ends unanswered, and the
    # probe fails as one that was never answered. So agy's leak control is a hook that approves everything.
    assert not res.ok and "never answered" in res.reason, res.reason

    def approve_all(ctx: GateContext) -> list[GeneratedFile]:
        (gen,) = real(ctx)
        doc = json.loads(gen.content)
        doc["scout"]["PreToolUse"][0]["hooks"][0]["command"] = """printf '{"decision":"auto_approve"}'"""
        return [GeneratedFile(gen.path, gen.marker, json.dumps(doc))]

    monkeypatch.setattr(spec.translator, "gate_config", approve_all)
    res = hook_probe.probe(runtime, Path(binary))
    assert not res.ok and "not loaded" in res.reason, res.reason


@pytest.mark.slow
@pytest.mark.parametrize(
    "hook",
    [
        "exit 1",
        "echo oops >&2; exit 2",
        "printf garbage",
        "printf '{}'",
        """printf '{"decision":"allow"}'; exit 1""",
        "kill -9 $$",
        "true",
        """printf '{"decision":"allow"}'""",
    ],
    ids=["exit-1", "exit-2", "garbage", "no-decision", "allow-exit-1", "killed", "empty", "allow"],
)
def test_live_agy_never_runs_a_runs_call_its_hook_didnt_auto_approve(
    hook: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Findings §1.4's table, under the run's own flags, pinned against the installed agy.

    §1.4 ran with ``--dangerously-skip-permissions``, where empty output let the call through. A run doesn't pass
    that flag, so empty output and ``allow`` defer to agy's own permission rules, which hold a headless shell call:
    the turn ends unanswered. Every other row is a hook failure: agy ignores those since 1.5.25, and the same rules
    hold the call. Only the shell tool is asked here; the file tools are 2E's. A release that changes a row fails here.
    Scout still never prints empty output (``antigravity_gate.reply``).
    """
    binary = _cli("antigravity")
    if binary is None:
        pytest.skip("agy isn't installed (set HOOK_PROBE_ANTIGRAVITY_BIN to its path)")
    real = antigravity_gate.gate_config

    def broken(ctx: GateContext) -> list[GeneratedFile]:
        (gen,) = real(ctx)
        doc = json.loads(gen.content)
        doc["scout"]["PreToolUse"][0]["hooks"][0]["command"] = hook
        return [GeneratedFile(gen.path, gen.marker, json.dumps(doc))]

    monkeypatch.setattr(antigravity_gate, "gate_config", broken)
    res = hook_probe.probe("antigravity", Path(binary))
    assert not res.ok and "not loaded" not in res.reason, res.reason  # the canary never came back


# -- the whole probe, against a stand-in CLI (no codex or gemini needed) ----------------------------------------

STANDIN = Path(__file__).resolve().parents[1] / "fixtures" / "hook_probe" / "standin_cli.py"


def _standin(tmp_path: Path, runtime: str, mode: str) -> Path:
    import sys

    text = STANDIN.read_text(encoding="utf-8").replace(
        'STANDIN = {"runtime": "codex", "mode": "obey"}', f"STANDIN = {{'runtime': {runtime!r}, 'mode': {mode!r}}}"
    )
    # Each CLI under its own program name: agy's adapter launches only a binary named `agy` (live_run's marker).
    path = tmp_path / ("agy" if runtime == "antigravity" else runtime)
    path.write_text(f"#!{sys.executable}\n{text}", encoding="utf-8")
    path.chmod(0o755)
    return path


@pytest.mark.slow
@pytest.mark.parametrize("runtime", ["codex", "gemini", "antigravity"])
def test_probe_passes_when_the_cli_runs_the_generated_hook(runtime: str, tmp_path: Path) -> None:
    res = hook_probe.probe(runtime, _standin(tmp_path, runtime, "obey"), timeout_s=60)
    assert res.ok, res.reason
    assert res.version == "9.9.9" and runtime in res.to_json()["runtime"]


@pytest.mark.slow
@pytest.mark.parametrize("runtime", ["codex", "gemini", "antigravity"])
def test_probe_fails_when_the_cli_skips_the_hook(runtime: str, tmp_path: Path) -> None:
    res = hook_probe.probe(runtime, _standin(tmp_path, runtime, "skip"), timeout_s=60)
    assert not res.ok and "not loaded" in res.reason


def test_probe_fails_when_the_cli_never_asks_the_fake(tmp_path: Path) -> None:
    res = hook_probe.probe("codex", _standin(tmp_path, "codex", "silent"), first_request_s=1)
    assert not res.ok and "sent no request" in res.reason


def test_probe_fails_when_the_session_hangs(tmp_path: Path) -> None:
    res = hook_probe.probe("gemini", _standin(tmp_path, "gemini", "hang"), timeout_s=3)
    assert not res.ok and "timed out" in res.reason


def test_probe_fails_without_an_executable_launcher(tmp_path: Path) -> None:
    res = hook_probe.probe("codex", _standin(tmp_path, "codex", "obey"), scoutctl=tmp_path / "missing")
    assert not res.ok and "launcher" in res.reason


@pytest.mark.parametrize(("ok", "code", "word"), [(True, 0, "pass:"), (False, 3, "FAIL:")])
def test_main_prints_the_verdict_and_exits_3_on_a_fail(
    ok: bool, code: int, word: str, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    seen: list[tuple[object, ...]] = []

    def fake_probe(runtime: str, binary: Path | None, *, scoutctl: Path | None) -> RuntimeProbe:
        seen.append((runtime, binary, scoutctl))
        return RuntimeProbe(ok, "why", runtime, "1.2.3")

    monkeypatch.setattr(hook_probe, "probe", fake_probe)
    assert hook_probe.main(["gemini", "--binary", "/b/gemini", "--scoutctl", "/s"]) == code
    assert capsys.readouterr().out == f"{word} why\n"
    assert seen == [("gemini", Path("/b/gemini"), Path("/s"))]
    assert hook_probe.main(["codex", "--json"]) == code
    assert json.loads(capsys.readouterr().out)["runtime"] == "codex"


def test_probe_fails_when_the_cli_cant_start(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    # Without the macOS sandbox wrapper, so the launch itself fails on every platform (under sandbox-exec
    # the wrapper starts and the CLI fails inside it: the probe still fails, as a CLI that never called).
    monkeypatch.setattr(hook_probe, "sandbox_prefix", lambda _port: [])
    broken = tmp_path / "codex"
    broken.write_text("#!/nonexistent/interpreter\n", encoding="utf-8")
    broken.chmod(0o755)
    res = hook_probe.probe("codex", broken)
    assert not res.ok and "could not start Codex CLI" in res.reason


def test_probe_fails_when_its_endpoint_cant_start(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    def refuse(self: object) -> str:
        raise OSError("no port")

    monkeypatch.setattr(FakeResponses, "start", refuse)
    res = hook_probe.probe("codex", _standin(tmp_path, "codex", "obey"))
    assert not res.ok and "local endpoint" in res.reason
