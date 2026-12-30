#!/usr/bin/env python3
"""Run a command under the shared local build lock, one test run at a time.

Agent sessions working in parallel worktrees take turns running tests so they
don't starve each other of CPU. This replaces the old convention

    until mkdir ~/.scout-worktrees/.build-lock; do sleep 30; done
    trap 'rmdir ~/.scout-worktrees/.build-lock' EXIT

which had no owner and no expiry: nobody could tell who held it, and a holder
killed before its trap ran left every other session waiting forever (#934).

Usage (from anywhere in the repo):

    scripts/build-lock.py [--timeout SECONDS] -- <command> [args...]
    scripts/build-lock.py --status

How it works
------------
* The lock is ``flock(2)`` on ``<lock dir>/.build-lock.flock``. The kernel
  drops it the moment the holder's process exits, however it exits, so a
  killed holder never blocks anyone.
* The holder writes who it is (PID, worktree, branch, command, start time)
  into that file. A waiter prints ``waiting on <holder> since <time>`` when it
  starts waiting, whenever the holder changes, and every few minutes.
* While it holds the lock it ALSO holds the legacy ``<lock dir>/.build-lock``
  directory (with a ``holder.json`` in it), so sessions still using the old
  ``mkdir`` line wait for it, and it waits for them. See "Legacy lock" below.
* The command runs in its own process group. SIGINT, SIGTERM and SIGHUP are
  forwarded to the whole group; after one, the lock is released only once the
  group is empty, and whatever is still running 10 s later
  (``SCOUT_BUILD_LOCK_KILL_AFTER``) is killed. If something in the group
  survives even that (a process the helper may not signal), the lock is
  released after the same delay again. Without a signal, the lock is
  released when the command exits. The exit status is the command's, or 128+N
  if the helper got signal N.
* The command inherits the flock's file descriptor, so if the helper alone is
  killed with SIGKILL the lock stays held until the command exits too. The
  holder record names the command's PID, so waiters can tell.
* Never delete ``.build-lock.flock``: a helper that opens a new file locks a
  new inode and can't see the holder of the old one.
* ``--timeout`` bounds the wait. On expiry it prints who holds the lock and
  exits 75 (EX_TEMPFAIL) without running the command.

Legacy lock (the bare ``mkdir`` directory)
------------------------------------------
When the helper holds the flock and finds ``.build-lock`` already there:

1. It contains a helper's ``holder.json`` and the helper named there is no
   longer running: stale, taken over at once. A helper only writes that file
   while holding the flock, and we hold the flock now, so its writer was
   killed before it could clean up. If the named helper IS still running,
   someone deleted the flock file under it: we wait instead, unless
   ``--force-legacy`` is given or the directory is past ``--legacy-max-age``.
2. Anything else is an old-style ``mkdir`` holder, and we wait for it. Its
   owner can't be told apart from a dead one (the ``mkdir`` may sit in a
   script file, or in a different shell call from its ``rmdir``), so it is
   taken over only
   * with ``--force-legacy``, for a person who has checked it is dead, or
   * once it is older than ``--legacy-max-age`` seconds (default 10800 = 3 h;
     0 turns it off), a backstop for an old-style holder that died.

Taking over means ``rmdir`` then ``mkdir`` again, so an old-style waiter that
grabs the directory in between wins fairly: we keep waiting and leave its
directory alone.

Environment: ``SCOUT_BUILD_LOCK_DIR`` (default ``~/.scout-worktrees``),
``SCOUT_BUILD_LOCK_POLL`` (seconds between checks, default 1) and
``SCOUT_BUILD_LOCK_KILL_AFTER`` (seconds, default 10) override the defaults;
tests use them.

Stdlib only, Python 3.9+, macOS and Linux. Dev tooling: not shipped with the
plugin.
"""

from __future__ import annotations

import argparse
import errno
import fcntl
import json
import os
import shlex
import signal
import socket
import subprocess
import sys
import time
from collections.abc import Callable
from pathlib import Path
from typing import Any

EX_TEMPFAIL = 75
LEGACY_NAME = ".build-lock"
FLOCK_NAME = ".build-lock.flock"
HOLDER_FILE = "holder.json"
RECORD_SIZE = 4096  # bytes a holder record is padded to; more than one takes
REPORT_EVERY = 300.0  # seconds between repeated "still waiting" lines
FORWARDED = (signal.SIGINT, signal.SIGTERM, signal.SIGHUP)


