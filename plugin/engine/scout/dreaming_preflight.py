"""The dreaming runner's preflight: run the vault's ``scripts/dreaming-preflight.sh`` before the session.

The run gate can't judge a script that big inside a hook, so ``run-dreaming.sh`` runs it first, outside the gate
(review of #840, Jordan), through ``scoutctl session dreaming-preflight``, and the session reads
``.scout-cache/dreaming-preflight.out`` instead of running it. Since a run can write the vault, the runner trusts
only the owner's copy:

- it runs the script only when the vault's git has it unchanged (:func:`scout.kb.script_files.vault_class` says
  TRACKED), its blob is in the owner's baseline (:mod:`scout.kb.script_baseline`, written by the owner's
  ``bootstrap upgrade``), the upgrade kept a verdict for it (:mod:`scout.kb.script_verdicts`), and every file that
  verdict's walk read (the helpers it runs or sources) is the same: tracked, unchanged, and in the baseline.
  Otherwise the out file says it was skipped;
- it runs the bytes it checked (``bash -c <bytes> scripts/dreaming-preflight.sh``, so ``$0`` is its path), never
  the file again by its name;
- the runner calls it after the integrity snapshot, and under the run's write sandbox when there is one
  (``SCOUT_SANDBOX_PROFILE``);
- it starts in its own process group, and the whole group is killed (SIGKILL) on a timeout and again when the
  script exits, so neither an ignored signal nor a background child outlives it;
- every step in ``.scout-cache`` goes through a descriptor of that folder opened without following a link, so
  nothing the run plants there (a link, a file in its place, a folder swapped in after the check) redirects a
  write; a planted out file is removed, and a folder in its place is left for the session to treat as missing.

Nothing here raises to the runner: every outcome is an exit status and a line on stderr.
"""

from __future__ import annotations

import hashlib
import os
import secrets
import signal
import stat
import subprocess
import time
from collections.abc import Mapping
from pathlib import Path

SCRIPT_REL = "scripts/dreaming-preflight.sh"
CACHE_REL = ".scout-cache"
OUT_NAME = "dreaming-preflight.out"
DEFAULT_TIMEOUT_S = 300.0
SANDBOX_EXEC = "/usr/bin/sandbox-exec"
_MAX_BYTES = 1 << 20  # what one `bash -c` argument may hold, with room to spare

# Exit statuses (the runner logs them; none stops the run).
RAN_OK = 0
RAN_FAILED = 1  # the script ran and exited non-zero, or timed out
SKIPPED = 2  # not the owner's version, or no preflight: the out file says so (or is removed)
REFUSED = 3  # .scout-cache or the out file isn't what it should be: nothing written

_NO_PREFLIGHT = "no preflight"


def _blobs(data: bytes) -> set[str]:
    header = b"blob %d\0" % len(data)
    return {hashlib.sha1(header + data).hexdigest(), hashlib.sha256(header + data).hexdigest()}  # noqa: S324


def _owners_file(vault: Path, rel: str, env: Mapping[str, str], baseline: frozenset[str]) -> tuple[str | None, bytes]:
    """(None, its bytes) when the vault file ``rel`` is the owner's: a regular file, tracked unchanged and not a
    run's, its blob in the baseline; else (why not, b"")."""
    from scout.kb import script_files

    path = vault / rel
    try:
        st = path.lstat()
    except OSError:
        return _NO_PREFLIGHT if rel == SCRIPT_REL else f"{rel} is missing", b""
    if not stat.S_ISREG(st.st_mode) or st.st_size > _MAX_BYTES:
        return f"{rel} is not a regular file", b""
    try:
        fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW)
        with os.fdopen(fd, "rb") as fh:
            data = fh.read(_MAX_BYTES + 1)
    except OSError:
        return f"{rel} is unreadable", b""
    try:
        why = script_files.vault_class(path.resolve(), data, vault, env)
    except Exception:  # noqa: BLE001 - any failure means not the owner's version
        return f"{rel}: its git state couldn't be read", b""
    if why != script_files.TRACKED:
        return (why if rel == SCRIPT_REL else f"{rel} {why}"), b""
    if not _blobs(data) & baseline:
        return ("not in the owner's baseline" if rel == SCRIPT_REL else f"{rel} not in the owner's baseline"), b""
    return None, data


