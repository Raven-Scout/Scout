"""Shared builders for the ``scoutctl try`` tests."""

from __future__ import annotations

import os
import subprocess
import sys
import time
from collections.abc import Callable
from pathlib import Path

ME = "alex@example.com"


def git(repo: Path, *args: str, who: str = ME) -> str:
    env = {**os.environ}
    for role in ("AUTHOR", "COMMITTER"):
        env |= {f"GIT_{role}_NAME": "Someone", f"GIT_{role}_EMAIL": who}
    return subprocess.run(["git", "-C", str(repo), *args], env=env, capture_output=True, text=True, check=True).stdout


def own_repo(path: Path, *, who: str = ME) -> Path:
    """A repo configured for :data:`ME` with one commit, authored by ``who``."""
    path.mkdir(parents=True)
    git(path, "init", "-q", "-b", "main")
    git(path, "config", "user.email", ME)
    git(path, "config", "user.name", "Alex")
    git(path, "commit", "-q", "--allow-empty", "-m", "start", who=who)
    return path


def count_calls(run: Callable[[], object]) -> int:
    """How many functions ``run`` calls: its work, the same on a busy machine as on an idle one."""
    calls = 0

    def count(frame: object, event: str, arg: object) -> None:
        nonlocal calls
        calls += event in ("call", "c_call")

    before = sys.getprofile()
    sys.setprofile(count)
    try:
        run()
    finally:
        sys.setprofile(before)
    return calls


def assert_linear(run: Callable[[str], object], small: str, big: str) -> None:
    """``run`` on ``big``, four times the size of ``small``, costs about four times as much, not sixteen.

    For work inside one regex match, which no call count shows. CPU time of this thread, best of several, so other
    programs on the machine don't count.
    """

    def cost(text: str) -> float:
        best = float("inf")
        for _ in range(7):
            started = time.thread_time()
            for _ in range(5):
                run(text)
            best = min(best, time.thread_time() - started)
        return best

    assert len(big) >= 3.9 * len(small)
    ratio = cost(big) / max(cost(small), 1e-5)
    assert ratio < 11, f"four times the text cost {ratio:.0f} times as much"
