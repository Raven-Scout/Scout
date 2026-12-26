"""`scoutctl agent-runtime` and `exec` (spec 2026-11-13 §8.2; plan Task 1.4)."""

from __future__ import annotations

import json
import os
import signal
import subprocess
import sys
import time
from collections.abc import Iterator
from pathlib import Path

import pytest
from typer.testing import CliRunner

from scout.agent_runtimes import exec as rt_exec
from scout.agent_runtimes.base import TIER_F_REQUIRES, Launch
from scout.errors import ConfigError
from tests._agent_runtimes import DummyRuntime, registered

ENGINE = Path(__file__).resolve().parents[2]
PROMPT = (
    "You are Scout, an autonomous knowledge management system.\nStep 1: Read SKILL.md — in full. 'quotes' $HOME `x`"
)


class Execd(Exception):
    pass


_SIGNALS = tuple(
    getattr(signal, name) for name in ("SIGPIPE", "SIGXFSZ", "SIGTERM", "SIGINT", "SIGHUP") if hasattr(signal, name)
)


@pytest.fixture(autouse=True)
def _keep_the_workers_signals() -> Iterator[None]:
    """exec resets SIGPIPE before its execve; with execve patched out the reset would stay in this worker.

    A worker left with SIGPIPE at default dies on the next write to a closed pipe (a hook test feeding a
    shell that exits early): xdist then reports a "crashed worker" in some unrelated test.
    """
    saved = {sig: signal.getsignal(sig) for sig in _SIGNALS}
    yield
    for sig, handler in saved.items():
        signal.signal(sig, handler)