def log(msg: str) -> None:
    print(f"build-lock: {msg}", file=sys.stderr, flush=True)


def lock_dir() -> Path:
    raw = os.environ.get("SCOUT_BUILD_LOCK_DIR") or "~/.scout-worktrees"
    return Path(os.path.expanduser(raw))


def poll_interval() -> float:
    try:
        return max(0.01, float(os.environ.get("SCOUT_BUILD_LOCK_POLL", "1")))
    except ValueError:
        return 1.0


def kill_after() -> float:
    try:
        return max(0.0, float(os.environ.get("SCOUT_BUILD_LOCK_KILL_AFTER", "10")))
    except ValueError:
        return 10.0


def fmt_time(epoch: float) -> str:
    return time.strftime("%H:%M:%S %Z", time.localtime(epoch))


def fmt_age(seconds: float) -> str:
    s = int(max(0, seconds))
    if s < 60:
        return f"{s}s"
    if s < 3600:
        return f"{s // 60}m{s % 60:02d}s"
    return f"{s // 3600}h{(s % 3600) // 60:02d}m"


def pid_alive(pid: int) -> bool:
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    except PermissionError:
        return True
    return True


def git_info(cwd: str) -> dict[str, str]:
    out: dict[str, str] = {}
    for key, args in (
        ("worktree", ["rev-parse", "--show-toplevel"]),
        ("branch", ["rev-parse", "--abbrev-ref", "HEAD"]),
    ):
        try:
            res = subprocess.run(["git", *args], cwd=cwd, capture_output=True, text=True, timeout=5)
        except (OSError, subprocess.SubprocessError):
            continue
        if res.returncode == 0 and res.stdout.strip():
            out[key] = res.stdout.strip()
    return out


def holder_record(command: list[str]) -> dict[str, Any]:
    cwd = os.getcwd()
    now = time.time()
    rec: dict[str, Any] = {
        "pid": os.getpid(),
        "host": socket.gethostname(),
        "cwd": cwd,
        "command": shlex.join(command)[:500],
        "started": time.strftime("%Y-%m-%dT%H:%M:%S%z", time.localtime(now)),
        "started_epoch": now,
    }
    rec.update(git_info(cwd))
    return rec


def describe(rec: dict[str, Any] | None) -> str:
    if not rec:
        return "an unknown holder"
    parts = [f"pid {rec.get('pid', '?')}"]
    pid = rec.get("pid")
    if isinstance(pid, int) and not pid_alive(pid):
        child = rec.get("child_pid")
        if isinstance(child, int) and pid_alive(child):
            parts[0] += f" (gone, but its command, pid {child}, is still running)"
        else:
            parts[0] += " (not running)"
    where = rec.get("worktree") or rec.get("cwd")
    if where:
        place = os.path.basename(str(where))
        if rec.get("branch"):
            place += f" [{rec['branch']}]"
        parts.append(place)
    if rec.get("command"):
        parts.append(f"`{rec['command']}`")
    return " · ".join(parts)


def write_record(fd: int, record: dict[str, Any]) -> None:
    """Put the record in the file in one write, padded so that a rewrite never changes the file's size.

    Waiters, ``--status`` and the command itself read a record while we rewrite it to add the command's pid.
    Truncating first left the file empty for a moment, and a reader in that moment saw no holder. Spaces after a
    JSON document are part of it."""
    data = json.dumps(record).encode("utf-8")
    os.pwrite(fd, data.ljust(max(RECORD_SIZE, os.fstat(fd).st_size)), 0)


def read_record(path: Path) -> dict[str, Any] | None:
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    return data if isinstance(data, dict) else None


# ---- legacy mkdir lock -------------------------------------------------------


def helper_still_running(rec: dict[str, Any] | None) -> bool:
    """Whether the helper a legacy ``holder.json`` names is still running."""
    if not rec:
        return False
    pid = rec.get("pid")
    if not isinstance(pid, int) or pid <= 0 or pid == os.getpid():
        return False
    # The lock directory is local, so the PID is this machine's whatever the
    # record's host says (macOS renames the host on some network changes).
    if not pid_alive(pid):
        return False
    try:
        res = subprocess.run(["ps", "-o", "command=", "-p", str(pid)], capture_output=True, text=True, timeout=10)
    except (OSError, subprocess.SubprocessError):
        return True  # can't tell: assume it is
    # A reused PID belongs to some other program.
    return res.returncode == 0 and "build-lock" in res.stdout


