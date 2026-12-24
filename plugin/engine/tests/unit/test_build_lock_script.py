"""scripts/build-lock.py: the shared local build lock agents run tests under (#934).

Every test points the helper at its own lock directory through
SCOUT_BUILD_LOCK_DIR, so nothing here touches a real lock on the machine.
"""

from __future__ import annotations

import fcntl
import importlib.util
import json
import os
import shlex
import signal
import socket
import subprocess
import sys
import time
from collections.abc import Callable, Iterator
from pathlib import Path

import pytest

SCRIPT = Path(__file__).resolve().parents[4] / "scripts" / "build-lock.py"

pytestmark = pytest.mark.skipif(sys.platform == "win32", reason="flock is POSIX-only")


def _wait_for(cond: Callable[[], bool], timeout: float = 15.0, what: str = "condition") -> None:
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if cond():
            return
        time.sleep(0.02)
    raise AssertionError(f"timed out waiting for {what}")


@pytest.fixture
def lock_dir(tmp_path: Path) -> Path:
    d = tmp_path / "locks"
    d.mkdir()
    return d


@pytest.fixture
def env(lock_dir: Path) -> dict[str, str]:
    e = dict(os.environ)
    e["SCOUT_BUILD_LOCK_DIR"] = str(lock_dir)
    e["SCOUT_BUILD_LOCK_POLL"] = "0.05"
    return e


@pytest.fixture
def procs() -> Iterator[list[subprocess.Popen[str]]]:
    started: list[subprocess.Popen[str]] = []
    yield started
    for p in started:
        if p.poll() is None:
            try:
                os.killpg(p.pid, signal.SIGKILL)
            except (ProcessLookupError, PermissionError):
                pass
            p.wait(timeout=10)


def _helper_args(*args: str) -> list[str]:
    return [sys.executable, str(SCRIPT), *args]


def _start(
    procs: list[subprocess.Popen[str]], env: dict[str, str], *args: str, err: Path | None = None
) -> subprocess.Popen[str]:
    """Start the helper in its own process group so a test can kill the whole tree.

    With `err`, its stderr goes to that file, so a test can wait for a line
    while it runs (a waiter reports before it waits; CI can be slow to start it).
    """
    if err is None:
        p = subprocess.Popen(_helper_args(*args), env=env, stdout=subprocess.DEVNULL, text=True, start_new_session=True)
    else:
        with err.open("w") as fh:
            p = subprocess.Popen(
                _helper_args(*args),
                env=env,
                stdout=subprocess.DEVNULL,
                stderr=fh,
                text=True,
                start_new_session=True,
            )
    procs.append(p)
    return p


def _said(err: Path, text: str) -> Callable[[], bool]:
    return lambda: err.exists() and text in err.read_text()


def _run(env: dict[str, str], *args: str, timeout: float = 30) -> subprocess.CompletedProcess[str]:
    return subprocess.run(_helper_args(*args), env=env, capture_output=True, text=True, timeout=timeout)


def _hold_until(marker_dir: Path, name: str) -> list[str]:
    """A command that announces it started, then waits for a release file (60 s at most)."""
    code = (
        "import pathlib,sys,time\n"
        f"d=pathlib.Path({str(marker_dir)!r})\n"
        f"(d/'{name}.started').write_text(str(time.time()))\n"
        "t=time.time()\n"
        f"while not (d/'{name}.release').exists() and time.time()-t<60: time.sleep(0.02)\n"
        f"(d/'{name}.ended').write_text(str(time.time()))\n"
    )
    return [sys.executable, "-c", code]


def _flock_free(lock_dir: Path) -> bool:
    fd = os.open(lock_dir / ".build-lock.flock", os.O_RDWR | os.O_CREAT)
    try:
        fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
    except OSError:
        return False
    finally:
        os.close(fd)  # closing drops the lock if we took it
    return True


