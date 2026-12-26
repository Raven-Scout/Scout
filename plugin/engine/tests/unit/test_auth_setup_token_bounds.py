"""`scoutctl auth setup-token` can't wait forever (#928).

A setup left in a terminal tab nobody looks at waited inside `claude setup-token` or at the paste
prompt for days, holding the sign-in lock. These tests pin the two bounds: an overall time limit and
the process that started it going away. `claude` is never run for real: a stand-in script that never
exits plays it. Tokens are fake and the store is a temp folder.
"""

from __future__ import annotations

import os
import signal
import subprocess
import sys
import textwrap
import time
from datetime import UTC, datetime
from pathlib import Path

import pytest
from typer.testing import CliRunner

from scout import claude_auth
from scout.cli import app

FAKE = "sk-ant-oat01-FAKE-TEST-TOKEN-0000000000000000"
NOW = datetime(2026, 12, 11, 9, 0, tzinfo=UTC)
ENGINE = Path(__file__).resolve().parents[2]
runner = CliRunner()


@pytest.fixture(autouse=True)
def _file_store(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(claude_auth, "_system", lambda: "Linux")


@pytest.fixture(autouse=True)
def _fast_ticks(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(claude_auth, "_WATCH_TICK_SECONDS", 0.05)


@pytest.fixture
def home(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    h = tmp_path / "home"
    h.mkdir()
    monkeypatch.setenv("HOME", str(h))
    monkeypatch.delenv("CLAUDE_CODE_OAUTH_TOKEN", raising=False)
    return h


def _alive(pid: int) -> bool:
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    except PermissionError:  # reused by someone else's process: not ours any more
        return False
    return True


def _wait_gone(pid: int, seconds: float) -> bool:
    end = time.monotonic() + seconds
    while time.monotonic() < end:
        if not _alive(pid):
            return True
        time.sleep(0.05)
    return not _alive(pid)


def _stuck_claude(tmp_path: Path) -> tuple[Path, Path]:
    """A stand-in `claude` that records its pid and then waits forever, like one left at "Paste code here"."""
    pid_file = tmp_path / "claude.pid"
    script = tmp_path / "claude"
    script.write_text(f'#!/bin/sh\necho $$ > "{pid_file}"\nexec sleep 600\n', encoding="utf-8")
    script.chmod(0o755)
    return script, pid_file


def _read_pid(pid_file: Path, seconds: float = 10) -> int:
    end = time.monotonic() + seconds
    while time.monotonic() < end:
        text = pid_file.read_text(encoding="utf-8").strip() if pid_file.exists() else ""
        if text:
            return int(text)
        time.sleep(0.05)
    raise AssertionError(f"no pid in {pid_file}")


def _no_alarm_left() -> None:
    assert signal.getitimer(signal.ITIMER_REAL) == (0.0, 0.0)
    assert signal.getsignal(signal.SIGALRM) in (signal.SIG_DFL, None)


# --- the time limit -------------------------------------------------------------------


def test_a_cli_that_never_exits_is_stopped_at_the_time_limit(home: Path, tmp_path: Path) -> None:
    claude, pid_file = _stuck_claude(tmp_path)
    store = claude_auth.default_store()
    said: list[str] = []
    started = time.monotonic()
    code = claude_auth.setup_token(
        store,
        claude_bin=str(claude),
        interactive=True,
        run=claude_auth._run_inherited,
        read_secret=lambda _p: pytest.fail("no paste after a stopped CLI"),
        say=said.append,
        timeout=1.0,
    )
    assert code == 1
    assert time.monotonic() - started < 15
    assert _wait_gone(_read_pid(pid_file), 5), "the stand-in claude outlived the setup"
    assert not store.exists()
    assert any("nothing stored" in s.lower() and "--timeout" in s for s in said), said
    _no_alarm_left()


def test_a_paste_that_never_comes_is_stopped_at_the_time_limit(home: Path) -> None:
    store = claude_auth.default_store()
    said: list[str] = []

    def never_pasted(_prompt: str) -> str:
        time.sleep(60)
        return FAKE

    code = claude_auth.setup_token(
        store,
        claude_bin="/opt/fake/claude",
        interactive=True,
        run=lambda _argv: 0,
        read_secret=never_pasted,
        say=said.append,
        timeout=0.5,
    )
    assert code == 1
    assert not store.exists()
    _no_alarm_left()


def test_a_question_nobody_answers_is_stopped_at_the_time_limit(home: Path) -> None:
    def never_answered(_q: str) -> bool:
        time.sleep(60)
        return True

    code = claude_auth.setup_token(
        claude_auth.default_store(),
        claude_bin="/opt/fake/claude",
        interactive=True,
        run=lambda _argv: pytest.fail("claude must not start without an answer"),
        read_secret=lambda _p: FAKE,
        say=lambda _s: None,
        confirm=never_answered,
        timeout=0.5,
    )
    assert code == 1
    _no_alarm_left()


def test_the_store_is_never_cut_off_by_the_time_limit(home: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """The limit covers the waits, never the write: a store cut off half way is worse than none."""
    seen: list[tuple[float, float]] = []
    real_save = claude_auth.save_token

    def save(store: claude_auth.TokenStore, token: str, **kw: object) -> None:
        seen.append(signal.getitimer(signal.ITIMER_REAL))
        real_save(store, token, **kw)  # type: ignore[arg-type]

    monkeypatch.setattr(claude_auth, "save_token", save)
    store = claude_auth.default_store()
    code = claude_auth.setup_token(
        store,
        claude_bin="/opt/fake/claude",
        interactive=True,
        run=lambda _argv: 0,
        read_secret=lambda _p: FAKE,
        say=lambda _s: None,
        now=NOW,
    )
    assert code == 0 and store.read() == FAKE
    assert seen == [(0.0, 0.0)]
    _no_alarm_left()


def test_a_finished_setup_stores_what_it_always_stored(home: Path) -> None:
    store = claude_auth.default_store()
    said: list[str] = []
    code = claude_auth.setup_token(
        store,
        claude_bin="/opt/fake/claude",
        interactive=True,
        run=lambda _argv: 0,
        read_secret=lambda _p: FAKE,
        say=said.append,
        now=NOW,
    )
    assert code == 0
    assert store.read() == FAKE
    assert claude_auth.status(store, now=NOW).mode == "token"
    assert FAKE not in "\n".join(said)


def test_a_pipe_that_never_closes_is_stopped_at_the_time_limit(home: Path) -> None:
    store = claude_auth.default_store()
    said: list[str] = []

    def never_closed() -> str:
        time.sleep(60)
        return FAKE

    assert claude_auth.store_piped(store, never_closed, say=said.append, timeout=0.5) == 1
    assert not store.exists()
    assert any("--timeout" in s for s in said)
    _no_alarm_left()


def test_a_piped_token_is_stored(home: Path) -> None:
    store = claude_auth.default_store()
    assert claude_auth.store_piped(store, lambda: FAKE + "\n", say=lambda _s: None, now=NOW) == 0
    assert store.read() == FAKE


def test_the_default_limit_leaves_a_person_minutes_not_seconds() -> None:
    assert claude_auth.SETUP_TIMEOUT_SECONDS >= 15 * 60


def test_the_cli_passes_its_timeout_on(home: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    seen: dict[str, object] = {}

    def fake_setup(store: claude_auth.TokenStore, **kw: object) -> int:
        seen.update(kw)
        return 0

    monkeypatch.setattr(claude_auth, "setup_token", fake_setup)
    result = runner.invoke(app, ["auth", "setup-token", "--claude-bin", "/opt/fake/claude", "--timeout", "90"])
    assert result.exit_code == 0, result.output
    assert seen["timeout"] == 90.0


def test_the_cli_default_timeout_is_the_module_default(home: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    seen: dict[str, object] = {}

    def fake_piped(store: claude_auth.TokenStore, read: object, **kw: object) -> int:
        seen.update(kw)
        return 0

    monkeypatch.setattr(claude_auth, "store_piped", fake_piped)
    result = runner.invoke(app, ["auth", "setup-token", "--stdin"], input=FAKE + "\n")
    assert result.exit_code == 0, result.output
    assert seen["timeout"] == float(claude_auth.SETUP_TIMEOUT_SECONDS)


# --- the process that started it goes away -----------------------------------------


def test_a_parent_that_went_away_stops_the_wait(home: Path) -> None:
    """``parent_pid`` is the parent recorded at start; once getppid() differs, the parent is gone."""
    said: list[str] = []

    def never_pasted(_prompt: str) -> str:
        time.sleep(60)
        return FAKE

    started = time.monotonic()
    code = claude_auth.setup_token(
        claude_auth.default_store(),
        claude_bin="/opt/fake/claude",
        interactive=True,
        run=lambda _argv: 0,
        read_secret=never_pasted,
        say=said.append,
        parent_pid=os.getppid() + 100_000,  # not our parent: reads as "the parent went away"
    )
    assert code == 1
    assert time.monotonic() - started < 10
    assert any("went away" in s for s in said), said
    _no_alarm_left()


def test_launchd_as_the_recorded_parent_is_not_watched() -> None:
    """Started by launchd or init directly (ppid 1): there is no parent to lose, only the time limit."""
    watch = claude_auth.SetupWatch(5.0, parent_pid=1)
    assert watch.parent_pid is None


# --- the watch's edges -------------------------------------------------------------------


def test_a_cli_that_ignores_sigterm_is_killed(home: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(claude_auth, "_STOP_GRACE_SECONDS", 0.3)
    pid_file = tmp_path / "claude.pid"
    stubborn = tmp_path / "claude"
    stubborn.write_text(
        f"#!{sys.executable}\n"
        "import os, signal, sys, time\n"
        "signal.signal(signal.SIGTERM, signal.SIG_IGN)\n"
        f"open({str(pid_file)!r}, 'w').write(str(os.getpid()))\n"
        "time.sleep(600)\n",
        encoding="utf-8",
    )
    stubborn.chmod(0o755)
    code = claude_auth.setup_token(
        claude_auth.default_store(),
        claude_bin=str(stubborn),
        interactive=True,
        run=claude_auth._run_inherited,
        read_secret=lambda _p: FAKE,
        say=lambda _s: None,
        timeout=1.5,
    )
    assert code == 1
    assert _wait_gone(_read_pid(pid_file), 5)
    _no_alarm_left()


def test_a_stop_that_falls_due_while_the_cli_starts_lands_after_it() -> None:
    reached: list[str] = []
    with pytest.raises(claude_auth.SetupInterrupted) as stopped, claude_auth.SetupWatch(0.05) as watch:
        with watch.held():
            time.sleep(0.5)  # several ticks fall due here; none may land inside
            reached.append("end of the hold")
        reached.append("after the hold")
    assert reached == ["end of the hold"]
    assert stopped.value.reason == "timeout"
    _no_alarm_left()


def test_off_the_main_thread_there_is_no_timer() -> None:
    import threading

    seen: list[object] = []

    def body() -> None:
        with claude_auth.SetupWatch(0.01):
            time.sleep(0.2)
            seen.append(signal.getitimer(signal.ITIMER_REAL))

    t = threading.Thread(target=body)
    t.start()
    t.join(5)
    assert seen == [(0.0, 0.0)]
    _no_alarm_left()


def test_the_terminal_settings_are_read_and_put_back(monkeypatch: pytest.MonkeyPatch) -> None:
    import termios

    put: list[object] = []
    monkeypatch.setattr(claude_auth.os, "isatty", lambda fd: True)
    monkeypatch.setattr(termios, "tcgetattr", lambda fd: ["saved"])
    monkeypatch.setattr(termios, "tcsetattr", lambda fd, when, state: put.append(state))
    state = claude_auth._tty_state()
    assert state == ["saved"]
    claude_auth._restore_tty(state)
    claude_auth._restore_tty(None)
    assert put == [["saved"]]

    def gone(_fd: int, _when: int, _state: object) -> None:
        raise termios.error(5, "Input/output error")

    monkeypatch.setattr(termios, "tcsetattr", gone)
    claude_auth._restore_tty(state)  # a terminal already gone: nothing to put back
    monkeypatch.setattr(claude_auth.os, "isatty", lambda fd: False)
    assert claude_auth._tty_state() is None


def test_a_terminal_that_cant_be_read_has_no_settings_to_put_back(monkeypatch: pytest.MonkeyPatch) -> None:
    import termios

    def unreadable(_fd: int) -> list[object]:
        raise termios.error(25, "Inappropriate ioctl for device")

    monkeypatch.setattr(claude_auth.os, "isatty", lambda fd: True)
    monkeypatch.setattr(termios, "tcgetattr", unreadable)
    assert claude_auth._tty_state() is None


def test_a_cli_that_cant_start_raises_with_nothing_to_stop(tmp_path: Path) -> None:
    with pytest.raises(FileNotFoundError):
        claude_auth._run_inherited([str(tmp_path / "no-claude-here")])


def test_stopping_a_cli_that_already_exited_signals_nothing() -> None:
    proc = subprocess.Popen(["/bin/sh", "-c", "exit 0"])
    proc.wait()
    claude_auth._stop_child(proc)  # reaped: its pid may be someone else's now, so it is left alone
    assert proc.returncode == 0


def test_a_terminal_already_gone_does_not_turn_the_stop_into_a_crash() -> None:
    def gone(_s: str) -> None:
        raise OSError(5, "Input/output error")

    claude_auth._say_quietly(gone, "stopped")


# --- review of #1021 -------------------------------------------------------------------


def test_a_tick_that_lands_as_the_block_ends_still_leaves_no_timer(home: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """A tick due just as the watch is taken down raised out of __exit__ before the timer was stopped."""

    class LateTick(claude_auth.SetupWatch):
        def __exit__(self, *exc: object) -> None:
            self._deadline = 0.0  # due now
            self._tick(signal.SIGALRM, None)  # the tick that lands as the block ends
            super().__exit__(*exc)

    monkeypatch.setattr(claude_auth, "SetupWatch", LateTick)
    code = claude_auth.setup_token(
        claude_auth.default_store(),
        claude_bin="/opt/fake/claude",
        interactive=True,
        run=lambda _argv: 0,
        read_secret=lambda _p: FAKE,
        say=lambda _s: None,
    )
    assert code == 1
    _no_alarm_left()
    assert claude_auth.SetupWatch._active is None
    assert claude_auth.store_piped(claude_auth.default_store(), lambda: FAKE, say=lambda _s: None) == 1
    _no_alarm_left()


def test_an_earlier_interval_timer_is_put_back() -> None:
    fired: list[int] = []

    def theirs(signum: int, _frame: object) -> None:
        fired.append(signum)

    previous = signal.signal(signal.SIGALRM, theirs)
    try:
        signal.setitimer(signal.ITIMER_REAL, 100.0, 7.0)
        with claude_auth.SetupWatch(5.0):
            time.sleep(0.2)
        left, interval = signal.getitimer(signal.ITIMER_REAL)
        assert 90.0 < left <= 100.0 and interval == 7.0
        assert signal.getsignal(signal.SIGALRM) is theirs
        assert fired == []
    finally:
        signal.setitimer(signal.ITIMER_REAL, 0)
        signal.signal(signal.SIGALRM, previous)
    _no_alarm_left()


def test_a_watch_off_the_main_thread_leaves_the_process_timer_alone() -> None:
    import threading

    signal.setitimer(signal.ITIMER_REAL, 100.0)
    previous = signal.signal(signal.SIGALRM, lambda *_a: None)
    try:
        t = threading.Thread(target=lambda: claude_auth.SetupWatch(0.01).__enter__().disarm())
        t.start()
        t.join(5)
        assert signal.getitimer(signal.ITIMER_REAL)[0] > 90.0
    finally:
        signal.setitimer(signal.ITIMER_REAL, 0)
        signal.signal(signal.SIGALRM, previous)
    _no_alarm_left()


@pytest.mark.parametrize("timeout", [float("inf"), float("nan"), 0.0, -5.0])
def test_a_limit_that_isnt_a_finite_positive_number_is_refused(timeout: float) -> None:
    with pytest.raises(ValueError):
        claude_auth.SetupWatch(timeout)


@pytest.mark.parametrize("value", ["inf", "nan", "-inf", "1e9", "0"])
def test_the_cli_refuses_a_timeout_that_would_never_end(
    home: Path, monkeypatch: pytest.MonkeyPatch, value: str
) -> None:
    monkeypatch.setattr(claude_auth, "setup_token", lambda *_a, **_k: pytest.fail("no setup with this --timeout"))
    monkeypatch.setattr(claude_auth, "store_piped", lambda *_a, **_k: pytest.fail("no setup with this --timeout"))
    result = runner.invoke(app, ["auth", "setup-token", "--stdin", "--timeout", value], input=FAKE + "\n")
    assert result.exit_code == 2, result.output


_GETPASS_ON_A_PTY = textwrap.dedent(
    """
    import os, pty, sys, termios
    pid, master = pty.fork()
    if pid == 0:
        import getpass
        from scout import claude_auth
        try:
            with claude_auth.SetupWatch(0.5):
                getpass.getpass("Paste: ")
            print("RESULT read", flush=True)
        except claude_auth.SetupInterrupted as e:
            echo = bool(termios.tcgetattr(0)[3] & termios.ECHO)
            print("RESULT interrupted", e.reason, "echo", echo, flush=True)
        os._exit(0)
    out = b""
    while True:
        try:
            chunk = os.read(master, 4096)
        except OSError:
            break
        if not chunk:
            break
        out += chunk
    os.waitpid(pid, 0)
    sys.stdout.write(out.decode(errors="replace"))
    """
)


def test_real_getpass_on_a_terminal_is_interrupted_and_echo_comes_back(tmp_path: Path) -> None:
    env = {**os.environ, "PYTHONPATH": str(ENGINE)}
    done = subprocess.run(
        [sys.executable, "-c", _GETPASS_ON_A_PTY], capture_output=True, text=True, env=env, timeout=30, check=False
    )
    assert "RESULT interrupted timeout echo True" in done.stdout, (done.stdout, done.stderr)


def test_the_timeout_message_counts_minutes() -> None:
    assert "30 minutes" in claude_auth.SetupInterrupted("timeout").describe(1800)
    assert "1 minute " in claude_auth.SetupInterrupted("timeout").describe(5)


_ORPHAN_PARENT = textwrap.dedent(
    """
    import os, subprocess, sys, time
    # The parent starts the setup, waits until its CLI runs, then dies without a word, like a killed shell.
    child = subprocess.Popen(
        [sys.executable, "-c", sys.argv[1], sys.argv[2]],
        stdin=subprocess.DEVNULL, stdout=open(sys.argv[4], "w"), stderr=subprocess.STDOUT,
    )
    print(child.pid, flush=True)
    end = time.monotonic() + 20
    while not os.path.exists(sys.argv[3]) and time.monotonic() < end:
        time.sleep(0.05)
    os._exit(0)
    """
)

_ORPHAN_CHILD = textwrap.dedent(
    """
    import sys
    from scout import claude_auth
    claude_auth._system = lambda: "Linux"
    claude_auth._WATCH_TICK_SECONDS = 0.1
    store = claude_auth.default_store()
    code = claude_auth.setup_token(
        store,
        claude_bin=sys.argv[1],
        interactive=True,
        run=claude_auth._run_inherited,
        read_secret=lambda _p: "",
        say=lambda s: print(s, flush=True),
        timeout=600,
    )
    print("exit", code, "stored", store.exists(), flush=True)
    sys.exit(code)
    """
)


def test_a_setup_whose_parent_dies_stops_and_takes_its_cli_with_it(home: Path, tmp_path: Path) -> None:
    claude, pid_file = _stuck_claude(tmp_path)
    log = tmp_path / "child.log"
    env = {**os.environ, "PYTHONPATH": str(ENGINE), "HOME": str(home)}
    parent = subprocess.run(
        [sys.executable, "-c", _ORPHAN_PARENT, _ORPHAN_CHILD, str(claude), str(pid_file), str(log)],
        capture_output=True,
        text=True,
        env=env,
        timeout=30,
        check=True,
    )
    setup_pid = int(parent.stdout.strip())
    claude_pid = _read_pid(pid_file)
    try:
        assert _wait_gone(setup_pid, 20), "the setup outlived the process that started it"
        assert _wait_gone(claude_pid, 10), "the stand-in claude outlived the setup"
    finally:
        for pid in (claude_pid, setup_pid):  # only the pids this test started
            if _alive(pid):
                os.kill(pid, signal.SIGKILL)
    out = log.read_text(encoding="utf-8")
    assert "went away" in out and "exit 1 stored False" in out, out
