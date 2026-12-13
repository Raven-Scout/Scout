"""scripts/build-lock.py: the shared local build lock agents run tests under (#934).

Every test points the helper at its own lock directory through
SCOUT_BUILD_LOCK_DIR, so nothing here touches a real lock on the machine.
"""

from __future__ import annotations

import fcntl
import json
import os
import signal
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
    """A command that announces it started, then waits for a release file."""
    code = (
        "import pathlib,sys,time\n"
        f"d=pathlib.Path({str(marker_dir)!r})\n"
        f"(d/'{name}.started').write_text(str(time.time()))\n"
        f"while not (d/'{name}.release').exists(): time.sleep(0.02)\n"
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
    # Old enough to pass the grace period, but its owner is still running.
    old = time.time() - 600
    os.utime(legacy, (old, old))

    b_err = tmp_path / "b.err"
    b = _start(
        procs, env, "--legacy-grace", "0", "--", sys.executable, "-c", f"open({str(tmp_path / 'b')!r},'w')", err=b_err
    )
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
        "--legacy-grace",
        "0",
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


def test_ownerless_legacy_lock_is_taken_over_after_grace(lock_dir: Path, env: dict[str, str]) -> None:
    legacy = lock_dir / ".build-lock"
    legacy.mkdir()
    old = time.time() - 120
    os.utime(legacy, (old, old))
    res = _run(env, "--timeout", "10", "--", sys.executable, "-c", "print('ran')")
    assert res.returncode == 0, res.stderr
    assert "no running process names it" in res.stderr
    assert not legacy.exists()


def test_fresh_ownerless_legacy_lock_waits_for_grace(lock_dir: Path, env: dict[str, str], tmp_path: Path) -> None:
    (lock_dir / ".build-lock").mkdir()
    res = _run(
        env,
        "--legacy-grace",
        "60",
        "--timeout",
        "0.3",
        "--",
        sys.executable,
        "-c",
        f"open({str(tmp_path / 'ran')!r},'w')",
    )
    assert res.returncode == 75
    assert not (tmp_path / "ran").exists()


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
    code = a.wait(timeout=20)
    assert code != 0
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


def test_only_shells_naming_the_legacy_path_count_as_owners(
    lock_dir: Path, env: dict[str, str], procs: list[subprocess.Popen[str]]
) -> None:
    legacy = lock_dir / ".build-lock"
    legacy.mkdir()
    old = time.time() - 120
    os.utime(legacy, (old, old))
    # Not a shell: e.g. an agent process whose prompt quotes the path.
    quoter = subprocess.Popen(
        [sys.executable, "-c", "import time; time.sleep(60)", str(legacy)], start_new_session=True, text=True
    )
    procs.append(quoter)
    res = _run(env, "--timeout", "10", "--", sys.executable, "-c", "print('ran')")
    assert res.returncode == 0, res.stderr
    assert "no running process names it" in res.stderr
