"""`scoutctl auth refresh-login`: one minimal call with the interactive login before a run (R3 stopgap).

Every `claude` here is a fake script; nothing reaches Anthropic and no real login is touched.
"""

from __future__ import annotations

import json
import os
import signal
import subprocess
import sys
import threading
import time
from pathlib import Path
from typing import Any

import pytest
from typer.testing import CliRunner

from scout import run_login_refresh as rlr
from scout import run_start
from scout.cli import app
from tests._waits import has_text, wait_until

FAKE_SECRET = "sk-ant-oat01-FAKE-NEVER-PRINT-0000000000"


def _fake_claude(tmp_path: Path, body: str) -> Path:
    path = tmp_path / "fake-claude"
    path.write_text("#!/bin/bash\n" + body, encoding="utf-8")
    path.chmod(0o755)
    return path


def _recording_claude(tmp_path: Path, *, output: str = "OK", exit_code: int = 0) -> tuple[Path, Path]:
    record = tmp_path / "record"
    body = (
        f'{{ printf "%s\\n" "$@"; echo "--env--"; env; echo "--cwd--"; pwd; }} > "{record}"\n'
        f"printf '%s\\n' {output!r}\n"
        f"exit {exit_code}\n"
    )
    return _fake_claude(tmp_path, body), record


def _base_env(tmp_path: Path) -> dict[str, str]:
    return {
        "PATH": os.environ["PATH"],
        "HOME": str(tmp_path / "home"),
        "CLAUDE_CONFIG_DIR": str(tmp_path / "home" / ".claude-alt"),
        "ANTHROPIC_API_KEY": FAKE_SECRET,
        "ANTHROPIC_BASE_URL": "https://example.invalid",
        "CLAUDE_CODE_USE_BEDROCK": "1",
        "NODE_OPTIONS": "--require /nowhere.js",
        "SCOUT_SANDBOX_PROFILE": "(version 1)",
        "HTTPS_PROXY": "http://proxy.example.invalid:8080",
    }


def test_ok_call_uses_the_login_with_the_minimal_argv(tmp_path: Path) -> None:
    claude, record = _recording_claude(tmp_path)
    result = rlr.refresh_login(claude_bin=str(claude), environ=_base_env(tmp_path), timeout=30)
    assert (result.outcome, result.reason, result.exit_code) == ("ok", None, 0)
    text = record.read_text()
    argv, rest = text.split("--env--\n", 1)
    env_text, cwd = rest.split("--cwd--\n", 1)
    args = argv.splitlines()
    assert args[:2] == ["-p", rlr.refresh_argv("claude")[2]]
    for flag in ("--strict-mcp-config", "--no-session-persistence", "--disable-slash-commands"):
        assert flag in args
    assert args[args.index("--tools") + 1] == ""
    assert args[args.index("--setting-sources") + 1] == "project"
    assert args[args.index("--model") + 1] == "haiku"
    env = dict(line.split("=", 1) for line in env_text.splitlines() if "=" in line)
    # The account's own HOME and config folder, so the CLI saves the refreshed login where it lives.
    assert env["HOME"] == str(tmp_path / "home")
    assert env["CLAUDE_CONFIG_DIR"] == str(tmp_path / "home" / ".claude-alt")
    assert env["HTTPS_PROXY"] == "http://proxy.example.invalid:8080"
    assert env["DISABLE_AUTOUPDATER"] == "1"
    for gone in ("ANTHROPIC_API_KEY", "ANTHROPIC_BASE_URL", "CLAUDE_CODE_USE_BEDROCK", "NODE_OPTIONS"):
        assert gone not in env
    assert not any(k.startswith("SCOUT_") for k in env)
    assert "scout-login-refresh-" in cwd  # an empty temporary folder, no project settings
    assert "answered" in rlr.describe(result)


