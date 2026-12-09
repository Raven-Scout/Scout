"""One short call to an agent CLI outside a run (its first start, a sign-in check), in a process group of its own.

The CLI may leave a child running after it exits (agy's local server, an updater) or hang on a sign-in. A child
that keeps stdout open would hold a pipe read to its EOF for as long as it lives, so the output goes to a file and
the call ends when the CLI itself exits. Then, and on a timeout, the whole group is killed: nothing the call
started outlives it (#904 review).
"""

from __future__ import annotations

import os
import signal
import subprocess
import tempfile
import time
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from pathlib import Path

POLL_S = 0.05
# The most of the CLI's output kept: its last part, where an error or a sign-in prompt is.
OUTPUT_TAIL = 64 * 1024


@dataclass(frozen=True)
class Result:
    returncode: int | None  # None: it didn't exit in time, and was killed
    output: str  # stdout and stderr together, the last OUTPUT_TAIL bytes


def _kill_group(proc: subprocess.Popen[bytes]) -> None:
    try:
        os.killpg(proc.pid, signal.SIGKILL)
    except (ProcessLookupError, PermissionError):
        pass  # the group is already gone
    if proc.poll() is None:  # pragma: no cover - only if killpg couldn't reach the leader
        proc.kill()
    proc.wait()


def run_group(argv: Sequence[str], *, env: Mapping[str, str], cwd: Path | str, timeout_s: float) -> Result:
    """``argv`` with stdin closed, in a new session, for at most ``timeout_s``; then its whole group is killed.
    :class:`OSError` when it can't start."""
    with tempfile.TemporaryFile() as out:
        proc = subprocess.Popen(
            list(argv),
            stdin=subprocess.DEVNULL,
            stdout=out,
            stderr=subprocess.STDOUT,
            env=dict(env),
            cwd=cwd,
            start_new_session=True,
        )
        deadline = time.monotonic() + timeout_s
        try:
            while (rc := proc.poll()) is None and time.monotonic() < deadline:
                time.sleep(POLL_S)
        finally:
            _kill_group(proc)
        out.seek(0, os.SEEK_END)
        size = out.tell()
        out.seek(max(0, size - OUTPUT_TAIL))
        text = out.read().decode("utf-8", errors="replace")
    return Result(returncode=rc, output=text)


__all__ = ["OUTPUT_TAIL", "Result", "run_group"]
