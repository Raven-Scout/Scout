"""Writes that never follow a symlink or a hard link a scheduled run could have planted.

A scheduled run's OS write sandbox (:mod:`scout.sandbox.profile`) denies writes to a list of protected paths and
allows everything else, so a run can put a symlink anywhere it may write: at a state file's temp name, at a lock
file, or at a log. A later write made *outside* the sandbox (the owner's CLI, the schedule tick, the heartbeat)
that opens such a name the ordinary way (``Path.write_text``, ``open(path, "a")``, ``os.open`` without
``O_NOFOLLOW``) writes through the link, into the plugin's hooks, a secrets folder or a git hook. These helpers
are the one way the engine writes those files:

- :func:`atomic_write_bytes` / :func:`atomic_write_text` replace a file whole: a temp file with a random name is
  created beside it with ``O_CREAT | O_EXCL | O_NOFOLLOW`` (so nothing already at that name, a link included, is
  ever opened), written, fsynced and renamed over the target. A rename replaces a symlink at the target itself
  and never writes through it.
- :func:`open_append` opens a log for appending, and :func:`open_lock` a lock file, with ``O_NOFOLLOW`` and
  ``O_NONBLOCK`` (a FIFO put there can't hang the open), then refuse anything but a regular file with one link.
- :func:`open_read` is the read side: ``O_NOFOLLOW | O_NONBLOCK``, and anything but a regular file is refused.

Each refusal is an :class:`UnsafeFileError`, an :class:`OSError`, so a best-effort writer that already swallows
``OSError`` keeps doing so, and nothing is written. A writer that must not stop (the schedule tick, the heartbeat,
self-update: a refusal there would stop every run) passes ``on_unsafe``: the name is then removed, the link only
and never what it points at, made again with ``O_EXCL | O_NOFOLLOW``, and ``on_unsafe(path, why)`` records it.

Only the file's own name is checked: its folder is used as found (a vault may legitimately sit behind a symlink).
The temp file and the target are reached through one open handle on that folder, so both land in the same place.
That is safe because the sandbox forbids renaming any folder above a protected path, and because of one rule for
callers: **never write a name that means something elsewhere (``hooks.json``, ``settings.json``, a key, a git
hook's name) under a folder a run may replace**, such as ``.scout-logs`` or ``.scout-cache``; a swapped folder
then only ever receives Scout's own inert names. (Opening each folder from the vault down with ``O_NOFOLLOW``
would lift the rule; that is a follow-up.)
"""

from __future__ import annotations

import contextlib
import errno
import os
import stat
from collections.abc import Callable, Iterator, Sequence
from pathlib import Path
from typing import IO, Any

__all__ = [
    "OnUnsafe",
    "UnsafeFileError",
    "atomic_write_bytes",
    "atomic_write_bytes_at",
    "atomic_write_text",
    "nofollow_dir",
    "open_append",
    "open_append_at",
    "open_lock",
    "open_read",
]

OnUnsafe = Callable[[Path, str], None]
"""Told ``(path, why)`` after an unsafe name was removed and made again; what it raises is ignored."""

_NOFOLLOW = getattr(os, "O_NOFOLLOW", 0)
_DIRECTORY = getattr(os, "O_DIRECTORY", 0)
_CLOEXEC = getattr(os, "O_CLOEXEC", 0)
_NONBLOCK = getattr(os, "O_NONBLOCK", 0)
NEW_FILE_MODE = 0o666  # less the process umask, as ``open()`` makes a file
_TMP_ATTEMPTS = 16


class UnsafeFileError(OSError):
    """A write refused because the name holds a symlink, a hard link to another file, or not a regular file."""

    def __init__(self, path: Path | str, why: str, *, refused: str = "write through") -> None:
        super().__init__(errno.ELOOP, f"refused to {refused} {why}", str(path))
        self.why = why


def atomic_write_bytes(
    path: Path | str,
    data: bytes,
    *,
    mode: int | None = None,
    fsync: bool = True,
    before_rename: Callable[[], bool] | None = None,
) -> bool:
    """Replace ``path`` with ``data``: a new temp file beside it, renamed over it. Raises OSError on failure.

    ``mode`` is the new file's permission bits; ``None`` keeps those of the regular file being replaced, or makes
    a new one as ``open()`` would (0666 less the umask). Nothing at ``path`` is followed: a symlink there is
    replaced, not written through. On any failure the temp file is removed and ``path`` is left as it was.

    ``before_rename``, if given, is asked once the temp file is written and synced, just before the rename; when it
    says False nothing is replaced, the temp file is removed and the call returns False. Otherwise it returns True.
    """
    path = Path(path)
    dir_fd = os.open(path.parent, os.O_RDONLY | _DIRECTORY | _CLOEXEC)
    try:
        return atomic_write_bytes_at(dir_fd, path.name, data, mode=mode, fsync=fsync, before_rename=before_rename)
    finally:
        os.close(dir_fd)