def test_acquire_runs_the_command_and_releases(lock_dir: Path, env: dict[str, str], tmp_path: Path) -> None:
    legacy = lock_dir / ".build-lock"
    probe = (
        "# exit-7-marker (first, so the 500-char command record keeps it)\n"
        "import json,os,pathlib,sys\n"
        f"legacy=pathlib.Path({str(legacy)!r})\n"
        # The legacy mkdir lock is held too, so an old-style `mkdir` fails.
        "assert legacy.is_dir()\n"
        "rec=json.loads((legacy/'holder.json').read_text())\n"
        "flock=json.loads(pathlib.Path(" + repr(str(lock_dir / ".build-lock.flock")) + ").read_text())\n"
        "assert rec['pid']==flock['pid']==os.getppid(), (rec, flock)\n"
        "assert 'exit-7-marker' in flock['command']\n"
        "assert flock['started'] and flock['cwd']\n"
        "sys.exit(7)\n"
    )
    res = _run(env, "--", sys.executable, "-c", probe)
    assert res.returncode == 7, res.stderr
    assert not legacy.exists()
    assert _flock_free(lock_dir)
    assert (lock_dir / ".build-lock.flock").read_text() == ""  # no stale holder left


def test_waiter_blocks_until_holder_finishes(
    lock_dir: Path, env: dict[str, str], tmp_path: Path, procs: list[subprocess.Popen[str]]
) -> None:
    a = _start(procs, env, "--", *_hold_until(tmp_path, "a"))
    _wait_for(lambda: (tmp_path / "a.started").exists(), what="holder to start")
    b_err = tmp_path / "b.err"
    (tmp_path / "b.release").write_text("")  # b may finish as soon as it runs
    b = _start(procs, env, "--", *_hold_until(tmp_path, "b"), err=b_err)
    _wait_for(_said(b_err, f"waiting on pid {a.pid}"), what="waiter to report the holder")

    time.sleep(0.3)
    assert b.poll() is None
    assert not (tmp_path / "b.started").exists()

    (tmp_path / "a.release").write_text("")
    assert a.wait(timeout=15) == 0
    assert b.wait(timeout=15) == 0
    err = b_err.read_text()
    assert "a.started" in err  # the holder's command is shown
    assert " since " in err
    assert float((tmp_path / "b.started").read_text()) >= float((tmp_path / "a.ended").read_text())


def test_timeout_gives_up_with_holder_named(
    lock_dir: Path, env: dict[str, str], tmp_path: Path, procs: list[subprocess.Popen[str]]
) -> None:
    a = _start(procs, env, "--", *_hold_until(tmp_path, "a"))
    _wait_for(lambda: (tmp_path / "a.started").exists(), what="holder to start")

    res = _run(env, "--timeout", "0.3", "--", sys.executable, "-c", f"open({str(tmp_path / 'ran')!r},'w')")
    assert res.returncode == 75
    assert "timed out" in res.stderr and f"pid {a.pid}" in res.stderr
    assert not (tmp_path / "ran").exists()
    # Giving up must not wipe the live holder's record.
    assert json.loads((lock_dir / ".build-lock.flock").read_text())["pid"] == a.pid

    status = _run(env, "--status")
    assert f"held by pid {a.pid}" in status.stdout
    (tmp_path / "a.release").write_text("")
    assert a.wait(timeout=15) == 0
    assert "flock: free" in _run(env, "--status").stdout


def test_dead_holder_is_taken_over(
    lock_dir: Path, env: dict[str, str], tmp_path: Path, procs: list[subprocess.Popen[str]]
) -> None:
    a = _start(procs, env, "--", *_hold_until(tmp_path, "a"))
    _wait_for(lambda: (tmp_path / "a.started").exists(), what="holder to start")
    command = json.loads((lock_dir / ".build-lock.flock").read_text())["child_pid"]
    os.killpg(command, signal.SIGKILL)  # the command runs in its own group
    os.killpg(a.pid, signal.SIGKILL)  # no cleanup runs at all
    a.wait(timeout=10)
    assert (lock_dir / ".build-lock" / "holder.json").exists()  # left behind

    res = _run(env, "--timeout", "10", "--", sys.executable, "-c", "print('b ran')")
    assert res.returncode == 0, res.stderr
    assert "b ran" in res.stdout
    assert "taking over the legacy lock" in res.stderr
    assert f"pid {a.pid}" in res.stderr
    assert not (lock_dir / ".build-lock").exists()


