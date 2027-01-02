"""Integration: the runners launch through `scoutctl agent-runtime` (spec 2026-11-13 §8.2; plan Task 1.4).

Two harnesses:

- **Stub scoutctl** (answers per test) with a stub ``claude-with-retry.sh`` that
  records its argv: resolve, check and the refusal and fallback branches.
- **The real thing, end to end**: each rendered runner, the real wrapper, the real
  engine (``python -P -m scout.cli``) and a stub ``claude`` that records its argv,
  environment and cwd. Only ``gates probe`` is stubbed (a stub claude can't fire the
  real hooks). The run through ``agent-runtime exec`` must reach claude exactly as the
  runner's direct launch does (the engine-without-the-command branch, today's line).
"""

from __future__ import annotations

import json
import os
import re
import shlex
import subprocess
import sys
from pathlib import Path

import pytest

from tests._gate_probe import runner_state_env
from tests._retry_wrapper import write_retry_wrapper

PLUGIN = Path(__file__).resolve().parents[2].parent
TEMPLATES = PLUGIN / "templates"
ENGINE = PLUGIN / "engine"

RUNNERS = [
    ("run-scout.sh.tmpl", "midday-consolidation"),
    ("run-dreaming.sh.tmpl", "dreaming-nightly"),
    ("run-research.sh.tmpl", "research"),
]


def _render(tmpl: Path, scout_dir: Path, scoutctl: str, claude: str) -> Path:
    text = tmpl.read_text(encoding="utf-8")
    for placeholder, value in {
        "{{SCOUT_DIR}}": str(scout_dir),
        "{{CLAUDE_BIN}}": claude,
        "{{SCOUTCTL_BIN}}": scoutctl,
        "{{INSTANCE_NAME_LOWER}}": "scout",
        "{{INSTANCE_NAME}}": "Scout",
        "{{MAX_BUDGET}}": "25",
        "{{USER_NAME}}": "Alex",
        "{{USER_SLACK_ID}}": "U0123456789",
    }.items():
        text = text.replace(placeholder, value)
    assert "{{" not in text, f"unrendered placeholder left in {tmpl.name}"
    out = scout_dir / tmpl.name.removesuffix(".tmpl")
    out.write_text(text, encoding="utf-8")
    out.chmod(0o755)
    scripts = scout_dir / "scripts"
    scripts.mkdir(parents=True, exist_ok=True)
    for name in ("scout-lock.sh", "run-outcome.sh"):
        body = (TEMPLATES / "scripts" / f"{name}.tmpl").read_text(encoding="utf-8")
        for placeholder, value in {
            "{{INSTANCE_NAME}}": "Scout",
            "{{SCOUT_DIR}}": str(scout_dir),
            "{{SCOUTCTL_BIN}}": scoutctl,
        }.items():
            body = body.replace(placeholder, value)
        (scripts / name).write_text(body, encoding="utf-8")
        (scripts / name).chmod(0o755)
    return out


def _env(slot_key: str, **extra: str) -> dict[str, str]:
    # No CLAUDE_* from the caller: a Claude Code shell sets some (CLAUDE_CODE_DISABLE_TERMINAL_TITLE …), a
    # scheduler doesn't, and the gate probe's cache is keyed on them.
    env = {k: v for k, v in os.environ.items() if not k.startswith(("SCOUT_", "PYTEST_", "CLAUDE_", "CLAUDECODE"))}
    env.update(
        SCOUT_RUN_SANDBOX="off",  # the write sandbox has its own kernel tests; here it would need real claude
        SCOUT_FORCE_MODE=slot_key,
        SCOUT_NO_CAFFEINATE="1",
        SCOUT_RETRY_DISABLE="1",
    )
    env.update(extra)
    return env


def _log(scout_dir: Path) -> str:
    return "\n".join(p.read_text(encoding="utf-8") for p in sorted((scout_dir / ".scout-logs").glob("*.log")))


def _outcomes(scout_dir: Path) -> list[dict[str, object]]:
    path = scout_dir / ".scout-logs" / "run-outcomes.jsonl"
    if not path.exists():
        return []
    return [json.loads(line) for line in path.read_text(encoding="utf-8").splitlines() if line.strip()]


# -- stub scoutctl ------------------------------------------------------------------------------------------


def _stub_scoutctl(
    tmp_path: Path,
    *,
    resolve: str | None = "claude-code",
    check_rc: int = 0,
    home: str = "exit 0",
    sandbox: str = "exit 0",
) -> tuple[Path, Path]:
    calls = tmp_path / "scoutctl.calls"
    script = tmp_path / "bin" / "scoutctl"
    script.parent.mkdir(parents=True, exist_ok=True)
    answer = f'echo "{resolve}"; exit 0' if resolve is not None else 'echo "error: bad config" >&2; exit 1'
    script.write_text(
        "#!/bin/bash\n"
        f'echo "$*" >> "{calls}"\n'
        f'if [ "$1 $2" = "agent-runtime resolve" ]; then {answer}; fi\n'
        f'if [ "$1 $2 $3" = "agent-runtime home prepare" ]; then {home}; fi\n'
        f'if [ "$1 $2" = "agent-runtime check" ] && [ {check_rc} -ne 0 ]; then '
        f'echo "[scout:agent-runtime] endpoint_unavailable: stub"; exit {check_rc}; fi\n'
        'if [ "$1 $2" = "model resolve" ]; then echo sonnet; exit 0; fi\n'
        f'if [ "$1 $2" = "sandbox profile" ]; then {sandbox}; fi\n'
        "exit 0\n",
        encoding="utf-8",
    )
    script.chmod(0o755)
    return script, calls