def atomic_write_bytes_at(
    dir_fd: int,
    name: str,
    data: bytes,
    *,
    mode: int | None = None,
    fsync: bool = True,
    before_rename: Callable[[], bool] | None = None,
) -> bool:
    """:func:`atomic_write_bytes` for ``name`` in the folder ``dir_fd`` (from :func:`nofollow_dir`).

    The temp file and the rename both go through ``dir_fd``, so the write lands in that folder even if a link is put
    at the folder's name after it was opened. ``name`` must be one plain file name. Raises OSError on failure.
    In a scheduled run's Linux view a file in a read-only folder is written in place (:func:`_write_in_place`).
    """
    if name in ("", ".", "..") or "/" in name or "\0" in name:
        raise UnsafeFileError(name, "a name that isn't one plain file")
    if mode is None:
        mode = _kept_mode(name, dir_fd)
    try:
        tmp, fd = _new_temp(name, dir_fd, 0o600 if mode is not None else NEW_FILE_MODE)
    except OSError as e:
        if e.errno != errno.EROFS or not _in_linux_view():
            raise
        return _write_in_place(dir_fd, name, data, fsync=fsync, before_rename=before_rename, refused=e)
    try:
        try:
            if mode is not None:
                os.fchmod(fd, mode)
            view = memoryview(data)
            while view:
                view = view[os.write(fd, view) :]
            if fsync:
                os.fsync(fd)
        finally:
            os.close(fd)
        if before_rename is not None and not before_rename():
            os.unlink(tmp, dir_fd=dir_fd)
            return False
        os.replace(tmp, name, src_dir_fd=dir_fd, dst_dir_fd=dir_fd)
    except BaseException:
        with contextlib.suppress(OSError):
            os.unlink(tmp, dir_fd=dir_fd)
        raise
    if fsync:
        with contextlib.suppress(OSError):  # not every filesystem syncs a folder; the file itself is synced
            os.fsync(dir_fd)
    return True


def _in_linux_view() -> bool:
    from scout.sandbox.backend import in_linux_view

    return in_linux_view()


def _write_in_place(
    dir_fd: int,
    name: str,
    data: bytes,
    *,
    fsync: bool,
    before_rename: Callable[[], bool] | None,
    refused: OSError,
) -> bool:
    """The write in a scheduled run's Linux view, for a file the run may change in a folder it can't add to
    (:mod:`scout.sandbox.linux_view`: the brain files and ``inbox.md`` in the vault's root).

    There a file can't be replaced, only written over, so a crash part way leaves it part old and part new. Only a
    regular file with one name; ``refused``, the replacement's own error, is raised for any other or a missing one.
    """
    try:
        fd = os.open(name, os.O_WRONLY | _CLOEXEC | _NOFOLLOW | _NONBLOCK, dir_fd=dir_fd)
    except OSError:
        raise refused from None  # missing, a link, or a file the run may not change
    try:
        st = os.fstat(fd)
        if not stat.S_ISREG(st.st_mode) or st.st_nlink != 1:
            raise refused
        if before_rename is not None and not before_rename():
            return False
        done = 0
        while done < len(data):
            done += os.pwrite(fd, data[done:], done)
        os.ftruncate(fd, len(data))
        if fsync:
            os.fsync(fd)
    finally:
        os.close(fd)
    return True


def atomic_write_text(
    path: Path | str, text: str, *, mode: int | None = None, fsync: bool = True, encoding: str = "utf-8"
) -> None:
    """:func:`atomic_write_bytes` for text (no newline translation: ``\\n`` stays ``\\n``)."""
    atomic_write_bytes(path, text.encode(encoding), mode=mode, fsync=fsync)


def open_append(
    path: Path | str,
    *,
    mode: int = NEW_FILE_MODE,
    binary: bool = False,
    encoding: str = "utf-8",
    on_unsafe: OnUnsafe | None = None,
) -> IO[Any]:
    """Open ``path`` to append to, refusing a symlink, a hard link or a non-file (or replacing it: ``on_unsafe``).

    A missing file is made with ``mode`` less the umask.

    Returns a file object (text in ``encoding`` unless ``binary``); the caller closes it, as with ``open``.
    """
    fd = _open_checked(path, os.O_WRONLY | os.O_APPEND | os.O_CREAT, mode, on_unsafe)
    if binary:
        return os.fdopen(fd, "ab")
    return os.fdopen(fd, "a", encoding=encoding)