def _old_style_holder(procs: list[subprocess.Popen[str]], legacy: Path) -> subprocess.Popen[str]:
    """A stand-in for a session using the old line: its command names the lock path."""
    legacy.mkdir()
    p = subprocess.Popen(
        ["/bin/sh", "-c", f"sleep 60; rmdir {legacy}"],
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
        text=True,
        start_new_session=True,
    )
    procs.append(p)
    return p


def test_live_legacy_lock_is_respected(
    lock_dir: Path, env: dict[str, str], tmp_path: Path, procs: list[subprocess.Popen[str]]
) -> None:
    legacy = lock_dir / ".build-lock"
    holder = _old_style_holder(procs, legacy)
    # Old, but under --legacy-max-age, and its owner is still running.
    old = time.time() - 600
    os.utime(legacy, (old, old))

    b_err = tmp_path / "b.err"
    b = _start(procs, env, "--", sys.executable, "-c", f"open({str(tmp_path / 'b')!r},'w')", err=b_err)
    _wait_for(_said(b_err, "legacy mkdir lock"), what="waiter to report the legacy lock")
    time.sleep(0.3)
    assert b.poll() is None
    assert not (tmp_path / "b").exists()

    # The old-style holder finishes and removes its directory.
    holder.kill()
    holder.wait(timeout=10)
    legacy.rmdir()
    assert b.wait(timeout=15) == 0
    assert "owner unknown" in b_err.read_text()
    assert (tmp_path / "b").exists()
    assert not legacy.exists()


def test_live_legacy_lock_times_out(
    lock_dir: Path, env: dict[str, str], tmp_path: Path, procs: list[subprocess.Popen[str]]
) -> None:
    _old_style_holder(procs, lock_dir / ".build-lock")
    res = _run(
        env,
        "--timeout",
        "0.4",
        "--",
        sys.executable,
        "-c",
        f"open({str(tmp_path / 'ran')!r},'w')",
    )
    assert res.returncode == 75
    assert "legacy mkdir lock" in res.stderr
    assert not (tmp_path / "ran").exists()
    assert (lock_dir / ".build-lock").is_dir()  # left for its owner
    assert _flock_free(lock_dir)  # and the flock is not kept after giving up


def _gives_up(env: dict[str, str], tmp_path: Path, *args: str) -> subprocess.CompletedProcess[str]:
    res = _run(env, *args, "--timeout", "0.4", "--", sys.executable, "-c", f"open({str(tmp_path / 'ran')!r},'w')")
    assert res.returncode == 75, res.stderr
    assert not (tmp_path / "ran").exists()
    return res


def test_legacy_lock_from_a_script_file_is_respected(
    lock_dir: Path, env: dict[str, str], tmp_path: Path, procs: list[subprocess.Popen[str]]
) -> None:
    """An old-style holder whose command line doesn't name the lock path still counts."""
    legacy = lock_dir / ".build-lock"
    script = tmp_path / "run-tests.sh"
    script.write_text(f"mkdir {legacy} || exit 1\nsleep 60\nrmdir {legacy}\n")
    holder = subprocess.Popen(["/bin/sh", str(script)], start_new_session=True, text=True)
    procs.append(holder)
    _wait_for(legacy.is_dir, what="old-style holder to take the directory")
    old = time.time() - 600
    os.utime(legacy, (old, old))

    res = _gives_up(env, tmp_path)
    assert "legacy mkdir lock" in res.stderr and "--force-legacy" in res.stderr
    assert legacy.is_dir()  # still its owner's to remove
    assert holder.poll() is None


