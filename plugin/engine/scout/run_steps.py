"""``.scout-logs/run-events.jsonl``: a start and an end event for every step of a run (#941).

Most rows come from the runner's shell (``scripts/scout-lock.sh``'s ``scout_step``, ``scout_run_begin``
and the run's EXIT trap): the run as a whole (``run``), each gate (``lock``, ``lease``, ``gate_probe``,
``sandbox_profile`` …), each pre-session hook, the session, the post-run steps and the ``outcome``
step that writes the run's ledger row. The engine writes its own with :func:`step` (the tick's
``spawn``). One row::

    {"ts": "2026-12-12T08:00:01.234Z", "event": "start", "step": "gate_probe", "run_id": "…",
     "runner": "scout", "mode": "morning-briefing", "pid": 4242}

An end row adds ``status`` (``ok``, ``failed``, ``error``, or for ``run`` the ledger outcome when the
run was skipped), ``exit_code`` when there is one, and ``duration_ms`` from its start. A start with no
end is a step the run never finished: it was killed or it is still going. ``run_id`` is missing from
rows a process outside a run wrote; :func:`pairs` keys those by pid.

The file is capped at :data:`MAX_BYTES` and rotated once (:mod:`scout.jsonl_log`); the shell writer
rotates at the same size.
"""

from __future__ import annotations

import contextlib
import os
import time
from collections.abc import Iterable, Iterator
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from scout import jsonl_log, paths
from scout import run_id as run_ids

FILENAME = "run-events.jsonl"
MAX_BYTES = 2 * 1024 * 1024  # a run writes ~10 KB: two files hold a few months of runs
EVENT_START = "start"
EVENT_END = "end"
SESSION_GROUP = "session_group"  # a marker from `agent-runtime exec`: `pgid`, the process group the session leads


def events_path(vault: Path | None = None) -> Path:
    return paths.logs_dir(vault) / FILENAME


def now_ms() -> int:
    return time.time_ns() // 1_000_000


def _ts(ms: int) -> str:
    return datetime.fromtimestamp(ms / 1000, UTC).strftime("%Y-%m-%dT%H:%M:%S.") + f"{ms % 1000:03d}Z"


def _row(event: str, step: str, at_ms: int, **extra: Any) -> dict[str, Any]:
    row: dict[str, Any] = {"ts": _ts(at_ms), "event": event, "step": step}
    run_ids.stamp(row)
    row["pid"] = os.getpid()
    row.update({k: v for k, v in extra.items() if v is not None})
    return row


_reported = False


def record(vault: Path | None, row: dict[str, Any]) -> bool:
    """Append ``row``; False when it couldn't be written. Never raises: a lost event never stops a run.

    The first failure in a process goes to the engine error log, so a log that can't be written (a folder
    at its name) is seen once rather than lost without a word on every event."""
    global _reported
    try:
        jsonl_log.append(events_path(vault), row, max_bytes=MAX_BYTES)
    except Exception:  # noqa: BLE001 - best effort, see above
        if not _reported:
            _reported = True
            from scout import error_log

            error_log.record("run_steps:append", vault=vault)
        return False
    return True


def emit(vault: Path | None, event: str, name: str, at_ms: int, **extra: Any) -> bool:
    """Append one start or end row, for a caller that times the step itself (``scout.run_start``'s hooks)."""
    return record(vault, _row(event, name, at_ms, **extra))


@contextlib.contextmanager
def step(vault: Path | None, name: str, **extra: Any) -> Iterator[bool]:
    """Record ``name``'s start, run the block, record its end with its duration.

    The block gets whether the start was written (``record``). A block that raises ends ``error`` with the
    exception's type, and the exception goes on as it was.
    """
    started = now_ms()
    recorded = record(vault, _row(EVENT_START, name, started, **extra))
    status, error = "ok", None
    try:
        yield recorded
    except BaseException as exc:
        status, error = "error", type(exc).__name__
        raise
    finally:
        ended = now_ms()
        record(vault, _row(EVENT_END, name, ended, status=status, error=error, duration_ms=ended - started, **extra))


def read(vault: Path | None = None) -> Iterator[dict[str, Any]]:
    """Every event, oldest first, rotated file included. Rows from older runners have no ``run_id``."""
    return jsonl_log.read(events_path(vault))


@dataclass(frozen=True)
class Step:
    """One step of one run: its start row, and its end row once it ended."""

    run: str
    name: str
    start: dict[str, Any]
    end: dict[str, Any] | None

    @property
    def duration_ms(self) -> int | None:
        d = self.end.get("duration_ms") if self.end else None
        return d if isinstance(d, int) and not isinstance(d, bool) else None

    @property
    def status(self) -> str | None:
        s = self.end.get("status") if self.end else None
        return s if isinstance(s, str) else None


def _run_key(row: dict[str, Any]) -> str:
    rid = row.get("run_id")
    return rid if isinstance(rid, str) and run_ids.valid(rid) else f"pid:{row.get('pid')}"


def pairs(rows: Iterable[dict[str, Any]]) -> list[Step]:
    """Each start matched with the next end of the same step in the same run, in start order."""
    steps: list[Step] = []
    open_at: dict[tuple[str, str], int] = {}
    for row in rows:
        name, event = row.get("step"), row.get("event")
        if not isinstance(name, str):
            continue
        key = (_run_key(row), name)
        if event == EVENT_START:
            open_at[key] = len(steps)
            steps.append(Step(key[0], name, row, None))
        elif event == EVENT_END and key in open_at:
            i = open_at.pop(key)
            steps[i] = Step(key[0], name, steps[i].start, row)
    return steps


__all__ = [
    "EVENT_END",
    "EVENT_START",
    "FILENAME",
    "MAX_BYTES",
    "Step",
    "emit",
    "events_path",
    "now_ms",
    "pairs",
    "read",
    "record",
    "step",
]
