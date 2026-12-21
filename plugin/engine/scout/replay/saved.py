"""The saved form of a replay of your vault: what may leave the terminal.

A replay written to a file, an SVG, a pipe or anything else that isn't a terminal holds no text from the vault: no
claim, item or queue text, no note, file, folder or project names, no commit subjects, and no arguments of the run's
calls. It keeps counts, the run's kind and times, connector names, kinds of step and commit SHAs.

It is an allow-list. Each saved event is built from the fields below, and only from values of the kind that field
holds (a count, a SHA, one of a fixed set of words), so a field added to the events later stays out of saved replays
until it is added here. Nothing puts the text back.
"""

from __future__ import annotations

import math
import re
from collections.abc import Callable, Sequence
from typing import Any

from scout.replay.events import ReplayEvent
from scout.replay.transcript import CONNECTORS, FAILED, MAYBE, NO_RESULT
from scout.replay.vault_diff import MARKERS

SAVED_LABEL = "note text and names left out"
WARNING = "This replay may show private notes. Saved replays leave them out."

_MODE = re.compile(r"[a-z][a-z-]{0,39}")
_DATE = re.compile(r"\d{4}-\d{2}-\d{2}")
_SHA = re.compile(r"[0-9a-f]{7,40}")
_TAGS = frozenset(MARKERS)
_ITEMS = ("new", "done", "moved", "carried")
_NO_ITEMS = frozenset({"no earlier list to compare", "no list committed for the day"})
_PRIORITIES = frozenset({"🔴", "🟡", "🟢"})
# How a run can end (scout.run_steps, and the skips of the runners' scout_record_skip). Any other word reads "unknown".
_STATUSES = frozenset(
    {
        *("ok", "failed", "error", "timeout", "unknown", "unfinished", "queued", "lease_held", "lease_unavailable"),
        *("skipped_lock", "skipped_redundant", "skipped_budget", "skipped_gates", "skipped_runtime", "skipped_sandbox"),
        *("gates_unsafe_endpoint", "gates_unsafe_launcher"),
    }
)

Check = Callable[[Any], Any]  # the value to keep, or None to leave it out


def _count(value: Any) -> int | None:
    return value if type(value) is int and 0 <= value < 10**9 else None


def _seconds(value: Any) -> float | None:
    ok = type(value) in (int, float) and math.isfinite(value) and 0 <= value < 10**8
    return float(value) if ok else None


def _flag(value: Any) -> bool | None:
    return value if type(value) is bool else None


def _one_of(*words: str) -> Check:
    allowed = frozenset(words)
    return lambda value: value if isinstance(value, str) and value in allowed else None


def _shaped(pattern: re.Pattern[str]) -> Check:
    return lambda value: value if isinstance(value, str) and pattern.fullmatch(value) else None


def _status(value: Any) -> str | None:
    return None if value is None else value if isinstance(value, str) and value in _STATUSES else "unknown"


def _marked(value: Any) -> dict[str, int] | None:
    if not isinstance(value, dict):
        return None
    kept = {tag: n for tag, n in value.items() if tag in _TAGS and _count(n) is not None}
    return kept or None


def _items(value: Any) -> dict[str, int] | str | None:
    if isinstance(value, str):
        return value if value in _NO_ITEMS else None
    if not isinstance(value, dict):
        return None
    return {key: n for key, n in value.items() if key in _ITEMS and _count(n) is not None}


def _guess(value: Any) -> Any:
    """``all`` or ``some`` in the first line, a count in the last."""
    return value if value in ("all", "some") or _count(value) else None


_CALL: dict[str, Check] = {
    "connector": _one_of(*CONNECTORS),
    "error": _one_of(FAILED, NO_RESULT, MAYBE),
    "n": _count,
}
FIELDS: dict[str, dict[str, Check]] = {
    "run": {"mode": _shaped(_MODE), "date": _shaped(_DATE), "guess": _guess},
    "read": _CALL,
    "send": _CALL,
    "draft": _CALL,
    "call": _CALL,
    "claim": {"tag": _one_of("cited", *MARKERS), "sources": _count},
    "queue": {"tag": _one_of(*MARKERS)},
    "item": {"change": _one_of("new", "done", "moved"), "priority": _one_of(*_PRIORITIES)},
    "commit": {"sha": _shaped(_SHA), "files": _count, "insertions": _count, "guess": _flag},
    "end": {
        "status": _status,
        "duration_s": _seconds,
        "connectors": _count,
        "reads": _count,
        "failed": _count,
        "unclear": _count,
        "claims": _count,
        "marked": _marked,
        "queue": _count,
        "items": _items,
        "commits": _count,
        "guess": _guess,
        "reads_known": _one_of("none", "some"),
        "left_out": _flag,
    },
}


def saved(events: Sequence[ReplayEvent]) -> list[ReplayEvent]:
    """The events as a saved replay holds them."""
    out = []
    for event in events:
        fields = FIELDS.get(event.kind)
        t = _seconds(abs(event.t))
        if fields is None or t is None:
            continue
        data = {name: kept for name, check in fields.items() if (kept := check(event.data.get(name))) is not None}
        if event.kind == "run":
            data["label"] = SAVED_LABEL
        out.append(ReplayEvent(round(event.t, 1), event.kind, data))
    return out