# An enforced write sandbox: another runtime runs only under one (#900 review, N3).
ENFORCED = "printf '(version 1)\\n(allow default)\\n'; exit 0"


def _sandboxed_env(slot_key: str) -> dict[str, str]:
    env = _env(slot_key)
    env.pop("SCOUT_RUN_SANDBOX")
    return env


def _stub_wrapper(scout_dir: Path) -> Path:
    argv_file = scout_dir / "wrapper.argv"
    stub = scout_dir / "scripts" / "claude-with-retry.sh"
    stub.parent.mkdir(parents=True, exist_ok=True)
    stub.write_text(
        "#!/bin/bash\n"
        f'printf \'%s\\n\' "$@" > "{argv_file}"\n'
        f'printf \'%s\\n\' "${{SCOUT_AGENT_BIN-<unset>}}" "${{SCOUT_AGENT_RUNTIME-<unset>}}" '
        f'"${{SCOUT_RUN_AWAKE_STARTED-<unset>}}" > "{argv_file}.env"\n'
        f'printf \'%s\\n\' "${{SCOUT_AGENT_HOME-<unset>}}" > "{argv_file}.home"\n'
        "exit 0\n",
        encoding="utf-8",
    )
    stub.chmod(0o755)
    return argv_file


def _setup(tmp_path: Path, name: str, **stub: object) -> tuple[Path, Path, Path, Path]:
    scout_dir = tmp_path / "Scout"
    scout_dir.mkdir()
    scoutctl, calls = _stub_scoutctl(tmp_path, **stub)  # type: ignore[arg-type]
    script = _render(TEMPLATES / name, scout_dir, str(scoutctl), "/opt/claude/bin/claude")
    argv_file = _stub_wrapper(scout_dir)
    return scout_dir, script, calls, argv_file


@pytest.mark.parametrize(("name", "slot_key"), RUNNERS)
def test_runner_launches_through_exec(tmp_path: Path, name: str, slot_key: str) -> None:
    scout_dir, script, calls, argv_file = _setup(tmp_path, name)
    result = subprocess.run([str(script)], env=_env(slot_key), capture_output=True, text=True, timeout=60)
    assert result.returncode == 0, result.stderr + _log(scout_dir)
    argv = argv_file.read_text(encoding="utf-8").splitlines()
    scoutctl = str(tmp_path / "bin" / "scoutctl")
    assert argv[1:11] == [
        scoutctl,
        "agent-runtime",
        "exec",
        "--runtime",
        "claude-code",
        "--bin",
        "/opt/claude/bin/claude",
        "--model",
        "sonnet",
        "--max-budget-usd",
    ]
    assert argv[11] == "25"
    assert argv[12] == "--name" and argv[13].startswith(f"scout-{slot_key}-")
    assert argv[14] == "-p"
    agent_bin, runtime, awake_start = Path(f"{argv_file}.env").read_text(encoding="utf-8").splitlines()
    assert (agent_bin, runtime) == ("/opt/claude/bin/claude", "claude-code")
    assert awake_start.split()[0] == "awake" and awake_start.split()[1].isdigit()
    log_calls = calls.read_text(encoding="utf-8")
    assert f"agent-runtime resolve --slot {slot_key}" in log_calls
    assert f"agent-runtime check --slot {slot_key} --runtime claude-code --bin /opt/claude/bin/claude" in log_calls
    # The runtime is resolved before the gate probe and checked after it, and the model for claude-code is
    # resolved as before. Claude Code's probe is the same call as before #652 (no --runtime).
    assert log_calls.index("agent-runtime resolve") < log_calls.index("gates probe")
    assert log_calls.index("gates probe") < log_calls.index("agent-runtime check")
    assert f"gates probe --cached --vault {scout_dir} --claude-bin /opt/claude/bin/claude\n" in log_calls
    assert f"model resolve --slot {slot_key}\n" in log_calls
    assert "=== agent runtime: claude-code ===" in _log(scout_dir)
    # The run-outcome row names the runtime and the run's awake length (spec §8.2, §8.6).
    row = _outcomes(scout_dir)[-1]
    assert row["agent_runtime"] == "claude-code"
    assert "agent_runtime_fallback" not in row
    assert isinstance(row["awake_s"], int) and 0 <= row["awake_s"] < 120


