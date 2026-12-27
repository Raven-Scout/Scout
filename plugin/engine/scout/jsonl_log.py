"""A small append-only JSONL log in ``.scout-logs``, capped by size: what ``run-events.jsonl`` and
``engine-errors.jsonl`` are written and read through (#941).

Appends are crash-safe the way ``scout/hooks/session_tokens.py``'s are (#981): one ``os.write`` per row,
on a descriptor opened ``O_APPEND | O_NOFOLLOW`` (so a link a run put at the name is never written
through: it is removed and the file made again), and a row starts its own line when the file ends
partway through one (a writer killed mid-row), so a torn row costs that row and never the next.

A file at :data:`max_bytes` or more is moved to ``<name>.1.jsonl`` before the next row, replacing the
one there, so each log holds at most about twice its cap (#939). Readers read the older file first.
``scripts/scout-lock.sh`` appends ``run-events.jsonl`` rows from the runner's shell the same way.

:func:`read` gives every row, oldest first, from the start of each file. :func:`since` and :func:`newest_first`
read from the end, keeping the newest rows within the read budget; ``since`` can also stop at a time, which only a
reader that gates nothing may use (see there). Both read the rotated copy too, so a rotation never hides recent rows
from them, and both open only plain files, never through a link and never waiting on a FIFO, as the writer does
(#939).
"""

from __future__ import annotations

import contextlib
import errno
import json
import os
import stat
import time
from collections.abc import Generator, Iterator
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

MAX_READ_BYTES = 16 * 1024 * 1024


def rotated(path: Path) -> Path:
    """``run-events.jsonl`` → ``run-events.1.jsonl``."""
    return path.with_name(f"{path.stem}.1{path.suffix}")


_FLAGS = (
    os.O_RDWR  # read: the line-start check looks at the last byte
    | os.O_APPEND
    | os.O_CREAT
    | getattr(os, "O_NOFOLLOW", 0)
    | getattr(os, "O_NONBLOCK", 0)  # a FIFO at the name fails at once instead of hanging the writer
    | getattr(os, "O_CLOEXEC", 0)
)


_TRIES = 8


def _same(a: os.stat_result, b: os.stat_result) -> bool:
    return (a.st_dev, a.st_ino) == (b.st_dev, b.st_ino)


def _open(path: Path) -> int:
    """An append descriptor on the plain file at ``path``. A link, hard link or non-file a run put at the
    name is removed and the file made again, never written through.

    Other writers share the file, so a name that changes under us is opened again rather than judged: a
    file with no link left (``st_nlink == 0``) was rotated away or deleted by one of them, and only what
    the name still holds is ever removed."""
    for _ in range(_TRIES):
        try:
            fd = os.open(path, _FLAGS, 0o600)
        except OSError:
            if not path.is_symlink():
                raise
            with contextlib.suppress(FileNotFoundError):
                path.unlink()
            continue
        st = os.fstat(fd)
        if stat.S_ISREG(st.st_mode) and st.st_nlink == 1:
            return fd
        os.close(fd)
        if stat.S_ISREG(st.st_mode) and st.st_nlink == 0:
            continue  # moved or deleted between our open and fstat: open the name again
        # Accepted race: another writer can put the live file at the name between this lstat and the
        # unlink, which then removes it. That needs something planted at the name first, and costs the
        # rows that writer appends before the next open makes the file again; nothing is written through.
        with contextlib.suppress(FileNotFoundError):
            if _same(os.lstat(path), st):  # still the hard link or non-file we opened
                path.unlink()
    raise OSError(f"{path.name}: no plain file after {_TRIES} tries")


_LOCK_TRIES = 50
_LOCK_WAIT = 0.01  # seconds: a writer waits at most about half a second for the rotation lock


def _lock(fd: int) -> bool | None:
    """Take the rotation flock on ``fd`` without ever blocking for long: True when held, False when
    another process kept it for :data:`_LOCK_TRIES` tries (the caller skips rotating and appends to the
    full file), None when the file system has no flock (the caller rotates unlocked).

    Never a blocking ``LOCK_EX``: whoever holds the lock (a run can open and flock the file) would hang
    every writer, and a hook that records an error before it denies would time out and allow the call."""
    import fcntl

    for _ in range(_LOCK_TRIES):
        try:
            fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
            return True
        except OSError as exc:
            if exc.errno not in (errno.EWOULDBLOCK, errno.EAGAIN, errno.EACCES):
                return None
        time.sleep(_LOCK_WAIT)
    return False


