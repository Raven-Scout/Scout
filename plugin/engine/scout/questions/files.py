"""Reading the questions' own files safely, and telling a vault-relative path from one that leaves the vault."""

from __future__ import annotations

import os
import stat
from pathlib import Path, PurePosixPath

from scout.errors import QuestionError

_FLAGS = os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0) | getattr(os, "O_NONBLOCK", 0) | getattr(os, "O_CLOEXEC", 0)


def read_regular(path: Path) -> bytes | None:
    """``path``'s bytes, or None when it is missing. A symlink, a FIFO or anything but a plain file is refused, so a
    planted link is never followed and a FIFO never blocks ``questions list`` (for the app or a run)."""
    try:
        fd = os.open(path, _FLAGS)
    except FileNotFoundError:
        return None
    except OSError as exc:
        raise QuestionError(f"{path} can't be read as a plain file ({exc.strerror}); fix or remove it") from None
    try:
        if not stat.S_ISREG(os.fstat(fd).st_mode):
            raise QuestionError(f"{path} isn't a plain file; fix or remove it")
        chunks: list[bytes] = []
        while chunk := os.read(fd, 1 << 16):
            chunks.append(chunk)
        return b"".join(chunks)
    finally:
        os.close(fd)


def in_vault(rel: str) -> bool:
    """Whether ``rel`` names a place inside the vault: relative, with no ``..`` step."""
    p = PurePosixPath(rel)
    return bool(rel) and not p.is_absolute() and ".." not in p.parts and not rel.startswith("~")