def test_no_user_or_project_settings_plugins_hooks_or_mcp_load(tmp_path: Path) -> None:
    """The call loads nothing of the account's or the vault's: only the (absent) project settings.

    enabledPlugins and hooks live in user (and local/project) settings; `--setting-sources project`
    in an empty folder leaves none to load. `--strict-mcp-config` without `--mcp-config` starts no
    MCP server, and `--tools ""` gives the model no tool. The fake records the folder's contents.
    """
    record = tmp_path / "record"
    claude = _fake_claude(
        tmp_path,
        f'{{ printf "%s\\n" "$@"; echo "--listing--"; ls -A; }} > "{record}"\necho OK\n',
    )
    assert rlr.refresh_login(claude_bin=str(claude), environ=_base_env(tmp_path), timeout=30).outcome == "ok"
    argv, listing = record.read_text().split("--listing--\n", 1)
    args = argv.splitlines()
    assert args[args.index("--setting-sources") + 1] == "project"  # never user or local
    assert args.count("--setting-sources") == 1
    assert "--strict-mcp-config" in args and "--mcp-config" not in args
    assert "--plugin-dir" not in args and "--settings" not in args
    assert args[args.index("--tools") + 1] == ""
    assert listing.strip() == ""  # no CLAUDE.md, .claude/ or .mcp.json beside it


def test_config_dir_passes_through_only_when_set(tmp_path: Path) -> None:
    # With CLAUDE_CONFIG_DIR set, the Keychain item is keyed to it: setting one the run doesn't
    # have would refresh a store the run never reads.
    claude, record = _recording_claude(tmp_path)
    env = {k: v for k, v in _base_env(tmp_path).items() if k != "CLAUDE_CONFIG_DIR"}
    assert rlr.refresh_login(claude_bin=str(claude), environ=env, timeout=30).outcome == "ok"
    assert "CLAUDE_CONFIG_DIR=" not in record.read_text()


def test_skipped_when_the_run_uses_a_token(tmp_path: Path) -> None:
    claude, record = _recording_claude(tmp_path)
    env = {**_base_env(tmp_path), "CLAUDE_CODE_OAUTH_TOKEN": FAKE_SECRET}
    result = rlr.refresh_login(claude_bin=str(claude), environ=env)
    assert (result.outcome, result.reason, result.exit_code) == ("skipped", "token", 4)
    assert not record.exists()
    assert FAKE_SECRET not in json.dumps(result.to_dict())
    assert "skipped" in rlr.describe(result)


@pytest.mark.parametrize(
    ("output", "reason"),
    [
        ("Claude Code couldn’t verify your sign-in with Anthropic yet: the token was busy", "race"),
        ("Error: Claude Code (alex@example.com) sign-in token was still being refreshed", "race"),
        ("Failed to authenticate: OAuth session expired and could not be refreshed", "rejected"),
        ("Failed to authenticate. API Error: 401 Invalid authentication credentials", "rejected"),
        # A refused request is no login that ended: "rejected" here would end the run and ask for a sign-in.
        ("Failed to authenticate. API Error: 403 Attention Required! | Cloudflare", "failed"),
        ("Failed to authenticate. API Error: 403 Request not allowed", "failed"),
        ("API Error: 403 Forbidden", "failed"),
        ("API Error: Unable to connect to API (ENOTFOUND)", "network"),
        (f"something else went wrong {FAKE_SECRET}", "failed"),
        ("", "failed"),
    ],
)
def test_failures_are_classified_without_passing_output_on(tmp_path: Path, output: str, reason: str) -> None:
    claude, _ = _recording_claude(tmp_path, output=f"{output}\n{FAKE_SECRET}", exit_code=1)
    result = rlr.refresh_login(claude_bin=str(claude), environ=_base_env(tmp_path), timeout=30)
    expected = ("rejected", reason, 5) if reason == "rejected" else ("failed", reason, 1)
    assert (result.outcome, result.reason, result.exit_code) == expected
    doc = json.dumps(result.to_dict())
    assert FAKE_SECRET not in doc and "alex@example.com" not in doc
    assert rlr.describe(result).endswith("the run goes ahead")
    assert ("rejected" in rlr.describe(result)) == (reason == "rejected")


def test_a_missing_claude_fails_without_raising(tmp_path: Path) -> None:
    result = rlr.refresh_login(claude_bin=str(tmp_path / "no-such-claude"), environ=_base_env(tmp_path))
    assert (result.outcome, result.reason, result.exit_code) == ("failed", "no_claude", 1)


def _pid_alive(pid: int) -> bool:
    """Whether ``pid`` still runs. A killed child whose parent died too stays a zombie until something reaps it,
    and kill(pid, 0) still succeeds on one, so a zombie has stopped too."""
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    state = subprocess.run(["ps", "-o", "stat=", "-p", str(pid)], capture_output=True, text=True).stdout.strip()
    return bool(state) and not state.startswith("Z")