@pytest.mark.parametrize(("name", "slot_key"), [*RUNNERS, ("run-respond.sh.tmpl", "respond")])
def test_runner_names_another_runtime_to_the_gate_probe_and_the_sandbox(
    tmp_path: Path, name: str, slot_key: str
) -> None:
    """#652 S6: the probe and the sandbox profile are the run's runtime's, not claude's."""
    scout_dir, script, calls, _argv = _setup(tmp_path, name, resolve="antigravity")
    env = _env(slot_key)
    env.pop("SCOUT_RUN_SANDBOX")  # so the runner asks for a profile (the stub's empty one is then a skip)
    result = subprocess.run([str(script)], env=env, capture_output=True, text=True, timeout=60)
    assert result.returncode == 0, result.stderr
    log_calls = calls.read_text(encoding="utf-8")
    probe = f"gates probe --cached --vault {scout_dir} --claude-bin /opt/claude/bin/claude --runtime antigravity\n"
    assert probe in log_calls, log_calls
    assert f"sandbox profile --vault {scout_dir} --runtime antigravity\n" in log_calls, log_calls


@pytest.mark.parametrize(("name", "slot_key"), [*RUNNERS, ("run-respond.sh.tmpl", "respond")])
def test_runner_asks_for_claude_codes_sandbox_as_before(tmp_path: Path, name: str, slot_key: str) -> None:
    scout_dir, script, calls, _argv = _setup(tmp_path, name)
    env = _env(slot_key)
    env.pop("SCOUT_RUN_SANDBOX")
    result = subprocess.run([str(script)], env=env, capture_output=True, text=True, timeout=60)
    assert result.returncode == 0, result.stderr
    assert f"sandbox profile --vault {scout_dir}\n" in calls.read_text(encoding="utf-8")


@pytest.mark.parametrize(("name", "slot_key"), RUNNERS)
def test_runner_resolve_failure_falls_back_to_claude_code(tmp_path: Path, name: str, slot_key: str) -> None:
    scout_dir, script, calls, argv_file = _setup(tmp_path, name, resolve=None)
    result = subprocess.run([str(script)], env=_env(slot_key), capture_output=True, text=True, timeout=60)
    assert result.returncode == 0, result.stderr
    log = _log(scout_dir)
    assert "agent runtime resolve failed — running on claude-code" in log
    assert "error: bad config" in log
    assert "--runtime claude-code" in calls.read_text(encoding="utf-8")
    assert argv_file.exists()
    # #652 S7: the row says so, for run health, not only the log.
    row = _outcomes(scout_dir)[-1]
    assert (row["agent_runtime"], row["agent_runtime_fallback"]) == ("claude-code", "resolve_failed")


def _slot(scout_dir: Path, slot_key: str, runtime: str | None, *, also: str = "") -> None:
    (scout_dir / ".scout-state").mkdir(exist_ok=True)
    line = f"    agent_runtime: {runtime}\n" if runtime else ""
    (scout_dir / ".scout-state" / "schedule.yaml").write_text(
        f"schema_version: 1\nslots:\n{also}  {slot_key}:\n    type: research\n{line}    weekdays: [Mon]\n"
        "  zz-last:\n    type: manual\n",
        encoding="utf-8",
    )


def _consent(tmp_path: Path, vault: Path, provider: str = "local") -> None:
    """The owner's consent record, in the run's HOME, for *vault*."""
    record = tmp_path / "home" / ".local" / "state" / "scout" / "provider-consent.json"
    record.parent.mkdir(parents=True, exist_ok=True)
    entry = {"consented_at": "2026-12-12T00:00:00Z"}
    if provider == "local":
        entry |= {"endpoint": "http://127.0.0.1:9931", "model": "inkling-2-mini"}
    record.write_text(json.dumps({"schema": 1, "vaults": {str(vault.resolve()): {"providers": {provider: entry}}}}))


def _run_unresolved(tmp_path: Path, script: Path, slot_key: str, **extra: str) -> None:
    """A run whose runtime the engine can't resolve, with a HOME of its own for the consent record."""
    (tmp_path / "home").mkdir(exist_ok=True)
    env = _env(slot_key, HOME=str(tmp_path / "home"), **extra)
    # Some callers start the real engine several times: 4 s alone, 45 s on a loaded macOS runner.
    result = subprocess.run([str(script)], env=env, capture_output=True, text=True, timeout=120)
    assert result.returncode == 0, result.stderr


def _assert_skipped_local(scout_dir: Path, calls: Path, argv_file: Path) -> dict[str, object]:
    assert not argv_file.exists(), "a slot set to a local model must never start on Claude Code"
    log = _log(scout_dir)
    assert "local_unresolved" in log and "running on claude-code" not in log
    assert "gates probe" not in calls.read_text(encoding="utf-8")
    row = _outcomes(scout_dir)[-1]
    assert (row["outcome"], row["runtime_refusal"]) == ("skipped_runtime", "local_unresolved")
    assert "agent_runtime_fallback" not in row
    return row


