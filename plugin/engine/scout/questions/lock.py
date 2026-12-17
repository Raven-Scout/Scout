"""One lock for the answers inbox and the question state: ``<vault>/.scout-state/questions.lock``.

The lock file stays empty. Only named files under ``.scout-state/`` are ignored (``questions.json`` beside it is
tracked on purpose), so the vault's ``.gitignore`` names the lock (``templates/.gitignore.tmpl``; an upgrade
appends the line to an existing vault) and no commit picks it up.
"""

from __future__ import annotations

import contextlib
import fcntl
import time
from collections.abc import Iterator
from pathlib import Path

from scout.errors import QuestionError
from scout.safe_write import open_lock

LOCK_TIMEOUT_S = 10.0
_POLL_S = 0.02


@contextlib.contextmanager
def questions_lock(vault: Path) -> Iterator[None]:
    """Hold the exclusive questions lock; wait up to ``LOCK_TIMEOUT_S`` seconds, then raise ``QuestionError``."""
    state = vault / ".scout-state"
    state.mkdir(parents=True, exist_ok=True)
    handle = open_lock(state / "questions.lock")
    try:
        deadline = time.monotonic() + LOCK_TIMEOUT_S
        while True:
            try:
                fcntl.flock(handle.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
                break
            except OSError:
                if time.monotonic() >= deadline:
                    raise QuestionError(
                        f"another questions write holds {state / 'questions.lock'}; gave up after {LOCK_TIMEOUT_S:.0f}s"
                    ) from None
                time.sleep(_POLL_S)
        try:
            yield
        finally:
            fcntl.flock(handle.fileno(), fcntl.LOCK_UN)
    finally:
        handle.close()
