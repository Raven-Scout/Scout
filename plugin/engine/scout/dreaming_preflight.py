"""The dreaming runner's preflight: run the vault's ``scripts/dreaming-preflight.sh`` before the session.

The run gate can't judge a script that big inside a hook, so ``run-dreaming.sh`` runs it first, outside the gate
(review of #840, Jordan), through ``scoutctl session dreaming-preflight``, and the session reads
``.scout-cache/dreaming-preflight.out`` instead of running it. Since a run can write the vault, the runner trusts
only the owner's copy:

- it runs the script only when the vault's git has it unchanged (:func:`scout.kb.script_files.vault_class` says
  TRACKED) **and** its blob is in the owner's baseline (:mod:`scout.kb.script_baseline`, written by the owner's
  ``bootstrap upgrade``); otherwise the out file says it was skipped;
- the runner calls it after the integrity snapshot, and under the run's write sandbox when there is one
  (``SCOUT_SANDBOX_PROFILE``);
- it starts in its own process group, and the whole group is killed (SIGKILL) on a timeout and again when the
  script exits, so neither an ignored signal nor a background child outlives it;
- it writes nothing when ``.scout-cache`` or the out file is a symlink or the wrong kind of file, and its temp
  file is created exclusively in the checked folder.

Nothing here raises to the runner: every outcome is an exit status and a line on stderr.
"""

from __future__ import annotations

import hashlib
import os
import signal
import stat
import subprocess
import tempfile
import time
from collections.abc import Mapping
from pathlib import Path

SCRIPT_REL = "scripts/dreaming-preflight.sh"
CACHE_REL = ".scout-cache"
OUT_NAME = "dreaming-preflight.out"
DEFAULT_TIMEOUT_S = 300.0
SANDBOX_EXEC = "/usr/bin/sandbox-exec"

# Exit statuses (the runner logs them; none stops the run).
RAN_OK = 0
RAN_FAILED = 1  # the script ran and exited non-zero, or timed out
SKIPPED = 2  # not the owner's version, or no preflight: the out file says so (or is removed)
REFUSED = 3  # .scout-cache or the out file isn't what it should be: nothing written


def owners_version(vault: Path, env: Mapping[str, str]) -> str | None:
    """None when ``scripts/dreaming-preflight.sh`` is the owner's version; else why not."""
    from scout.kb import script_baseline, script_files

    path = vault / SCRIPT_REL
    try:
        st = path.lstat()
    except OSError:
        return "no preflight"
    if not stat.S_ISREG(st.st_mode):
        return "not a regular file"
    try:
        fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW)
        with os.fdopen(fd, "rb") as fh:
            data = fh.read()
    except OSError:
        return "unreadable"
    # The runner calls this before the run starts, so HEAD now is the run's start: no commit is this run's yet,
    # and the ledger, lane subjects and owner's baseline judge the rest as the gate does.
    head = script_files._git(vault, ["rev-parse", "--verify", "-q", "HEAD^{commit}"], env)
    start = {**env, "SCOUT_RUN_START_HEAD": head.strip() if head else ""}
    try:
        why = script_files.vault_class(path.resolve(), data, vault, start)
    except Exception:  # noqa: BLE001 - any failure means not the owner's version
        return "its git state couldn't be read"
    if why != script_files.TRACKED:
        return why
    base = script_baseline.read(vault)
    if base is None:
        return "no owner baseline recorded"
    header = b"blob %d\0" % len(data)
    blobs = {hashlib.sha1(header + data).hexdigest(), hashlib.sha256(header + data).hexdigest()}  # noqa: S324
    if not blobs & base.blobs:
        return "not in the owner's baseline"
    return None


def _cache_dir(vault: Path) -> Path | None:
    """``.scout-cache``, made if missing; None when it (or the vault) is a symlink or not a folder."""
    cache = vault / CACHE_REL
    try:
        if vault.is_symlink() or not vault.is_dir():
            return None
        try:
            st = cache.lstat()
        except FileNotFoundError:
            cache.mkdir(mode=0o700)
            st = cache.lstat()
    except OSError:
        return None
    return cache if stat.S_ISDIR(st.st_mode) else None


