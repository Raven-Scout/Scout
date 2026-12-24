"""How much of a ``scoutctl mcp serve --accounts`` server one account may use, so no account can crowd out another.

Three limits, set for every account by a ``limits`` block at the top of the accounts file and for one account by its
own, which names only what differs (:func:`parse_limits`):

- ``requests_per_minute``: every request that comes with one of the account's tokens or people.
- ``calls_at_once``: how many of its reads run at the same time. The rest wait their turn, so an account that asks for
  ten searches at once never holds every worker.
- ``proposals_per_hour``: each one writes a commit and pushes it.

They count per account, whoever in it asks: two people or five tokens share one allowance. Counts live in the server's
memory (:class:`Meter`, :class:`Slots`), so a restart starts them again. A server with one vault has no limits.
"""

from __future__ import annotations

import threading
import time
from collections.abc import Callable
from dataclasses import dataclass, fields, replace
from typing import Any

MINUTE = 60.0
HOUR = 3600.0
MAX_RATE = 100_000


@dataclass(frozen=True)
class Limits:
    """One account's allowance. The defaults leave room for a busy chat and hold back a client stuck in a loop."""

    requests_per_minute: int = 120
    calls_at_once: int = 2
    proposals_per_hour: int = 60

    def __str__(self) -> str:
        return (
            f"{self.requests_per_minute} requests a minute, {self.calls_at_once} at once, "
            f"{self.proposals_per_hour} proposals an hour"
        )


class LimitsError(ValueError):
    """A ``limits`` block that can't be served."""


def parse_limits(raw: Any, base: Limits, where: str, *, workers: int) -> Limits:
    """``base`` with what the ``limits`` block ``raw`` sets. ``LimitsError`` on an unknown name or anything but a whole
    number from 1: there is no "no limit", since one account without one can use up the server. ``workers`` is how
    many calls the whole server runs at once, so the most ``calls_at_once`` can mean."""
    if not isinstance(raw, dict):
        raise LimitsError(f"{where}: limits must be a mapping")
    names = [f.name for f in fields(Limits)]
    unknown = sorted(str(k) for k in set(raw) - set(names))
    if unknown:
        raise LimitsError(f"{where}: limits: unknown {', '.join(unknown)} (it takes {', '.join(names)})")
    for name, value in raw.items():
        most = workers if name == "calls_at_once" else MAX_RATE
        if not isinstance(value, int) or isinstance(value, bool) or not 1 <= value <= most:
            raise LimitsError(f"{where}: limits: {name} must be a whole number from 1 to {most}")
    return replace(base, **raw)


@dataclass
class _Bucket:
    left: float
    size: int
    at: float


class Meter:
    """Counts what each account has used. Each ``(account, what)`` has a bucket of ``size`` that refills evenly over
    ``per`` seconds: an account may use its whole allowance in one burst, then goes on at the rate it refills."""

    def __init__(self, ticks: Callable[[], float] = time.monotonic) -> None:
        self.ticks = ticks
        self._lock = threading.Lock()
        self._buckets: dict[tuple[str, str], _Bucket] = {}

    def take(self, account: str, what: str, size: int, per: float) -> float:
        """Take one: 0.0 when there was one to take, else how many seconds until there is (and nothing is taken)."""
        with self._lock:
            now = self.ticks()
            b = self._buckets.get((account, what))
            if b is None:
                b = self._buckets[(account, what)] = _Bucket(float(size), size, now)
            if b.size != size:  # the accounts file changed: what was used stays used
                b.left, b.size = max(0.0, b.left + size - b.size), size
            b.left = min(float(size), b.left + (now - b.at) * size / per)
            b.at = now
            if b.left >= 1.0:
                b.left -= 1.0
                return 0.0
            return (1.0 - b.left) * per / size


class Slots:
    """How many reads each account has running. A slot is held until the read ends, not until its client gives up."""

    def __init__(self) -> None:
        self._changed = threading.Condition()
        self._held: dict[str, int] = {}

    def acquire(self, account: str, most: int, timeout: float) -> bool:
        """Wait up to ``timeout`` seconds for one of ``account``'s ``most`` slots. Other accounts never make it wait."""
        with self._changed:
            if not self._changed.wait_for(lambda: self._held.get(account, 0) < most, timeout=max(0.0, timeout)):
                return False
            self._held[account] = self._held.get(account, 0) + 1
            return True

    def release(self, account: str) -> None:
        with self._changed:
            left = self._held.get(account, 0) - 1
            if left > 0:
                self._held[account] = left
            else:
                self._held.pop(account, None)
            self._changed.notify_all()

    def held(self, account: str) -> int:
        with self._changed:
            return self._held.get(account, 0)


def wait_words(seconds: float) -> str:
    """``seconds`` as an answer says it: rounded up, so asking again then works."""
    if seconds > 90:
        return f"{int(seconds // 60) + 1} minutes"
    whole = int(seconds) + 1
    return "1 second" if whole == 1 else f"{whole} seconds"


__all__ = [
    "HOUR",
    "MAX_RATE",
    "MINUTE",
    "Limits",
    "LimitsError",
    "Meter",
    "Slots",
    "parse_limits",
    "wait_words",
]