@pytest.fixture
def vault(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    v = tmp_path / "Scout"
    (v / ".scout-state").mkdir(parents=True)
    monkeypatch.setenv("SCOUT_DATA_DIR", str(v))
    monkeypatch.setenv("HOME", str(tmp_path / "home"))
    monkeypatch.delenv("SCOUT_AGENT_RUNTIME", raising=False)
    # As the runners leave it: exec starts another vendor's CLI only inside the write sandbox (#900 follow-up).
    monkeypatch.setenv("SCOUT_SANDBOX_STATUS", "enforced")
    return v


def _cli(*args: str, env: dict[str, str] | None = None) -> tuple[int, str, BaseException | None]:
    from scout.cli import app

    res = CliRunner().invoke(app, list(args), env=env)
    return res.exit_code, res.output, res.exception


def _exec_args(cap: str = "5.00", runtime: str = "claude-code") -> list[str]:
    return [
        "agent-runtime",
        "exec",
        "--runtime",
        runtime,
        "--bin",
        "/opt/claude/bin/claude",
        "--model",
        "opus",
        "--max-budget-usd",
        cap,
        "--name",
        "scout-morning-briefing-20261116-0800",
        "-p",
        PROMPT,
    ]


GOLDEN = [
    "/opt/claude/bin/claude",
    "--permission-mode",
    "auto",
    "--model",
    "opus",
    "--max-budget-usd",
    "5.00",
    "--name",
    "scout-morning-briefing-20261116-0800",
    "-p",
    PROMPT,
]


def _capture_execve(monkeypatch: pytest.MonkeyPatch) -> list[tuple[str, list[str], dict[str, str]]]:
    calls: list[tuple[str, list[str], dict[str, str]]] = []

    def fake(path: str, argv: list[str], env: dict[str, str]) -> None:
        calls.append((path, list(argv), dict(env)))
        raise Execd

    monkeypatch.setattr(rt_exec.os, "execve", fake)
    return calls


def test_exec_argv_for_claude_code_equals_golden(vault: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    calls = _capture_execve(monkeypatch)
    monkeypatch.setenv("CLAUDE_CODE_DISABLE_TERMINAL_TITLE", "1")
    old = signal.signal(signal.SIGPIPE, signal.SIG_IGN)
    try:
        _, _, exc = _cli(*_exec_args())
        assert isinstance(exc, Execd)
        assert signal.getsignal(signal.SIGPIPE) == signal.SIG_DFL  # CPython's SIG_IGN isn't passed on
    finally:
        signal.signal(signal.SIGPIPE, old)
    path, argv, env = calls[0]
    assert path == GOLDEN[0]
    assert argv == GOLDEN
    assert env == dict(os.environ)  # the runner already exports the marker: nothing added, nothing dropped


def test_exec_honours_retry_rewritten_cap(vault: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    calls = _capture_execve(monkeypatch)
    _cli(*_exec_args(cap="1.37"))
    argv = calls[0][1]
    assert argv[argv.index("--max-budget-usd") + 1] == "1.37"


def test_exec_print_argv(vault: Path) -> None:
    code, out, _ = _cli(*_exec_args(), "--print-argv")
    assert code == 0
    assert json.loads(out) == GOLDEN


def test_exec_unknown_runtime_never_falls_back(vault: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    calls = _capture_execve(monkeypatch)
    code, out, _ = _cli(*_exec_args(runtime="grok-build"))
    assert code == 2 and "unknown agent runtime 'grok-build'" in out
    assert calls == []


def test_exec_missing_binary_is_127(vault: Path) -> None:
    args = _exec_args()
    args[args.index("--bin") + 1] = str(vault / "no-such-dir" / "claude")
    code, out, _ = _cli(*args)
    assert code == 127 and "can't start Claude Code" in out


def _stub(tmp_path: Path) -> Path:
    stub = tmp_path / "bin" / "claude"
    stub.parent.mkdir(parents=True, exist_ok=True)
    stub.write_text(
        "#!/bin/bash\n"
        'printf "%s\\0" "$@" > "$STUB_OUT.argv"\n'
        'env -0 > "$STUB_OUT.env"\n'
        'pwd > "$STUB_OUT.cwd"\n'
        "exit 7\n",
        encoding="utf-8",
    )
    stub.chmod(0o755)
    return stub


def _read(out: Path) -> tuple[list[str], dict[str, str], str]:
    argv = Path(f"{out}.argv").read_bytes().split(b"\0")[:-1]
    env_items = [e.split(b"=", 1) for e in Path(f"{out}.env").read_bytes().split(b"\0") if e]
    env = {k.decode(): v.decode() for k, v in env_items}
    return [a.decode() for a in argv], env, Path(f"{out}.cwd").read_text().strip()


def test_a_real_exec_matches_a_direct_launch(tmp_path: Path) -> None:
    """argv, environment, cwd and exit code: scoutctl agent-runtime exec vs the runner's direct claude line."""
    stub = _stub(tmp_path)
    vault = tmp_path / "Scout"
    vault.mkdir()
    base = {k: v for k, v in os.environ.items() if not k.startswith(("PYTEST_", "COV_"))}
    base.update(SCOUT_DATA_DIR=str(vault), CLAUDE_CODE_DISABLE_TERMINAL_TITLE="1", SCOUT_AGENT_RUNTIME="claude-code")
    flags = ["--model", "sonnet", "--max-budget-usd", "2.50", "--name", "scout-x-1", "-p", PROMPT]

    direct = subprocess.run(
        [str(stub), "--permission-mode", "auto", *flags],
        env={**base, "STUB_OUT": str(tmp_path / "direct.x")},
        cwd=vault,
        check=False,
    )
    via = subprocess.run(
        [
            sys.executable,
            "-P",
            "-m",
            "scout.cli",
            "agent-runtime",
            "exec",
            "--runtime",
            "claude-code",
            "--bin",
            str(stub),
            *flags,
        ],
        env={**base, "STUB_OUT": str(tmp_path / "via.x")},
        cwd=vault,
        check=False,
    )
    assert direct.returncode == via.returncode == 7
    d_argv, d_env, d_cwd = _read(tmp_path / "direct.x")
    v_argv, v_env, v_cwd = _read(tmp_path / "via.x")
    assert v_argv == d_argv
    assert v_cwd == d_cwd
    d_env.pop("STUB_OUT")
    v_env.pop("STUB_OUT")
    # bash sets `_` to the program it runs; everything else must match exactly.
    for noise in ("_",):
        d_env.pop(noise, None)
        v_env.pop(noise, None)
    assert v_env == d_env


def test_run_with_timeout_stops_the_process_group(tmp_path: Path) -> None:
    script = tmp_path / "slow.sh"
    pidfile = tmp_path / "child.pid"
    script.write_text(f"#!/bin/bash\nsleep 300 &\necho $! > {pidfile}\nwait\n", encoding="utf-8")
    script.chmod(0o755)
    env = {**os.environ, "SCOUT_RUN_STARTED": str(int(time.time()))}
    t0 = time.monotonic()
    code = rt_exec.run_with_timeout(Launch(argv=(str(script),)), env, timeout_s=2, runtime_name="Slow", grace_s=2)
    assert code == rt_exec.TIMEOUT_EXIT
    assert time.monotonic() - t0 < 30
    child = int(pidfile.read_text())
    for _ in range(50):
        try:
            os.kill(child, 0)
        except ProcessLookupError:
            break
        time.sleep(0.1)
    else:
        pytest.fail("the CLI's own child outlived the timeout")


def test_run_with_timeout_passes_the_exit_code_and_shares_the_deadline(tmp_path: Path) -> None:
    script = tmp_path / "quick.sh"
    script.write_text("#!/bin/bash\nexit 3\n", encoding="utf-8")
    script.chmod(0o755)
    ok = {**os.environ, "SCOUT_RUN_STARTED": str(int(time.time()))}
    assert rt_exec.run_with_timeout(Launch(argv=(str(script),)), ok, timeout_s=60, runtime_name="Q") == 3
    # A retry after the run's deadline doesn't start at all.
    late = {**os.environ, "SCOUT_RUN_STARTED": str(int(time.time()) - 3600)}
    assert rt_exec.run_with_timeout(Launch(argv=(str(script),)), late, timeout_s=60, runtime_name="Q") == 124


@pytest.mark.parametrize(
    "bin_path",
    ["/Users/alex/.local/bin/agy", "/opt/tools/codex", "/usr/bin/python3", "/x/versions/2.1.318", "/x/claudette"],
)
def test_exec_claude_code_starts_only_the_claude_cli(
    vault: Path, monkeypatch: pytest.MonkeyPatch, bin_path: str
) -> None:
    """Claude's launch keeps the runner's whole environment and skips the refusal check: never another CLI."""
    calls = _capture_execve(monkeypatch)
    args = _exec_args()
    args[args.index("--bin") + 1] = bin_path
    for extra in ([], ["--print-argv"]):
        code, out, _ = _cli(*args, *extra)
        assert code == 3 and "isn't the claude CLI" in out and calls == []


@pytest.mark.parametrize(
    "bin_path",
    ["/opt/claude/bin/claude", "/Users/alex/.local/share/claude/versions/2.1.318", "claude", "/eval/shim/claude-shim"],
)
def test_exec_claude_code_takes_claude_or_one_of_its_versions(bin_path: str) -> None:
    assert rt_exec.is_claude_binary(Path(bin_path))


def test_an_adapters_refused_launch_is_a_refusal_not_a_traceback(
    vault: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """headless_argv's ConfigError (here: agy under another name) exits 3 with the reason, run or --print-argv."""
    monkeypatch.setenv("PATH", "/usr/bin:/bin")
    _check_allows(monkeypatch)
    other = tmp_path / "bin" / "antigravity"
    other.parent.mkdir(parents=True)
    other.write_text("#!/bin/sh\nexit 0\n")
    other.chmod(0o755)
    calls = _capture_execve(monkeypatch)
    home = _agy_run_home(monkeypatch)  # past the run-home rule, so the name rule is what refuses
    args = ["agent-runtime", "exec", "--runtime", "antigravity", "--bin", str(other), "--model", "gemini-3.1-pro"]
    for extra in ([], ["--print-argv"]):
        code, out, exc = _cli(*args, "--name", "n", "-p", PROMPT, *extra, env={"SCOUT_AGENT_HOME": str(home)})
        assert code == 3 and "must be run as 'agy'" in out and calls == [], out
        assert not isinstance(exc, ConfigError)


def _check_allows(monkeypatch: pytest.MonkeyPatch) -> None:
    from scout.agent_runtimes import check as rt_check

    monkeypatch.setattr(rt_check, "check", lambda *_a, **_k: None)


def test_exec_refuses_a_non_anthropic_runtime_the_check_refuses(vault: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """The runners ask `agent-runtime check` first; exec asks again, so no caller skips it (review of #898)."""
    from scout.agent_runtimes import check as rt_check

    ran: list[object] = []
    monkeypatch.setattr(rt_exec, "run_with_timeout", lambda *a, **k: ran.append(a) or 0)
    calls = _capture_execve(monkeypatch)
    seen: dict[str, object] = {}

    def refuse(*_a: object, **k: object) -> rt_check.Refusal:
        seen.update(k)
        return rt_check.Refusal("provider_not_consented", "no consent here")

    monkeypatch.setattr(rt_check, "check", refuse)
    with registered(DummyRuntime("dummy", binary=Path("/bin/dummy"))):
        code, out, _ = _cli(*_exec_args(runtime="dummy"))
    assert code == rt_check.EXIT_REFUSE and calls == [] and ran == []
    assert "provider_not_consented: no consent here" in out
    assert seen["interactive"] is False and seen["reader"] == "autonomous"


def test_a_runtime_without_a_cap_runs_under_the_timeout(vault: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    seen: dict[str, object] = {}

    def fake_run(
        launch: Launch,
        env: dict[str, str],
        *,
        timeout_s: int,
        runtime_name: str,
        events_to: Path | None = None,
        on_start: object = None,
    ) -> int:
        seen.update(timeout_s=timeout_s, argv=launch.argv, mark=env.get("DUMMY_MARK"))
        return 0

    monkeypatch.setattr(rt_exec, "run_with_timeout", fake_run)
    _check_allows(monkeypatch)
    calls = _capture_execve(monkeypatch)
    with registered(DummyRuntime("dummy", binary=Path("/bin/dummy"))):
        code, _, _ = _cli(*_exec_args(runtime="dummy"))
    assert code == 0 and calls == []
    assert seen["timeout_s"] == 45 * 60
    assert seen["mark"] == "1"
    # The run's slot (SCOUT_MODE, which the runners export) picks the kind's default: research starts at 90.
    with registered(DummyRuntime("dummy", binary=Path("/bin/dummy"))):
        code, _, _ = _cli(*_exec_args(runtime="dummy"), env={"SCOUT_MODE": "research-manual"})
    assert code == 0 and seen["timeout_s"] == 90 * 60


# -- resolve / check / list / show ----------------------------------------------------------------------------


def test_resolve(vault: Path) -> None:
    code, out, _ = _cli("agent-runtime", "resolve", "--slot", "morning-briefing", "--json")
    assert code == 0 and json.loads(out) == {"runtime": "claude-code", "source": "builtin"}
    code, out, _ = _cli("agent-runtime", "resolve", env={"SCOUT_AGENT_RUNTIME": "grok-build"})
    assert code == 1 and "grok-build" in out
    code, out, _ = _cli("agent-runtime", "resolve", "--json", env={"SCOUT_AGENT_RUNTIME": "codex"})
    assert code == 0 and json.loads(out)["runtime"] == "codex"


def test_check_exit_codes(vault: Path) -> None:
    with registered(DummyRuntime("dummy", provider="openai", caps=TIER_F_REQUIRES, binary=Path("/bin/true"))):
        code, out, _ = _cli("agent-runtime", "check", "--runtime", "dummy", "--slot", "research-manual", "--json")
        assert code == 3
        payload = json.loads(out.splitlines()[0])
        assert payload["code"] == "provider_not_consented" and payload["allowed"] is False
        assert "[scout:agent-runtime] provider_not_consented" in out
        # A run whose kind can't be told (no slot) is refused before anything else (plan 2C mode allowlist).
        code, out, _ = _cli("agent-runtime", "check", "--runtime", "dummy")
        assert code == 3 and "[scout:agent-runtime] mode_needs_connectors: Dummy CLI can't run slot '(none)'" in out
    with registered(DummyRuntime("dummy", provider="anthropic", caps=TIER_F_REQUIRES, binary=Path("/bin/true"))):
        from scout.agent_runtimes import limits

        limits.set_owner_limit(vault, "dummy", max_tokens_per_day="10")
        (vault / ".scout-logs").mkdir()
        ts = time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())
        (vault / ".scout-logs" / "usage-tracker.jsonl").write_text(
            json.dumps({"source": "runner", "ts": ts, "agent_runtime": "dummy", "tokens": 11}) + "\n", encoding="utf-8"
        )
        code, out, _ = _cli("agent-runtime", "check", "--runtime", "dummy")
        assert code == 4 and "token_ceiling" in out
    code, out, _ = _cli("agent-runtime", "check", "--runtime", "nope")
    assert code == 3 and "check_failed" in out  # never 2: the runners read 2 as an engine without the command
    code, out, _ = _cli("agent-runtime", "check", "--slot", "x", env={"SCOUT_AGENT_RUNTIME": "nope"})
    assert code == 3 and "check_failed" in out


def test_list_and_show(vault: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("PATH", f"{Path(sys.executable).parent}:/usr/bin:/bin")  # never the real agy
    code, out, _ = _cli("agent-runtime", "list", "--json")
    rows = {r["id"]: r for r in json.loads(out)}
    assert code == 0 and sorted(rows) == ["antigravity", "claude-code", "claude-code-local", "codex", "gemini"]
    assert rows["claude-code"]["provider"] == "anthropic" and rows["claude-code"]["consented"] is True
    assert rows["antigravity"]["consented"] is False
    code, out, _ = _cli("agent-runtime", "show", "--json")
    payload = json.loads(out)
    assert code == 0
    assert payload["runtime"] == "claude-code" and payload["model"] == "opus"
    assert payload["run_timeout_s"] is None and payload["max_tokens_per_day"] is None


def test_run_with_timeout_puts_the_signal_handlers_back(tmp_path: Path) -> None:
    script = tmp_path / "quick.sh"
    script.write_text("#!/bin/bash\nexit 0\n", encoding="utf-8")
    script.chmod(0o755)
    before = {sig: signal.getsignal(sig) for sig in (signal.SIGTERM, signal.SIGINT, signal.SIGHUP)}
    env = {**os.environ, "SCOUT_RUN_STARTED": str(int(time.time()))}
    assert rt_exec.run_with_timeout(Launch(argv=(str(script),)), env, timeout_s=60, runtime_name="Q") == 0
    assert {sig: signal.getsignal(sig) for sig in before} == before


def test_the_worker_keeps_sigpipe_ignored_after_an_exec_test() -> None:
    """Pins the fixture above: CPython ignores SIGPIPE, and a test must not leave it at default."""
    assert signal.getsignal(signal.SIGPIPE) == signal.SIG_IGN


def test_model_resolve_for_another_runtime(vault: Path) -> None:
    code, out, _ = _cli("model", "resolve", "--slot", "x", "--runtime", "claude-code")
    assert code == 0 and out.strip() == "opus"
    with registered(DummyRuntime("dummy")):
        code, out, _ = _cli("model", "resolve", "--runtime", "dummy", "--json")
        assert code == 0 and json.loads(out) == {"model": "dm-default", "source": "builtin"}
    code, out, _ = _cli("model", "resolve", "--runtime", "nope")
    assert code == 1 and "nope" in out


# -- the run timeout counts awake time (Jordan, 2026-11-16, option A) --------------------------------------------


def _script(tmp_path: Path, body: str) -> Path:
    script = tmp_path / "cli.sh"
    script.write_text("#!/bin/bash\n" + body, encoding="utf-8")
    script.chmod(0o755)
    return script


def test_time_asleep_doesnt_count(tmp_path: Path) -> None:
    """The host "sleeps" for hours on the wall clock while the awake clock stands still: the run isn't stopped."""
    script = _script(tmp_path, "sleep 1\nexit 5\n")
    env = {**os.environ, "SCOUT_RUN_AWAKE_STARTED": "awake 1000", "SCOUT_RUN_STARTED": str(int(time.time()))}
    wall = iter(range(0, 10**9, 3600))  # every look at the wall clock is an hour later
    code = rt_exec.run_with_timeout(
        Launch(argv=(str(script),)),
        env,
        timeout_s=60,
        runtime_name="Q",
        awake_now=lambda: ("awake", 1010),
        wall_now=lambda: float(next(wall)),
        poll_s=0.05,
    )
    assert code == 5


def test_awake_time_does_count(tmp_path: Path) -> None:
    script = _script(tmp_path, "sleep 30\n")
    env = {**os.environ, "SCOUT_RUN_AWAKE_STARTED": "awake 1000"}
    ticks = iter(range(1000, 10**6, 20))  # 20 s of awake time per look
    t0 = time.monotonic()
    code = rt_exec.run_with_timeout(
        Launch(argv=(str(script),)),
        env,
        timeout_s=60,
        runtime_name="Q",
        awake_now=lambda: ("awake", next(ticks)),
        poll_s=0.05,
        grace_s=2,
    )
    assert code == rt_exec.TIMEOUT_EXIT
    assert time.monotonic() - t0 < 10


def test_spent_falls_back_to_wall_time_and_never_mixes_clocks() -> None:
    assert rt_exec.spent_s({"SCOUT_RUN_AWAKE_STARTED": "awake 100"}, awake_now=lambda: ("awake", 160)) == 60
    assert rt_exec.spent_s({"SCOUT_RUN_AWAKE_STARTED": "wall 100"}, wall_now=lambda: 400.0) == 300
    assert rt_exec.spent_s({"SCOUT_RUN_STARTED": "100"}, wall_now=lambda: 130.0) == 30
    assert (
        rt_exec.spent_s({"SCOUT_RUN_AWAKE_STARTED": "junk", "SCOUT_RUN_STARTED": "100"}, wall_now=lambda: 130.0) == 30
    )
    assert rt_exec.spent_s({}) == 0


def test_the_awake_clock_matches_the_runners_shell() -> None:
    """scout-lock.sh's _scout_awake_now and scout.agent_runtimes.awake read the same clock, in the same format."""
    from scout.agent_runtimes import awake

    lock = (Path(__file__).resolve().parents[3] / "templates" / "scripts" / "scout-lock.sh.tmpl").read_text()
    assert 'getattr(time, "CLOCK_UPTIME_RAW", time.CLOCK_MONOTONIC)' in lock
    assert 'print("awake", int(time.clock_gettime(c)))' in lock
    shell = subprocess.run(
        [sys.executable, "-I", "-c", lock.split("python3 -I -c '")[1].split("'")[0]], capture_output=True, text=True
    ).stdout.split()
    clock, here = awake.now()
    assert shell[0] == clock == "awake"
    assert abs(int(shell[1]) - here) <= 2


def test_set_limit_is_the_owners_alone(vault: Path) -> None:
    from scout.agent_runtimes import limits

    code, out, _ = _cli("agent-runtime", "set-limit", "claude-code", "--run-timeout-minutes", "45")
    assert code == 0 and '"run_timeout_minutes": 45' in out
    assert limits.owner_limits(vault, "claude-code") == {"run_timeout_minutes": 45}
    for env in ({"SCOUT_MODE": "dreaming"}, {"SCOUT_READER": "autonomous"}):
        code, out, _ = _cli("agent-runtime", "set-limit", "claude-code", "--run-timeout-minutes", "off", env=env)
        assert code == 2 and "refused" in out
    assert limits.owner_limits(vault, "claude-code") == {"run_timeout_minutes": 45}
    code, _, _ = _cli("agent-runtime", "set-limit", "claude-code")
    assert code == 1
    code, out, _ = _cli("agent-runtime", "set-limit", "claude-code", "--clear")
    assert code == 0 and "defaults" in out


def test_exec_reads_the_slot_kind_from_the_runners_run_type(vault: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    seen: dict[str, object] = {}

    def fake_run(
        launch: Launch,
        env: dict[str, str],
        *,
        timeout_s: int,
        runtime_name: str,
        events_to: Path | None = None,
        on_start: object = None,
    ) -> int:
        seen["timeout_s"] = timeout_s
        return 0

    monkeypatch.setattr(rt_exec, "run_with_timeout", fake_run)
    _check_allows(monkeypatch)
    _capture_execve(monkeypatch)
    with registered(DummyRuntime("dummy", binary=Path("/bin/dummy"))):
        _cli(*_exec_args(runtime="dummy"), env={"SCOUT_MODE": "midday-x", "SCOUT_RUN_TYPE": "research"})
    assert seen["timeout_s"] == 90 * 60


def test_exec_logs_config_values_the_limits_ignored(vault: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    _capture_execve(monkeypatch)
    (vault / "scout-config.yaml").write_text(
        "budget:\n  per_runtime:\n    claude-code:\n      run_timeout_minutes: 5\n", encoding="utf-8"
    )
    _, out, exc = _cli(*_exec_args())
    assert isinstance(exc, Execd)
    assert "=== run limits: scout-config.yaml budget.per_runtime.claude-code ignored: run_timeout_minutes: 5" in out


# -- antigravity (runtime-agnostic plan 2B) ---------------------------------------------------------------------


def _fake_agy_bin(tmp_path: Path) -> Path:
    path = tmp_path / "agy-bin" / "agy"
    path.parent.mkdir(parents=True)
    path.write_text('#!/bin/sh\necho "agy 1.5.17"\n')
    path.chmod(0o755)
    return path


def _agy_run_home(monkeypatch: pytest.MonkeyPatch) -> Path:
    from scout.agent_runtimes import run_home
    from scout.kb import hook_paths

    monkeypatch.setattr(hook_paths, "_transient", lambda _d: False)
    (run_home.template_dir("antigravity") / ".gemini").mkdir(parents=True)
    return run_home.prepare("antigravity", owner_pid=os.getpid())


def test_exec_print_argv_for_antigravity(vault: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("PATH", "/usr/bin:/bin")  # never the real agy
    agy = _fake_agy_bin(tmp_path)
    args = ["agent-runtime", "exec", "--runtime", "antigravity", "--bin", str(agy), "--model", "gemini-3.1-pro"]
    home = _agy_run_home(monkeypatch)
    code, out, _ = _cli(
        *args, "--name", "scout-dreaming-x", "-p", PROMPT, "--print-argv", env={"SCOUT_AGENT_HOME": str(home)}
    )
    assert code == 0, out
    argv = json.loads(out)
    head = [str(agy), "-p", PROMPT, "--output-format", "stream-json", "--model", "gemini-3.1-pro"]
    assert argv[:9] == [*head, "--print-timeout", "0s"]
    assert argv[9] == "--settings" and json.loads(argv[10])["permissions"]["deny"]


def test_exec_never_starts_agy_without_its_run_home(
    vault: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Findings §7.4.5: no SCOUT_AGENT_HOME, or one that isn't a run home, and agy isn't started (exit 3). The
    refusal check, which exec now runs too (review of #898), is let through here to reach the HOME rule."""
    monkeypatch.setenv("PATH", "/usr/bin:/bin")
    _check_allows(monkeypatch)
    agy = _fake_agy_bin(tmp_path)
    args = ["agent-runtime", "exec", "--runtime", "antigravity", "--bin", str(agy), "--model", "gemini-3.1-pro"]
    for env in ({}, {"SCOUT_AGENT_HOME": os.environ["HOME"]}):
        for extra in (["--print-argv"], []):
            code, out, _ = _cli(*args, "--name", "n", "-p", PROMPT, *extra, env=env)
            assert code == 3 and "its own HOME" in out, (env, extra, out)


@pytest.mark.parametrize("status", [None, "off", "unavailable", "failed", "conflict", "Enforced"])
def test_exec_never_starts_another_vendors_cli_outside_the_sandbox(
    status: str | None, vault: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """#900 follow-up, nit 5: the runners skip such a run (skipped_sandbox); exec refuses too, before any other
    rule, so no caller starts agy unsandboxed. --print-argv starts nothing, so it still prints."""
    monkeypatch.setenv("PATH", "/usr/bin:/bin")
    _check_allows(monkeypatch)
    agy = _fake_agy_bin(tmp_path)
    home = _agy_run_home(monkeypatch)
    env = {"SCOUT_AGENT_HOME": str(home)}
    if status is None:
        monkeypatch.delenv("SCOUT_SANDBOX_STATUS", raising=False)
    else:
        env["SCOUT_SANDBOX_STATUS"] = status
    args = ["agent-runtime", "exec", "--runtime", "antigravity", "--bin", str(agy), "--model", "gemini-3.1-pro"]
    code, out, _ = _cli(*args, "--name", "n", "-p", PROMPT, env=env)
    assert code == 3 and "sandbox_not_enforced" in out, out
    code, out, _ = _cli(*args, "--name", "n", "-p", PROMPT, "--print-argv", env=env)
    assert code == 0 and json.loads(out)[0] == str(agy), out


def test_exec_refuses_another_vendors_model_on_antigravity(
    vault: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("PATH", "/usr/bin:/bin")
    agy = _fake_agy_bin(tmp_path)
    args = ["agent-runtime", "exec", "--runtime", "antigravity", "--bin", str(agy), "--model", "opus"]
    home = _agy_run_home(monkeypatch)
    code, out, exc = _cli(*args, "--name", "n", "-p", PROMPT, "--print-argv", env={"SCOUT_AGENT_HOME": str(home)})
    assert code == 3 and exc is not None and "Antigravity CLI model" in out


def test_list_shows_antigravity_and_its_default(vault: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("PATH", "/usr/bin:/bin")  # HOME is the test's, so no agy is found
    code, out, _ = _cli("agent-runtime", "list", "--json")
    assert code == 0, out
    rows = {r["id"]: r for r in json.loads(out)}
    assert set(rows) == {"antigravity", "claude-code", "claude-code-local", "codex", "gemini"}
    assert (rows["codex"]["default_model"], rows["gemini"]["default_model"]) == ("gpt-6.2-sol", "auto")
    agy = rows["antigravity"]
    assert (agy["provider"], agy["binary"], agy["default_model"], agy["models"]) == (
        "google",
        None,
        "gemini-4-neon-medium",
        [],
    )
