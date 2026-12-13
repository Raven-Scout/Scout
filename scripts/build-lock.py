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
* The command runs as a child. SIGINT, SIGTERM and SIGHUP are forwarded to it;
  once it exits the legacy directory is removed and the lock released. The
  exit status is the command's (128+N if a signal N ended it).
* ``--timeout`` bounds the wait. On expiry it prints who holds the lock and
  exits 75 (EX_TEMPFAIL) without running the command.

Legacy lock (the bare ``mkdir`` directory)
------------------------------------------
When the helper holds the flock and finds ``.build-lock`` already there:

1. It contains this helper's ``holder.json``: stale, taken over at once. A
   helper only writes it while holding the flock, and we hold the flock now,
   so its writer is gone (killed before it could clean up).
2. Anything else (an old-style ``mkdir`` holder, owner unknown): it is taken
   over only if it is at least ``--legacy-grace`` seconds old (default 60) AND
   no running shell other than this one's ancestors has the legacy path in its
   command line. Every old-style holder and waiter is such a shell (the
   ``mkdir`` and ``rmdir`` sit in its ``sh -c``/``zsh -c`` command), so none
   left means nobody is left to remove it. Other processes that merely quote
   the path (an agent's prompt) don't count. As a backstop it is also taken over once it is older
   than ``--legacy-max-age`` seconds (default 10800 = 3 h; 0 turns it off),
   which covers a dead holder whose waiters are still spinning.
   Otherwise it waits, re-checking every poll.

Taking over means ``rmdir`` then ``mkdir`` again, so an old-style waiter that
grabs the directory in between wins fairly and we keep waiting.

Environment: ``SCOUT_BUILD_LOCK_DIR`` (default ``~/.scout-worktrees``) and
``SCOUT_BUILD_LOCK_POLL`` (seconds between checks, default 1) override the
defaults; tests use both.

Stdlib only, Python 3.9+, macOS and Linux. Dev tooling: not shipped with the
plugin.
"""

from __future__ import annotations

import argparse
import errno
import fcntl
import json
import os
import re
import shlex
import signal
import socket
import subprocess
import sys
import time
from pathlib import Path
from typing import Any

EX_TEMPFAIL = 75
LEGACY_NAME = ".build-lock"
FLOCK_NAME = ".build-lock.flock"
HOLDER_FILE = "holder.json"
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


def read_record(path: Path) -> dict[str, Any] | None:
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    return data if isinstance(data, dict) else None


# ---- legacy mkdir lock -------------------------------------------------------


def mention_patterns(path: Path) -> list[re.Pattern[str]]:
    """Ways a shell command line can spell the legacy lock path."""
    spellings = {str(path)}
    home = os.path.expanduser("~")
    try:
        rel = path.relative_to(home)
    except ValueError:
        rel = None
    if rel is not None:
        for prefix in ("~/", "$HOME/", "${HOME}/"):
            spellings.add(prefix + str(rel))
    # Not followed by more of a path name, so `.build-lock.flock` doesn't match.
    return [re.compile(re.escape(s) + r"(?![\w.-])") for s in spellings]


SHELLS = frozenset({"sh", "bash", "zsh", "dash", "ksh", "mksh", "fish"})


def _is_shell(command: str) -> bool:
    first = command.split(None, 1)[0] if command.strip() else ""
    return os.path.basename(first).lstrip("-") in SHELLS


def processes_mentioning(path: Path) -> list[int]:
    """Shell PIDs (other than us and our ancestors) whose command line names `path`.

    Only shells count: an old-style holder or waiter is always a shell running
    the `mkdir`/`rmdir` line, while other long-lived processes (an agent whose
    prompt quotes the path, say) would otherwise keep a dead lock alive.
    """
    try:
        res = subprocess.run(["ps", "-axo", "pid=,ppid=,command="], capture_output=True, text=True, timeout=10)
    except (OSError, subprocess.SubprocessError):
        return [-1]  # can't tell: assume someone might
    if res.returncode != 0:
        return [-1]
    parents: dict[int, int] = {}
    commands: dict[int, str] = {}
    for line in res.stdout.splitlines():
        bits = line.strip().split(None, 2)
        if len(bits) < 2:
            continue
        try:
            pid, ppid = int(bits[0]), int(bits[1])
        except ValueError:
            continue
        parents[pid] = ppid
        commands[pid] = bits[2] if len(bits) > 2 else ""
    mine = set()
    pid = os.getpid()
    while pid > 0 and pid not in mine:
        mine.add(pid)
        pid = parents.get(pid, 0)
    pats = mention_patterns(path)
    return [p for p, cmd in commands.items() if p not in mine and _is_shell(cmd) and any(r.search(cmd) for r in pats)]


class Legacy:
    """The old `mkdir` lock directory, claimed alongside the flock."""

    def __init__(self, path: Path, grace: float, max_age: float) -> None:
        self.path = path
        self.grace = grace
        self.max_age = max_age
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
            return f"stale: left by {describe(rec)}, which no longer holds the flock"
        since = fmt_time(st.st_mtime)
        if self.max_age > 0 and age >= self.max_age:
            return f"stale: owner unknown, created {since}, older than --legacy-max-age ({fmt_age(age)})"
        if age >= self.grace:
            mentions = processes_mentioning(self.path)
            if not mentions:
                return f"stale: owner unknown, created {since}, and no running process names it"
        return f"legacy mkdir lock {self.path} (owner unknown) since {since}"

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
        try:
            (self.path / HOLDER_FILE).write_text(json.dumps(record), encoding="utf-8")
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


def _raise_interrupted(signum: int, _frame: Any) -> None:
    raise Interrupted(signum)


class BuildLock:
    def __init__(self, directory: Path, grace: float, max_age: float) -> None:
        self.dir = directory
        self.flock_path = directory / FLOCK_NAME
        self.legacy = Legacy(directory / LEGACY_NAME, grace, max_age)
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
        data = json.dumps(record).encode("utf-8")
        os.ftruncate(self.fd, 0)
        os.pwrite(self.fd, data, 0)

    def current_holder(self) -> dict[str, Any] | None:
        return read_record(self.flock_path)

    def acquire(self, record: dict[str, Any], timeout: float | None) -> bool:
        start = time.monotonic()
        poll = poll_interval()
        last_said: str | None = None
        last_said_at = 0.0
        while True:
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


def run_child(command: list[str]) -> int:
    received: list[int] = []
    child: subprocess.Popen | None = None  # type: ignore[type-arg]

    def forward(signum: int, _frame: Any) -> None:
        received.append(signum)
        if child is not None and child.poll() is None:
            try:
                child.send_signal(signum)
            except ProcessLookupError:
                pass

    old = {s: signal.signal(s, forward) for s in FORWARDED}
    try:
        try:
            child = subprocess.Popen(command)
        except OSError as exc:
            log(f"cannot run {command[0]!r}: {exc.strerror}")
            return 127
        if received:  # a signal arrived before the child existed
            child.send_signal(received[0])
        while True:
            try:
                code = child.wait(timeout=10 if received else None)
                break
            except subprocess.TimeoutExpired:
                log("command ignored the signal for 10s; killing it")
                child.kill()
    finally:
        for s, h in old.items():
            signal.signal(s, h)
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
        usage="%(prog)s [--timeout S] [--legacy-grace S] [--legacy-max-age S] -- COMMAND...\n       %(prog)s --status",
    )
    p.add_argument("--timeout", type=float, default=None, help="give up after S seconds of waiting (exit 75)")
    p.add_argument(
        "--legacy-grace",
        type=float,
        default=60.0,
        help="min age before an ownerless legacy dir may be taken over (default 60)",
    )
    p.add_argument(
        "--legacy-max-age",
        type=float,
        default=10800.0,
        help="take over any legacy dir older than this (default 10800; 0 = never)",
    )
    p.add_argument("--status", action="store_true", help="print who holds the lock and exit")
    args = p.parse_args(argv)

    lock = BuildLock(lock_dir(), args.legacy_grace, args.legacy_max_age)
    if args.status:
        return status(lock)
    if not command:
        p.error("give the command to run after --")

    record = holder_record(command)
    # A signal while waiting (or between claiming and starting the command)
    # must still clean up: the legacy directory is not released by the kernel.
    old = {s: signal.signal(s, _raise_interrupted) for s in FORWARDED}
    try:
        if not lock.acquire(record, args.timeout):
            return EX_TEMPFAIL
    except Interrupted as exc:
        lock.release()
        return 128 + exc.signum
    finally:
        for s, h in old.items():
            signal.signal(s, h)
    try:
        return run_child(command)
    finally:
        lock.release()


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
