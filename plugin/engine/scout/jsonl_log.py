"""A small append-only JSONL log in ``.scout-logs``, capped by size: what ``run-events.jsonl`` and
``engine-errors.jsonl`` are written and read through (#941).

Appends are crash-safe the way ``scout/hooks/session_tokens.py``'s are (#981): one ``os.write`` per row,
on a descriptor opened ``O_APPEND | O_NOFOLLOW`` (so a link a run put at the name is never written
through: it is removed and the file made again), and a row starts its own line when the file ends
partway through one (a writer killed mid-row), so a torn row costs that row and never the next.

A file at :data:`max_bytes` or more is moved to ``<name>.1.jsonl`` before the next row, replacing the
one there, so each log holds at most about twice its cap (#939). Readers read the older file first.
``scripts/scout-lock.sh`` appends ``run-events.jsonl`` rows from the runner's shell the same way.
"""

from __future__ import annotations

import contextlib
import json
import os
import stat
from collections.abc import Iterator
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
        with contextlib.suppress(FileNotFoundError):
            if _same(os.lstat(path), st):  # still the hard link or non-file we opened
                path.unlink()
    raise OSError(f"{path.name}: no plain file after {_TRIES} tries")


def _rotate(path: Path, fd: int, max_bytes: int) -> None:
    """Move the full file at ``path`` (open on ``fd``) to ``<name>.1.jsonl``. Writers that find it full
    together take turns on an flock of the file and only the first moves it: the others find the name no
    longer holds their file and leave the copy alone. A non-file at the copy's name is removed; if the move
    still fails, the row goes on the full file rather than nowhere."""
    import fcntl

    fcntl.flock(fd, fcntl.LOCK_EX)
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
        fcntl.flock(fd, fcntl.LOCK_UN)


def _line_start(fd: int, size: int) -> bytes:
    return b"\n" if size and os.pread(fd, 1, size - 1) != b"\n" else b""


def append(path: Path, row: dict[str, Any], *, max_bytes: int) -> None:
    """Append ``row`` as one JSON line. Raises OSError (or ValueError for a row JSON can't hold)."""
    data = (json.dumps(row, ensure_ascii=False, separators=(",", ":"), default=str) + "\n").encode("utf-8")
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


__all__ = ["MAX_READ_BYTES", "append", "read", "rotated"]
