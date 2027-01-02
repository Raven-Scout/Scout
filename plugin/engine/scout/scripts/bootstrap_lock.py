"""Global pipeline lock for `scoutctl bootstrap install|upgrade`.

Holds ``.scout-logs/.scout-session.lock`` for the entire 8-stage pipeline.
Runner scripts and the dispatcher already check this lock and skip when
held — so holding it for the pipeline closes every interleaving window
between bootstrap stages and dispatcher ticks.
"""

from __future__ import annotations

import contextlib
import os
import re
import subprocess
import time
from pathlib import Path

from scout.sandbox.backend import in_linux_view


class LockBusyError(Exception):
    """Raised when the lock is already held by a live PID."""

    def __init__(self, lock_path: Path, pid: int) -> None:
        self.lock_path = lock_path
        self.pid = pid
        super().__init__(f"lock {lock_path} held by live PID {pid}")


def _read_lock_pid(lock_path: Path) -> int | None:
    """Return the PID written in the lock file, or None if absent/unparseable.

    None covers the empty file a racing winner leaves between its O_EXCL
    create and its PID write, as well as a corrupt lock.
    """
    try:
        return int(lock_path.read_text(encoding="utf-8").strip())
    except (ValueError, OSError):
        return None


def _pid_alive(pid: int) -> bool:
    """Return True iff `pid` is a live process we should treat as the holder."""
    if pid <= 0:
        # Corrupt lock — refuse to call os.kill(0, 0) (process group) or
        # os.kill(-1, 0) (every process owned by user).
        return False
    try:
        os.kill(pid, 0)  # signal 0 — existence probe, no actual signal sent
        return True
    except ProcessLookupError:
        return False
    except PermissionError:
        # Different uid — process exists but we can't signal it. Treat as live.
        return True


# How long after the lock was written a live process with its PID must have started to be another program that was
# given a dead holder's PID. Matches scout-lock.sh's LOCK_REUSED_MARGIN_SECS.
_REUSED_MARGIN_S = 300
# What a holder's command line names: a runner, scoutctl, or any python (an engine started another way).
_HOLDER_COMMAND_RE = re.compile(r"scout|run-(dreaming|research|respond)\.sh|python", re.IGNORECASE)
_ETIME_RE = re.compile(r"(?:(\d+)-)?(?:(\d+):)?(\d+):(\d+)")  # ps's [[dd-]hh:]mm:ss


def _process_age_and_command(pid: int) -> tuple[int, str] | None:
    """How long ``pid`` has run, in seconds, and its command line; None when ``ps`` can't say. A seam for tests."""
    try:
        out = subprocess.run(
            ["/bin/ps", "-ww", "-o", "etime=", "-o", "command=", "-p", str(pid)],
            capture_output=True, text=True, errors="replace", timeout=5, check=False,
        )  # fmt: skip
    except (OSError, subprocess.SubprocessError):
        return None
    etime, _, command = out.stdout.strip().partition(" ")
    match = _ETIME_RE.fullmatch(etime)
    if out.returncode != 0 or match is None or not command.strip():
        return None
    days, hours, minutes, seconds = (int(part or 0) for part in match.groups())
    return days * 86400 + hours * 3600 + minutes * 60 + seconds, command.strip()


def _pid_reused(lock_path: Path, pid: int) -> bool:
    """Whether the live ``pid`` can't be the holder that wrote it in the lock: that holder is gone, and the system
    gave its PID to another program.

    Both must hold, or it counts as the holder: it started well after the lock was written, and its command line
    names nothing that takes this lock. The start time alone could be wrong after the clock was set. The same rule
    as scout-lock.sh's _scout_pid_reused.
    """
    try:
        written = lock_path.stat().st_mtime
    except OSError:
        return False
    if time.time() - written <= _REUSED_MARGIN_S:
        return False  # nothing can have started that long after it
    found = _process_age_and_command(pid)
    if found is None or _HOLDER_COMMAND_RE.search(found[1]):
        return False
    return time.time() - found[0] - written > _REUSED_MARGIN_S


def _holds(lock_path: Path, pid: int) -> bool:
    """Whether ``pid``, read from the lock, is a live holder of it.

    Always, in a Linux run view: the holder is the runner outside, whose PID names nothing in here. Judging it dead
    let a run's own ``scoutctl`` remove the lock the run was holding, and a second run start beside it.
    """
    if in_linux_view() and pid > 0:
        return True
    return _pid_alive(pid) and not _pid_reused(lock_path, pid)


def is_lock_held_by_live_pid(lock_path: Path) -> bool:
    """Return True iff the lock file exists and its PID is alive.

    TOCTOU note: a process could exit between this check and a subsequent
    operation. That's acceptable for single-user single-machine use; the
    lock is a coordination signal between scout-app sessions, not a
    cross-host mutex.
    """
    if not lock_path.exists():
        return False
    pid = _read_lock_pid(lock_path)
    if pid is None:
        return False
    return _holds(lock_path, pid)


# A takeover guard older than this was left by a process that died inside the
# few-syscall critical section of _discard_stale_lock; it is safe to clear.
_GUARD_ABANDONED_S = 30


# A lock that still names no PID this long after it was written was left by a holder that died, or ran out of disk
# space, between its create and its PID write: they are a moment apart. Matches scout-lock.sh's
# LOCK_UNREADABLE_SECS.
_UNREADABLE_ABANDONED_S = 300


def _unreadable_abandoned(lock_path: Path) -> bool:
    """Whether a lock naming no PID is too old for its holder to be about to write one. One that can't be read now
    may name a live holder, so it is busy."""
    try:
        if lock_path.read_text(encoding="utf-8", errors="replace").strip().isdigit():
            return False
        return time.time() - lock_path.stat().st_mtime > _UNREADABLE_ABANDONED_S
    except OSError:
        return False