def owners_version(vault: Path, env: Mapping[str, str]) -> tuple[str | None, bytes]:
    """(None, the preflight's bytes) when ``scripts/dreaming-preflight.sh`` and every file its kept verdict read
    are the owner's; else (why not, b"")."""
    from scout.kb import script_baseline, script_files, script_verdicts

    if not (vault / SCRIPT_REL).is_symlink() and not (vault / SCRIPT_REL).exists():
        return _NO_PREFLIGHT, b""
    base = script_baseline.read(vault)
    if base is None:
        return "no owner baseline recorded", b""
    # The runner calls this before the run starts, so HEAD now is the run's start: no commit is this run's yet,
    # and the ledger, lane subjects and owner's baseline judge the rest as the gate does.
    head = script_files._git(vault, ["rev-parse", "--verify", "-q", "HEAD^{commit}"], env)
    start = {**env, "SCOUT_RUN_START_HEAD": head.strip() if head else ""}
    why, data = _owners_file(vault, SCRIPT_REL, start, base.blobs)
    if why is not None:
        return why, b""
    if b"\0" in data:
        return "not text", b""
    # The helpers it runs or sources (review of #840, round 9): what the upgrade's walk of it read, each still the
    # owner's. No kept verdict, no run: the runner can't tell what else it would run.
    entry = script_verdicts.lookup(vault, SCRIPT_REL)
    if entry is None:
        return "no kept verdict for it from the owner's last upgrade", b""
    for rel, blob in entry.deps:
        if rel == SCRIPT_REL:
            if blob not in _blobs(data):
                return "changed since the owner's last upgrade", b""
            continue
        why, dep = _owners_file(vault, rel, start, base.blobs)
        if why is not None:
            return why, b""
        if blob not in _blobs(dep):
            return f"{rel} changed since the owner's last upgrade", b""
    return None, data


def command(env: Mapping[str, str], data: bytes) -> list[bytes]:
    """The preflight's argv: the checked bytes as ``bash -c``'s program with its path as ``$0``, under the run's
    write sandbox when the runner has a profile for it."""
    argv = [b"/bin/bash", b"-c", data, SCRIPT_REL.encode()]
    profile = env.get("SCOUT_SANDBOX_PROFILE", "")
    if profile and os.access(SANDBOX_EXEC, os.X_OK):
        return [SANDBOX_EXEC.encode(), b"-p", profile.encode(), *argv]
    return argv


def _kill_group(pgid: int) -> None:
    try:
        os.killpg(pgid, signal.SIGKILL)
    except (ProcessLookupError, PermissionError):
        pass


def _run(vault: Path, fh: int, env: Mapping[str, str], data: bytes, timeout: float) -> tuple[int | None, bool]:
    """Run the checked bytes with their output on ``fh``; (exit status or None, whether it timed out)."""
    try:
        proc = subprocess.Popen(  # noqa: S603 - argv built here; the program is the owner's checked bytes
            command(env, data),
            cwd=vault,
            env=dict(env),
            stdin=subprocess.DEVNULL,
            stdout=fh,
            stderr=subprocess.STDOUT,
            start_new_session=True,  # its own process group, killed whole below
        )
    except OSError:
        return None, False
    timed_out = False
    try:
        proc.wait(timeout=timeout)
    except subprocess.TimeoutExpired:
        timed_out = True
    finally:
        _kill_group(proc.pid)  # on a timeout, and anything it left in the background
        proc.wait()
    return proc.returncode, timed_out


_DIR_FLAGS = os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW


def _open_cache(vault: Path) -> int | None:
    """A descriptor of ``.scout-cache`` (made if missing), opened without following a link; None when the vault or
    it is a link or not a folder."""
    try:
        vfd = os.open(vault, _DIR_FLAGS)
    except OSError:
        return None
    try:
        try:
            os.mkdir(CACHE_REL, 0o700, dir_fd=vfd)
        except FileExistsError:
            pass
        return os.open(CACHE_REL, _DIR_FLAGS, dir_fd=vfd)
    except OSError:
        return None
    finally:
        os.close(vfd)


