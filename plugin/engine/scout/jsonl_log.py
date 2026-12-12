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


def _plain(fd: int) -> bool:
    st = os.fstat(fd)
    return stat.S_ISREG(st.st_mode) and st.st_nlink == 1


def _open(path: Path) -> int:
    """An append descriptor on the plain file at ``path``. A link, hard link or non-file a run put at the
    name is removed and the file made again, never written through."""
    try:
        fd = os.open(path, _FLAGS, 0o600)
    except OSError:
        if not path.is_symlink():
            raise
        fd = -1
    if fd >= 0:
        if _plain(fd):
            return fd
        os.close(fd)
    path.unlink()
    fd = os.open(path, _FLAGS | os.O_EXCL, 0o600)
    if not _plain(fd):
        os.close(fd)
        raise OSError(f"{path.name} is not a plain file")
    return fd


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
            with contextlib.suppress(FileNotFoundError):
                os.replace(path, rotated(path))
            os.close(fd)
            fd = _open(path)
            st = os.fstat(fd)
        data = _line_start(fd, st.st_size) + data
        while data:
            data = data[os.write(fd, data) :]
    finally:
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
