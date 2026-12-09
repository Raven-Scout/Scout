"""Where one read's time goes: named phases and a few counts, for a server's log line.

A caller wraps the work in :func:`recording` and gets a :class:`Timings` back; code
underneath marks its steps with :func:`phase` and adds counts with :func:`note`. With
no recording open (every ``scoutctl`` command but ``mcp serve``), both do nothing, so
the reads cost the same as before.

What is kept is only names, durations and counts: never a path, a note's text or the
words searched for, so the line is safe in a log the owner might paste somewhere.
"""

from __future__ import annotations

import time
from collections.abc import Iterator
from contextlib import contextmanager
from contextvars import ContextVar
from dataclasses import dataclass, field

_current: ContextVar[Timings | None] = ContextVar("scout_kb_timings", default=None)


@dataclass
class Timings:
    """Seconds per phase (a phase met twice adds up) and counts, in the order first seen."""

    phases: dict[str, float] = field(default_factory=dict)
    counts: dict[str, int | str] = field(default_factory=dict)

    def summary(self) -> str:
        """``labels 812ms, grep 301ms; files=3204 grep=rg`` (phases under 1 ms left out)."""
        parts = [f"{name} {round(s * 1000)}ms" for name, s in self.phases.items() if s >= 0.001]
        facts = [f"{k}={v}" for k, v in self.counts.items()]
        return "; ".join(p for p in (", ".join(parts), " ".join(facts)) if p)


@contextmanager
def recording() -> Iterator[Timings]:
    """Collect the phases and counts of everything run inside the block (this thread or task only)."""
    timings = Timings()
    token = _current.set(timings)
    try:
        yield timings
    finally:
        _current.reset(token)


def active() -> bool:
    """Whether a recording is open here (so a caller can skip work only a timing line needs)."""
    return _current.get() is not None


@contextmanager
def phase(name: str) -> Iterator[None]:
    timings = _current.get()
    if timings is None:
        yield
        return
    start = time.perf_counter()
    try:
        yield
    finally:
        timings.phases[name] = timings.phases.get(name, 0.0) + time.perf_counter() - start


def note(**counts: int | str) -> None:
    """Record counts (``files=3204``); a number met again adds up, a word is replaced."""
    timings = _current.get()
    if timings is None:
        return
    for key, value in counts.items():
        old = timings.counts.get(key)
        if isinstance(value, int) and isinstance(old, int):
            timings.counts[key] = old + value
        else:
            timings.counts[key] = value