def test_ownerless_legacy_lock_waits_until_max_age(lock_dir: Path, env: dict[str, str], tmp_path: Path) -> None:
    legacy = lock_dir / ".build-lock"
    legacy.mkdir()  # nothing running names it, as when acquire and rmdir are separate shell calls
    old = time.time() - 3000
    os.utime(legacy, (old, old))
    _gives_up(env, tmp_path, "--legacy-max-age", "3600")
    assert legacy.is_dir()


def test_force_legacy_takes_over_an_ownerless_lock(lock_dir: Path, env: dict[str, str]) -> None:
    legacy = lock_dir / ".build-lock"
    legacy.mkdir()
    res = _run(env, "--force-legacy", "--timeout", "10", "--", sys.executable, "-c", "print('ran')")
    assert res.returncode == 0, res.stderr
    assert "--force-legacy was given" in res.stderr
    assert not legacy.exists()


def test_legacy_record_of_a_running_helper_is_not_taken_over(
    lock_dir: Path, env: dict[str, str], tmp_path: Path, procs: list[subprocess.Popen[str]]
) -> None:
    """If the flock file was deleted under a live helper, don't run beside it."""
    other = tmp_path / "other-locks"
    other.mkdir()
    a = _start(procs, {**env, "SCOUT_BUILD_LOCK_DIR": str(other)}, "--", *_hold_until(tmp_path, "a"))
    _wait_for(lambda: (tmp_path / "a.started").exists(), what="holder to start")
    legacy = lock_dir / ".build-lock"
    legacy.mkdir()
    (legacy / "holder.json").write_text(json.dumps({"pid": a.pid, "host": socket.gethostname()}))

    res = _gives_up(env, tmp_path)
    assert "a running helper without the flock" in res.stderr
    assert (legacy / "holder.json").exists()
    forced = _run(env, "--force-legacy", "--timeout", "10", "--", sys.executable, "-c", "print('ran')")
    assert forced.returncode == 0, forced.stderr
    assert "--force-legacy was given" in forced.stderr
    (tmp_path / "a.release").write_text("")
    assert a.wait(timeout=15) == 0


def test_legacy_record_with_a_reused_pid_is_taken_over(
    lock_dir: Path, env: dict[str, str], procs: list[subprocess.Popen[str]]
) -> None:
    unrelated = subprocess.Popen(["sleep", "60"], start_new_session=True, text=True)
    procs.append(unrelated)
    legacy = lock_dir / ".build-lock"
    legacy.mkdir()
    (legacy / "holder.json").write_text(json.dumps({"pid": unrelated.pid, "host": socket.gethostname()}))
    res = _run(env, "--timeout", "10", "--", sys.executable, "-c", "print('ran')")
    assert res.returncode == 0, res.stderr
    assert "no longer running" in res.stderr


def test_legacy_record_from_an_old_host_name_is_judged_by_its_pid(lock_dir: Path, env: dict[str, str]) -> None:
    """macOS can rename the host on a network change; the lock dir is still this machine's."""
    gone = subprocess.Popen(["true"])
    gone.wait(timeout=10)
    legacy = lock_dir / ".build-lock"
    legacy.mkdir()
    (legacy / "holder.json").write_text(json.dumps({"pid": gone.pid, "host": "old-name.local"}))
    old = time.time() - 5 * 3600
    os.utime(legacy, (old, old))
    res = _run(env, "--timeout", "10", "--", sys.executable, "-c", "print('ran')")
    assert res.returncode == 0, res.stderr
    assert "no longer running" in res.stderr
    assert "a running helper" not in res.stderr