@pytest.mark.parametrize(("name", "slot_key"), [*RUNNERS, ("run-respond.sh.tmpl", "respond")])
def test_a_typo_in_a_local_slots_runtime_skips_the_run(tmp_path: Path, name: str, slot_key: str) -> None:
    scout_dir, script, calls, argv_file = _setup(tmp_path, name, resolve=None)
    _slot(scout_dir, slot_key, "claude-code-locl")
    _run_unresolved(tmp_path, script, slot_key)
    row = _assert_skipped_local(scout_dir, calls, argv_file)
    assert row["agent_runtime"] == "claude-code-local"


@pytest.mark.parametrize(
    "case", ["slot", "quoted", "one line", "default", "environment", "no command", "broken yaml", "wrong answer"]
)
def test_an_engine_that_cant_resolve_a_local_slot_skips_the_run(tmp_path: Path, case: str) -> None:
    """An engine from before the runtime (exit 1), or before the command (exit 2), wherever the id is set."""
    scout_dir, script, calls, argv_file = _setup(
        tmp_path, "run-research.sh.tmpl", resolve="two words" if case == "wrong answer" else None
    )
    extra: dict[str, str] = {}
    _slot(scout_dir, "research", "claude-code-local" if case in ("slot", "no command", "wrong answer") else None)
    schedule, config = scout_dir / ".scout-state" / "schedule.yaml", scout_dir / "scout-config.yaml"
    if case == "quoted":
        _slot(scout_dir, "research", '"Claude-Code-Local"  # on this Mac')
    elif case == "one line":
        text = "slots:\n  research: {type: research, agent_runtime: claude-code-local, weekdays: [Mon]}\n"
        schedule.write_text(text, encoding="utf-8")
    elif case == "default":
        config.write_text("agent_runtimes:\n  # the default\n  default: claude-code-local\n", encoding="utf-8")
    elif case == "environment":
        extra["SCOUT_AGENT_RUNTIME"] = "claude-code-local"
    elif case == "broken yaml":
        config.write_text("agent_runtimes:\n  default: claude-code-local\nbudget: [1, {\n", encoding="utf-8")
    elif case == "no command":
        scoutctl = tmp_path / "bin" / "scoutctl"
        scoutctl.write_text(scoutctl.read_text(encoding="utf-8").replace("exit 1; fi", "exit 2; fi", 1))
    _run_unresolved(tmp_path, script, "research", **extra)
    _assert_skipped_local(scout_dir, calls, argv_file)


@pytest.mark.skipif(os.geteuid() == 0, reason="root reads every file")
@pytest.mark.parametrize("consented", [True, False])
def test_an_unreadable_config_skips_only_where_a_local_model_is_consented_to(tmp_path: Path, consented: bool) -> None:
    """The runner can't see what the slot was set to. A consent to a local model means it may be that; with none,
    no local run was ever allowed here, so it falls back as before."""
    scout_dir, script, calls, argv_file = _setup(tmp_path, "run-research.sh.tmpl", resolve=None)
    _slot(scout_dir, "research", None)
    config = scout_dir / "scout-config.yaml"
    config.write_text("agent_runtimes:\n  default: claude-code-local\n", encoding="utf-8")
    config.chmod(0)
    _consent(tmp_path, scout_dir, "local" if consented else "openai")
    try:
        _run_unresolved(tmp_path, script, "research")
    finally:
        config.chmod(0o600)
    if consented:
        assert "agent_runtime" not in _assert_skipped_local(scout_dir, calls, argv_file)
    else:
        assert argv_file.exists()
        assert _outcomes(scout_dir)[-1]["agent_runtime_fallback"] == "resolve_failed"


@pytest.mark.parametrize("consent", ["none", "another vault's", "this vault's"])
@pytest.mark.parametrize("runtime", ["antigravty", "codexx", "claude-code", "claude-code-2", None])
def test_every_other_slot_still_falls_back(tmp_path: Path, runtime: str | None, consent: str) -> None:
    """Even beside a slot set to a local model. With one consented to for this vault, only a slot whose own name says
    it is another runtime's does."""
    scout_dir, script, _calls, argv_file = _setup(tmp_path, "run-research.sh.tmpl", resolve=None)
    _slot(scout_dir, "research", runtime, also="  night:\n    type: research\n    agent_runtime: claude-code-locl\n")
    if consent != "none":
        _consent(tmp_path, scout_dir if consent == "this vault's" else tmp_path / "other")
    _run_unresolved(tmp_path, script, "research")
    if consent == "this vault's" and runtime in ("claude-code-2", None):
        _assert_skipped_local(scout_dir, _calls, argv_file)
        return
    assert argv_file.exists()
    row = _outcomes(scout_dir)[-1]
    assert (row["agent_runtime"], row["agent_runtime_fallback"]) == ("claude-code", "resolve_failed")