def _discard_stale_lock(lock_path: Path, dead_pid: int | None) -> bool:
    """Remove the lock iff it still holds ``dead_pid``. Return True if the path is now free.

    ``dead_pid`` None is a lock with no PID in it, removed only while :func:`_unreadable_abandoned` says so.

    Reading the PID and then unlinking the path is not atomic: another waiter
    that read the same dead PID may already have taken the lock over, and an
    unlink would delete its live lock (#322). So recovery is serialised behind
    an O_EXCL ``<lock>.takeover`` guard, and the PID is re-read while holding
    it. Every remover takes the guard first, and nobody can create a lock
    while the dead one occupies the path, so a lock that still reads
    ``dead_pid`` under the guard is still the dead one when it is unlinked.
    The path is never emptied while a live holder is in it.
    """
    guard = lock_path.with_name(f"{lock_path.name}.takeover")
    try:
        os.close(os.open(str(guard), os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o644))
    except FileExistsError:
        # Another waiter is recovering. Clear the guard only if its owner
        # died mid-recovery; the caller retries on its next poll either way.
        with contextlib.suppress(OSError):
            if time.time() - guard.stat().st_mtime > _GUARD_ABANDONED_S:
                guard.unlink()
        return False
    try:
        if not lock_path.exists():
            return True  # another waiter cleared it and its winner has since released
        if _read_lock_pid(lock_path) != dead_pid:
            return False  # taken over already: a live PID, or a winner mid-write
        if dead_pid is None and not _unreadable_abandoned(lock_path):
            return False  # another waiter cleared the old one, and this is its winner mid-write
        # Kept beside the lock: the tick settles a run that died from it (scout.lost_runs). The path is free either way.
        try:
            os.replace(lock_path, lock_path.with_name(lock_path.name + ".died"))
        except OSError:
            lock_path.unlink()
        return True
    finally:
        with contextlib.suppress(FileNotFoundError):
            guard.unlink()


def acquire_lock(lock_path: Path) -> None:
    """Take the lock by atomically creating the file with our PID.

    Uses ``O_CREAT | O_EXCL`` so two racing callers cannot both believe
    they hold the lock — one wins the create, the other gets
    ``FileExistsError`` and we surface it as :class:`LockBusyError`.

    Stale recovery happens ONLY in response to that create conflict, and
    for a parseable, dead PID (a crashed holder): such a lock is
    unlinked and the atomic claim retried once. An existing lock whose
    contents we cannot parse — most importantly the empty file a racing
    winner leaves in the window between its O_EXCL create and its PID
    write — is treated as busy, unless it has stood like that for
    ``_UNREADABLE_ABANDONED_S``: then its holder died (a power cut, a full
    disk) and nothing else would ever clear it. The previous pre-check
    unlinked any "not held by a live PID" lock, which classified that
    empty file as stale and let both racers win; doing stale recovery
    only on the O_EXCL conflict, and never for a fresh lock without a PID,
    closes that window (#36). The dead-PID lock itself is removed through
    :func:`_discard_stale_lock`, so two waiters recovering the same crashed
    holder can't both win either (#322).
    """
    lock_path.parent.mkdir(parents=True, exist_ok=True)

    for attempt in range(2):
        try:
            fd = os.open(str(lock_path), os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o644)
        except FileExistsError as e:
            pid = _read_lock_pid(lock_path)
            # Clear and retry once only for a dead PID, or for a lock that has
            # named none for minutes. A fresh one without a PID (a racing
            # winner mid-write) or a live holder is busy — never unlink it.
            dead = _unreadable_abandoned(lock_path) if pid is None else not _holds(lock_path, pid)
            if dead and attempt == 0 and _discard_stale_lock(lock_path, pid):
                continue
            raise LockBusyError(lock_path, pid if pid is not None else -1) from e
        else:
            try:
                with os.fdopen(fd, "w", encoding="utf-8") as f:
                    f.write(str(os.getpid()))
                # The computer slept, or its clock was set, between the two: a waiter may have taken the empty lock.
                if _read_lock_pid(lock_path) != os.getpid():
                    raise LockBusyError(lock_path, _read_lock_pid(lock_path) or -1)
            except LockBusyError:
                raise  # the lock at the path is not ours
            except Exception:
                # Roll back the partial claim so the next caller can retry cleanly.
                with contextlib.suppress(FileNotFoundError):
                    lock_path.unlink()
                raise
            return


def release_lock(lock_path: Path) -> None:
    """Release the lock if we still hold it.

    A lock whose contents don't parse is left alone: it is most likely a
    competitor between its O_EXCL create and its PID write, not ours (#322).
    While our PID is in the file nobody else removes it — stale recovery
    only discards a dead PID — so the read-then-unlink here is safe.
    """
    if _read_lock_pid(lock_path) == os.getpid():
        with contextlib.suppress(FileNotFoundError):
            lock_path.unlink()


def remove_stale_lock(lock_path: Path) -> None:
    """Remove the lock file iff its holder is gone. No-op otherwise.

    A fresh empty or unparseable lock is left alone, as in :func:`acquire_lock`.
    """
    pid = _read_lock_pid(lock_path)
    if _unreadable_abandoned(lock_path) if pid is None else not _holds(lock_path, pid):
        _discard_stale_lock(lock_path, pid)


def acquire_lock_with_wait(lock_path: Path, *, timeout_s: int = 300, poll_s: int = 10) -> None:
    """Acquire with up to ``timeout_s`` of polling. Raise LockBusyError on timeout."""
    deadline = time.monotonic() + timeout_s
    while True:
        try:
            acquire_lock(lock_path)
            return
        except LockBusyError:
            if time.monotonic() >= deadline:
                raise
            time.sleep(poll_s)
