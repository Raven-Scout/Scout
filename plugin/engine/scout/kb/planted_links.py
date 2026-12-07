"""Whether a command plants a link into the KB: a link to a note, or to a KB folder or one above it, that a later
read follows where the gate can't see it (the shell pre-filter never looks inside links, so `cat docs/kblink/a.md`
never reaches the gate). The KB read gate denies the planting instead (scout.kb.live_run, scout.kb.other_reads):

- a link (`ln`, `ln -s`, `link`, `cp -l`/`-s`) whose target is in or above a KB folder, wherever it lands;
- a copy or a link of a folder (`cp -R`, `rsync -r`, `ditto`, `ln -s DIR`) that holds such a link;
- an archive extracted (`tar -x`, `unzip`) with such a link among its members.

What the gate can't look through (a tree past :data:`MAX_ENTRIES`, an archive it can't read, one from stdin) makes
the folder it lands in unknown for the rest of the command (a read below it there is denied).
"""

from __future__ import annotations

import os
import stat
from pathlib import Path

MAX_ENTRIES = 5000


def reaches_kb(path: Path, vault: Path) -> bool:
    """Whether ``path``, its links followed, is in a KB folder, or is the vault or a folder above it, or a vault
    folder holding a KB folder (``action-items`` holds ``context/``)."""
    from scout.kb.raw_read import KB_DIRS, is_kb_path

    try:
        real, home = path.resolve(), vault.resolve()
    except (OSError, RuntimeError):
        return True  # a link loop or a path it can't follow: may be anything
    if home.is_relative_to(real):
        return True
    if not real.is_relative_to(home):
        return False
    rel = real.relative_to(home).as_posix()
    return is_kb_path(rel) or any(d.startswith(rel + "/") for d in KB_DIRS)


def tree_reaches_kb(root: Path, vault: Path, cap: int | None = None) -> bool | None:
    """Whether a file or folder a command copies or links whole is, or holds, a symbolic link into or above a KB
    folder. None when it can't tell (more than ``cap`` entries, :data:`MAX_ENTRIES` by default; a folder it can't
    list)."""
    cap = MAX_ENTRIES if cap is None else cap
    try:
        if root.is_symlink():
            return reaches_kb(root, vault)
        if not root.is_dir():
            return False
    except OSError:
        return None
    seen = 0
    try:
        for folder, dirs, files in os.walk(root, followlinks=False):
            for name in (*dirs, *files):
                seen += 1
                if seen > cap:
                    return None
                entry = Path(folder) / name
                if entry.is_symlink() and reaches_kb(entry, vault):
                    return True
    except OSError:
        return None
    return False


def archive_reaches_kb(archive: Path, dest: Path, vault: Path, cap: int | None = None) -> bool | None:
    """Whether an archive extracted into ``dest`` holds a link (symbolic or hard) whose target, read from where the
    member lands, is in or above a KB folder. None when it can't tell (it can't read the archive, or it has more
    than ``cap`` members, :data:`MAX_ENTRIES` by default)."""
    import tarfile
    import zipfile

    cap = MAX_ENTRIES if cap is None else cap

    try:
        if zipfile.is_zipfile(archive):
            with zipfile.ZipFile(archive) as z:
                infos = z.infolist()
                if len(infos) > cap:
                    return None
                for info in infos:
                    if stat.S_ISLNK(info.external_attr >> 16):
                        target = z.read(info).decode("utf-8", "surrogateescape")
                        if _lands_in_kb(dest, info.filename, target, vault, symbolic=True):
                            return True
            return False
        with tarfile.open(archive) as t:
            for count, member in enumerate(t, 1):
                if count > cap:
                    return None
                if member.issym() or member.islnk():
                    if _lands_in_kb(dest, member.name, member.linkname, vault, symbolic=member.issym()):
                        return True
        return False
    except (OSError, tarfile.TarError, zipfile.BadZipFile, EOFError, ValueError):
        return None


def _lands_in_kb(dest: Path, member: str, target: str, vault: Path, *, symbolic: bool) -> bool:
    # A symbolic link's target is from the member's folder; a hard link's from the archive's root.
    base = dest / os.path.dirname(member) if symbolic else dest
    where = Path(target) if os.path.isabs(target) else base / target
    return reaches_kb(where, vault)
