"""scout.safe_write.nofollow_dir where the walk itself fails: a name that isn't one folder, a folder that vanishes
after it was made, a link whose kind can't be read, and a folder the walk may not enter. Each is an error, never a
fd on some other folder."""

from __future__ import annotations

import errno
import os
from pathlib import Path
from typing import Any

import pytest

from scout import safe_write
from scout.safe_write import UnsafeFileError, nofollow_dir


@pytest.mark.parametrize("name", ["", ".", "..", "a/b", "a\0b"])
@pytest.mark.parametrize("create", [False, True])
def test_a_part_that_isnt_one_plain_folder_is_refused(tmp_path: Path, name: str, create: bool) -> None:
    with pytest.raises(UnsafeFileError, match="isn't one plain folder") as err, nofollow_dir(tmp_path, (name,)):
        pass
    assert err.value.why == "a name that isn't one plain folder"
    (tmp_path / "ok").mkdir(exist_ok=True)  # refused below a real folder too, made or not
    with pytest.raises(UnsafeFileError), nofollow_dir(tmp_path, ("ok", name), create=create):
        pass


def test_a_base_that_cant_be_opened_after_it_was_made_raises(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    base = tmp_path / "home"
    real_open = os.open

    def vanished(path: Any, flags: int, *args: Any, **kw: Any) -> int:
        if str(path) == str(base):
            raise FileNotFoundError(errno.ENOENT, "gone", str(path))
        return real_open(path, flags, *args, **kw)

    monkeypatch.setattr(os, "open", vanished)
    with pytest.raises(FileNotFoundError), nofollow_dir(base, ("a",), create=True):
        pass
    with nofollow_dir(base, ("a",)) as fd:  # without create, a missing base is just None
        assert fd is None


def test_a_folder_removed_between_mkdir_and_open_raises_when_creating(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(os, "mkdir", lambda *_a, **_k: None)  # made, then removed at once by someone else
    with pytest.raises(FileNotFoundError), nofollow_dir(tmp_path, ("a", "b"), create=True):
        pass
    assert not (tmp_path / "a").exists()


def test_a_link_whose_kind_cant_be_read_is_still_refused(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    (tmp_path / "target").mkdir()
    (tmp_path / "link").symlink_to(tmp_path / "target")
    real_stat = os.stat

    def no_lstat(path: Any, *args: Any, **kw: Any) -> os.stat_result:
        if kw.get("dir_fd") is not None:
            raise PermissionError(errno.EACCES, "denied", str(path))
        return real_stat(path, *args, **kw)

    monkeypatch.setattr(os, "stat", no_lstat)
    with pytest.raises(UnsafeFileError) as err, nofollow_dir(tmp_path, ("link", "x")):
        pass
    # ELOOP (macOS, Linux) says "a symlink" on its own; ENOTDIR can't tell, so it says "not a folder".
    assert err.value.why in ("a symlink", "something that isn't a folder")
    assert err.value.filename == str(tmp_path / "link")


@pytest.mark.skipif(os.geteuid() == 0, reason="root enters a folder without search permission")
def test_a_folder_the_walk_may_not_enter_raises_its_own_error(tmp_path: Path) -> None:
    locked = tmp_path / "locked"
    (locked / "inner").mkdir(parents=True)
    locked.chmod(0o600)  # no search permission: opening a name inside it fails with EACCES
    try:
        with pytest.raises(PermissionError) as err, nofollow_dir(tmp_path, ("locked", "inner")):
            pass
        assert not isinstance(err.value, UnsafeFileError)
    finally:
        locked.chmod(0o700)


def test_every_fd_is_closed_when_the_walk_fails(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    closed: list[int] = []
    real_close = os.close

    def track(fd: int) -> None:
        closed.append(fd)
        real_close(fd)

    (tmp_path / "a").mkdir()
    monkeypatch.setattr(safe_write.os, "close", track)
    with pytest.raises(UnsafeFileError), nofollow_dir(tmp_path, ("a", "..")):
        pass
    assert len(closed) == 2  # the base's fd, then a's
