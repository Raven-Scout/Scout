"""scout.run_start: the sign-in check, then the pre-session hooks, each within its time budget (#922)."""

from __future__ import annotations

import ast
import contextlib
import hashlib
import json
import os
import re
import signal
import subprocess
import textwrap
import threading
import time
from collections.abc import Callable, Iterator
from pathlib import Path
from typing import Any

import pytest
import yaml
from typer.testing import CliRunner

from scout import __version__, claude_auth, health, layout, run_login_refresh, run_start, run_steps
from scout.cli import app
from tests._waits import has_text, wait_until

REPO_ROOT = Path(__file__).resolve().parents[3]  # …/plugin
DEFAULTS = REPO_ROOT / "engine" / "scout" / "defaults" / "scout-config.yaml"
TEMPLATES = REPO_ROOT / "templates"
LOCK_LIB = TEMPLATES / "scripts" / "scout-lock.sh.tmpl"


@pytest.fixture(autouse=True)
def _default_stop_signals() -> Iterator[None]:
    """Each test starts with the stop signals at their defaults, and leaves them as it found them.

    `_stop_on_signals` leaves an ignored signal ignored, and this process may have one ignored: pytest started
    under nohup, or an earlier test in the same worker that ran a CLI command which ignores SIGHUP.
    """
    defaults = {
        signal.SIGTERM: signal.SIG_DFL,
        signal.SIGHUP: signal.SIG_DFL,
        signal.SIGINT: signal.default_int_handler,
    }
    previous = {sig: signal.signal(sig, handler) for sig, handler in defaults.items()}
    try:
        yield
    finally:
        for sig, handler in previous.items():
            signal.signal(sig, handler)


def _script(path: Path, body: str) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text("#!/bin/bash\n" + textwrap.dedent(body), encoding="utf-8")
    path.chmod(0o755)
    return path


def _alive(pid: int) -> bool:
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    # A zombie still answers kill 0 until its parent reaps it; ps says Z.
    stat = subprocess.run(["ps", "-o", "stat=", "-p", str(pid)], capture_output=True, text=True).stdout.strip()
    return bool(stat) and not stat.startswith("Z")


def _wait_gone(pid: int, seconds: float = 10.0) -> bool:
    deadline = time.monotonic() + seconds
    while time.monotonic() < deadline:
        if not _alive(pid):
            return True
        time.sleep(0.05)
    return False


def _wait_gone_or_kill(pid: int) -> bool:
    """As :func:`_wait_gone`, and a process still there is killed, so a failing test leaves nothing running."""
    gone = _wait_gone(pid)
    if not gone:
        with contextlib.suppress(ProcessLookupError):
            os.kill(pid, signal.SIGKILL)
    return gone


# ----- the hook table and its budgets ---------------------------------------------


def test_the_shipped_budgets_are_the_hook_defaults() -> None:
    shipped = yaml.safe_load(DEFAULTS.read_text(encoding="utf-8"))["run_start"]["hook_timeouts_s"]
    assert shipped == {h.name: h.timeout_s for h in run_start.HOOKS}


def test_every_runner_names_known_hooks_in_order() -> None:
    assert set(run_start.RUNNER_HOOKS) == {"scout", "dreaming", "research", "respond"}
    for hooks in run_start.RUNNER_HOOKS.values():
        assert list(hooks) == [h for h in run_start.HOOK_NAMES if h in hooks]


def test_the_ledger_and_health_know_the_same_hooks() -> None:
    assert health._HOOKS == run_start.HOOK_NAMES
    outcome = (REPO_ROOT / "templates" / "scripts" / "run-outcome.sh.tmpl").read_text(encoding="utf-8")
    (names,) = re.findall(r"known_hooks = (\([^)]*\))", outcome)
    assert ast.literal_eval(names) == run_start.HOOK_NAMES


def test_the_untimed_fallback_runs_the_same_hooks_with_the_same_arguments() -> None:
    """scout-lock.sh's _scout_hooks_untimed (an engine without `run-start`) must match the table."""
    text = LOCK_LIB.read_text(encoding="utf-8")
    body = text[text.index("_scout_hooks_untimed() {") :]
    calls = re.findall(r'scout_step (\w+) "\$SCOUT_DIR/([^"]+)"([^>]*)>>', body)
    seen = {name: (path, args.split()) for name, path, args in calls}
    for hook in run_start.HOOKS:
        path, args = seen[hook.name]
        assert path == hook.path
        assert [("{mode}" if a == '"$hook_mode"' else a) for a in args] == list(hook.args)
    assert 'if [ "$RUNNER_KIND" != research ]' in body  # research: materialize only
    assert run_start.RUNNER_HOOKS["research"] == ("materialize_daily_file",)


@pytest.mark.parametrize(
    ("runner", "mode", "want"),
    [
        ("scout", "morning-briefing", "morning-briefing"),
        ("dreaming", "dreaming-nightly", "dreaming"),
        ("respond", "respond", "respond"),
    ],
)
def test_hook_mode(runner: str, mode: str, want: str, tmp_path: Path) -> None:
    hook = run_start.HOOKS[0]
    assert run_start.hook_argv(tmp_path, hook, runner=runner, mode=mode) == [str(tmp_path / hook.rel(tmp_path)), want]