@pytest.mark.parametrize("default", ["", "agent_runtimes:\n  default: claude-code\n"])
@pytest.mark.parametrize("how", ["merge key", "next line", "alias"])
def test_a_local_runtime_the_line_reader_misses_is_skipped(tmp_path: Path, how: str, default: str) -> None:
    """The runner reads lines, not YAML. With a local model consented to, no answer is "can't tell", not "Claude"."""
    scout_dir, script, calls, argv_file = _setup(tmp_path, "run-research.sh.tmpl", resolve=None)
    _slot(scout_dir, "research", None)
    text = {
        "merge key": "x: &x {agent_runtime: claude-code-local}\nslots:\n  research:\n    <<: *x\n    type: research\n",
        "next line": "slots:\n  research:\n    agent_runtime:\n      claude-code-local\n    type: research\n",
        "alias": "x: &x claude-code-local\nslots:\n  research:\n    agent_runtime: *x\n    type: research\n",
    }[how]
    (scout_dir / ".scout-state" / "schedule.yaml").write_text(text, encoding="utf-8")
    (scout_dir / "scout-config.yaml").write_text(default or "instance_name: Scout\n", encoding="utf-8")
    _consent(tmp_path, scout_dir)
    _run_unresolved(tmp_path, script, "research")
    _assert_skipped_local(scout_dir, calls, argv_file)


@pytest.mark.parametrize("record", ["{not json", '{"schema": 2, "vaults": {}}', "[]"])
def test_a_consent_record_that_cant_be_read_may_hold_one(tmp_path: Path, record: str) -> None:
    scout_dir, script, calls, argv_file = _setup(tmp_path, "run-research.sh.tmpl", resolve=None)
    _consent(tmp_path, scout_dir)
    (tmp_path / "home" / ".local" / "state" / "scout" / "provider-consent.json").write_text(record, encoding="utf-8")
    _run_unresolved(tmp_path, script, "research")
    _assert_skipped_local(scout_dir, calls, argv_file)


@pytest.mark.parametrize(
    "broken",
    [
        b"agent_runtimes:\n  default: claude-code-local\nbudget: [1, {\n",
        b"agent_runtim\xe9s:\n  default: claude-code-local\n",  # not UTF-8: loads, without that setting
    ],
    ids=["not yaml", "not utf-8"],
)
@pytest.mark.parametrize("consent", ["local", "openai", None])
def test_a_config_that_doesnt_load_never_moves_a_local_slot_to_claude_code(
    tmp_path: Path, consent: str | None, broken: bytes
) -> None:
    """The real engine's resolver: a file that doesn't load used to give the packaged default, claude-code."""
    scout_dir = tmp_path / "Scout"
    scout_dir.mkdir()
    subprocess.run(["git", "init", "-q", str(scout_dir)], check=True)
    claude = _stub_claude(tmp_path)
    scoutctl = _engine_scoutctl(tmp_path, scout_dir, claude)
    script = _render(TEMPLATES / "run-research.sh.tmpl", scout_dir, str(scoutctl), str(claude))
    argv_file = _stub_wrapper(scout_dir)
    (scout_dir / "scout-config.yaml").write_bytes(broken)
    if consent:
        _consent(tmp_path, scout_dir, consent)
    env = {"PYTHONPATH": str(ENGINE), **runner_state_env(tmp_path)}
    _run_unresolved(tmp_path, script, "research", **env)
    if consent == "local":
        assert not argv_file.exists()
        assert "a model on this machine is consented to for this vault" in _log(scout_dir)
        row = _outcomes(scout_dir)[-1]
        assert (row["outcome"], row["runtime_refusal"]) == ("skipped_runtime", "local_unresolved")
    else:  # no local run was ever allowed here: exactly as before the runtime
        assert argv_file.exists()
        row = _outcomes(scout_dir)[-1]
        assert row["agent_runtime"] == "claude-code" and "agent_runtime_fallback" not in row


def test_a_resolve_answer_that_isnt_a_runtime_id_falls_back_to_claude_code(tmp_path: Path) -> None:
    scout_dir, script, calls, argv_file = _setup(tmp_path, "run-scout.sh.tmpl", resolve="connector-health: 2 sessions")
    result = subprocess.run([str(script)], env=_env("x"), capture_output=True, text=True, timeout=60)
    assert result.returncode == 0, result.stderr
    assert "gave no runtime id" in _log(scout_dir)
    assert "--runtime claude-code --bin" in calls.read_text(encoding="utf-8")
    assert argv_file.exists()
    assert _outcomes(scout_dir)[-1]["agent_runtime_fallback"] == "resolve_failed"


@pytest.mark.parametrize(("name", "slot_key"), RUNNERS)
def test_runner_check_refusal_records_skipped_runtime_and_never_launches(
    tmp_path: Path, name: str, slot_key: str
) -> None:
    scout_dir, script, _calls, argv_file = _setup(tmp_path, name, resolve="claude-code", check_rc=3)
    result = subprocess.run([str(script)], env=_env(slot_key), capture_output=True, text=True, timeout=60)
    assert result.returncode == 0, result.stderr
    assert not argv_file.exists(), "a refused runtime must never launch, nor fall back to another"
    assert "refused here (exit 3" in _log(scout_dir)
    rows = _outcomes(scout_dir)
    assert rows and rows[-1]["outcome"] == "skipped_runtime"
    assert rows[-1]["runtime_refusal"] == "endpoint_unavailable"