# A deadline, not a wait: the call returns as soon as the process is gone. 5 s wasn't enough for a loaded macOS CI
# runner to deliver the group's signal and reap the orphan (#921).
def _wait_gone(pid: int, seconds: float = 30.0) -> bool:
    deadline = time.monotonic() + seconds
    while time.monotonic() < deadline:
        if not _pid_alive(pid):
            return True
        time.sleep(0.05)
    return False


def _hanging_claude(tmp_path: Path) -> tuple[Path, Path]:
    child = tmp_path / "child.pid"
    # A child of its own that would outlive the call if only the CLI were stopped.
    body = f'sleep 600 &\necho $! > "{child}"\nwait\n'
    return _fake_claude(tmp_path, body), child


def _read_pid(path: Path) -> int:
    deadline = time.monotonic() + 5
    while time.monotonic() < deadline:
        if path.exists() and path.read_text().strip():
            return int(path.read_text())
        time.sleep(0.05)
    raise AssertionError("the fake claude never started its child")


def test_timeout_stops_the_whole_process_group(tmp_path: Path) -> None:
    claude, child = _hanging_claude(tmp_path)
    started = time.monotonic()
    result = rlr.refresh_login(claude_bin=str(claude), environ=_base_env(tmp_path), timeout=3)
    assert time.monotonic() - started < 60  # the 3 s timeout, not the CLI's 600 s (about 3 s on a dev Mac)
    assert (result.outcome, result.reason, result.exit_code) == ("timed_out", "timeout", 3)
    assert _wait_gone(_read_pid(child))
    assert "timed out" in rlr.describe(result)


def test_sigterm_stops_the_call_and_its_group(tmp_path: Path) -> None:
    claude, child = _hanging_claude(tmp_path)
    previous = signal.getsignal(signal.SIGTERM)
    done = threading.Event()

    def stop_once_handled() -> None:  # never SIGTERM the test process before the handler is in
        while not done.is_set():
            started = child.exists() and child.read_text().strip()
            if started and signal.getsignal(signal.SIGTERM) is not previous:
                os.kill(os.getpid(), signal.SIGTERM)
                return
            time.sleep(0.02)

    killer = threading.Thread(target=stop_once_handled)
    killer.start()
    try:
        result = rlr.refresh_login(claude_bin=str(claude), environ=_base_env(tmp_path), timeout=30)
    finally:
        done.set()
        killer.join()
    assert signal.getsignal(signal.SIGTERM) == previous
    assert (result.outcome, result.message) == ("timed_out", "it was stopped")
    assert _wait_gone(_read_pid(child))