def _out_ok(out: Path) -> bool:
    """The out file is absent or a regular file (never a symlink, folder, fifo …)."""
    try:
        return stat.S_ISREG(out.lstat().st_mode)
    except FileNotFoundError:
        return True
    except OSError:
        return False


def command(env: Mapping[str, str]) -> list[str]:
    """The preflight's argv: under the run's write sandbox when the runner has a profile for it."""
    argv = ["/bin/bash", SCRIPT_REL]
    profile = env.get("SCOUT_SANDBOX_PROFILE", "")
    if profile and os.access(SANDBOX_EXEC, os.X_OK):
        return [SANDBOX_EXEC, "-p", profile, *argv]
    return argv


def _kill_group(pgid: int) -> None:
    try:
        os.killpg(pgid, signal.SIGKILL)
    except (ProcessLookupError, PermissionError):
        pass


def _run(vault: Path, fh: int, env: Mapping[str, str], timeout: float) -> tuple[int | None, bool]:
    """Run the script with its output on ``fh``; (exit status or None, whether it timed out)."""
    try:
        proc = subprocess.Popen(  # noqa: S603 - argv built here, never from the vault
            command(env),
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


def run(vault: Path, env: Mapping[str, str], timeout: float = DEFAULT_TIMEOUT_S) -> tuple[int, str]:
    """Run the preflight if it's the owner's version and write the out file; (exit status, a line for the log)."""
    cache = _cache_dir(vault)
    if cache is None:
        return REFUSED, f"{CACHE_REL} is a symlink or not a folder: nothing run or written"
    out = cache / OUT_NAME
    if not _out_ok(out):
        return REFUSED, f"{CACHE_REL}/{OUT_NAME} is a symlink or not a regular file: nothing run or written"
    why = owners_version(vault, env)
    if why == "no preflight":
        try:
            out.unlink()  # a stale file would read as this run's
        except FileNotFoundError:
            pass
        except OSError:
            return REFUSED, f"couldn't remove a stale {CACHE_REL}/{OUT_NAME}"
        return SKIPPED, "no scripts/dreaming-preflight.sh"
    try:
        fd, tmp_name = tempfile.mkstemp(prefix=".dreaming-preflight.", suffix=".tmp", dir=cache)
    except OSError:
        return REFUSED, f"couldn't create a temp file in {CACHE_REL}"
    tmp = Path(tmp_name)
    started = time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())
    status, line = SKIPPED, ""
    try:
        with os.fdopen(fd, "wb", buffering=0) as fh:
            fh.write(f"# dreaming preflight, run by the runner at {started}\n".encode())
            if why is not None:
                fh.write(f"# skipped: not the owner's version ({why})\n".encode())
                status, line = SKIPPED, f"skipped: not the owner's version ({why})"
            else:
                code, timed_out = _run(vault, fh.fileno(), env, timeout)
                if code is None:
                    fh.write(b"# exit status: couldn't start\n")
                    status, line = RAN_FAILED, "couldn't start"
                elif timed_out:
                    fh.write(f"\n# timed out after {timeout:g}s: killed\n# exit status: {code}\n".encode())
                    status, line = RAN_FAILED, f"timed out after {timeout:g}s"
                else:
                    fh.write(f"\n# exit status: {code}\n".encode())
                    status, line = (RAN_OK if code == 0 else RAN_FAILED), f"exit {code}"
        if not _out_ok(out):  # planted while it ran
            tmp.unlink(missing_ok=True)
            return REFUSED, f"{CACHE_REL}/{OUT_NAME} became a symlink or not a regular file: nothing written"
        os.replace(tmp, out)  # replaces the name itself, never a file a link points at
    except OSError as e:
        tmp.unlink(missing_ok=True)
        return REFUSED, f"couldn't write {CACHE_REL}/{OUT_NAME}: {e.strerror}"
    return status, line