def _load_script():  # type: ignore[no-untyped-def]
    spec = importlib.util.spec_from_file_location("build_lock_script", SCRIPT)
    assert spec and spec.loader
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def test_takeover_loses_cleanly_to_an_old_style_mkdir_in_between(lock_dir: Path) -> None:
    """An old-style session that wins the directory between our rmdir and mkdir keeps it."""
    mod = _load_script()
    path = lock_dir / ".build-lock"
    path.mkdir()
    (path / "holder.json").write_text(json.dumps({"command": "a helper that was killed"}))
    legacy = mod.Legacy(path, max_age=0)
    remove = legacy._remove

    def racing_remove() -> bool:
        ok = remove()
        path.mkdir()  # the old-style `until mkdir …` loop gets in here
        return ok

    legacy._remove = racing_remove
    assert legacy.try_claim({"pid": os.getpid()}) is not None
    assert not legacy.owned
    legacy.release()
    assert path.is_dir()
    assert list(path.iterdir()) == []  # we wrote nothing into its directory


def test_legacy_lock_past_max_age_is_taken_over_even_if_named(
    lock_dir: Path, env: dict[str, str], procs: list[subprocess.Popen[str]]
) -> None:
    legacy = lock_dir / ".build-lock"
    _old_style_holder(procs, legacy)  # e.g. a waiter still spinning behind a dead holder
    old = time.time() - 7200
    os.utime(legacy, (old, old))
    res = _run(env, "--legacy-max-age", "3600", "--timeout", "10", "--", sys.executable, "-c", "print('ran')")
    assert res.returncode == 0, res.stderr
    assert "older than --legacy-max-age" in res.stderr


@pytest.mark.parametrize("sig", [signal.SIGTERM, signal.SIGINT, signal.SIGHUP])
def test_signal_stops_the_command_and_releases(
    sig: signal.Signals, lock_dir: Path, env: dict[str, str], tmp_path: Path, procs: list[subprocess.Popen[str]]
) -> None:
    a = _start(procs, env, "--", *_hold_until(tmp_path, "a"))
    _wait_for(lambda: (tmp_path / "a.started").exists(), what="holder to start")
    os.kill(a.pid, sig)  # the helper only, as a parent shell or Ctrl-C would
    assert a.wait(timeout=20) == 128 + sig
    assert not (tmp_path / "a.ended").exists()  # the command was stopped, not finished
    assert not (lock_dir / ".build-lock").exists()
    assert _flock_free(lock_dir)


def test_signal_while_waiting_leaves_the_queue_cleanly(
    lock_dir: Path, env: dict[str, str], tmp_path: Path, procs: list[subprocess.Popen[str]]
) -> None:
    a = _start(procs, env, "--", *_hold_until(tmp_path, "a"))
    _wait_for(lambda: (tmp_path / "a.started").exists(), what="holder to start")
    b_err = tmp_path / "b.err"
    b = _start(procs, env, "--", sys.executable, "-c", f"open({str(tmp_path / 'b')!r},'w')", err=b_err)
    # Once it says it is waiting, its signal handling is in place.
    _wait_for(_said(b_err, "waiting on"), what="waiter to report")
    os.kill(b.pid, signal.SIGTERM)
    assert b.wait(timeout=10) == 128 + signal.SIGTERM
    # The holder is untouched.
    assert a.poll() is None
    assert (lock_dir / ".build-lock" / "holder.json").exists()
    (tmp_path / "a.release").write_text("")
    assert a.wait(timeout=15) == 0


def test_usage_errors(env: dict[str, str]) -> None:
    res = _run(env)
    assert res.returncode == 2
    assert "after --" in res.stderr
    missing = _run(env, "--", "/nonexistent/command-xyz")
    assert missing.returncode == 127


def test_a_command_that_ignores_the_signal_is_killed(
    lock_dir: Path, env: dict[str, str], tmp_path: Path, procs: list[subprocess.Popen[str]]
) -> None:
    stubborn = (
        "import pathlib,signal,time\n"
        "signal.signal(signal.SIGTERM, signal.SIG_IGN)\n"
        f"pathlib.Path({str(tmp_path / 'started')!r}).write_text('')\n"
        "time.sleep(60)\n"
    )
    err = tmp_path / "err"
    a = _start(procs, {**env, "SCOUT_BUILD_LOCK_KILL_AFTER": "0.5"}, "--", sys.executable, "-c", stubborn, err=err)
    _wait_for(lambda: (tmp_path / "started").exists(), what="command to start")
    os.kill(a.pid, signal.SIGTERM)
    assert a.wait(timeout=15) == 128 + signal.SIGTERM
    assert "killing what is left" in err.read_text()
    assert not (lock_dir / ".build-lock").exists()
    assert _flock_free(lock_dir)