@pytest.mark.parametrize(("name", "slot_key"), RUNNERS)
def test_runner_token_ceiling_is_skipped_budget(tmp_path: Path, name: str, slot_key: str) -> None:
    scout_dir, script, _calls, argv_file = _setup(tmp_path, name, check_rc=4)
    result = subprocess.run([str(script)], env=_env(slot_key), capture_output=True, text=True, timeout=60)
    assert result.returncode == 0, result.stderr
    assert not argv_file.exists()
    assert "past its daily token ceiling" in _log(scout_dir)
    assert _outcomes(scout_dir)[-1]["outcome"] == "skipped_budget"
    # A cap the owner set: the scheduler never offers the slot again (#919).
    assert _outcomes(scout_dir)[-1]["skip_reason"] == "token_cap"


@pytest.mark.parametrize(("name", "slot_key"), RUNNERS)
def test_an_engine_without_the_command_launches_claude_directly(tmp_path: Path, name: str, slot_key: str) -> None:
    scout_dir, script, _calls, argv_file = _setup(tmp_path, name, check_rc=2)
    result = subprocess.run([str(script)], env=_env(slot_key), capture_output=True, text=True, timeout=60)
    assert result.returncode == 0, result.stderr
    argv = argv_file.read_text(encoding="utf-8").splitlines()
    assert argv[1:7] == ["/opt/claude/bin/claude", "--permission-mode", "auto", "--model", "sonnet", "--max-budget-usd"]
    assert "this engine has no agent-runtime command" in _log(scout_dir)


@pytest.mark.parametrize(("name", "slot_key"), [*RUNNERS, ("run-respond.sh.tmpl", "respond")])
def test_an_agy_run_gets_its_own_home_and_the_runner_removes_it(tmp_path: Path, name: str, slot_key: str) -> None:
    """Findings §7.4.5: the runner makes the run's HOME before the profile, names it to the profile and to exec,
    and removes it on exit. Claude runs never ask for one (test_runner_launches_through_exec)."""
    home = "/accounts/alex/.scout-agent-homes/antigravity/runs/1-0123456789ab"
    scout_dir, script, calls, argv_file = _setup(tmp_path, name, resolve="antigravity", home=f'echo "{home}"; exit 0')
    env = _env(slot_key)
    env.pop("SCOUT_RUN_SANDBOX")
    result = subprocess.run([str(script)], env=env, capture_output=True, text=True, timeout=60)
    assert result.returncode == 0, result.stderr
    log_calls = calls.read_text(encoding="utf-8")
    prepare = log_calls.index("agent-runtime home prepare --runtime antigravity --owner-pid ")
    profile = log_calls.index(f"sandbox profile --vault {scout_dir} --runtime antigravity --agent-home {home}\n")
    assert prepare < profile
    assert f"agent-runtime home remove --runtime antigravity {home}\n" in log_calls[profile:]


@pytest.mark.parametrize(("name", "slot_key"), RUNNERS)
def test_an_agy_run_whose_home_cant_be_made_is_skipped(tmp_path: Path, name: str, slot_key: str) -> None:
    scout_dir, script, calls, argv_file = _setup(
        tmp_path, name, resolve="antigravity", home='echo "[scout:agent-runtime] run_home_failed: x" >&2; exit 3'
    )
    result = subprocess.run([str(script)], env=_env(slot_key), capture_output=True, text=True, timeout=60)
    assert result.returncode == 0, result.stderr
    assert not argv_file.exists()
    log_calls = calls.read_text(encoding="utf-8")
    assert "sandbox profile" not in log_calls and "home remove" not in log_calls
    assert "per-run HOME couldn't be made (exit 3" in _log(scout_dir)
    assert _outcomes(scout_dir)[-1]["outcome"] == "skipped_runtime"


def test_an_agy_runs_home_reaches_exec(tmp_path: Path) -> None:
    home = "/accounts/alex/.scout-agent-homes/antigravity/runs/1-0123456789ab"
    _scout_dir, script, _calls, argv_file = _setup(
        tmp_path, "run-dreaming.sh.tmpl", resolve="antigravity", home=f'echo "{home}"; exit 0', sandbox=ENFORCED
    )
    result = subprocess.run(
        [str(script)], env=_sandboxed_env("dreaming-nightly"), capture_output=True, text=True, timeout=60
    )
    assert result.returncode == 0, result.stderr
    assert Path(f"{argv_file}.home").read_text(encoding="utf-8").splitlines() == [home]


