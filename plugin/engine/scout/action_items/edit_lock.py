"""One edit of the action-items files at a time.

Every mutator reads a file, changes a line and replaces the file whole. Two of them at once would each start from
the same text, and the second rename would drop the first one's edit without either noticing. So each holds this
lock from its first read to its last write.

The lock is an ``flock`` on the ``action-items/`` folder itself:

- there is no lock file to leave behind, commit by accident, or have a link planted at;
- a scheduled run may always read that folder, and inside the Linux view it is the same inode as outside, so an edit
  in a run and one in the app exclude each other;
- the kernel drops it when the holder exits, however it exits.

It is **not** the vault's session lock, which a run holds from start to end: this one is held for a single edit.
A waiter gives up after :data:`WAIT_SECONDS` with an error and writes nothing, so slow reading (the stale archive's
replay of every daily file) is done before the lock is taken, and a dry run doesn't take it. It is advisory: an
editor, or a run rewriting the file with its own tools, doesn't take it.
"""

from __future__ import annotations

import errno
import functools
import os
import threading
import time
from collections.abc import Callable, Iterator
from contextlib import contextmanager, suppress
from pathlib import Path
from typing import ParamSpec, TypeVar

from scout import paths
from scout.errors import ActionItemError, ActionItemsBusy

WAIT_SECONDS = 10.0
_POLL_SECONDS = 0.02
# What flock answers on a file system without it (some network mounts). Edits there go ahead unlocked, as before.
_NO_FLOCK = frozenset({errno.ENOLCK, errno.ENOSYS, errno.EOPNOTSUPP, errno.ENOTSUP, errno.EINVAL})

_P = ParamSpec("_P")
_R = TypeVar("_R")
_held = threading.local()


@contextmanager
def edit_lock(folder: Path, *, wait: float | None = None) -> Iterator[None]:
    """Hold the edit lock of ``folder`` for the block. A thread that already holds it goes straight in.

    A folder that doesn't exist has nothing to protect: the block runs, and reports what it finds missing.
    Raises :class:`ActionItemsBusy` when another edit still holds the lock after ``wait`` seconds
    (:data:`WAIT_SECONDS` unless given).
    """
    import fcntl

    wait = WAIT_SECONDS if wait is None else wait
    fd: int | None = None
    with suppress(FileNotFoundError, NotADirectoryError):
        try:
            fd = os.open(folder, os.O_RDONLY | os.O_DIRECTORY | os.O_CLOEXEC)
        except PermissionError as e:
            raise ActionItemError(f"can't open {folder}: permission denied; nothing was changed") from e
    if fd is None:
        yield
        return
    try:
        st = os.fstat(fd)
        key = (st.st_dev, st.st_ino)
        mine: set[tuple[int, int]] = _held.__dict__.setdefault("folders", set())
        if key in mine:
            yield
            return
        deadline = time.monotonic() + wait
        while True:
            try:
                fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
                break
            except BlockingIOError:
                if time.monotonic() >= deadline:
                    raise ActionItemsBusy(
                        f"another action-items edit is still going after {wait:g}s; nothing was changed, try again"
                    ) from None
                time.sleep(_POLL_SECONDS)
            except OSError as e:
                if e.errno in _NO_FLOCK:
                    break
                raise
        mine.add(key)
        try:
            yield
        finally:
            mine.discard(key)
    finally:
        os.close(fd)  # drops the lock


def exclusive_edit(func: Callable[_P, _R]) -> Callable[_P, _R]:
    """Run a mutator under the edit lock of its vault: the one its ``data_dir`` keyword names, else the default.
    A call with ``dry_run=True`` writes nothing and takes no lock."""

    @functools.wraps(func)
    def locked(*args: _P.args, **kwargs: _P.kwargs) -> _R:
        if kwargs.get("dry_run"):
            return func(*args, **kwargs)
        data_dir = kwargs.get("data_dir")
        with edit_lock(paths.action_items_dir(data_dir if isinstance(data_dir, Path) else None)):
            return func(*args, **kwargs)

    return locked
