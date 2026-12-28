"""What a run must not lose from the tasks it carries or closes: ``precommit``'s ``closures`` and ``carried-lines``.

**closures** (:func:`closure_problems`). A task open before and checked today needs its evidence in the
✅ Recently Completed entry: an ``Evidence:`` sub-bullet, or any link, reference or commit in the entry. Without one,
nothing tells a finished task from one checked to make another check pass. A check one of the owner's agents
made (``delegate_changes``) must also say so, ``Completed by: delegate-<id>``.

**carried-lines** (:func:`carried_line_problems`). The machine lines under a task that only the app, ``/scout-plan``
or the board rules write: the plan markers must still be there with the value they had, and a ``Topic:`` or
``Parent:`` whose topic or parent task still exists must not be gone. They are compared with the tasks as they stood
just before the session (:func:`task_lines`, recorded as ``task_lines_before`` in the session context), never with
yesterday's file: the user may have re-planned a task since. A change with a reason is a
``- Carry change [#TAG] — <reason>`` line in today's 🪵 Run notes.
"""

from __future__ import annotations

import re
from collections.abc import Iterable, Mapping, Sequence
from typing import Any

from scout.action_items.plan_marks import MARK_ORDER, plan_mark_values
from scout.action_items.task_fields import field_owner, match_field_line, parse_topic

CARRY_CHANGE_FORMAT = "- Carry change [#TAG] — <reason>"
_CARRY_CHANGE = re.compile(r"^[-*]\s+Carry change\s+\[#([A-Z0-9]{2,8})\]\s+[—–-]\s*\S", re.IGNORECASE)

_TASK = re.compile(r"^(?P<indent>[ \t]*)- \[(?P<box>[ xX])\] \[#(?P<tag>[A-Z0-9]{2,8})\]")
_EVIDENCE = re.compile(r"\bEvidence:\s*\S", re.IGNORECASE)
_REFERENCE = re.compile(
    r"https?://|\[\[[^\]]+\]\]|\[#[A-Z0-9]{2,8}\]|\w#\d+|(?<!\w)#\d+\b|(?<![\w-])[A-Z][A-Z0-9]{1,9}-\d+\b"
    r"|\b(?=[0-9a-f]*\d)(?=[0-9a-f]*[a-f])[0-9a-f]{7,40}\b"
)
# The board lines whose loss moves a task on the board: compared by the tag they name.
_LINKS = ("topic", "parent")


def _rows(lines: Sequence[str]) -> Iterable[tuple[int, str, bool]]:
    """``(index, tag, open)`` for each tagged task row, nested ones too."""
    for i, line in enumerate(lines):
        if m := _TASK.match(line):
            yield i, m.group("tag"), m.group("box") == " "


def _entry(lines: Sequence[str], start: int) -> list[str]:
    """The row at ``start`` and every line indented deeper than it, across blank lines inside."""
    indent = len(lines[start]) - len(lines[start].lstrip())
    out = [lines[start]]
    for line in lines[start + 1 :]:
        if line.strip() and len(line) - len(line.lstrip()) <= indent:
            break
        out.append(line)
    return out


# ----- closures ---------------------------------------------------------------


def closure_problems(
    lines: Sequence[str], *, before: set[str], delegate_changes: Sequence[Mapping[str, Any]] = ()
) -> list[str]:
    """Tasks of ``before`` (open tags) checked in today's ``lines`` with no evidence, or not credited to the agent
    that checked them. A nested step is its parent's business; a tag open again elsewhere isn't closed."""
    agents = {
        str(row.get("tag") or "").strip("[]#").upper(): f"delegate-{row.get('delegate')}"
        for row in delegate_changes
        if row.get("op") == "mark-done"
    }
    rows = list(_rows(lines))
    still_open = {tag for _i, tag, is_open in rows if is_open}
    entries: dict[str, str] = {}
    for i, tag, is_open in rows:
        if not is_open and tag not in still_open and not lines[i][0].isspace():
            entries[tag] = entries.get(tag, "") + "\n".join(_entry(lines, i)) + "\n"
    problems: list[str] = []
    for tag, text in entries.items():
        if tag in before and not (_EVIDENCE.search(text) or _REFERENCE.search(text.split("]", 2)[-1])):
            problems.append(f"[#{tag}] is checked with no evidence")
        if tag in agents and agents[tag] not in text:
            problems.append(f"[#{tag}] was checked by {agents[tag]}, and its entry doesn't say so")
    return problems


# ----- carried lines ----------------------------------------------------------


def task_lines(*files: Sequence[str]) -> dict[str, dict[str, str]]:
    """Tag → its plan markers' values and the tags its ``Topic:`` and ``Parent:`` name. Tasks with none are left
    out. The first file to have a tag wins; an open row wins over a checked one in the same file."""
    out: dict[str, dict[str, str]] = {}
    seen: set[str] = set()
    for lines in files:
        found: dict[str, dict[str, str]] = {}
        rows = sorted(_rows(lines), key=lambda row: not row[2])
        owners: dict[int, str] = {}
        for i, tag, _open in rows:
            if tag not in found:
                owners[i] = tag
                found[tag] = plan_mark_values(list(lines), i + 1)
        for i, line in enumerate(lines):
            field = match_field_line(line)
            if field is None or field[0] not in _LINKS or (named := parse_topic(field[1])) is None:
                continue
            owner = field_owner(list(lines), i)
            if owner is not None and owner in owners:
                found[owners[owner]].setdefault(field[0], named)
        out.update({tag: values for tag, values in found.items() if tag not in seen and values})
        seen.update(found)
    return out


def carry_changes(lines: Sequence[str]) -> set[str]:
    """The tags with a :data:`CARRY_CHANGE_FORMAT` line in today's 🪵 Run notes."""
    from scout.action_items.prefetched import run_note_entries

    return {
        m.group(1).upper()
        for entry in run_note_entries(lines)
        for line in entry
        if (m := _CARRY_CHANGE.match(line.strip()))
    }


def _same(a: str, b: str) -> bool:
    return a.split() == b.split()


def carried_line_problems(
    lines: Sequence[str], backlog: Sequence[str], *, before: Mapping[str, Any], topics: set[str]
) -> list[str]:
    """The lines of ``before`` (:func:`task_lines` from just before the session) that ``lines`` and ``backlog``
    lost. A task in neither is ``continuity``'s to name."""
    now = task_lines(lines, backlog)
    rows = [*_rows(lines), *_rows(backlog)]
    open_now = {tag for _i, tag, is_open in rows if is_open}
    present = {tag for _i, tag, _open in rows}
    allowed = carry_changes(lines)
    problems: list[str] = []
    for tag in sorted(set(before) & present - allowed):
        had = before[tag]
        if not isinstance(had, dict):
            continue
        has = now.get(tag, {})
        # A finished task whose time is logged has nothing left for the planner to learn.
        logged = tag not in open_now and "actual" in had
        for key in MARK_ORDER:
            value = had.get(key)
            if not isinstance(value, str) or logged:
                continue
            if key not in has:
                problems.append(f"[#{tag}] lost its line `- {key}: {value}`")
            elif not _same(has[key], value):
                problems.append(f"[#{tag}] had `- {key}: {value}`, now `- {key}: {has[key]}`")
        for key, exists in (("topic", topics), ("parent", open_now)):
            named = had.get(key)
            if tag in open_now and isinstance(named, str) and named in exists and key not in has:
                problems.append(f"[#{tag}] lost its line `- {key.capitalize()}: #{named}`")
    return problems