def open_lock(path: Path | str, *, mode: int = 0o600, on_unsafe: OnUnsafe | None = None) -> IO[bytes]:
    """Open (or make) the lock file ``path`` for ``fcntl.flock``, refusing a symlink, a hard link or a non-file
    (or replacing it: ``on_unsafe``).

    Nothing is ever written to it. Returns an unbuffered binary file object; the caller closes it.
    """
    fd = _open_checked(path, os.O_RDWR | os.O_CREAT, mode, on_unsafe)
    return os.fdopen(fd, "r+b", buffering=0)


@contextlib.contextmanager
def nofollow_dir(
    base: Path | str, parts: Sequence[str], *, create: bool = False, mode: int = 0o700
) -> Iterator[int | None]:
    """An fd on the folder ``base/parts…`` with no link followed below ``base``, or None when a folder on the way is
    missing and not ``create``.

    ``base`` (a trusted folder, such as the account's home; made with its parents when missing and ``create``) is
    opened as it is; each of ``parts`` is opened from the
    one above it with ``O_NOFOLLOW | O_DIRECTORY``, so a link (or a non-folder) at any depth raises
    :class:`UnsafeFileError` naming it and nothing past it is touched. With ``create`` each missing folder is made
    with ``mode`` first. For an owner store under a path a run might plant a link on (round 3 of #831): open the
    store itself relative to the fd (:func:`open_append_at`, or ``os.open(name, …, dir_fd=fd)`` with
    ``O_NOFOLLOW``). The fd is closed on exit."""
    fd = _walk(Path(base), parts, create, mode)
    try:
        yield fd
    finally:
        if fd is not None:
            os.close(fd)


def _walk(base: Path, parts: Sequence[str], create: bool, mode: int) -> int | None:
    if create:
        base.mkdir(parents=True, exist_ok=True, mode=mode)
    try:
        fd = os.open(base, os.O_RDONLY | _DIRECTORY | _CLOEXEC)
    except FileNotFoundError:
        if create:
            raise
        return None
    shown = base
    try:
        for name in parts:
            shown = shown / name
            if name in ("", ".", "..") or "/" in name or "\0" in name:
                raise UnsafeFileError(shown, "a name that isn't one plain folder")
            if create:
                with contextlib.suppress(FileExistsError):
                    os.mkdir(name, mode, dir_fd=fd)
            try:
                nxt = os.open(name, os.O_RDONLY | _DIRECTORY | _NOFOLLOW | _CLOEXEC, dir_fd=fd)
            except FileNotFoundError:
                if create:
                    raise
                os.close(fd)
                return None
            except OSError as e:
                if e.errno in (errno.ELOOP, errno.ENOTDIR):
                    try:
                        is_link = stat.S_ISLNK(os.stat(name, dir_fd=fd, follow_symlinks=False).st_mode)
                    except OSError:
                        is_link = e.errno == errno.ELOOP
                    raise UnsafeFileError(shown, "a symlink" if is_link else "something that isn't a folder") from e
                raise
            os.close(fd)
            fd = nxt
    except BaseException:
        os.close(fd)
        raise
    return fd


def open_append_at(dir_fd: int, name: str, *, mode: int = NEW_FILE_MODE, encoding: str = "utf-8") -> IO[str]:
    """:func:`open_append` for ``name`` in the folder ``dir_fd`` (from :func:`nofollow_dir`): the same refusals of a
    symlink, a hard link or a non-file; a missing file is made with ``mode`` less the umask. The descriptor is opened
    read-write (``O_APPEND`` still puts every write at the end), so a caller can ``pread`` the tail it appends to."""
    fd = _open_once(name, os.O_RDWR | os.O_APPEND | os.O_CREAT, mode, dir_fd=dir_fd)
    return os.fdopen(fd, "a", encoding=encoding)