def _rotate(path: Path, fd: int, max_bytes: int) -> None:
    """Move the full file at ``path`` (open on ``fd``) to ``<name>.1.jsonl``. Writers that find it full
    together take turns on an flock of the file and only the first moves it: the others find the name no
    longer holds their file and leave the copy alone. A lock held too long skips the move (the row goes
    on the full file); with no flock at all it moves unlocked, the inode check still in place. Unlocked,
    one race remains and is accepted: B passes the check on file X, A moves X to the copy, C makes a new
    file Y at the name, and B's move then puts Y over the copy, losing at most one cap of rows. A non-file
    at the copy's name is removed; if the move still fails, the row goes on the full file rather than
    nowhere."""
    import fcntl

    locked = _lock(fd)
    if locked is False:
        return
    try:
        try:
            if not _same(os.lstat(path), os.fstat(fd)):
                return
        except FileNotFoundError:
            return
        if os.fstat(fd).st_size < max_bytes:
            return
        target = rotated(path)
        try:
            os.replace(path, target)
        except OSError:
            with contextlib.suppress(OSError):
                if not stat.S_ISREG(os.lstat(target).st_mode):
                    if target.is_dir() and not target.is_symlink():
                        target.rmdir()
                    else:
                        target.unlink()
            with contextlib.suppress(OSError):
                os.replace(path, target)
    finally:
        if locked:
            with contextlib.suppress(OSError):
                fcntl.flock(fd, fcntl.LOCK_UN)


def rotate_if_full(path: Path, *, max_bytes: int) -> None:
    """Move the log at ``path`` to ``<name>.1.jsonl`` once it holds ``max_bytes`` or more, for a writer that
    appends some other way than :func:`append` (and so keeps its own row format and refusals). Best-effort: a
    missing file, a link or a non-file is left for that writer's own open to judge, and nothing is raised."""
    try:
        if os.lstat(path).st_size < max_bytes:
            return
        fd = os.open(path, _FLAGS & ~os.O_CREAT)
    except OSError:
        return
    try:
        st = os.fstat(fd)
        if stat.S_ISREG(st.st_mode) and st.st_nlink == 1:
            _rotate(path, fd, max_bytes)
    except OSError:
        pass
    finally:
        os.close(fd)


def _line_start(fd: int, size: int) -> bytes:
    return b"\n" if size and os.pread(fd, 1, size - 1) != b"\n" else b""


def append(path: Path, row: dict[str, Any], *, max_bytes: int) -> None:
    """Append ``row`` as one JSON line. Raises OSError (or ValueError for a row JSON can't hold)."""
    # backslashreplace: a lone surrogate (a filename that isn't UTF-8) becomes its JSON escape, not an error
    data = (json.dumps(row, ensure_ascii=False, separators=(",", ":"), default=str) + "\n").encode(
        "utf-8", "backslashreplace"
    )
    path.parent.mkdir(parents=True, exist_ok=True)
    fd = _open(path)
    try:
        st = os.fstat(fd)
        if st.st_size >= max_bytes:
            _rotate(path, fd, max_bytes)
            os.close(fd)
            fd = -1
            fd = _open(path)
            st = os.fstat(fd)
        data = _line_start(fd, st.st_size) + data
        while data:
            data = data[os.write(fd, data) :]
    finally:
        if fd >= 0:
            os.close(fd)


def _lines(path: Path, budget: int) -> Iterator[bytes]:
    try:
        fd = os.open(path, os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0) | getattr(os, "O_NONBLOCK", 0))
    except OSError:
        return
    with os.fdopen(fd, "rb") as f:
        if not stat.S_ISREG(os.fstat(f.fileno()).st_mode):
            return
        read = 0
        for raw in f:
            read += len(raw)
            if read > budget:
                return
            yield raw


def read(path: Path) -> Iterator[dict[str, Any]]:
    """Every row of the log, oldest first (``<name>.1.jsonl`` then the file); a line that isn't a JSON
    object is skipped. Never through a link, at most :data:`MAX_READ_BYTES` a file; nothing when unreadable."""
    for p in (rotated(path), path):
        for raw in _lines(p, MAX_READ_BYTES):
            try:
                row = json.loads(raw)
            except ValueError:
                continue
            if isinstance(row, dict):
                yield row


# ----- reading from the end (#939) ------------------------------------------------------------------------------

_BLOCK = 64 * 1024
# A reader that stops at a time keeps going past it by this much, and stops only after this many dated rows in a
# row are older still: rows from several writers land a little out of order, and one stray old row (a wrong clock,
# a run's hand-written line) must not hide the rows above it.
SLACK = timedelta(hours=6)
RUN_OF_OLDER = 64


def parse_ts(value: object) -> datetime | None:
    """An ISO 8601 ``ts`` (``Z`` or an offset; none means UTC) as an aware datetime, or None."""
    if not isinstance(value, str) or not value:
        return None
    try:
        ts = datetime.fromisoformat(value.replace("Z", "+00:00"))
    except ValueError:
        return None
    return ts if ts.tzinfo is not None else ts.replace(tzinfo=UTC)


def _open_read(path: Path) -> int | None:
    """A read descriptor on the plain file at ``path``, or None: never through a link, never waiting on a FIFO."""
    try:
        fd = os.open(
            path,
            os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0) | getattr(os, "O_NONBLOCK", 0) | getattr(os, "O_CLOEXEC", 0),
        )
    except OSError:
        return None
    if stat.S_ISREG(os.fstat(fd).st_mode):
        return fd
    os.close(fd)
    return None