def test_another_runtime_whose_check_says_2_is_refused_not_launched_as_claude(tmp_path: Path) -> None:
    scout_dir, script, _calls, argv_file = _setup(
        tmp_path, "run-dreaming.sh.tmpl", resolve="antigravity", check_rc=2, sandbox=ENFORCED
    )
    result = subprocess.run(
        [str(script)], env=_sandboxed_env("dreaming-nightly"), capture_output=True, text=True, timeout=60
    )
    assert result.returncode == 0, result.stderr
    assert not argv_file.exists()
    assert _outcomes(scout_dir)[-1]["outcome"] == "skipped_runtime"


# -- the real engine, end to end ------------------------------------------------------------------------------


# What a passing `gates probe --cached` leaves behind, written in the runner's own environment, so the
# claude-code adapter's capabilities (which read that cache) see the probe the runner just passed.
PASSED_PROBE = """
import sys
from datetime import UTC, datetime
from pathlib import Path
from scout.agent_runtimes import gate_probe as g
vault, claude = Path(sys.argv[1]), Path(sys.argv[2])
g._write_cache(vault, g.ProbeResult(
    ok=True, reason="test: passed", claude_version=g.claude_version(claude),
    hooks_sha256=g.hooks_sha256(g.default_plugin_root()), flags=g.PROBE_FLAGS, env_key=g.env_key(),
    config_sha256=g.config_sha256(vault), checked_at=datetime.now(UTC).isoformat()))
"""


def _engine_scoutctl(tmp_path: Path, scout_dir: Path, claude: Path) -> Path:
    """The real engine, except `gates probe`: a stub claude can't fire Scout's hooks, so it records a pass."""
    script = tmp_path / "bin" / "scoutctl"
    script.parent.mkdir(parents=True, exist_ok=True)
    probe = tmp_path / "passed_probe.py"
    probe.write_text(PASSED_PROBE, encoding="utf-8")
    script.write_text(
        "#!/bin/bash\n"
        f'if [ "$1" = gates ]; then exec "{sys.executable}" -P "{probe}" "{scout_dir}" "{claude}"; fi\n'
        f'if [ "${{SCOUT_TEST_OLD_ENGINE:-}}" = 1 ] && [ "$1" = agent-runtime ]; then exit 2; fi\n'
        f'exec "{sys.executable}" -P -m scout.cli "$@"\n',
        encoding="utf-8",
    )
    script.chmod(0o755)
    return script


def _stub_claude(tmp_path: Path) -> Path:
    stub = tmp_path / "claude-install" / "claude"
    stub.parent.mkdir(parents=True)
    stub.write_text(
        "#!/bin/bash\n"
        'if [ "$1" = --version ]; then echo "2.1.0 (Claude Code)"; exit 0; fi\n'
        'printf "%s\\0" "$@" > "$CLAUDE_OUT.argv"\n'
        'env -0 > "$CLAUDE_OUT.env"\n'
        'pwd > "$CLAUDE_OUT.cwd"\n'
        "echo 'session complete'\n"
        "exit 0\n",
        encoding="utf-8",
    )
    stub.chmod(0o755)
    return stub


def _seen(prefix: Path) -> tuple[list[str], dict[str, str], str]:
    argv = [a.decode() for a in Path(f"{prefix}.argv").read_bytes().split(b"\0")[:-1]]
    env = dict(e.decode().split("=", 1) for e in Path(f"{prefix}.env").read_bytes().split(b"\0") if e)
    return argv, env, Path(f"{prefix}.cwd").read_text(encoding="utf-8").strip()


