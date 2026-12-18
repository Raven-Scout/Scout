"""Compress a run's real timeline into a short playback (design §Pacing)."""

from __future__ import annotations

import math
from collections.abc import Sequence

from scout.replay.events import ReplayEvent

HOLD_S = 3.0  # the end line stays up this long
MIN_GAP = 0.15  # a burst of events still reads one line at a time
MAX_GAP = 2.5  # a long think never eats the clip


def schedule(events: Sequence[ReplayEvent], seconds: float = 20.0) -> list[float]:
    """Playback time (seconds from the start) for each event: monotonic, the last at ``seconds - HOLD_S``."""
    if not events:
        return []
    weights = [0.0]
    for prev, cur in zip(events, events[1:], strict=False):
        gap = max(cur.t - prev.t, 0.0)
        weights.append(min(max(math.log1p(gap), MIN_GAP), MAX_GAP))
    total = sum(weights)
    budget = max(seconds - HOLD_S, 0.0)
    scale = budget / total if total > 0 else 0.0
    out, at = [], 0.0
    for w in weights:
        at += w * scale
        out.append(round(at, 3))
    return out
