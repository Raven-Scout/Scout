"""Owner-only folders for derived data a run must not be able to touch (#940).

A cache kept in the vault sits in a folder a run can write: it can link, swap or plant the files the
owner's engine then opens and writes, between any check and SQLite's open. So such caches live in
``~/.local/state/scout/<name>/`` under the account's home (:func:`~scout.kb.hook_paths.account_home`,
never ``$HOME``), a folder both of the run gate's layers protect when ``<name>`` is one of
:data:`~scout.kb.hook_paths.OWNER_STATE_NAMES`. Each vault gets its own files there, named by
:func:`vault_key`.

:func:`open_owner_folder` walks to the folder from the home one name at a time, never following a
link, makes what is missing, and returns the folder's descriptor: a caller opens files through it
(``dir_fd=``), and compares :func:`same_folder` before trusting a path-based open (SQLite opens by
name) that the walk's result still names this folder.
"""

from __future__ import annotations

import hashlib
import os
import stat
from pathlib import Path

_DIR = os.O_RDONLY | os.O_DIRECTORY | getattr(os, "O_CLOEXEC", 0)
_NOFOLLOW = getattr(os, "O_NOFOLLOW", 0)
# Under the account's home, as the owner stores are (hook_paths.owner_state_folders protects each by name).
_PARENTS = (".local", "state", "scout")


def folder_path(name: str) -> Path:
    """``~/.local/state/scout/<name>`` under the account's home, spelled as :func:`open_owner_folder` walks it."""
    from scout.kb.hook_paths import account_home

    return account_home().joinpath(*_PARENTS, name)


def vault_key(vault: Path) -> str:
    """A file name stem for ``vault`` (resolved): one per vault, from its real path."""
    return hashlib.sha256(str(vault).encode("utf-8", "surrogateescape")).hexdigest()[:32]


def open_owner_folder(name: str) -> tuple[int, Path]:
    """``(descriptor, path)`` of :func:`folder_path`, made owner-only (0700) when it is made or found wider.

    Every folder below the home is opened ``O_NOFOLLOW`` from the one above it and must be this user's;
    a missing one is made. ``PermissionError`` (or another ``OSError``) when that can't be done: a link
    or another user's folder on the way, or a folder this process may not write (a sandboxed run).
    """
    path = folder_path(name)
    fd = os.open(path.parents[len(_PARENTS)], _DIR)  # the home, from the account database
    try:
        for part in (*_PARENTS, name):
            try:
                os.mkdir(part, 0o700 if part == name else 0o777, dir_fd=fd)
            except FileExistsError:
                pass
            child = os.open(part, _DIR | _NOFOLLOW, dir_fd=fd)
            os.close(fd)
            fd = child
            if os.fstat(fd).st_uid != os.geteuid():
                raise PermissionError(f"{part} on the way to {path} is not this user's")
        if stat.S_IMODE(os.fstat(fd).st_mode) != 0o700:
            os.fchmod(fd, 0o700)
    except BaseException:
        os.close(fd)
        raise
    return fd, path


def same_folder(fd: int, path: Path) -> bool:
    """Whether ``path``, followed as a path-based open would follow it, is still the folder ``fd`` holds."""
    held = os.fstat(fd)
    try:
        now = os.stat(path)
    except OSError:
        return False
    return (now.st_dev, now.st_ino) == (held.st_dev, held.st_ino)
