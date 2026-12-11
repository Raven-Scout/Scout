"""safe_write.atomic_write_bytes_at: an atomic write into a folder held open by its descriptor."""

from __future__ import annotations

import os
import stat
from pathlib import Path

import pytest

from scout import safe_write


def _dir_fd(path: Path) -> int:
    return os.open(path, os.O_RDONLY | getattr(os, "O_DIRECTORY", 0))


def test_it_writes_a_new_file_and_replaces_an_old_one(tmp_path: Path) -> None:
    fd = _dir_fd(tmp_path)
    try:
        safe_write.atomic_write_bytes_at(fd, "a.json", b"one")
        assert (tmp_path / "a.json").read_bytes() == b"one"
        os.chmod(tmp_path / "a.json", 0o640)
        safe_write.atomic_write_bytes_at(fd, "a.json", b"two", fsync=False)
    finally:
        os.close(fd)
    assert (tmp_path / "a.json").read_bytes() == b"two"
    assert stat.S_IMODE((tmp_path / "a.json").stat().st_mode) == 0o640  # the replaced file's mode is kept
    assert sorted(p.name for p in tmp_path.iterdir()) == ["a.json"]  # no temp file left


def test_it_writes_into_the_folder_it_was_given_wherever_that_folder_is_now(tmp_path: Path) -> None:
    """The point of a descriptor: a link put at the folder's old name afterwards is not followed."""
    (tmp_path / "state").mkdir()
    fd = _dir_fd(tmp_path / "state")
    (tmp_path / "state").rename(tmp_path / "moved")
    (tmp_path / "elsewhere").mkdir()
    (tmp_path / "state").symlink_to(tmp_path / "elsewhere", target_is_directory=True)
    try:
        safe_write.atomic_write_bytes_at(fd, "a.json", b"one")
    finally:
        os.close(fd)
    assert (tmp_path / "moved" / "a.json").read_bytes() == b"one"
    assert list((tmp_path / "elsewhere").iterdir()) == []


def test_a_failed_write_leaves_the_old_file_and_no_temp(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    (tmp_path / "a.json").write_bytes(b"old")
    fd = _dir_fd(tmp_path)

    def broken(*args: object, **kwargs: object) -> None:
        raise OSError("no space")

    monkeypatch.setattr(safe_write.os, "replace", broken)
    try:
        with pytest.raises(OSError, match="no space"):
            safe_write.atomic_write_bytes_at(fd, "a.json", b"new")
    finally:
        os.close(fd)
    assert (tmp_path / "a.json").read_bytes() == b"old"
    assert sorted(p.name for p in tmp_path.iterdir()) == ["a.json"]


@pytest.mark.parametrize("name", ["", ".", "..", "a/b", "x\0"])
def test_a_name_that_is_not_one_plain_file_is_refused(tmp_path: Path, name: str) -> None:
    fd = _dir_fd(tmp_path)
    try:
        with pytest.raises((OSError, ValueError)):
            safe_write.atomic_write_bytes_at(fd, name, b"x")
    finally:
        os.close(fd)
    assert list(tmp_path.iterdir()) == []


def test_a_write_the_caller_calls_off_before_the_rename_replaces_nothing(tmp_path: Path) -> None:
    (tmp_path / "a.json").write_bytes(b"old")
    asked: list[list[str]] = []

    def not_now() -> bool:
        asked.append(sorted(p.name for p in tmp_path.iterdir()))
        return False

    assert safe_write.atomic_write_bytes(tmp_path / "a.json", b"new", before_rename=not_now) is False
    assert len(asked) == 1 and len(asked[0]) == 2  # asked once, with the temp file written
    assert (tmp_path / "a.json").read_bytes() == b"old"
    assert sorted(p.name for p in tmp_path.iterdir()) == ["a.json"]

    assert safe_write.atomic_write_bytes(tmp_path / "a.json", b"new", before_rename=lambda: True) is True
    assert (tmp_path / "a.json").read_bytes() == b"new"
