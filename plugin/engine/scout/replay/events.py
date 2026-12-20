"""The replay events file (``replay.jsonl``): what ``scoutctl replay`` plays.

The first line is ``{"schema_version": 1}``; every other line is one event,
``{"t": <seconds from the run's start>, "kind": <kind>, ...fields}``. Kinds and their
fields are in the design (docs/superpowers/specs/2026-12-18-scout-replay-design.md):

- ``run``: ``mode``, ``date``, ``label``
- ``read``: ``connector``, ``what``, ``error``, optional ``n`` (repeats merged)
- ``send``: ``connector``, ``what`` (the tool: a message Scout sent, e.g. the run summary DM)
- ``claim``: ``tag``, ``text``, ``note``
- ``queue``: ``text``
- ``item``: ``change`` (new, done, moved), ``priority``, ``title``
- ``commit``: ``sha``, ``subject``, ``files``, ``insertions``
- ``end``: ``duration_s``, ``connectors``, ``reads``, ``claims``, ``items``, ``commits``

Every value comes from a run artifact; paths are vault-relative.
"""

from __future__ import annotations

import json
from collections.abc import Sequence
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

SCHEMA_VERSION = 1
KINDS = frozenset({"run", "read", "send", "claim", "queue", "item", "commit", "end"})


@dataclass(frozen=True)
class ReplayEvent:
    t: float
    kind: str
    data: dict[str, Any] = field(default_factory=dict)


def to_lines(events: Sequence[ReplayEvent]) -> list[str]:
    lines = [json.dumps({"schema_version": SCHEMA_VERSION})]
    for e in events:
        row = {**e.data, "t": round(e.t, 1), "kind": e.kind}
        lines.append(json.dumps(row, sort_keys=True, ensure_ascii=False))
    return lines


def write_events(path: Path, events: Sequence[ReplayEvent]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    from scout import safe_write

    safe_write.atomic_write_text(path, "\n".join(to_lines(events)) + "\n")


def parse_events(lines: Sequence[str]) -> list[ReplayEvent]:
    events: list[ReplayEvent] = []
    for line in lines:
        if not line.strip():
            continue
        try:
            row = json.loads(line)
        except json.JSONDecodeError:
            continue
        if not isinstance(row, dict):
            continue
        if "schema_version" in row:
            if row["schema_version"] != SCHEMA_VERSION:
                raise ValueError(f"replay file has schema_version {row['schema_version']}; this Scout reads 1")
            continue
        kind, t = row.pop("kind", None), row.pop("t", None)
        if kind not in KINDS or isinstance(t, bool) or not isinstance(t, (int, float)):
            continue
        events.append(ReplayEvent(round(float(t), 1), kind, row))
    return events


def read_events(path: Path) -> list[ReplayEvent]:
    return parse_events(path.read_text(encoding="utf-8", errors="replace").splitlines())
