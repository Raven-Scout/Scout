"""Each open task entity's ``surface_rule`` applied to today (#931 part 2).

A task entity may carry (``scout/kb/schema.yaml``)::

    surface_rule:
      default: do_not_surface        # or surface_daily, the default when absent
      windows:
        - {from: YYYY-MM-DD, to: YYYY-MM-DD, surface: "🟡", task: "label override"}
      always_visible_if: [<condition strings>]

The action-items phase used to have every run read each block and do the date arithmetic itself.
This module does the arithmetic, in the vault's timezone (the caller passes today's date there), and
leaves the judgment to the run:

- a ``windows`` entry is live when ``from <= today <= to`` (either end may be left out);
- an ``always_visible_if`` condition that is a deadline distance ("final week before the deadline",
  "within two weeks of return_date", "3 days before", "T-3") fires when ``0 <= (date - today) <= N``.
  The date is the field the condition names when the entity has it, else ``deadline``;
- any other condition (a schedule change, a budget threshold), and a deadline distance this module
  can't read or has no date for, is listed under ``unevaluated`` for the run to decide.

The digest sorts each task into ``live`` (render it), ``judge`` (a condition here is the run's to
decide: a ``do_not_surface`` task renders only when one fires, a ``surface_daily`` task renders anyway
and turns 🔴 when one fires; each row says its ``default``) and ``muted`` (do not render it). A task
with no ``surface_rule``, or a ``surface_daily`` one with nothing live and nothing to judge, surfaces
daily and is not listed. Every list is capped, and every string cut short.
"""

from __future__ import annotations

import datetime as _dt
import re
from typing import Any

MAX_LIVE = 30
MAX_JUDGE = 30
MAX_MUTED = 60
TEXT_MAX = 120
TERMINAL = frozenset({"completed", "complete", "cancelled", "canceled", "done", "closed", "archived"})
DEFAULT_SURFACE = "🟡"
FORCED_SURFACE = "🔴"

_NUMBER_WORDS = {
    "a": 1,
    "an": 1,
    "one": 1,
    "two": 2,
    "three": 3,
    "four": 4,
    "five": 5,
    "six": 6,
    "seven": 7,
    "eight": 8,
    "nine": 9,
    "ten": 10,
    "eleven": 11,
    "twelve": 12,
    "fourteen": 14,
    "thirty": 30,
}
_NUM = r"(\d{1,3}|" + "|".join(sorted(_NUMBER_WORDS, key=len, reverse=True)) + r")"
_UNIT = r"(days?|weeks?)"
# "final week", "last 2 weeks", "within ten days", "in the final 5 days": the number may be left out.
_LEAD = re.compile(
    rf"\b(?:within|in\s+the\s+(?:final|last)|final|last)\s+(?:the\s+)?(?:{_NUM}\s+)?{_UNIT}\b",
    re.I,
)
# "3 days before the deadline", "two weeks out", "a week prior".
_TRAIL = re.compile(rf"\b{_NUM}\s+{_UNIT}\s+(?:before|until|to|of|out|from|prior)\b", re.I)
_T_MINUS = re.compile(r"\bT\s*-\s*(\d{1,3})\b", re.I)


def _date(value: object) -> _dt.date | None:
    if isinstance(value, _dt.datetime):
        return value.date()
    if isinstance(value, _dt.date):
        return value
    if isinstance(value, str):
        try:
            return _dt.date.fromisoformat(value.strip()[:10])
        except ValueError:
            return None
    return None


def _cut(value: object) -> str:
    text = " ".join(str(value).split())
    return text if len(text) <= TEXT_MAX else text[: TEXT_MAX - 1].rstrip() + "…"


def window_days(condition: str) -> int | None:
    """How many days before its date a deadline-distance condition starts firing, or None when it isn't one."""
    for pattern in (_LEAD, _TRAIL):
        found = pattern.search(condition)
        if found:
            number, unit = found.group(1), found.group(2).lower()
            count = 1 if number is None else int(number) if number.isdigit() else _NUMBER_WORDS[number.lower()]
            return count * (7 if unit.startswith("week") else 1)
    t_minus = _T_MINUS.search(condition)
    return int(t_minus.group(1)) if t_minus else None


def _named_date(condition: str, task: dict[str, Any]) -> tuple[str, _dt.date] | None:
    """The date field the condition names (``return_date`` or "return date"), else ``deadline``."""
    lowered = condition.lower()
    for key, value in task.items():
        when = _date(value)
        if when is None or key == "deadline" or not isinstance(key, str):
            continue
        if key.lower() in lowered or key.lower().replace("_", " ") in lowered:
            return key, when
    deadline = _date(task.get("deadline"))
    return ("deadline", deadline) if deadline else None