def test_sigkill_of_the_helper_alone_keeps_the_lock_until_the_command_ends(
    lock_dir: Path, env: dict[str, str], tmp_path: Path, procs: list[subprocess.Popen[str]]
) -> None:
    a = _start(procs, env, "--", *_hold_until(tmp_path, "a"))
    _wait_for(lambda: (tmp_path / "a.started").exists(), what="holder to start")
    try:
        os.kill(a.pid, signal.SIGKILL)  # the helper only; its command keeps running
        a.wait(timeout=10)
        assert not _flock_free(lock_dir)  # the command still holds it
        res = _gives_up(env, tmp_path)
        assert "its command, pid" in res.stderr and "is still running" in res.stderr
        assert "is still running" in _run(env, "--status").stdout
    finally:
        (tmp_path / "a.release").write_text("")
    _wait_for(lambda: (tmp_path / "a.ended").exists(), what="command to finish")
    res = _run(env, "--timeout", "10", "--", sys.executable, "-c", "print('b ran')")
    assert res.returncode == 0, res.stderr
    assert "b ran" in res.stdout


def test_a_signal_reaches_and_outlasts_the_whole_command_group(
    lock_dir: Path, env: dict[str, str], tmp_path: Path, procs: list[subprocess.Popen[str]]
) -> None:
    """A grandchild that ignores SIGTERM keeps the lock until it is killed, even after its shell dies."""
    pid_file = tmp_path / "grandchild.pid"
    stubborn = (
        "import os,pathlib,signal,time\n"
        "signal.signal(signal.SIGTERM, signal.SIG_IGN)\n"
        f"pathlib.Path({str(pid_file)!r}).write_text(str(os.getpid()))\n"
        "time.sleep(60)\n"
    )
    shell = f"{shlex.quote(sys.executable)} -c {shlex.quote(stubborn)}; true"  # `; true`: sh forks, not execs
    err = tmp_path / "err"
    a = _start(procs, {**env, "SCOUT_BUILD_LOCK_KILL_AFTER": "1"}, "--", "/bin/sh", "-c", shell, err=err)
    _wait_for(lambda: pid_file.exists() and pid_file.read_text() != "", what="grandchild to start")
    grandchild = int(pid_file.read_text())
    try:
        os.kill(a.pid, signal.SIGTERM)
        time.sleep(0.4)  # the shell has died by now; the grandchild hasn't
        assert a.poll() is None
        assert not _flock_free(lock_dir)
        assert a.wait(timeout=15) == 128 + signal.SIGTERM
        assert "killing what is left" in err.read_text()
        _wait_for(lambda: not _alive(grandchild), what="grandchild to be gone")
        assert _flock_free(lock_dir)
        assert not (lock_dir / ".build-lock").exists()
    finally:
        if _alive(grandchild):
            os.kill(grandchild, signal.SIGKILL)


def _alive(pid: int) -> bool:
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    except PermissionError:
        return True
    return True