def open_read(
    path: Path | str,
    *,
    dir_fd: int | None = None,
    follow_symlinks: bool = False,
    encoding: str | None = None,
    errors: str | None = None,
) -> IO[Any]:
    """Open the regular file ``path`` (in the folder ``dir_fd`` when given) to read, refusing anything else.

    A read the ordinary way (``Path.read_bytes``, ``open(path)``) of a name a run can write blocks for ever on a FIFO
    put there, and reads whatever a link put there points at: a device that never ends, another account's file. This
    opens with ``O_NONBLOCK`` (a FIFO can't hang the open) and, unless ``follow_symlinks``, ``O_NOFOLLOW``, then
    refuses anything that isn't a regular file (a FIFO, a socket, a device, a folder) with :class:`UnsafeFileError`.
    A hard link is not refused: reading one writes nothing. ``follow_symlinks`` is for a path a run can't plant a link
    at but that may itself sit behind one (a session's transcript); a FIFO or a device there is still refused.

    Returns a file object, binary unless ``encoding`` is given; the caller closes it, as with ``open``.
    """
    flags = os.O_RDONLY | _NONBLOCK | _CLOEXEC | getattr(os, "O_NOCTTY", 0) | (0 if follow_symlinks else _NOFOLLOW)
    try:
        fd = os.open(path, flags, dir_fd=dir_fd)
    except OSError as e:
        if e.errno == errno.ELOOP and not follow_symlinks:
            raise UnsafeFileError(path, "a symlink", refused="read") from e
        if e.errno in _NOT_A_FILE:
            raise UnsafeFileError(path, "something that isn't a regular file", refused="read") from e
        raise
    try:
        if not stat.S_ISREG(os.fstat(fd).st_mode):
            raise UnsafeFileError(path, "something that isn't a regular file", refused="read")
        os.set_blocking(fd, True)
        if encoding is None:
            return os.fdopen(fd, "rb")
        return os.fdopen(fd, "r", encoding=encoding, errors=errors)
    except BaseException:
        os.close(fd)
        raise


def _open_checked(path: Path | str, flags: int, mode: int, on_unsafe: OnUnsafe | None) -> int:
    try:
        return _open_once(path, flags, mode)
    except UnsafeFileError as e:
        if on_unsafe is None:
            raise
        why = e.why
        fd = _make_again(path, flags, mode, e)
    try:
        on_unsafe(Path(path), why)
    except Exception:  # noqa: BLE001 - recording is best effort; the file is safe to use either way
        pass
    return fd


def _make_again(path: Path | str, flags: int, mode: int, err: UnsafeFileError) -> int:
    """Remove the unsafe name (the name only: a link's target and a hard link's other names are untouched) and
    make it again ``O_EXCL``; ``err`` when that can't be done safely (a folder there, or a link put back)."""
    try:
        st: os.stat_result | None = os.lstat(path)
    except FileNotFoundError:
        st = None
    if st is not None:
        if stat.S_ISDIR(st.st_mode):
            raise err
        try:
            os.unlink(path)
        except FileNotFoundError:
            pass
        except OSError as e:
            raise err from e
    try:
        return _open_once(path, flags | os.O_EXCL, mode)
    except (FileExistsError, UnsafeFileError) as e:
        raise err from e


_NOT_A_FILE = (errno.ENXIO, errno.EOPNOTSUPP, getattr(errno, "ENOTSUP", errno.EOPNOTSUPP))


def _open_once(path: Path | str, flags: int, mode: int, *, dir_fd: int | None = None) -> int:
    try:
        fd = os.open(path, flags | _NOFOLLOW | _NONBLOCK | _CLOEXEC, mode, dir_fd=dir_fd)
    except OSError as e:
        if e.errno == errno.ELOOP:
            raise UnsafeFileError(path, "a symlink") from e
        if e.errno in _NOT_A_FILE:  # a FIFO with no reader, a socket, a device
            raise UnsafeFileError(path, "something that isn't a regular file") from e
        raise
    try:
        st = os.fstat(fd)
        if not stat.S_ISREG(st.st_mode):
            raise UnsafeFileError(path, "something that isn't a regular file")
        if st.st_nlink != 1:
            raise UnsafeFileError(path, "a hard link")
        os.set_blocking(fd, True)
    except BaseException:
        os.close(fd)
        raise
    return fd


def _new_temp(name: str, dir_fd: int, mode: int) -> tuple[str, int]:
    """A temp file made by this call alone: a random name, opened ``O_EXCL | O_NOFOLLOW``."""
    for _ in range(_TMP_ATTEMPTS):
        tmp = f".{name}.{_suffix()}.tmp"
        try:
            fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_EXCL | _NOFOLLOW | _CLOEXEC, mode, dir_fd=dir_fd)
        except FileExistsError:
            continue
        return tmp, fd
    raise FileExistsError(errno.EEXIST, "no free temporary name", name)  # pragma: no cover - 16 random collisions


def _suffix() -> str:
    """12 random hex digits. ``os.urandom``, not ``secrets``: importing secrets loads hashlib, random and base64,
    which ``scoutctl version`` must not pay for (tests/perf/test_startup.py)."""
    return os.urandom(6).hex()


def _kept_mode(name: str, dir_fd: int) -> int | None:
    """The permission bits of the regular file at ``name``; None when there is none (a symlink is not kept)."""
    try:
        st = os.stat(name, dir_fd=dir_fd, follow_symlinks=False)
    except FileNotFoundError:
        return None
    return stat.S_IMODE(st.st_mode) if stat.S_ISREG(st.st_mode) else None