def evaluate(task: dict[str, Any], today: _dt.date) -> dict[str, Any] | None:
    """One task's verdict for today, or None when it has no ``surface_rule`` (it surfaces daily)."""
    rule = task.get("surface_rule")
    if not isinstance(rule, dict):
        return None
    reasons: list[str] = []
    surface = ""
    label = ""
    unevaluated: list[str] = []
    windows = rule.get("windows") or []
    for window in windows if isinstance(windows, list) else [windows]:
        if not isinstance(window, dict):
            unevaluated.append(f"window {_cut(window)}")
            continue
        start, end = _date(window.get("from")), _date(window.get("to"))
        if (window.get("from") and start is None) or (window.get("to") and end is None):
            unevaluated.append(f"window {_cut(window)}")
            continue
        if (start is None or start <= today) and (end is None or today <= end):
            reasons.append(f"window {start or '…'}..{end or '…'}")
            surface = surface or str(window.get("surface") or DEFAULT_SURFACE)
            label = label or _cut(window.get("task") or "")
    forced = False
    conditions = rule.get("always_visible_if") or []
    for raw in conditions if isinstance(conditions, list) else [conditions]:
        condition = _cut(raw)
        days = window_days(condition)
        named = _named_date(condition, task) if days is not None else None
        if days is None or named is None:
            unevaluated.append(condition)
            continue
        field, when = named
        left = (when - today).days
        if 0 <= left <= days:
            forced = True
            reasons.append(f"always_visible_if: {condition} ({field} {when.isoformat()}, {left} days left)")
    deadline = _date(task.get("deadline"))
    row: dict[str, Any] = {
        "name": _cut(task.get("name") or ""),
        "path": str(task.get("path") or ""),
        "visibility": "normal" if task.get("visibility") == "normal" else "private",
    }
    daily = str(rule.get("default") or "surface_daily").strip().lower() != "do_not_surface"
    row["default"] = "surface_daily" if daily else "do_not_surface"
    if reasons:
        row.update(
            verdict="live",
            surface=FORCED_SURFACE if forced else surface,
            label=label,
            why=reasons,
            deadline=deadline.isoformat() if deadline else "",
            days_to_deadline=(deadline - today).days if deadline else None,
            past_due=bool(deadline and deadline < today),
        )
    elif daily and not unevaluated:
        return None  # surfaces daily, like a task without a rule
    else:
        # A daily task with a condition no date decides is judged too: it still surfaces, but the
        # run decides whether that condition fires and forces it to 🔴.
        row["verdict"] = "judge" if unevaluated else "muted"
    if unevaluated:
        row["unevaluated"] = unevaluated
    return row


def finished(task: dict[str, Any]) -> bool:
    """Whether the task's ``status`` is one of :data:`TERMINAL`."""
    return str(task.get("status") or "").strip().lower() in TERMINAL


def surface_triggers(tasks: list[dict[str, Any]], today: _dt.date) -> dict[str, Any]:
    """The digest for the session context: ``{"date", "live", "judge", "muted", "counts", "truncated"}``.

    ``tasks`` are the session context's ``personal_tasks`` rows (frontmatter plus ``path`` and
    ``visibility``); a task in a terminal status is skipped."""
    found: dict[str, list[dict[str, Any]]] = {"live": [], "judge": [], "muted": []}
    for task in tasks:
        if finished(task):
            continue
        try:
            row = evaluate(task, today)
        except Exception:  # noqa: BLE001 - one odd block must not lose the others
            row = {
                "name": _cut(task.get("name") or ""),
                "path": str(task.get("path") or ""),
                "verdict": "judge",
                "unevaluated": ["surface_rule could not be read"],
            }
        if row is not None:
            found[row.pop("verdict")].append(row)
    found["live"].sort(key=lambda r: (r["surface"] != FORCED_SURFACE, r["days_to_deadline"] is None, r["path"]))
    caps = {"live": MAX_LIVE, "judge": MAX_JUDGE, "muted": MAX_MUTED}
    return {
        "date": today.isoformat(),
        "live": found["live"][:MAX_LIVE],
        "judge": found["judge"][:MAX_JUDGE],
        "muted": [r["path"] for r in found["muted"][:MAX_MUTED]],
        "counts": {k: len(v) for k, v in found.items()},
        "truncated": any(len(found[k]) > cap for k, cap in caps.items()),
    }


__all__ = ["evaluate", "finished", "surface_triggers", "window_days"]
