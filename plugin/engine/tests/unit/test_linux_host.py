"""scout.linux_host: is cron running, and is a folder on a Windows drive (WSL)."""

from __future__ import annotations

from pathlib import Path

import pytest

from scout import linux_host

WSL2 = "6.6.87.2-microsoft-standard-WSL2"
MOUNTS = r"""
23 28 0:21 / /proc rw,nosuid - proc proc rw
28 1 8:32 / / rw,relatime - ext4 /dev/sdc rw
61 28 0:54 / /mnt/c rw,noatime - 9p C:\134 rw,aname=drvfs;path=C:\;uid=1000
62 28 0:55 / /mnt/my\040disk rw,noatime - virtiofs drvfsaD rw
63 61 8:48 / /mnt/c/linux rw,relatime - ext4 /dev/sdd rw
""".lstrip()


def _proc(tmp_path: Path, *, release: str = WSL2, names: tuple[str, ...] = ("systemd", "cron")) -> Path:
    proc = tmp_path / "proc"
    for folder in ("sys/kernel", "self", "irq"):
        (proc / folder).mkdir(parents=True)
    (proc / "sys/kernel/osrelease").write_text(release + "\n", encoding="utf-8")
    (proc / "self/mountinfo").write_text(MOUNTS, encoding="utf-8")
    for pid, name in enumerate(names, 1):
        (proc / str(pid)).mkdir()
        (proc / str(pid) / "comm").write_text(name + "\n", encoding="utf-8")
    return proc


@pytest.mark.parametrize(
    ("release", "wsl"), [(WSL2, True), ("4.4.0-26100-Microsoft", True), ("6.8.0-90-generic", False)]
)
def test_wsl_is_told_by_the_kernel(tmp_path, release, wsl):
    assert linux_host.in_wsl(_proc(tmp_path, release=release)) is wsl


@pytest.mark.parametrize(
    ("path", "windows"),
    [
        ("/mnt/c/Users/alex/Scout", True),
        ("/mnt/c", True),
        ("/mnt/my disk/Scout", True),
        ("/mnt/c/linux/Scout", False),  # a Linux disk mounted inside it
        ("/mnt/cc/Scout", False),
        ("/home/alex/Scout", False),
    ],
)
def test_a_windows_drive_is_told_by_its_mount(tmp_path, path, windows):
    assert linux_host.on_windows_drive(Path(path), _proc(tmp_path)) is windows


def test_the_same_mount_outside_wsl_is_no_windows_drive(tmp_path):
    proc = _proc(tmp_path, release="6.8.0-90-generic")
    assert linux_host.on_windows_drive(Path("/mnt/c/Scout"), proc) is False


@pytest.mark.parametrize(("name", "running"), [("cron", True), ("crond", True), ("crontab", False)])
def test_cron_is_found_by_its_process(tmp_path, name, running):
    assert linux_host.cron_running(_proc(tmp_path, names=("init", name)), ()) is running


def test_systemd_cron_counts_though_it_has_no_process(tmp_path):
    generator = tmp_path / "systemd-crontab-generator"
    proc = _proc(tmp_path, names=("systemd",))
    assert linux_host.cron_running(proc, (generator,)) is False
    generator.touch()
    assert linux_host.cron_running(proc, (generator,)) is True


def test_a_hidden_process_list_says_nothing(tmp_path):
    assert linux_host.cron_running(_proc(tmp_path, names=()), ()) is None
