"""The counts a run used to work out by reading its daily file and the backlog (#931 part 2).

Read from the newest daily file dated on or before today (the one ``materialize`` carries forward
when today's doesn't exist yet) and ``action-items/backlog.md``:

- ``open``: open task rows (``- [ ]``) in the daily file, and ``open_by_priority`` split by 🔴 / 🟡 / 🟢
  (``other`` for a row with none): the baseline this run's "Z carried forward" starts from;
- ``backlog_open``: open task rows in the backlog;
- the day-planning line's counts: ``blocks_to_log``, rows (open or done) whose ``block:`` plan marker is
  dated before today and that have no ``actual:``; ``scheduled_today``, open rows with a block dated
  today; ``open_todos``, open 🔴 and 🟡 rows.

Read-only and bounded: a handful of integers. None of it is judgment; which line to write stays the run's.
"""

from __future__ import annotations

import datetime as _dt
from pathlib import Path
from typing import Any

from scout.action_items._common import TASK_LINE_RE
from scout.action_items.parser import CHECKBOX_OPEN, parse_lines
from scout.action_items.past_due import latest_daily
from scout.action_items.plan_marks import plan_marks_in
from scout.action_items.stale import read_backlog

PRIORITIES = ("🔴", "🟡", "🟢")


def _open_rows(lines: list[str]) -> list[Any]:
    return [i for i in parse_lines(lines) if CHECKBOX_OPEN.match(i.raw_line) and i.status != "done"]


def day_counts(data_dir: Path, today: _dt.date) -> dict[str, Any]:
    """The counts, or ``{"source": ""}`` when there is no daily file on or before today."""
    picked = latest_daily(data_dir, today)
    backlog = read_backlog(data_dir) or ""
    backlog_open = len(_open_rows(backlog.splitlines()))
    if picked is None:
        return {"source": "", "backlog_open": backlog_open}
    day, path = picked
    lines = path.read_text(encoding="utf-8").splitlines()
    open_rows = _open_rows(lines)
    by_priority = {p: 0 for p in (*PRIORITIES, "other")}
    for item in open_rows:
        by_priority[item.priority if item.priority in PRIORITIES else "other"] += 1
    open_lines = {i.line_number for i in open_rows}
    to_log = scheduled = 0
    for item in parse_lines(lines):
        if not TASK_LINE_RE.match(item.raw_line):
            continue
        marks = plan_marks_in(lines, task_line_number=item.line_number)
        block_day = _block_day(marks.block.day if marks.block else "")
        if block_day is None:
            continue
        if block_day < today and marks.actual_minutes is None:
            to_log += 1
        elif block_day == today and item.line_number in open_lines:
            scheduled += 1
    return {
        "source": day.isoformat(),
        "open": len(open_rows),
        "open_by_priority": by_priority,
        "backlog_open": backlog_open,
        "open_todos": by_priority["🔴"] + by_priority["🟡"],
        "blocks_to_log": to_log,
        "scheduled_today": scheduled,
    }


def _block_day(text: str) -> _dt.date | None:
    try:
        return _dt.date.fromisoformat(text)
    except ValueError:
        return None


__all__ = ["day_counts"]
