"""Shared builders for the ``scoutctl try`` tests."""

from __future__ import annotations

import os
import subprocess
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