@pytest.mark.parametrize(("name", "slot_key"), RUNNERS)
def test_live_run_still_matches_exec_launched_claude(tmp_path: Path, name: str, slot_key: str) -> None:
    """Through the real engine's exec, claude gets the direct launch's argv, environment and cwd."""
    scout_dir = tmp_path / "Scout"
    scout_dir.mkdir()
    subprocess.run(["git", "init", "-q", str(scout_dir)], check=True)
    claude = _stub_claude(tmp_path)
    scoutctl = _engine_scoutctl(tmp_path, scout_dir, claude)
    script = _render(TEMPLATES / name, scout_dir, str(scoutctl), str(claude))
    write_retry_wrapper(scout_dir / "scripts" / "claude-with-retry.sh", scout_dir)
    home = tmp_path / "home"
    home.mkdir()

    seen = {}
    for label, extra in (("exec", {}), ("direct", {"SCOUT_TEST_OLD_ENGINE": "1"})):
        env = _env(slot_key, HOME=str(home), CLAUDE_OUT=str(tmp_path / label), **extra)
        env["PYTHONPATH"] = str(ENGINE)
        env.update(runner_state_env(tmp_path))  # the gate-probe cache stays out of the real owner store
        result = subprocess.run([str(script)], env=env, capture_output=True, text=True, timeout=120)
        assert result.returncode == 0, result.stderr + _log(scout_dir)
        seen[label] = _seen(tmp_path / label)
    log = _log(scout_dir)
    assert "=== agent runtime: claude-code ===" in log
    assert "this engine has no agent-runtime command" in log

    (x_argv, x_env, x_cwd), (d_argv, d_env, d_cwd) = seen["exec"], seen["direct"]
    # The run name carries the minute; everything else is word for word.
    i = d_argv.index("--name")
    x_argv[i + 1] = d_argv[i + 1] = "<name>"
    # The second run is told to read from the first one's start (`pre-session where-to-look`).
    x_argv, d_argv = (
        [re.sub(r"since the last run\" means since .*", "<since>", a) for a in v] for v in (x_argv, d_argv)
    )
    assert x_argv == d_argv
    assert d_argv[:2] == ["--permission-mode", "auto"]  # bash's "$@": argv[0] is the stub itself
    assert x_cwd == d_cwd == str(scout_dir)
    # An engine without `agent-runtime` can't resolve one either, so that run records the fallback (#652 S7).
    assert (x_env["SCOUT_AGENT_RUNTIME_FALLBACK"], d_env["SCOUT_AGENT_RUNTIME_FALLBACK"]) == ("", "resolve_failed")
    for env in (x_env, d_env):
        # SCOUT_RUN_LOG is the run's log name (claude-with-retry.sh), per run like SCOUT_RUN_STARTED.
        for noise in (
            "_", "SCOUT_RUN_STARTED", "SCOUT_RUN_AWAKE_STARTED", "SCOUT_TEST_OLD_ENGINE",
            "SCOUT_AGENT_RUNTIME_FALLBACK", "SCOUT_RUN_LOG",
            "SCOUT_RUN_ID",  # minted per run (#941)
        ):  # fmt: skip
            env.pop(noise, None)
        env.pop("CLAUDE_OUT")
    assert x_env == d_env
    assert x_env["SCOUT_AGENT_RUNTIME"] == "claude-code"
    assert "SCOUT_AGENT_BIN" not in x_env  # the wrapper drops it before any attempt
    assert x_env["CLAUDE_CODE_DISABLE_TERMINAL_TITLE"] == "1"


def _refusing_wrapper(scout_dir: Path, *, says: str, exit_code: int = 3) -> None:
    """A wrapper whose session step wrote *says* to the run log and exited *exit_code*."""
    stub = scout_dir / "scripts" / "claude-with-retry.sh"
    stub.write_text(f"#!/bin/bash\nprintf '%s\\n' {shlex.quote(says)} >> \"$1\"\nexit {exit_code}\n", encoding="utf-8")
    stub.chmod(0o755)


STOPPED = "[scout:agent-runtime] endpoint_unavailable: the local model server isn't answering"


@pytest.mark.parametrize(("name", "slot_key"), RUNNERS)
def test_a_server_that_stops_before_the_session_is_a_skip_with_its_reason(
    tmp_path: Path, name: str, slot_key: str
) -> None:
    scout_dir, script, calls, _ = _setup(tmp_path, name, resolve="claude-code-local", sandbox=ENFORCED)
    _refusing_wrapper(scout_dir, says=STOPPED)
    result = subprocess.run([str(script)], env=_sandboxed_env(slot_key), capture_output=True, text=True, timeout=60)
    assert result.returncode == 0, result.stderr
    row = _outcomes(scout_dir)[-1]
    assert (row["outcome"], row["runtime_refusal"], row["exit_code"]) == ("skipped_runtime", "endpoint_unavailable", 0)
    failures = scout_dir / ".scout-logs" / "failures.log"
    assert not failures.exists() or "FAILED with exit code" not in failures.read_text(encoding="utf-8")
    # Nothing for the budget check to back off from, and every step after the session still ran.
    cost = [line for line in calls.read_text(encoding="utf-8").splitlines() if line.startswith("budget record-run")]
    assert cost and all(line.endswith("--exit-code 0") for line in cost)
    assert "changes scan" in calls.read_text(encoding="utf-8")


@pytest.mark.parametrize(
    ("resolve", "says", "exit_code"),
    [
        ("claude-code-local", "the session failed", 3),  # no refusal line
        ("claude-code-local", STOPPED, 1),  # a session's own exit
        # A session that did its work, printed such a line itself and exited 3.
        ("claude-code-local", f"=== Scout agent start: Claude Code (local model) ===\nDone.\n{STOPPED}", 3),
        ("claude-code-local", f"=== Claude retry attempt 2/3 at noon ===\n{STOPPED}", 3),  # an attempt had started
        ("claude-code", STOPPED, 3),
    ],
)
def test_a_session_that_failed_is_still_a_failure(tmp_path: Path, resolve: str, says: str, exit_code: int) -> None:
    name, slot_key = RUNNERS[0]
    scout_dir, script, _calls, _ = _setup(tmp_path, name, resolve=resolve, sandbox=ENFORCED)
    _refusing_wrapper(scout_dir, says=says, exit_code=exit_code)
    subprocess.run([str(script)], env=_sandboxed_env(slot_key), capture_output=True, text=True, timeout=60)
    row = _outcomes(scout_dir)[-1]
    assert (row["outcome"], row["exit_code"]) == ("failed", exit_code)
    assert "runtime_refusal" not in row
