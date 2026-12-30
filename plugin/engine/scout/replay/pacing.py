"""Compress a run's real timeline into a short playback (design §Pacing)."""

from __future__ import annotations

import math
from collections.abc import Sequence

from scout.replay.events import ReplayEvent

HOLD_S = 3.0  # the SVG's end line stays up this long before the clip starts again
MIN_GAP = 0.15  # a burst of events still reads one line at a time
MAX_GAP = 2.5  # a long think never eats the clip


def schedule(events: Sequence[ReplayEvent], last: float) -> list[float]:
    """Playback time (seconds from the start) for each event: monotonic, the last one at ``last``."""
    if not events:
        return []
    weights = [0.0]
    for prev, cur in zip(events, events[1:], strict=False):
        gap = max(cur.t - prev.t, 0.0)
        weights.append(min(max(math.log1p(gap), MIN_GAP), MAX_GAP))
    total = sum(weights)
    scale = max(last, 0.0) / total if total > 0 else 0.0
    out, at = [], 0.0
    for w in weights:
        at += w * scale
        out.append(round(at, 3))
    return out