class Legacy:
    """The old `mkdir` lock directory, claimed alongside the flock."""

    def __init__(self, path: Path, max_age: float, force: bool = False) -> None:
        self.path = path
        self.max_age = max_age
        self.force = force
        self.owned = False

    def try_claim(self, record: dict[str, Any]) -> str | None:
        """Claim the directory. None on success, else a description of who has it.

        Must only be called while holding the flock.
        """
        try:
            os.mkdir(self.path)
        except FileExistsError:
            pass
        else:
            self._own(record)
            return None
        verdict = self._judge()
        if verdict.startswith("stale:"):
            log(f"taking over the legacy lock {self.path}: {verdict[len('stale:') :].strip()}")
            if self._remove() and self._mkdir():
                self._own(record)
                return None
            return "legacy mkdir lock (re-taken by an old-style session)"
        return verdict

    def _judge(self) -> str:
        try:
            st = os.stat(self.path)
            names = os.listdir(self.path)
        except FileNotFoundError:
            return "stale: it disappeared"
        except OSError as exc:
            return f"legacy lock {self.path} (unreadable: {exc.strerror})"
        age = time.time() - st.st_mtime
        if names == [HOLDER_FILE]:
            rec = read_record(self.path / HOLDER_FILE)
            if helper_still_running(rec):
                if self.force:
                    return f"stale: {describe(rec)} is running without the flock, and --force-legacy was given"
                if self.max_age > 0 and age >= self.max_age:
                    return f"stale: left by {describe(rec)}, older than --legacy-max-age ({fmt_age(age)})"
                return (
                    f"legacy lock {self.path} held by {describe(rec)}, a running helper without the flock"
                    f" (was {FLOCK_NAME} deleted?)"
                )
            return f"stale: left by {describe(rec)}, which is no longer running"
        since = fmt_time(st.st_mtime)
        if self.force:
            return f"stale: owner unknown, created {since}, and --force-legacy was given"
        if self.max_age > 0 and age >= self.max_age:
            return f"stale: owner unknown, created {since}, older than --legacy-max-age ({fmt_age(age)})"
        return (
            f"legacy mkdir lock {self.path} (owner unknown) since {since};"
            " if its owner is gone, rerun with --force-legacy"
        )

    def _mkdir(self) -> bool:
        try:
            os.mkdir(self.path)
        except FileExistsError:
            return False
        return True

    def _remove(self) -> bool:
        try:
            (self.path / HOLDER_FILE).unlink()
        except FileNotFoundError:
            pass
        except OSError:
            return False
        try:
            os.rmdir(self.path)
        except FileNotFoundError:
            return True
        except OSError:
            return False
        return True

    def _own(self, record: dict[str, Any]) -> None:
        self.owned = True
        self.update(record)

    def update(self, record: dict[str, Any]) -> None:
        """Rewrite our holder.json (only while we own the directory)."""
        if not self.owned:
            return
        try:
            fd = os.open(self.path / HOLDER_FILE, os.O_RDWR | os.O_CREAT, 0o644)
            try:
                write_record(fd, record)
            finally:
                os.close(fd)
        except OSError:
            pass

    def release(self) -> None:
        if self.owned:
            self._remove()
            self.owned = False


# ---- the flock ---------------------------------------------------------------


class Interrupted(Exception):
    def __init__(self, signum: int) -> None:
        super().__init__(signum)
        self.signum = signum


class Signals:
    """SIGINT/SIGTERM/SIGHUP, caught from before the wait until after release.

    The handler only records the signal and passes it on to the command if one
    is running. It never raises, so a signal can't land half-way through
    claiming or releasing the lock; the wait loop and the command loop check
    ``received`` at safe points instead.
    """

    def __init__(self) -> None:
        self.received: list[int] = []
        self.pgid: int | None = None  # the command's process group, while it has members
        self.pending = False  # arrived while no command was there to get it
        self._old: dict[int, Any] = {}

    def install(self) -> None:
        self._old = {s: signal.signal(s, self._handle) for s in FORWARDED}

    def restore(self) -> None:
        for s, h in self._old.items():
            signal.signal(s, h)
        self._old = {}

    def _handle(self, signum: int, _frame: Any) -> None:
        self.received.append(signum)
        if self.pgid is None:
            self.pending = True
            return
        signal_group(self.pgid, signum)

    def check(self) -> None:
        if self.received:
            raise Interrupted(self.received[0])


