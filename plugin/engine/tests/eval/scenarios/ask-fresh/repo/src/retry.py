"""Retry a call that may fail for a moment."""

import time

MAX_ATTEMPTS = 4


def with_retry(call, wait=0.2):
    """Run ``call`` until it works, at most ``MAX_ATTEMPTS`` times, waiting longer after each failure."""
    for attempt in range(1, MAX_ATTEMPTS + 1):
        try:
            return call()
        except OSError:
            if attempt == MAX_ATTEMPTS:
                raise
            time.sleep(wait * attempt)