def _pread(fd: int, start: int, end: int) -> bytes:
    chunks: list[bytes] = []
    at = start
    while at < end:
        chunk = os.pread(fd, end - at, at)
        if not chunk:  # the file got shorter under us
            break
        chunks.append(chunk)
        at += len(chunk)
    return b"".join(chunks)


def _lines_backward(fd: int, size: int, budget: int) -> Iterator[bytes]:
    """The lines in the first ``size`` bytes of ``fd``, last first, within its last ``budget`` bytes. A last line
    with no newline (a row being written, or torn) comes too, for the caller to judge; a first line the budget
    cuts does not."""
    floor = max(0, size - budget)
    end = size
    carry = b""
    while end > floor:
        start = max(floor, end - _BLOCK)
        chunk = _pread(fd, start, end)
        if len(chunk) < end - start:  # the file got shorter under us: stop at what was whole
            return
        end = start
        parts = (chunk + carry).split(b"\n")
        carry = parts[0]
        for line in reversed(parts[1:]):
            if line.strip():
                yield line
    if floor == 0 and carry.strip():
        yield carry


def _row(raw: bytes) -> dict[str, Any] | None:
    try:
        # replace: a byte that isn't UTF-8 spoils at most a string in its own row
        row = json.loads(raw.decode("utf-8", "replace"))
    except (ValueError, RecursionError):  # RecursionError: a line nested deeper than the decoder goes
        return None
    return row if isinstance(row, dict) else None


def newest_first(
    path: Path, *, budget: int = MAX_READ_BYTES, max_row_bytes: int | None = None
) -> Generator[dict[str, Any], None, None]:
    """The log's rows from the newest back: the file from its end, then ``<name>.1.jsonl``. A line that isn't a
    JSON object is skipped, a byte that isn't UTF-8 is replaced. At most ``budget`` bytes in all, the newest
    kept; never through a link or a non-file; nothing when unreadable. A line over ``max_row_bytes`` is skipped
    before it is decoded: a small line of JSON can take many times its size in memory.

    The file is opened before the copy, so a rotation between the two opens finds the copy to be the file just
    opened, which is then read once. Rows written after a file is opened are not read."""
    fds: list[int] = []
    try:
        for p in (path, rotated(path)):
            if (fd := _open_read(p)) is not None:
                fds.append(fd)
        if len(fds) == 2 and _same(os.fstat(fds[0]), os.fstat(fds[1])):
            os.close(fds.pop())
        left = budget
        for fd in fds:
            if left <= 0:
                return
            size = os.fstat(fd).st_size
            for raw in _lines_backward(fd, size, left):
                if max_row_bytes is not None and len(raw) > max_row_bytes:
                    continue
                if (row := _row(raw)) is not None:
                    yield row
            left -= size
    finally:
        for fd in fds:
            os.close(fd)


def since(
    path: Path,
    cutoff: datetime | None,
    *,
    ts_key: str = "ts",
    slack: timedelta = SLACK,
    budget: int = MAX_READ_BYTES,
    max_row_bytes: int | None = None,
) -> list[dict[str, Any]]:
    """The log's rows back to ``cutoff``, oldest first (the order they were written), across ``<name>.1.jsonl``.

    Reads from the end and stops after :data:`RUN_OF_OLDER` dated rows in a row older than ``cutoff`` less
    ``slack``, so some rows older than ``cutoff`` come too: the caller still checks each row's time. Rows with no
    readable ``ts_key`` never stop it. With ``cutoff`` None it reads every row, within ``budget``. A ``cutoff``
    with no offset is UTC, as a ``ts`` with none is.

    A cutoff trusts the file's order: rows dated long ago appended at the end (a clock that went back, or a run,
    which may write ``.scout-logs``) stop the read there and hide everything above them. So a reader that gates
    anything (the budget check, the token ceiling, the heartbeat) passes None and checks times itself; the logs it
    reads are bounded, which keeps that cheap (#939 review).
    """
    if cutoff is not None and cutoff.tzinfo is None:
        cutoff = cutoff.replace(tzinfo=UTC)
    rows: list[dict[str, Any]] = []
    floor = cutoff - slack if cutoff is not None else None
    older = 0
    for row in newest_first(path, budget=budget, max_row_bytes=max_row_bytes):
        rows.append(row)
        if floor is None or (ts := parse_ts(row.get(ts_key))) is None:
            continue
        older = older + 1 if ts < floor else 0
        if older >= RUN_OF_OLDER:
            break
    rows.reverse()
    return rows


__all__ = [
    "MAX_READ_BYTES",
    "RUN_OF_OLDER",
    "SLACK",
    "append",
    "newest_first",
    "parse_ts",
    "read",
    "rotate_if_full",
    "rotated",
    "since",
]
