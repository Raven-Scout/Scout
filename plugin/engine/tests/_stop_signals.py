"""Keep one test's stop signal handlers from reaching the next test in the same process."""

from __future__ import annotations

import signal
from collections.abc import Iterator
from contextlib import contextmanager

STOP_SIGNALS = (signal.SIGHUP, signal.SIGINT, signal.SIGTERM)


@contextmanager
def restored() -> Iterator[None]:
    """Put the stop signals' handlers back as they were when the block was entered."""
    before = {sig: signal.getsignal(sig) for sig in STOP_SIGNALS}
    try:
        yield
    finally:
        for sig, handler in before.items():
            # None: a handler C code installed, which signal.signal can't put back.
            if handler is not None and signal.getsignal(sig) is not handler:
                signal.signal(sig, handler)