def test_both_records_name_the_running_command(
    lock_dir: Path, env: dict[str, str], tmp_path: Path, procs: list[subprocess.Popen[str]]
) -> None:
    """The legacy holder.json gets the command's pid too, so `--status` agrees on both lines."""
    a = _start(procs, env, "--", *_hold_until(tmp_path, "a"))
    _wait_for(lambda: (tmp_path / "a.started").exists(), what="holder to start")
    legacy_holder = lock_dir / ".build-lock" / "holder.json"
    flock_file = lock_dir / ".build-lock.flock"
    try:
        _wait_for(lambda: "child_pid" in legacy_holder.read_text(), what="holder.json to name the command")
        rec = json.loads(legacy_holder.read_text())
        assert rec == json.loads(flock_file.read_text())
        os.kill(a.pid, signal.SIGKILL)  # the helper only; its command keeps running
        a.wait(timeout=10)
        out = _run(env, "--status").stdout  # the command spans lines, so count, don't split
        assert out.startswith("flock: held by") and "\nlegacy " in out, out
        assert out.count(f"its command, pid {rec['child_pid']}, is still running") == 2, out
    finally:
        (tmp_path / "a.release").write_text("")
    _wait_for(lambda: (tmp_path / "a.ended").exists(), what="command to finish")


def test_a_failure_recording_the_command_does_not_release_the_lock_under_it(
    capsys: pytest.CaptureFixture[str],
) -> None:
    mod = _load_script()

    def disk_full(_pid: int) -> None:
        raise OSError(28, "No space left on device")

    started = time.monotonic()
    code = mod.run_child([sys.executable, "-c", "import time; time.sleep(0.5)"], mod.Signals(), None, disk_full)
    assert code == 0
    assert time.monotonic() - started >= 0.5  # it waited for the command
    assert "could not record the command's pid" in capsys.readouterr().err


def test_a_group_member_that_cannot_be_killed_does_not_hold_the_lock_forever(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    """A member we may not signal reads as alive forever; the wait for it is bounded."""
    mod = _load_script()
    real_killpg = os.killpg

    def killpg(pgid: int, sig: int) -> None:
        if sig in (0, signal.SIGKILL):
            raise PermissionError(1, "Operation not permitted")
        real_killpg(pgid, sig)

    monkeypatch.setattr(os, "killpg", killpg)
    monkeypatch.setenv("SCOUT_BUILD_LOCK_KILL_AFTER", "0.2")
    monkeypatch.setenv("SCOUT_BUILD_LOCK_POLL", "0.05")
    signals = mod.Signals()

    def got_term(_pid: int) -> None:
        signals.received.append(signal.SIGTERM)  # as if it arrived just after the start

    started = time.monotonic()
    code = mod.run_child([sys.executable, "-c", "pass"], signals, None, got_term)
    assert code == 128 + signal.SIGTERM
    # Twice the 0.2 s kill wait, not twice the 10 s default (about 1.3 s on a dev Mac).
    assert time.monotonic() - started < 15
    err = capsys.readouterr().err
    assert "killing what is left" in err and "releasing the lock anyway" in err


def test_a_rewritten_holder_record_is_whole_at_every_step(lock_dir: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """The helper adds the command's pid to both records while the command runs, and the command, a waiter or
    ``--status`` may read them at any moment. Each used to be emptied before it was written, and the command in
    test_acquire_runs_the_command_and_releases once read one then (#921)."""
    mod = _load_script()
    paths = (lock_dir / ".build-lock.flock", lock_dir / ".build-lock" / "holder.json")
    seen: list[dict[str, object]] = []
    real = {name: getattr(os, name) for name in ("open", "pwrite", "ftruncate", "close")}

    def watch(name: str) -> None:
        def call(*args: object, **kwargs: object) -> object:
            result = real[name](*args, **kwargs)
            seen.extend(json.loads(path.read_text()) for path in paths)
            return result

        monkeypatch.setattr(mod.os, name, call)

    lock = mod.BuildLock(lock_dir, max_age=0)
    record: dict[str, object] = {"pid": os.getpid(), "command": "sleep 1"}
    assert lock.acquire(record, timeout=0)
    for name in real:
        watch(name)
    record["child_pid"] = 12345
    lock._write_holder(record)
    lock.legacy.update(record)
    monkeypatch.undo()
    assert seen and all(rec["command"] == "sleep 1" for rec in seen)
    assert [json.loads(path.read_text()) for path in paths] == [record, record]
    lock.release()
    assert paths[0].read_text() == ""