class BuildLock:
    def __init__(self, directory: Path, max_age: float, force_legacy: bool = False) -> None:
        self.dir = directory
        self.flock_path = directory / FLOCK_NAME
        self.legacy = Legacy(directory / LEGACY_NAME, max_age, force_legacy)
        self.fd: int | None = None
        self.held = False

    def _open(self) -> int:
        self.dir.mkdir(parents=True, exist_ok=True)
        return os.open(self.flock_path, os.O_RDWR | os.O_CREAT, 0o644)

    def _try_flock(self) -> bool:
        if self.fd is None:
            self.fd = self._open()
        try:
            fcntl.flock(self.fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except OSError as exc:
            if exc.errno in (errno.EWOULDBLOCK, errno.EAGAIN, errno.EACCES):
                return False
            raise
        self.held = True
        return True

    def _write_holder(self, record: dict[str, Any]) -> None:
        assert self.fd is not None
        write_record(self.fd, record)

    def current_holder(self) -> dict[str, Any] | None:
        return read_record(self.flock_path)

    def acquire(self, record: dict[str, Any], timeout: float | None, signals: Signals | None = None) -> bool:
        """Wait for the lock. False on timeout; raises Interrupted on a signal."""
        start = time.monotonic()
        poll = poll_interval()
        last_said: str | None = None
        last_said_at = 0.0
        while True:
            if signals:
                signals.check()
            if self._try_flock():
                self._write_holder(record)
                blocker = self.legacy.try_claim(record)
                if blocker is None:
                    if last_said is not None:
                        log(f"got the lock after {fmt_age(time.monotonic() - start)}")
                    return True
                # An old-style holder has the directory. Keep the flock (other
                # helpers queue behind us) and keep checking the directory.
                waiting_on = blocker
            else:
                rec = self.current_holder()
                since = rec.get("started_epoch") if rec else None
                waiting_on = describe(rec)
                if isinstance(since, (int, float)):
                    waiting_on += f" since {fmt_time(since)}"
            now = time.monotonic()
            if waiting_on != last_said or now - last_said_at >= REPORT_EVERY:
                log(f"waiting on {waiting_on} (waited {fmt_age(now - start)})")
                last_said, last_said_at = waiting_on, now
            if timeout is not None and now - start >= timeout:
                log(f"timed out after {fmt_age(now - start)} waiting for the build lock; held by {waiting_on}")
                self.release()
                return False
            time.sleep(poll)

    def release(self) -> None:
        self.legacy.release()
        if self.fd is not None:
            try:
                if self.held:
                    os.ftruncate(self.fd, 0)  # don't leave a stale holder behind
                    fcntl.flock(self.fd, fcntl.LOCK_UN)
            finally:
                os.close(self.fd)
                self.fd = None
                self.held = False


# ---- running the command -----------------------------------------------------


def signal_group(pgid: int, signum: int) -> bool:
    """Send a signal to a process group. False once the group is empty."""
    try:
        os.killpg(pgid, signum)
    except ProcessLookupError:
        return False
    except PermissionError:
        return True
    return True


def run_child(
    command: list[str],
    signals: Signals,
    keep_fd: int | None = None,
    on_start: Callable[[int], None] | None = None,
) -> int:
    """Run the command, passing signals on. 128+N if signal N reached the helper."""
    if signals.received:  # a signal came while we were claiming the lock
        return 128 + signals.received[0]
    try:
        # Its own process group, so a signal reaches everything it started.
        # It inherits the flock: if the helper is SIGKILLed, the lock stays
        # held until the command is gone too.
        child = subprocess.Popen(command, pass_fds=() if keep_fd is None else (keep_fd,), start_new_session=True)
    except OSError as exc:
        log(f"cannot run {command[0]!r}: {exc.strerror}")
        return 127
    pgid = child.pid
    signals.pgid = pgid
    if signals.pending:  # it arrived while the command was being started
        signal_group(pgid, signals.received[0])
    if on_start is not None:
        # The command is running now: whatever goes wrong here, wait for it, or
        # the lock would be released under it.
        try:
            on_start(child.pid)
        except Exception as exc:  # noqa: BLE001
            log(f"could not record the command's pid ({exc}); running it anyway")
    kill_at: float | None = None
    give_up_at: float | None = None
    code: int | None = None
    while True:
        # Short waits, so a signal is noticed even if the command ignores it.
        if code is None:
            try:
                code = child.wait(timeout=0.1)
            except subprocess.TimeoutExpired:
                pass
        else:
            time.sleep(0.1)
        if code is not None and not (signals.received and signal_group(pgid, 0)):
            break  # done; after a signal, only once nothing in its group is left
        if signals.received and kill_at is None:
            kill_at = time.monotonic() + kill_after()
        if kill_at is not None and time.monotonic() >= kill_at:
            log(f"the command ignored the signal for {kill_after():g}s; killing what is left of it")
            signal_group(pgid, signal.SIGKILL)
            kill_at = float("inf")
            give_up_at = time.monotonic() + max(kill_after(), 1.0)
        if give_up_at is not None and time.monotonic() >= give_up_at:
            # Something in the group survived SIGKILL: most likely a process we
            # may not signal (it changed user). Don't hold the lock for it forever.
            log(f"process group {pgid} still has members after SIGKILL; releasing the lock anyway")
            break
    signals.pgid = None
    if signals.received:
        return 128 + signals.received[0]
    assert code is not None  # without a signal the loop ends only once the command has exited
    if code < 0:
        return 128 - code
    return code


def main(argv: list[str] | None = None) -> int:
    argv = list(sys.argv[1:] if argv is None else argv)
    command: list[str] = []
    if "--" in argv:
        i = argv.index("--")
        argv, command = argv[:i], argv[i + 1 :]
    p = argparse.ArgumentParser(
        prog="scripts/build-lock.py",
        description="Run a command under the shared local build lock (see the module docstring).",
        usage="%(prog)s [--timeout S] [--legacy-max-age S] [--force-legacy] -- COMMAND...\n       %(prog)s --status",
    )
    p.add_argument("--timeout", type=float, default=None, help="give up after S seconds of waiting (exit 75)")
    p.add_argument(
        "--legacy-max-age",
        type=float,
        default=10800.0,
        help="take over any legacy dir older than this (default 10800; 0 = never)",
    )
    p.add_argument(
        "--force-legacy",
        action="store_true",
        help="take over an old-style legacy dir now (only once you know its owner is gone)",
    )
    p.add_argument("--status", action="store_true", help="print who holds the lock and exit")
    args = p.parse_args(argv)

    lock = BuildLock(lock_dir(), args.legacy_max_age, args.force_legacy)
    if args.status:
        return status(lock)
    if not command:
        p.error("give the command to run after --")

    record = holder_record(command)
    # One set of handlers from before the wait until after the release, so no
    # signal can slip between them and leave the legacy directory behind (the
    # kernel releases only the flock).
    signals = Signals()
    signals.install()
    try:
        try:
            if not lock.acquire(record, args.timeout, signals):
                return EX_TEMPFAIL
        except Interrupted as exc:
            return 128 + exc.signum

        def started(child_pid: int) -> None:
            # In both records, so `--status` and waiters agree on who is running.
            record["child_pid"] = child_pid
            lock._write_holder(record)
            lock.legacy.update(record)

        return run_child(command, signals, lock.fd, started)
    finally:
        lock.release()
        signals.restore()


def status(lock: BuildLock) -> int:
    free = lock._try_flock()
    legacy = lock.legacy.path
    if free:
        print("flock: free")
        lock.release()
    else:
        rec = lock.current_holder()
        since = rec.get("started_epoch") if rec else None
        tail = f" since {fmt_time(since)}" if isinstance(since, (int, float)) else ""
        print(f"flock: held by {describe(rec)}{tail}")
    if legacy.is_dir():
        rec = read_record(legacy / HOLDER_FILE)
        owner = describe(rec) if rec else "owner unknown (old-style mkdir)"
        print(f"legacy {legacy}: present, created {fmt_time(legacy.stat().st_mtime)}, {owner}")
    else:
        print(f"legacy {legacy}: absent")
    return 0


if __name__ == "__main__":
    sys.exit(main())
