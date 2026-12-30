"""Build the demo vault: a small, tidy vault of invented data for demos, screenshots and recordings.

``docs/demo/build-demo-vault.sh`` is the way to run it; ``tests/unit/test_demo_vault_reads.py``
builds the same vault and has the engine read it. It is the eval fixture (:func:`.build.build_vault`,
the shared stand-ins Alex, Priya and Sam) with ``docs/demo/vault/`` on top, minus what the evals put
in to trip a run up: a large generated index whose links go nowhere, and a meeting series nobody holds any more.

Absolute paths the install wrote are rewritten to ``/Users/alex``, so they can't show the builder's
home folder in a screenshot. That also makes the vault one to look at, not to run.
"""

from __future__ import annotations

import sys
from datetime import date
from pathlib import Path

from .build import _git, _git_env, _overlay, build_vault

REPO_ROOT = Path(__file__).resolve().parents[5]
DEMO_OVERLAY = REPO_ROOT / "docs" / "demo" / "vault"
DEMO_HOME = "/Users/alex"
# Eval bait, not something a person's vault holds (see the module docstring).
EVAL_ONLY = ("knowledge-base.md", "knowledge-base/work/meetings/widgets-launch-standup/widgets-launch-standup.md")


def build_demo_vault(dest: Path, *, today: date, home: Path | None = None) -> Path:
    """Build the demo vault in ``dest`` (empty or missing) as of ``today``; returns ``dest``."""
    build_vault(dest, today=today)
    for rel in EVAL_ONLY:
        (dest / rel).unlink()
    (dest / EVAL_ONLY[1]).parent.rmdir()
    _overlay(DEMO_OVERLAY, dest, today)
    # The vault and the checkout first: either may sit under the home folder.
    _rewrite_paths(
        dest,
        [
            (str(dest), f"{DEMO_HOME}/Scout"),
            (str(REPO_ROOT), f"{DEMO_HOME}/scout-engine"),
            (str(home or Path.home()).rstrip("/"), DEMO_HOME),
        ],
    )
    env = _git_env(today)
    _git(dest, env, "add", "-A")
    _git(dest, env, "commit", "-q", "--amend", "-m", "demo vault (invented data)")
    return dest


def _rewrite_paths(dest: Path, swaps: list[tuple[str, str]]) -> None:
    for path in dest.rglob("*"):
        if not path.is_file() or ".git" in path.relative_to(dest).parts:
            continue
        try:
            text = path.read_text(encoding="utf-8")
        except (UnicodeDecodeError, OSError):
            continue
        new = text
        for old, repl in swaps:
            new = new.replace(old, repl)
        if new != text:
            path.write_text(new, encoding="utf-8")


if __name__ == "__main__":
    print(build_demo_vault(Path(sys.argv[1]), today=date.today()))
