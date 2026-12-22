"""scout.safe_write.open_read: a read of a name a run can write that never blocks on a FIFO, never follows a link
(unless asked), and reads nothing but a regular file."""

from __future__ import annotations

import os
import socket
from pathlib import Path

import pytest

from scout import safe_write
from scout.safe_write import UnsafeFileError


def test_a_regular_file_is_read_as_bytes_or_text(tmp_path: Path) -> None:
    path = tmp_path / "f"
    path.write_bytes("é\n".encode())
    with safe_write.open_read(path) as f:
        assert f.read() == "é\n".encode()
    with safe_write.open_read(path, encoding="utf-8") as f:
        assert f.read() == "é\n"
    path.write_bytes(b"\xff\n")
    with safe_write.open_read(path, encoding="utf-8", errors="replace") as f:
        assert f.read() == "�\n"


def test_a_name_in_a_folder_descriptor_is_read(tmp_path: Path) -> None:
    (tmp_path / "f").write_bytes(b"x")
    with safe_write.nofollow_dir(tmp_path, []) as dir_fd:
        assert dir_fd is not None
        with safe_write.open_read("f", dir_fd=dir_fd) as f:
            assert f.read() == b"x"


def test_a_hard_link_is_read(tmp_path: Path) -> None:
    (tmp_path / "a").write_bytes(b"x")
    os.link(tmp_path / "a", tmp_path / "b")
    with safe_write.open_read(tmp_path / "b") as f:
        assert f.read() == b"x"


def test_a_link_is_refused_unless_followed(tmp_path: Path) -> None:
    (tmp_path / "target").write_bytes(b"x")
    (tmp_path / "link").symlink_to(tmp_path / "target")
    with pytest.raises(UnsafeFileError) as err:
        safe_write.open_read(tmp_path / "link")
    assert err.value.why == "a symlink"
    assert "refused to read a symlink" in str(err.value)  # a read, not "write through"
    with safe_write.open_read(tmp_path / "link", follow_symlinks=True) as f:
        assert f.read() == b"x"


@pytest.mark.parametrize("follow_symlinks", [False, True])
def test_a_fifo_is_refused_at_once(tmp_path: Path, follow_symlinks: bool) -> None:
    os.mkfifo(tmp_path / "pipe")
    with pytest.raises(UnsafeFileError) as err:
        safe_write.open_read(tmp_path / "pipe", follow_symlinks=follow_symlinks)
    assert err.value.why == "something that isn't a regular file"


def test_a_fifo_behind_a_followed_link_is_refused(tmp_path: Path) -> None:
    os.mkfifo(tmp_path / "pipe")
    (tmp_path / "link").symlink_to(tmp_path / "pipe")
    with pytest.raises(UnsafeFileError):
        safe_write.open_read(tmp_path / "link", follow_symlinks=True)


def test_a_folder_is_refused(tmp_path: Path) -> None:
    with pytest.raises(UnsafeFileError):
        safe_write.open_read(tmp_path)


def test_a_device_behind_a_followed_link_is_refused(tmp_path: Path) -> None:
    (tmp_path / "link").symlink_to("/dev/zero")
    with pytest.raises(UnsafeFileError):
        safe_write.open_read(tmp_path / "link", follow_symlinks=True)


def test_a_socket_is_refused(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.chdir(tmp_path)  # a short relative name: a socket path has a small length limit
    with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as sock:
        sock.bind("s")
        with pytest.raises(UnsafeFileError) as err:
            safe_write.open_read(tmp_path / "s")
    assert err.value.why == "something that isn't a regular file"


def test_a_missing_file_is_file_not_found(tmp_path: Path) -> None:
    with pytest.raises(FileNotFoundError):
        safe_write.open_read(tmp_path / "missing")


def test_a_link_loop_followed_is_a_plain_error(tmp_path: Path) -> None:
    (tmp_path / "a").symlink_to(tmp_path / "b")
    (tmp_path / "b").symlink_to(tmp_path / "a")
    with pytest.raises(OSError) as err:
        safe_write.open_read(tmp_path / "a", follow_symlinks=True)
    assert not isinstance(err.value, UnsafeFileError)


def test_the_descriptor_is_closed_when_the_file_is_refused(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    closed: list[int] = []
    real = os.close

    def close(fd: int) -> None:
        closed.append(fd)
        real(fd)

    monkeypatch.setattr(safe_write.os, "close", close)
    with pytest.raises(UnsafeFileError):
        safe_write.open_read(tmp_path)
    assert len(closed) == 1