def _out_kind(cfd: int) -> str:
    """``absent``, ``file`` (a regular file), ``folder``, or ``other`` (a link, fifo, device …)."""
    try:
        st = os.stat(OUT_NAME, dir_fd=cfd, follow_symlinks=False)
    except FileNotFoundError:
        return "absent"
    except OSError:
        return "other"
    if stat.S_ISREG(st.st_mode):
        return "file"
    return "folder" if stat.S_ISDIR(st.st_mode) else "other"


def _clear_planted(cfd: int) -> str:
    """Remove a planted out name (a link, fifo …: never followed) so no stale content stands; a folder stays, and
    the session treats it as missing. The refusal's line for the log."""
    kind = _out_kind(cfd)
    if kind == "folder":
        return f"{CACHE_REL}/{OUT_NAME} is a folder: nothing run or written"
    try:
        os.unlink(OUT_NAME, dir_fd=cfd)
    except OSError:
        return f"{CACHE_REL}/{OUT_NAME} is a link or not a regular file, and couldn't be removed"
    return f"{CACHE_REL}/{OUT_NAME} was a link or not a regular file: removed, nothing run"


def run(vault: Path, env: Mapping[str, str], timeout: float = DEFAULT_TIMEOUT_S) -> tuple[int, str]:
    """Run the preflight if it's the owner's version and write the out file; (exit status, a line for the log)."""
    cfd = _open_cache(vault)
    if cfd is None:
        return REFUSED, f"{CACHE_REL} is a link or not a folder: nothing run or written"
    try:
        return _run_in(cfd, vault, env, timeout)
    finally:
        os.close(cfd)


def _run_in(cfd: int, vault: Path, env: Mapping[str, str], timeout: float) -> tuple[int, str]:
    if _out_kind(cfd) not in ("absent", "file"):
        return REFUSED, _clear_planted(cfd)
    why, data = owners_version(vault, env)
    if why == _NO_PREFLIGHT:
        try:
            os.unlink(OUT_NAME, dir_fd=cfd)  # a stale file would read as this run's
        except FileNotFoundError:
            pass
        except OSError:
            return REFUSED, f"couldn't remove a stale {CACHE_REL}/{OUT_NAME}"
        return SKIPPED, "no scripts/dreaming-preflight.sh"
    tmp = f".dreaming-preflight.{secrets.token_hex(8)}.tmp"
    try:
        fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o600, dir_fd=cfd)
    except OSError:
        return REFUSED, f"couldn't create a temp file in {CACHE_REL}"
    started = time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())
    status, line = SKIPPED, ""
    try:
        with os.fdopen(fd, "wb", buffering=0) as fh:
            fh.write(f"# dreaming preflight, run by the runner at {started}\n".encode())
            if why is not None:
                fh.write(f"# skipped: not the owner's version ({why})\n".encode())
                status, line = SKIPPED, f"skipped: not the owner's version ({why})"
            else:
                code, timed_out = _run(vault, fh.fileno(), env, data, timeout)
                if code is None:
                    fh.write(b"# exit status: couldn't start\n")
                    status, line = RAN_FAILED, "couldn't start"
                elif timed_out:
                    fh.write(f"\n# timed out after {timeout:g}s: killed\n# exit status: {code}\n".encode())
                    status, line = RAN_FAILED, f"timed out after {timeout:g}s"
                else:
                    fh.write(f"\n# exit status: {code}\n".encode())
                    status, line = (RAN_OK if code == 0 else RAN_FAILED), f"exit {code}"
        if _out_kind(cfd) not in ("absent", "file"):  # planted while it ran
            os.unlink(tmp, dir_fd=cfd)
            return REFUSED, _clear_planted(cfd)
        os.replace(tmp, OUT_NAME, src_dir_fd=cfd, dst_dir_fd=cfd)  # replaces the name, never what a link names
    except OSError as e:
        try:
            os.unlink(tmp, dir_fd=cfd)
        except OSError:
            pass
        return REFUSED, f"couldn't write {CACHE_REL}/{OUT_NAME}: {e.strerror}"
    return status, line
