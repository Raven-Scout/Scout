"""What the Linux machine under Scout is like, where that decides whether scheduled runs start at all.

Two things a plain Linux check misses: the cron service may not be running (a ``crontab`` command doesn't mean its
service is up; in WSL, Windows' Linux environment, it often isn't), and a vault in WSL may sit on a Windows drive.
Each answer is None or False when it can't be told: a doctor warning must not be a guess.
"""

from __future__ import annotations

import os
from pathlib import Path

# cron's process, by the name Debian (cron) and cronie, dcron and busybox (crond) give it.
_CRON_NAMES = frozenset({"cron", "crond", "fcron"})
# systemd-cron has no process of its own: it turns crontabs into timers.
_SYSTEMD_CRON = tuple(
    Path(d) / "systemd/system-generators/systemd-crontab-generator" for d in ("/usr/lib", "/lib", "/etc")
)
# How WSL mounts a Windows drive: 9p or virtiofs in WSL 2, drvfs in WSL 1. Its Linux disk is ext4.
_WINDOWS_DRIVE_TYPES = frozenset({"9p", "drvfs", "virtiofs"})


def _read(path: Path) -> str | None:
    try:
        return path.read_text(encoding="utf-8", errors="replace")
    except OSError:
        return None


def in_wsl(proc: Path = Path("/proc")) -> bool:
    """Whether this Linux runs inside Windows (WSL 1 or 2): Microsoft's name is in the kernel's release."""
    return "microsoft" in (_read(proc / "sys/kernel/osrelease") or "").lower()


def cron_running(proc: Path = Path("/proc"), generators: tuple[Path, ...] = _SYSTEMD_CRON) -> bool | None:
    """Whether something here runs crontabs; None when the process list doesn't show other users' processes."""
    if _read(proc / "1/comm") is None:
        return None  # no /proc, or one that hides them (hidepid)
    try:
        pids = [name for name in os.listdir(proc) if name.isdigit()]
    except OSError:
        return None
    if any((_read(proc / pid / "comm") or "").strip() in _CRON_NAMES for pid in pids):
        return True
    return any(g.exists() for g in generators)


def on_windows_drive(path: Path, proc: Path = Path("/proc")) -> bool:
    """Whether ``path`` is on a Windows drive as WSL shows it (``/mnt/c``), judged by its mount, not its name."""
    if not in_wsl(proc):
        return False
    real = os.path.realpath(path)
    best, kind = "", ""
    for line in (_read(proc / "self/mountinfo") or "").splitlines():
        left, sep, right = line.partition(" - ")
        fields = left.split()
        if not sep or len(fields) < 5 or not right.split():
            continue
        point = fields[4].replace("\\040", " ")
        inside = real == point or real.startswith(point.rstrip("/") + "/")
        if inside and len(point) >= len(best):  # a later mount on the same folder covers the earlier one
            best, kind = point, right.split()[0]
    return kind in _WINDOWS_DRIVE_TYPES
