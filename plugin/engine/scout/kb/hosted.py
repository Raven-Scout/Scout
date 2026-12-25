"""The vaults this process hosts for other people, and how their state folders are written: no link followed.

``scoutctl mcp serve --accounts`` serves a clone of each account's vault, and an account's own commits decide what
that clone holds. So the server refuses an account whose state folders aren't plain folders
(:func:`scout.mcp_accounts.state_problem`), and the engine's writers don't rely on that check alone: in a vault
:func:`add` was told about, they open the state folder from the vault down with ``O_NOFOLLOW`` and write relative to
its descriptor (:func:`scout.safe_write.nofollow_dir`), so a folder swapped for a link after the check is refused too.

Every other vault is written as it always was: its owner may keep ``.scout-cache`` or ``.scout-logs`` behind a link
of their own. The writers ask :func:`is_hosted`; only an accounts file (:func:`scout.mcp_accounts.parse_accounts`)
calls :func:`add`. A vault stays hosted for the life of the process, as a call may still be running after its account
is removed.
"""

from __future__ import annotations

import contextlib
import os
import threading
from collections.abc import Iterator, Sequence
from pathlib import Path

from scout import safe_write

_lock = threading.Lock()
_vaults: frozenset[Path] = frozenset()


def add(vault: Path) -> None:
    """From now on, write ``vault``'s state folders with no link followed."""
    global _vaults
    with _lock:
        _vaults = _vaults | {Path(os.path.realpath(vault))}


def is_hosted(vault: Path) -> bool:
    """Whether ``vault`` is hosted here, or lies inside a vault that is (a delegate's view, under its ``.git``)."""
    if not _vaults:
        return False
    real = Path(os.path.realpath(vault))
    return any(real.is_relative_to(v) for v in _vaults)


@contextlib.contextmanager
def folder(vault: Path, parts: Sequence[str]) -> Iterator[int]:
    """A descriptor on ``vault/parts…``, each missing folder made owner-only and no link followed below ``vault``
    (:class:`~scout.safe_write.UnsafeFileError`, an ``OSError``, for one)."""
    with safe_write.nofollow_dir(vault, parts, create=True) as fd:
        assert fd is not None  # create=True makes it or raises
        yield fd


def atomic_write_text(vault: Path, parts: Sequence[str], name: str, text: str, *, fsync: bool = True) -> None:
    """Replace the owner-only file ``name`` in ``vault/parts…`` atomically, no link followed."""
    with folder(vault, parts) as fd:
        safe_write.atomic_write_bytes_at(fd, name, text.encode("utf-8"), mode=0o600, fsync=fsync)


def read_text(vault: Path, parts: Sequence[str], name: str) -> str:
    """The text of the regular file ``name`` in ``vault/parts…``, no link followed. ``OSError`` when there is none."""
    with safe_write.nofollow_dir(vault, parts) as fd:
        if fd is None:
            raise FileNotFoundError(os.path.join(vault, *parts, name))
        with safe_write.open_read(name, dir_fd=fd, encoding="utf-8") as fh:
            text: str = fh.read()
            return text


__all__ = ["add", "atomic_write_text", "folder", "is_hosted", "read_text"]