def _config(vault: Path, text: str) -> None:
    vault.mkdir(parents=True, exist_ok=True)
    (vault / "scout-config.yaml").write_text(textwrap.dedent(text), encoding="utf-8")


def test_timeouts_take_the_vaults_overrides_and_keep_defaults_for_bad_values(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    _config(
        tmp_path,
        """\
        run_start:
          hook_timeouts_s:
            cc_session_cache: 7
            kb_pre_filter: 0
            pre_session_data: "90"
            materialize_daily_file: true
            no_such_hook: 5
        """,
    )
    got = run_start.timeouts(tmp_path)
    assert got == {"kb_pre_filter": 120, "pre_session_data": 180, "cc_session_cache": 7, "materialize_daily_file": 60}
    err = capsys.readouterr().err
    assert "kb_pre_filter" in err and "pre_session_data" in err and "materialize_daily_file" in err
    assert "an unknown key under run_start; ignored" in err and "no_such_hook" not in err


def test_timeouts_ignore_a_section_that_isnt_a_mapping(tmp_path: Path) -> None:
    _config(tmp_path, "run_start:\n  hook_timeouts_s: 30\n")
    assert run_start.timeouts(tmp_path) == {h.name: h.timeout_s for h in run_start.HOOKS}


@pytest.mark.parametrize("section", [{"hook_timeouts_s": 30}, {"hook_timeouts_s": None}, "x"])
def test_timeouts_keep_the_defaults_when_the_loaded_budgets_arent_a_mapping(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, section: object
) -> None:
    monkeypatch.setattr("scout.config.vault_layer", lambda _d=None, **_kw: {"run_start": section})
    assert run_start.timeouts(tmp_path) == {h.name: h.timeout_s for h in run_start.HOOKS}


def test_signals_are_left_alone_off_the_main_thread() -> None:
    """signal.signal only works on the main thread; elsewhere the hooks still run, with their budgets."""
    before = signal.getsignal(signal.SIGTERM)
    seen: list[str] = []

    def body() -> None:
        with run_start._stop_on_signals():
            seen.append("ran")

    t = threading.Thread(target=body)
    t.start()
    t.join()
    assert seen == ["ran"]
    assert signal.getsignal(signal.SIGTERM) is before


def test_timeouts_survive_a_config_that_cant_load(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    def boom(_d: Path | None = None, **_kw: object) -> dict:
        raise RuntimeError("broken")

    monkeypatch.setattr("scout.config.vault_layer", boom)
    assert run_start.timeouts(tmp_path) == {h.name: h.timeout_s for h in run_start.HOOKS}


# ----- the sign-in check ---------------------------------------------------------


class _Store:
    kind = "keychain"

    def __init__(self, exists: bool | Exception) -> None:
        self._exists = exists

    def exists(self) -> bool:
        if isinstance(self._exists, Exception):
            raise self._exists
        return self._exists


def _refresh(outcome: str, *, calls: list | None = None):
    def fake(**kw: object) -> run_login_refresh.RefreshResult:
        if calls is not None:
            calls.append(kw)
        return run_login_refresh.RefreshResult(outcome, None, "words", 1.0)

    return fake


def test_sign_in_check_is_off_when_the_owner_turned_the_refresh_off() -> None:
    calls: list = []
    got = run_start.sign_in_check(
        runtime="claude-code",
        claude_bin="claude",
        environ={"SCOUT_PRERUN_REFRESH": "0"},
        refresh=_refresh("ok", calls=calls),
    )
    assert got[0] == "off" and not calls


def test_sign_in_check_leaves_another_runtime_alone() -> None:
    calls: list = []
    got = run_start.sign_in_check(
        runtime="antigravity", claude_bin="claude", environ={}, refresh=_refresh("ok", calls=calls)
    )
    assert got[0] == "other_runtime" and not calls


def test_sign_in_check_skips_a_run_on_a_token_in_the_environment() -> None:
    calls: list = []
    env = {claude_auth.ENV_VAR: "sk-ant-oat01-FAKE-TEST-TOKEN"}
    got = run_start.sign_in_check(
        runtime="claude-code", claude_bin="claude", environ=env, refresh=_refresh("ok", calls=calls)
    )
    assert got[0] == "token" and not calls


def test_sign_in_check_skips_a_run_on_a_stored_token() -> None:
    calls: list = []
    got = run_start.sign_in_check(
        runtime="claude-code", claude_bin="claude", environ={}, store=_Store(True), refresh=_refresh("ok", calls=calls)
    )
    assert got[0] == "token" and not calls


@pytest.mark.parametrize("store", [_Store(False), _Store(OSError("locked"))])
def test_sign_in_check_refreshes_the_login_without_a_readable_token(store: _Store) -> None:
    calls: list = []
    outcome, line = run_start.sign_in_check(
        runtime="claude-code",
        claude_bin="/opt/claude",
        environ={"SCOUT_PRERUN_REFRESH_TIMEOUT_S": "9"},
        store=store,
        refresh=_refresh("rejected", calls=calls),
    )
    assert outcome == "rejected" and "rejected" in line
    (call,) = calls
    assert call["claude_bin"] == "/opt/claude" and call["timeout"] == 9.0
    assert call["handle_sigterm"] is False  # a TERM is Stopped here, not a refresh that "timed out"


@pytest.mark.parametrize(("raw", "want"), [("", 60.0), ("0", 60.0), ("x", 60.0), ("123456", 60.0), ("45", 45.0)])
def test_sign_in_check_reads_the_timeout_as_the_wrapper_does(raw: str, want: float) -> None:
    calls: list = []
    run_start.sign_in_check(
        runtime="",
        claude_bin="c",
        environ={"SCOUT_PRERUN_REFRESH_TIMEOUT_S": raw},
        store=_Store(False),
        refresh=_refresh("ok", calls=calls),
    )
    assert calls[0]["timeout"] == want


def test_a_refresh_the_engine_skipped_counts_as_a_token() -> None:
    """The engine skips the refresh only on a token, which the wrapper reads (exit 4) as `token`."""
    got = run_start.sign_in_check(
        runtime="claude-code", claude_bin="c", environ={}, store=_Store(False), refresh=_refresh("skipped")
    )
    assert got[0] == "token"


def test_a_stop_during_the_check_goes_on_up() -> None:
    """Stopped is no Exception: the check never turns a stopped run into a failure it carries on past."""

    def stopped(**_kw: object) -> run_login_refresh.RefreshResult:
        raise run_start.Stopped(signal.SIGHUP)

    with pytest.raises(run_start.Stopped) as e:
        run_start.sign_in_check(runtime="claude-code", claude_bin="c", environ={}, store=_Store(False), refresh=stopped)
    assert e.value.signum == signal.SIGHUP


def test_a_stop_before_the_refresh_call_starts_goes_on_up(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    def interrupted(*_a: object, **_kw: object) -> None:
        raise KeyboardInterrupt

    monkeypatch.setattr(run_login_refresh.subprocess, "Popen", interrupted)
    with pytest.raises(KeyboardInterrupt):
        run_login_refresh.refresh_login(claude_bin="claude", environ={"HOME": str(tmp_path)}, handle_sigterm=False)


@pytest.mark.parametrize("sig", [signal.SIGTERM, signal.SIGHUP, signal.SIGINT])
def test_a_stop_during_the_real_refresh_stops_its_call_too(tmp_path: Path, sig: signal.Signals) -> None:
    """The refresh's `claude -p` runs in a session of its own: a stopped run must not leave it running."""
    pid_file = tmp_path / "pid"
    claude = _script(tmp_path / "claude", f'echo $$ > "{pid_file}"\nexec sleep 300\n')

    def stopper() -> None:
        while not (pid_file.exists() and pid_file.read_text().strip()):
            time.sleep(0.02)
        os.kill(os.getpid(), sig)

    t = threading.Thread(target=stopper)
    t.start()
    with pytest.raises(run_start.Stopped) as e, run_start._stop_on_signals():
        run_start.sign_in_check(
            runtime="claude-code",
            claude_bin=str(claude),
            environ={"HOME": str(tmp_path), "PATH": os.environ.get("PATH", "/usr/bin:/bin")},
            store=_Store(False),
        )
    t.join()
    assert e.value.signum == sig
    assert _wait_gone(int(pid_file.read_text()))


@contextlib.contextmanager
def _stopped_while_starting(monkeypatch: pytest.MonkeyPatch, pid_file: Path, sig: signal.Signals) -> Iterator[None]:
    """The stop lands while ``Popen`` is still returning: the child runs already, and nothing has its pid yet.

    A loaded machine does this by itself now and then: the child writes its pid, which is what the tests above wait
    for before they send the stop, sooner than its parent gets a core back."""

    class Popen(subprocess.Popen):
        def __init__(self, *args: Any, **kwargs: Any) -> None:
            super().__init__(*args, **kwargs)
            wait_until(lambda: has_text(pid_file), timeout=60, message="no child")
            os.kill(os.getpid(), sig)

    with monkeypatch.context() as patch:
        patch.setattr(subprocess, "Popen", Popen)
        yield


@pytest.mark.parametrize("sig", [signal.SIGTERM, signal.SIGHUP, signal.SIGINT])
def test_a_stop_while_the_refresh_call_is_starting_stops_it_too(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, sig: signal.Signals
) -> None:
    pid_file = tmp_path / "pid"
    claude = _script(tmp_path / "claude", f'echo $$ > "{pid_file}"\nexec sleep 300\n')
    with (
        _stopped_while_starting(monkeypatch, pid_file, sig),
        pytest.raises(run_start.Stopped) as e,
        run_start._stop_on_signals(),
    ):
        run_start.sign_in_check(
            runtime="claude-code",
            claude_bin=str(claude),
            environ={"HOME": str(tmp_path), "PATH": os.environ.get("PATH", "/usr/bin:/bin")},
            store=_Store(False),
        )
    assert e.value.signum == sig
    assert _wait_gone_or_kill(int(pid_file.read_text()))


@pytest.mark.parametrize("sig", [signal.SIGTERM, signal.SIGHUP, signal.SIGINT])
def test_a_stop_while_a_hook_is_starting_stops_it_too(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, sig: signal.Signals
) -> None:
    pid_file = tmp_path / "pid"
    hook = _script(tmp_path / "hook.sh", f'echo $$ > "{pid_file}"\nexec sleep 300\n')
    with (
        _stopped_while_starting(monkeypatch, pid_file, sig),
        pytest.raises(run_start.Stopped) as e,
        run_start._stop_on_signals(),
    ):
        run_start.run_hook([str(hook)], timeout=60)
    assert e.value.signum == sig
    assert _wait_gone_or_kill(int(pid_file.read_text()))


def test_a_check_that_crashes_never_stops_the_run() -> None:
    def boom(**_kw: object) -> run_login_refresh.RefreshResult:
        raise RuntimeError("no")

    got = run_start.sign_in_check(runtime="claude-code", claude_bin="c", environ={}, store=_Store(False), refresh=boom)
    assert got[0] == "failed" and "RuntimeError" in got[1]


def test_stored_token_in_a_file_store_needs_content(tmp_path: Path) -> None:
    path = tmp_path / "claude-oauth-token"
    store = claude_auth.FileTokenStore(path)
    assert run_start._stored_token(store) is False
    path.write_text("", encoding="utf-8")
    assert run_start._stored_token(store) is False
    path.write_text("sk-ant-oat01-FAKE-TEST-TOKEN\n", encoding="utf-8")
    path.chmod(0o600)
    assert run_start._stored_token(store) is True


def test_stored_token_on_the_default_store(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(claude_auth, "default_store", lambda: claude_auth.FileTokenStore(tmp_path / "none"))
    assert run_start._stored_token(None) is False


def test_stored_token_unstattable_file_is_none(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    store = claude_auth.FileTokenStore(tmp_path / "t")
    monkeypatch.setattr(claude_auth.FileTokenStore, "exists", lambda self: True)
    assert run_start._stored_token(store) is False


# ----- one hook ------------------------------------------------------------------


def test_a_hook_that_finishes_is_ok_or_failed(tmp_path: Path) -> None:
    ok = _script(tmp_path / "ok.sh", "exit 0\n")
    bad = _script(tmp_path / "bad.sh", "exit 3\n")
    assert run_start.run_hook([str(ok)], timeout=10)[:2] == ("ok", 0)
    assert run_start.run_hook([str(bad)], timeout=10)[:2] == ("failed", 3)


def test_a_hook_that_cant_start_is_failed(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    status, rc, _ = run_start.run_hook([str(tmp_path / "nope.sh")], timeout=5)
    assert (status, rc) == ("failed", None)
    assert "couldn't start" in capsys.readouterr().err


def test_a_hook_past_its_budget_has_its_group_stopped_and_only_its_group(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The hook and a child it left in its group are stopped; a process outside that group is not."""
    pids = tmp_path / "pids"
    # Both ignore TERM (the child inherits that), so only the KILL to the whole group ends them.
    hook = _script(
        tmp_path / "slow.sh",
        f"""\
        trap '' TERM
        sleep 300 &
        echo "$! $$" > "{pids}"
        wait
        """,
    )

    class Popen(subprocess.Popen):
        """The budget starts once the hook has written its pids: a loaded machine can take over a second to start it."""

        def __init__(self, *args: Any, **kwargs: Any) -> None:
            super().__init__(*args, **kwargs)
            wait_until(lambda: has_text(pids), timeout=60, message="the hook never started")

    bystander = subprocess.Popen(["sleep", "300"], start_new_session=True)
    try:
        with monkeypatch.context() as patch:
            patch.setattr(subprocess, "Popen", Popen)
            status, rc, secs = run_start.run_hook([str(hook)], timeout=0.2, grace=0.5)
        assert (status, rc) == ("timed_out", None)
        assert secs < 120  # its budget ended it, not its own 300 s
        child, leader = (int(p) for p in pids.read_text(encoding="utf-8").split())
        gone = [_wait_gone_or_kill(pid) for pid in (child, leader)]
        assert gone == [True, True]
        assert bystander.poll() is None  # untouched
        assert os.getpgrp() != leader  # and this process's own group is still here
    finally:
        bystander.kill()
        bystander.wait()


def test_stop_group_never_signals_this_processs_own_group(monkeypatch: pytest.MonkeyPatch) -> None:
    sent: list = []
    monkeypatch.setattr(os, "killpg", lambda *a: sent.append(a))

    class _P:
        pid = os.getpgrp()

        def wait(self, timeout: float) -> int:
            return 0

    run_start._stop_group(_P(), 0.1)
    assert sent == []


def test_stop_group_waits_out_a_leader_that_wont_die(monkeypatch: pytest.MonkeyPatch) -> None:
    sent: list = []
    monkeypatch.setattr(os, "killpg", lambda pg, sig: sent.append(sig))

    class _P:
        pid = 999_999

        def wait(self, timeout: float) -> int:
            raise subprocess.TimeoutExpired("x", timeout)

    run_start._stop_group(_P(), 0.01)
    assert sent == [signal.SIGTERM, signal.SIGKILL]


class _Lingering:
    """A hook's group leader that outlives every wait; ``on_first_wait`` runs in the first."""

    pid = 999_999

    def __init__(self, on_first_wait: Callable[[], object]) -> None:
        self.waits = 0
        self.on_first_wait = on_first_wait

    def wait(self, timeout: float) -> int:
        self.waits += 1
        if self.waits == 1:
            self.on_first_wait()
        raise subprocess.TimeoutExpired("x", timeout)


@pytest.mark.parametrize("sig", [signal.SIGTERM, signal.SIGHUP, signal.SIGINT])
def test_a_stop_during_the_grace_never_skips_the_kill(monkeypatch: pytest.MonkeyPatch, sig: int) -> None:
    """A stop signal while a group is stopped for its budget is held until it's gone, then still stops the run."""
    sent: list = []
    monkeypatch.setattr(os, "killpg", lambda _pg, s: sent.append(s))

    with pytest.raises(run_start.Stopped) as e, run_start._stop_on_signals():
        # The handler runs in the wait, as the signal arriving there would run it.
        run_start._stop_group(_Lingering(lambda: signal.getsignal(sig)(sig, None)), 0.01)
    assert e.value.signum == sig
    assert sent == [signal.SIGTERM, signal.SIGKILL]
    assert run_start._Signals.held is None


def test_a_ctrl_c_with_no_handler_still_lets_the_kill_go(monkeypatch: pytest.MonkeyPatch) -> None:
    sent: list = []
    monkeypatch.setattr(os, "killpg", lambda _pg, s: sent.append(s))

    def interrupt() -> None:
        raise KeyboardInterrupt

    with pytest.raises(KeyboardInterrupt):
        run_start._stop_group(_Lingering(interrupt), 0.01)
    assert sent == [signal.SIGTERM, signal.SIGKILL]


def test_after_the_first_stop_every_later_one_is_ignored(monkeypatch: pytest.MonkeyPatch) -> None:
    """The reaper's second TERM (to each pid, after the group's) lands while the run stops: it changes nothing."""
    sent: list = []
    monkeypatch.setattr(os, "killpg", lambda _pg, s: sent.append(s))

    with run_start._stop_on_signals():
        with pytest.raises(run_start.Stopped):
            run_start._on_stop_signal(signal.SIGTERM, None)
        assert run_start._on_stop_signal(signal.SIGINT, None) is None
        # The group the first stop interrupted is stopped in full, with no stop raised out of it.
        run_start._stop_group(_Lingering(lambda: run_start._on_stop_signal(signal.SIGTERM, None)), 0.01)
    assert sent == [signal.SIGTERM, signal.SIGKILL]
    assert not run_start._Signals.stopping


def test_a_signal_ignored_at_the_start_stays_ignored() -> None:
    previous = signal.signal(signal.SIGINT, signal.SIG_IGN)
    try:
        with run_start._stop_on_signals():
            assert signal.getsignal(signal.SIGINT) is signal.SIG_IGN
            assert signal.getsignal(signal.SIGTERM) is run_start._on_stop_signal
        assert signal.getsignal(signal.SIGINT) is signal.SIG_IGN
    finally:
        signal.signal(signal.SIGINT, previous)


def test_a_group_stopped_with_no_signal_raises_nothing(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(os, "killpg", lambda _pg, _sig: None)

    class _P:
        pid = 999_999

        def wait(self, timeout: float) -> int:
            return 0

    with run_start._stop_on_signals():
        run_start._stop_group(_P(), 0.01)
    assert run_start._Signals.held is None


def test_a_stop_while_a_hook_runs_stops_the_hook_too(tmp_path: Path) -> None:
    pid_file = tmp_path / "pid"
    hook = _script(tmp_path / "h.sh", f'echo $$ > "{pid_file}"\nexec sleep 300\n')

    def stopper() -> None:
        while not (pid_file.exists() and pid_file.read_text().strip()):
            time.sleep(0.02)
        os.kill(os.getpid(), signal.SIGTERM)

    t = threading.Thread(target=stopper)
    t.start()
    with pytest.raises(run_start.Stopped), run_start._stop_on_signals():
        run_start.run_hook([str(hook)], timeout=60, grace=0.5)
    t.join()
    assert _wait_gone(int(pid_file.read_text()))


# ----- the hooks of a run --------------------------------------------------------


def _vault_with_hooks(tmp_path: Path, *, slow: str | None = None) -> tuple[Path, Path]:
    vault = tmp_path / "Scout"
    (vault / ".scout-logs").mkdir(parents=True)
    ran = tmp_path / "ran"
    for hook in run_start.HOOKS:
        body = f'echo "{hook.name} $*" >> "{ran}"\n'
        if hook.name == slow:
            body += "exec sleep 300\n"
        _script(vault / hook.rel(vault), body)
    return vault, ran


def _end_rows(vault: Path) -> dict[str, dict]:
    return {r["step"]: r for r in run_steps.read(vault) if r["event"] == "end"}


def test_run_hooks_runs_each_in_order_with_its_arguments(tmp_path: Path) -> None:
    vault, ran = _vault_with_hooks(tmp_path)
    results = run_start.run_hooks(vault, runner="scout", mode="morning-briefing", budgets={})
    assert [r.status for r in results] == ["ok"] * 4
    assert ran.read_text(encoding="utf-8").splitlines() == [
        "kb_pre_filter morning-briefing",
        "pre_session_data morning-briefing",
        "cc_session_cache 24",
        "materialize_daily_file ",
    ]
    ends = _end_rows(vault)
    assert {n: ends[n]["status"] for n in run_start.HOOK_NAMES} == dict.fromkeys(run_start.HOOK_NAMES, "ok")
    assert ends["kb_pre_filter"]["runner"] == "scout" and ends["kb_pre_filter"]["mode"] == "morning-briefing"


def test_run_hooks_can_run_only_some(tmp_path: Path) -> None:
    vault, ran = _vault_with_hooks(tmp_path)
    results = run_start.run_hooks(vault, runner="scout", mode="m", budgets={}, only=run_start.ALWAYS)
    assert [r.name for r in results] == ["materialize_daily_file"]
    assert ran.read_text(encoding="utf-8").splitlines() == ["materialize_daily_file "]


def test_every_runner_makes_todays_file() -> None:
    assert all(name in hooks for name in run_start.ALWAYS for hooks in run_start.RUNNER_HOOKS.values())
    # Last, as before #922: pre-session data reads today's file as it stood before the run.
    assert all(hooks[-1] == "materialize_daily_file" for hooks in run_start.RUNNER_HOOKS.values())


def test_research_runs_only_materialize(tmp_path: Path) -> None:
    vault, ran = _vault_with_hooks(tmp_path)
    results = run_start.run_hooks(vault, runner="research", mode="research", budgets={})
    assert [r.name for r in results] == ["materialize_daily_file"]
    assert ran.read_text(encoding="utf-8").splitlines() == ["materialize_daily_file "]


def test_a_missing_hook_is_skipped_quietly(tmp_path: Path) -> None:
    vault = tmp_path / "Scout"
    (vault / ".scout-logs").mkdir(parents=True)
    (vault / "scripts").mkdir()
    (vault / "scripts" / "pre-session-data.sh").write_text("#!/bin/bash\n", encoding="utf-8")  # not executable
    results = run_start.run_hooks(vault, runner="dreaming", mode="dreaming-nightly", budgets={})
    assert {r.status for r in results} == {"missing"}
    assert list(run_steps.read(vault)) == []


def test_a_hook_past_its_budget_is_recorded_and_the_rest_still_run(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    vault, ran = _vault_with_hooks(tmp_path, slow="cc_session_cache")
    results = run_start.run_hooks(vault, runner="respond", mode="respond", budgets={"cc_session_cache": 1}, grace=0.5)
    assert [(r.name, r.status) for r in results] == [
        ("kb_pre_filter", "ok"),
        ("pre_session_data", "ok"),
        ("cc_session_cache", "timed_out"),
        ("materialize_daily_file", "ok"),
    ]
    end = _end_rows(vault)["cc_session_cache"]
    assert end["status"] == "timed_out" and end["timeout_s"] == 1 and "exit_code" not in end
    assert "materialize_daily_file" in ran.read_text(encoding="utf-8")
    assert "cc_session_cache ran past its 1 s budget" in capsys.readouterr().err


def test_run_hooks_reads_the_vaults_budgets_by_default(tmp_path: Path) -> None:
    vault, _ = _vault_with_hooks(tmp_path, slow="materialize_daily_file")
    _config(vault, "run_start:\n  hook_timeouts_s:\n    materialize_daily_file: 1\n")
    results = run_start.run_hooks(vault, runner="research", mode="research", grace=0.2)
    assert [r.status for r in results] == ["timed_out"]


# ----- prepare: the check, then the hooks ------------------------------------------


def test_prepare_runs_the_hooks_after_a_good_check(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    order: list[str] = []

    def sign_in(**kw: object) -> tuple[str, str]:
        order.append("sign_in")
        return "ok", "pre-run login refresh done (fine)"

    def hooks(vault: Path, **kw: object) -> list[run_start.HookResult]:
        order.append("hooks")
        return [run_start.HookResult("kb_pre_filter", "ok"), run_start.HookResult("cc_session_cache", "timed_out")]

    (tmp_path / ".scout-logs").mkdir()
    got = run_start.prepare(
        tmp_path, runner="scout", mode="m", runtime="claude-code", claude_bin="c", sign_in=sign_in, hooks=hooks
    )
    assert order == ["sign_in", "hooks"]
    assert got.lines() == ["login=ok", "hooks=ran", "hook_timeouts=cc_session_cache"]
    err = capsys.readouterr().err
    assert "=== Claude sign-in: pre-run login refresh done (fine) ===" in err
    assert "couldn't read SKILL.md" in err  # this vault has none: no stamp, and the run log says so
    assert _end_rows(tmp_path)["sign_in_check"]["status"] == "ok"


def test_prepare_makes_only_todays_file_when_claude_rejects_the_login(tmp_path: Path) -> None:
    seen: list[dict] = []

    def hooks(vault: Path, **kw: object) -> list[run_start.HookResult]:
        seen.append(kw)
        return [run_start.HookResult("materialize_daily_file", "ok")]

    (tmp_path / ".scout-logs").mkdir()
    got = run_start.prepare(
        tmp_path,
        runner="dreaming",
        mode="m",
        runtime="claude-code",
        claude_bin="c",
        sign_in=lambda **kw: ("rejected", "rejected"),
        hooks=hooks,
    )
    assert got.lines() == ["login=rejected", "hooks=skipped_sign_in", "hook_timeouts="]
    assert [kw["only"] for kw in seen] == [run_start.ALWAYS]


@pytest.mark.parametrize(
    ("runner", "name"),
    [("scout", "SKILL.md"), ("dreaming", "DREAMING.md"), ("research", "RESEARCH.md"), ("respond", "RESPOND.md")],
)
def test_prepare_stamps_the_brain_the_session_is_given(tmp_path: Path, runner: str, name: str) -> None:
    """The runner's own brain file, as it is once the hooks are done (#930)."""
    (tmp_path / ".scout-logs").mkdir()
    for other in run_start.BRAIN_FILES.values():
        (tmp_path / other).write_text(f"before the hooks: {other}\n", encoding="utf-8")
    brain = f"# {name} — the brain\n".encode()

    def hooks(vault: Path, **_kw: object) -> list[run_start.HookResult]:
        (vault / name).write_bytes(brain)
        return []

    got = run_start.prepare(
        tmp_path,
        runner=runner,
        mode="m",
        runtime="claude-code",
        claude_bin="c",
        sign_in=lambda **_kw: ("ok", "fine"),
        hooks=hooks,
    )
    assert got.lines()[3:] == [
        f"brain_sha256={hashlib.sha256(brain).hexdigest()}",
        f"brain_bytes={len(brain)}",
        f"plugin_version={__version__}",
    ]


def test_a_layout_v2_vault_stamps_the_brain_in_scout_brain(tmp_path: Path) -> None:
    (tmp_path / ".scout-logs").mkdir()
    brain = tmp_path / layout.brain_path("SKILL")
    brain.parent.mkdir(parents=True)
    brain.write_bytes(b"# the brain\n")
    (tmp_path / "SKILL.md").write_text("an old copy at the root\n", encoding="utf-8")
    got = run_start.prepare(
        tmp_path,
        runner="scout",
        mode="m",
        runtime="claude-code",
        claude_bin="c",
        sign_in=lambda **_kw: ("ok", "fine"),
        hooks=lambda _vault, **_kw: [],
    )
    assert f"brain_sha256={hashlib.sha256(b'# the brain' + bytes([10])).hexdigest()}" in got.lines()


def test_every_runner_has_a_brain_file_its_prompt_names() -> None:
    assert set(run_start.BRAIN_FILES) == set(run_start.RUNNER_HOOKS)
    for runner, name in run_start.BRAIN_FILES.items():
        text = (TEMPLATES / f"run-{runner}.sh.tmpl").read_text(encoding="utf-8")
        assert f"Read {{{{SCOUT_DIR}}}}/{layout.brain_path(name.removesuffix('.md'))} in full" in text


@pytest.mark.parametrize("kind", ["missing", "link", "folder", "fifo", "too big"])
def test_a_brain_that_isnt_a_plain_file_is_not_read(
    tmp_path: Path, capsys: pytest.CaptureFixture[str], kind: str
) -> None:
    brain = tmp_path / "SKILL.md"
    if kind == "link":
        (tmp_path / "elsewhere").write_text("x", encoding="utf-8")
        brain.symlink_to(tmp_path / "elsewhere")
    elif kind == "folder":
        brain.mkdir()
    elif kind == "fifo":
        os.mkfifo(brain)
    elif kind == "too big":
        with brain.open("wb") as fh:
            fh.truncate(run_start.BRAIN_MAX_BYTES + 1)  # sparse
    assert run_start.brain_stamp(tmp_path, "scout") is None
    assert "won't say which brain it read" in capsys.readouterr().err


def test_prepare_starts_no_hook_when_the_run_is_stopped_during_the_check(tmp_path: Path) -> None:
    def sign_in(**_kw: object) -> tuple[str, str]:
        raise run_start.Stopped(signal.SIGTERM)

    def hooks(vault: Path, **kw: object) -> list[run_start.HookResult]:
        raise AssertionError("no hook may start")

    (tmp_path / ".scout-logs").mkdir()
    with pytest.raises(run_start.Stopped):
        run_start.prepare(
            tmp_path, runner="scout", mode="m", runtime="claude-code", claude_bin="c", sign_in=sign_in, hooks=hooks
        )


def test_materialize_today_runs_only_todays_file(tmp_path: Path) -> None:
    vault, ran = _vault_with_hooks(tmp_path)
    got = run_start.materialize_today(vault, runner="dreaming", mode="dreaming-nightly")
    assert got.lines() == ["login=", "hooks=ran", "hook_timeouts="]
    assert ran.read_text(encoding="utf-8").splitlines() == ["materialize_daily_file "]


# ----- the CLI ---------------------------------------------------------------------


def test_cli_prints_the_lines_for_the_runner(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    seen: dict = {}

    def fake(vault: Path, **kw: object) -> run_start.Prepared:
        seen.update(kw, vault=vault)
        return run_start.Prepared("token", "ran", [run_start.HookResult("kb_pre_filter", "timed_out")])

    monkeypatch.setattr(run_start, "prepare", fake)
    result = CliRunner().invoke(
        app,
        [
            "run-start",
            "prepare",
            "--vault",
            str(tmp_path),
            "--runner",
            "scout",
            "--mode",
            "m",
            "--claude-bin",
            "/x/claude",
        ],
    )
    assert result.exit_code == 0, result.output
    assert result.stdout.splitlines() == ["login=token", "hooks=ran", "hook_timeouts=kb_pre_filter"]
    assert seen["runner"] == "scout" and seen["runtime"] == "claude-code" and seen["claude_bin"] == "/x/claude"


@pytest.mark.parametrize("step", ["prepare", "materialize"])
def test_cli_refuses_an_unknown_runner(tmp_path: Path, step: str) -> None:
    """Never with 2, which the runner reads as an engine without `run-start`."""
    result = CliRunner().invoke(app, ["run-start", step, "--vault", str(tmp_path), "--runner", "x", "--mode", "m"])
    assert result.exit_code == 64


@pytest.mark.parametrize(
    ("raised", "want"),
    [(run_start.Stopped(), 143), (run_start.Stopped(signal.SIGHUP), 129), (KeyboardInterrupt(), 130)],
)
@pytest.mark.parametrize(("step", "target"), [("prepare", "prepare"), ("materialize", "materialize_today")])
def test_cli_exits_128_plus_the_signal_when_the_run_is_stopped(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, raised: BaseException, want: int, step: str, target: str
) -> None:
    def stopped(vault: Path, **kw: object) -> run_start.Prepared:
        raise raised

    monkeypatch.setattr(run_start, target, stopped)
    result = CliRunner().invoke(app, ["run-start", step, "--vault", str(tmp_path), "--runner", "scout", "--mode", "m"])
    assert result.exit_code == want
    assert "hooks=" not in result.stdout


def test_cli_materialize_prints_the_lines(tmp_path: Path) -> None:
    vault, ran = _vault_with_hooks(tmp_path)
    result = CliRunner().invoke(
        app, ["run-start", "materialize", "--vault", str(vault), "--runner", "research", "--mode", "research"]
    )
    assert result.exit_code == 0, result.output
    assert result.stdout.splitlines() == ["login=", "hooks=ran", "hook_timeouts="]
    assert ran.read_text(encoding="utf-8").splitlines() == ["materialize_daily_file "]


# ----- health ----------------------------------------------------------------------


def _row(slot: str, finished: int, **extra: object) -> str:
    return json.dumps(
        {"slot": slot, "mode": slot, "started_at": finished - 60, "finished_at": finished, "exit_code": 0, **extra}
    )


def test_health_reads_hook_timeouts_and_reports_the_newest_run(tmp_path: Path) -> None:
    logs = tmp_path / ".scout-logs"
    logs.mkdir()
    now = int(time.time())
    (logs / "run-outcomes.jsonl").write_text(
        "\n".join(
            [
                _row("morning-briefing", now - 300, hook_timeouts=["cc_session_cache", "bogus", 3]),
                _row("morning-briefing", now - 200, outcome="skipped_budget"),  # starts no hook: says nothing
                _row("dreaming-nightly", now - 100, hook_timeouts="cc_session_cache"),  # not a list: ignored
            ]
        )
        + "\n",
        encoding="utf-8",
    )
    rows = health.read_outcomes(tmp_path)
    assert rows[0].hook_timeouts == ("cc_session_cache",) and rows[2].hook_timeouts == ()
    (finding,) = health.hook_timeout_findings(rows, vault=tmp_path)
    assert finding.id == "run.hook_timeout" and finding.severity == "note"
    assert "cc_session_cache" in finding.summary and "morning-briefing" in finding.summary
    assert "run_start.hook_timeouts_s" in finding.fix


def test_health_says_nothing_once_the_slots_next_run_is_clean(tmp_path: Path) -> None:
    logs = tmp_path / ".scout-logs"
    logs.mkdir()
    now = int(time.time())
    (logs / "run-outcomes.jsonl").write_text(
        _row("a", now - 300, hook_timeouts=["kb_pre_filter"]) + "\n" + _row("a", now - 100) + "\n", encoding="utf-8"
    )
    assert health.hook_timeout_findings(health.read_outcomes(tmp_path), vault=tmp_path) == []


def test_health_names_every_slot_and_hook(tmp_path: Path) -> None:
    logs = tmp_path / ".scout-logs"
    logs.mkdir()
    now = int(time.time())
    (logs / "run-outcomes.jsonl").write_text(
        _row("a", now - 300, hook_timeouts=["kb_pre_filter"])
        + "\n"
        + _row("b", now - 100, hook_timeouts=["materialize_daily_file"])
        + "\n",
        encoding="utf-8",
    )
    (finding,) = health.hook_timeout_findings(health.read_outcomes(tmp_path), vault=tmp_path)
    assert "slots a, b" in finding.summary and "kb_pre_filter, materialize_daily_file" in finding.summary