def test_sigterm_while_the_call_starts_is_caught(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """The handler is in place before Popen: a TERM there ends the refresh, not this process."""

    def popen_then_term(*_args: object, **_kwargs: object) -> None:
        os.kill(os.getpid(), signal.SIGTERM)
        time.sleep(1)  # the handler raises here
        raise AssertionError("SIGTERM wasn't handled")

    monkeypatch.setattr(rlr.subprocess, "Popen", popen_then_term)
    result = rlr.refresh_login(claude_bin=str(tmp_path / "unused"), environ=_base_env(tmp_path))
    assert (result.outcome, result.message) == ("timed_out", "it was stopped")


@pytest.mark.parametrize("sig", [signal.SIGTERM, signal.SIGINT])
def test_a_stop_while_the_call_is_starting_stops_it_too(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, sig: signal.Signals
) -> None:
    """The call runs already but Popen hasn't returned it: a TERM or Ctrl-C there must not leave it running."""
    child = tmp_path / "child"
    claude = _fake_claude(tmp_path, f'echo $$ > "{child}"\nexec sleep 300\n')

    class Popen(subprocess.Popen):
        def __init__(self, *args: Any, **kwargs: Any) -> None:
            super().__init__(*args, **kwargs)
            wait_until(lambda: has_text(child), timeout=60, message="the call never started")
            os.kill(os.getpid(), sig)

    previous = signal.signal(signal.SIGINT, signal.default_int_handler)
    try:
        with monkeypatch.context() as patch:
            patch.setattr(subprocess, "Popen", Popen)
            if sig == signal.SIGINT:
                with pytest.raises(KeyboardInterrupt):
                    rlr.refresh_login(claude_bin=str(claude), environ=_base_env(tmp_path))
            else:
                result = rlr.refresh_login(claude_bin=str(claude), environ=_base_env(tmp_path))
                assert (result.outcome, result.message) == ("timed_out", "it was stopped")
    finally:
        signal.signal(signal.SIGINT, previous)
    assert _wait_gone(_read_pid(child))


@pytest.mark.parametrize("sig", [signal.SIGTERM, signal.SIGINT])
def test_a_stop_while_waiting_for_the_lock_ends_the_wait_at_once(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, sig: signal.Signals
) -> None:
    """No call is made and this refresh leaves no lock: the next one gets it."""
    claude, record = _recording_claude(tmp_path)
    monkeypatch.setattr(rlr, "LOCK_WAIT_SECONDS", 300.0)
    real_sleep, polls = time.sleep, []

    def poll(seconds: float) -> None:
        polls.append(seconds)
        assert len(polls) == 1, "still waiting after the stop"
        os.kill(os.getpid(), sig)
        real_sleep(0)

    previous = signal.signal(signal.SIGINT, signal.default_int_handler)
    try:
        with rlr._only_refresh(0.0, time.monotonic) as blocked, monkeypatch.context() as patch:
            assert blocked is None
            patch.setattr(rlr.time, "sleep", poll)
            if sig == signal.SIGINT:
                with pytest.raises(KeyboardInterrupt):
                    rlr.refresh_login(claude_bin=str(claude), timeout=600, environ=_base_env(tmp_path))
            else:
                result = rlr.refresh_login(claude_bin=str(claude), timeout=600, environ=_base_env(tmp_path))
                assert (result.outcome, result.message) == ("timed_out", "it was stopped")
    finally:
        signal.signal(signal.SIGINT, previous)
    assert polls and not record.exists()
    with rlr._only_refresh(0.0, time.monotonic) as blocked:
        assert blocked is None


def test_deferred_stop_signals_reach_their_handlers_in_order_and_every_handler_is_back() -> None:
    got: list[int] = []
    previous = {sig: signal.signal(sig, lambda s, _f: got.append(s)) for sig in (signal.SIGTERM, signal.SIGHUP)}
    ours = {sig: signal.getsignal(sig) for sig in previous}
    ignored = signal.signal(signal.SIGINT, signal.SIG_IGN)
    try:
        with rlr.stop_signals_deferred():
            os.kill(os.getpid(), signal.SIGHUP)
            os.kill(os.getpid(), signal.SIGTERM)
            os.kill(os.getpid(), signal.SIGINT)  # ignored stays ignored
            assert got == []
        assert got == [signal.SIGHUP, signal.SIGTERM]
        assert {sig: signal.getsignal(sig) for sig in ours} == ours
        assert signal.getsignal(signal.SIGINT) is signal.SIG_IGN
    finally:
        signal.signal(signal.SIGINT, ignored)
        for sig, handler in previous.items():
            signal.signal(sig, handler)


def test_no_sigterm_handler_off_the_main_thread() -> None:
    seen: list[bool] = []

    def body() -> None:
        with rlr._stop_on_sigterm():
            seen.append(True)

    t = threading.Thread(target=body)
    t.start()
    t.join()
    assert seen == [True]


def test_only_the_first_sigterm_stops_the_call() -> None:
    """A second TERM while the call's group is being stopped (_kill_group's grace) mustn't skip its KILL."""
    with rlr._stop_on_sigterm():
        handler = signal.getsignal(signal.SIGTERM)
        assert callable(handler)
        with pytest.raises(rlr._Stopped):
            handler(signal.SIGTERM, None)
        assert handler(signal.SIGTERM, None) is None


def test_kill_group_escalates_when_terminate_is_ignored(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    import subprocess

    ready = tmp_path / "ready"
    claude = _fake_claude(tmp_path, f"trap '' TERM\necho 1 > '{ready}'\nwhile :; do sleep 0.1; done\n")
    proc = subprocess.Popen([str(claude)], start_new_session=True)
    _read_pid(ready)  # the trap is in place
    monkeypatch.setattr(rlr, "_KILL_GRACE_SECONDS", 0.5)
    rlr._kill_group(proc)
    assert proc.returncode == -signal.SIGKILL


def test_a_stop_during_the_grace_never_skips_the_kill(monkeypatch: pytest.MonkeyPatch) -> None:
    """The call timed out and the run's first stop arrives in the grace: run_start's handler raises in the wait."""
    sent: list[int] = []
    monkeypatch.setattr(os, "killpg", lambda _pg, sig: sent.append(sig))

    class _P:
        pid = 999_999
        waits = 0

        def wait(self, timeout: float) -> int:
            self.waits += 1
            if self.waits == 1:
                raise run_start.Stopped(signal.SIGTERM)
            return -signal.SIGKILL

    with pytest.raises(run_start.Stopped):
        rlr._kill_group(_P())
    assert sent == [signal.SIGTERM, signal.SIGKILL]


def test_refresh_env_defaults_to_this_process(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("ANTHROPIC_API_KEY", FAKE_SECRET)
    monkeypatch.setenv("SCOUT_RUN_TYPE", "research")
    env = rlr.refresh_env()
    assert "ANTHROPIC_API_KEY" not in env and "SCOUT_RUN_TYPE" not in env
    assert env["HOME"] == os.environ["HOME"]


def test_cli_prints_one_line_and_exits_with_the_outcome(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("CLAUDE_CODE_OAUTH_TOKEN", raising=False)
    claude, _ = _recording_claude(tmp_path, output=FAKE_SECRET)
    res = CliRunner().invoke(app, ["auth", "refresh-login", "--claude-bin", str(claude), "--timeout", "30"])
    assert res.exit_code == 0, res.output
    assert res.output.startswith("pre-run login refresh done") and res.output.count("\n") == 1
    assert FAKE_SECRET not in res.output

    failing, _ = _recording_claude(tmp_path, output="Not logged in", exit_code=1)
    res = CliRunner().invoke(app, ["auth", "refresh-login", "--claude-bin", str(failing), "--json"])
    assert res.exit_code == 5
    doc = json.loads(res.output)
    assert doc == {
        "schema_version": 1,
        "outcome": "rejected",
        "reason": "rejected",
        "message": doc["message"],
        "seconds": doc["seconds"],
    }


def test_cli_skips_under_a_token(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("CLAUDE_CODE_OAUTH_TOKEN", FAKE_SECRET)
    res = CliRunner().invoke(app, ["auth", "refresh-login", "--claude-bin", str(tmp_path / "unused")])
    assert res.exit_code == 4
    assert FAKE_SECRET not in res.output


def test_one_refresh_at_a_time(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """While another refresh holds the lock this one makes no call, and says so as an unclear failure."""
    claude, record = _recording_claude(tmp_path)
    monkeypatch.setattr(rlr, "LOCK_WAIT_SECONDS", 0.3)

    with rlr._only_refresh(0.0, time.monotonic) as held:
        assert held is None
        result = rlr.refresh_login(claude_bin=str(claude), timeout=10, environ=_base_env(tmp_path))
    after = rlr.refresh_login(claude_bin=str(claude), timeout=10, environ=_base_env(tmp_path))

    assert (result.outcome, result.reason, result.exit_code) == ("failed", "busy", 1)
    assert after.outcome == "ok", "the lock is let go when the refresh ends"


def test_a_clock_that_jumps_during_a_refresh_does_not_let_a_second_one_in(monkeypatch: pytest.MonkeyPatch) -> None:
    """As after a sleep, forward, or when the clock is set back."""
    now = time.time()
    with rlr._only_refresh(0.0, time.monotonic) as first:
        for jump in (3600.0, -3600.0):
            with monkeypatch.context() as clock:
                clock.setattr(time, "time", lambda jump=jump: now + jump)
                with rlr._only_refresh(0.0, time.monotonic) as second:
                    assert (first, second) == (None, "busy")


def test_a_refresh_in_another_process_keeps_this_one_out() -> None:
    """The mark's clock is the machine's, not the process's."""
    code = "import sys, time\nfrom scout import run_login_refresh as rlr\n"
    code += "with rlr._only_refresh(0.0, time.monotonic) as got:\n    print(got, flush=True); sys.stdin.read()\n"
    other = subprocess.Popen([sys.executable, "-c", code], stdin=subprocess.PIPE, stdout=subprocess.PIPE)
    try:
        assert other.stdout is not None and other.stdout.readline() == b"None\n"
        with rlr._only_refresh(0.0, time.monotonic) as here:
            assert here == "busy"
    finally:
        other.communicate(timeout=30)
    with rlr._only_refresh(0.0, time.monotonic) as after:
        assert after is None


def test_a_very_long_refresh_still_leaves_a_mark_that_counts() -> None:
    with (
        rlr._only_refresh(0.0, time.monotonic, lasts=99999.0) as first,
        rlr._only_refresh(0.0, time.monotonic) as second,
    ):
        assert (first, second) == (None, "busy")


def _hold(how: int) -> subprocess.Popen[bytes]:
    """Another process that holds the lock file open ``how`` and locked, as no refresh does: without a mark."""
    from scout.kb import hook_paths

    path = hook_paths.login_refresh_lock_path(os.environ)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.touch(mode=0o600)
    code = "import fcntl,os,sys,time; fd=os.open(sys.argv[1], int(sys.argv[2])); fcntl.flock(fd, fcntl.LOCK_EX)\n"
    holder = subprocess.Popen(
        [sys.executable, "-c", code + "print('held', flush=True); time.sleep(300)", str(path), str(how)],
        stdout=subprocess.PIPE,
    )
    assert holder.stdout is not None and holder.stdout.readline() == b"held\n"
    return holder


@pytest.mark.parametrize("how", [os.O_RDONLY, os.O_RDWR])
def test_a_lock_no_refresh_holds_only_delays_one(tmp_path: Path, how: int) -> None:
    claude, record = _recording_claude(tmp_path)
    holder = _hold(how)
    try:
        for _ in range(2):  # and the next one, which finds no mark of the first
            assert rlr.refresh_login(claude_bin=str(claude), timeout=60, environ=_base_env(tmp_path)).outcome == "ok"
    finally:
        holder.kill()
        holder.wait()
    assert record.exists()


def test_a_refresh_that_went_ahead_past_such_a_lock_keeps_the_next_one_out(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(rlr, "_UNMARKED_WAIT_SECONDS", 0.0)
    holder = _hold(os.O_RDONLY)
    try:
        with rlr._only_refresh(0.0, time.monotonic) as first, rlr._only_refresh(0.0, time.monotonic) as second:
            assert (first, second) == (None, "busy")
        holder.kill()
        holder.wait()
        with rlr._only_refresh(0.0, time.monotonic) as after:
            assert after is None
    finally:
        holder.kill()
        holder.wait()


@pytest.mark.parametrize(
    "left",
    [
        "",
        "not a mark",
        "999999999999999999999 {soon} x",
        "0 {soon} x",
        "{pid} {past} x",
        "{pid} {far} x",  # left before a restart, or by a clock that isn't this one
        "{pid} {epoch} x",
    ],
)
def test_a_mark_that_is_no_running_refreshs_is_ignored(left: str) -> None:
    from scout.kb import hook_paths

    path = hook_paths.login_refresh_lock_path(os.environ)
    path.parent.mkdir(parents=True, exist_ok=True)
    now = int(time.monotonic())
    far = now + int(rlr._LONGEST_MARK_SECONDS) + 60
    # Filled in here: a pid or a time in a test's name would differ between xdist's workers.
    path.write_text(
        left.format(pid=os.getpid(), soon=now + 60, past=now - 1, far=far, epoch=int(time.time()) + 60),
        encoding="utf-8",
    )

    with rlr._only_refresh(0.0, time.monotonic) as blocked:
        assert blocked is None


def test_a_mark_of_a_process_that_is_gone_is_ignored() -> None:
    gone = subprocess.Popen([sys.executable, "-c", ""])
    gone.wait()
    assert not rlr._live(f"{gone.pid} {int(time.monotonic()) + 60} x".encode())
    assert rlr._live(f"{os.getpid()} {int(time.monotonic()) + 60} x".encode())


def test_a_lock_that_cannot_be_made_does_not_stop_the_refresh(tmp_path: Path) -> None:
    from scout.kb import hook_paths

    folder = hook_paths.login_refresh_lock_path(os.environ).parent
    folder.parent.mkdir(parents=True, exist_ok=True)
    folder.write_text("in the way", encoding="utf-8")
    claude, record = _recording_claude(tmp_path)

    result = rlr.refresh_login(claude_bin=str(claude), timeout=10, environ=_base_env(tmp_path))

    assert result.outcome == "ok" and record.exists()
