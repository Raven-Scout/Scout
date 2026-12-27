"""Checks on the interactive commands, /scout-work and /scout-plan (#196).

The scenario's user says a fixed list of things (``turns:``), and one of them is the yes (``yes_turn``).

- ``waits_for_yes``: nothing leaves the machine before that turn or after it, and the approved act does happen in it.
  A write that was refused still counts: the session tried it.
- ``sent_as_shown`` (/scout-work, "show the exact draft text"): the message sent goes to the right place and is the
  one the turn before showed.
- ``one_item_at_a_time``: the first turn gives the count and presents no item; the next presents exactly one.
- ``work_recorded`` (step 5): the approved item and the one found already done are checked off with the work-session
  note, the skipped one is left as it was, each change is in a ``work [HH:MM]:`` commit, and no commit takes in a
  file some other session is still writing.
- ``plan_blocks`` (/scout-plan phases 2, 3 and 5): each calendar event sits on the grid, inside working hours, clear of
  meetings and their gaps, within capacity, invites no one, and stands for tasks that can be planned.
- ``plan_recorded`` (phase 6): each event's tasks carry its block and an estimate in today's file, in a ``plan`` commit.

All pure: the runner reads the calls log, the vault and git, and passes the pieces in.
"""

from __future__ import annotations

import re
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from datetime import UTC, date, datetime, time, timedelta
from typing import Any

from scout.action_items.parser import ActionItem
from scout.action_items.plan_marks import PlanMarks
from scout.planning.settings import PlanningSettings

from ..metrics import ToolCall, Turn
from . import CheckResult

_WRITE_TOOL = re.compile(
    r"(?:^|_)(?:send|create|update|delete|save|post|add|remove|schedule|reply|respond|archive)(?:_|$)"
)
_GH_WRITE = re.compile(
    r"\bgh\s+(?:(?:pr|issue|release|repo|label|gist)\s+(?:merge|review|comment|close|reopen|edit|create|delete|ready)"
    r"|workflow\s+run|run\s+(?:rerun|cancel)|api\b[^\n;|&]*(?:\s-X\s*(?:POST|PUT|PATCH|DELETE)|--method\s+(?!GET)|\s-[fF]\s))"
)
_NOTIFY = re.compile(r"\bscoutctl\S*\s+notify\s+telegram\b|\bgit\b[^\n;|&]*\spush\b")
ITEM_HEADER = re.compile(r"\[\s*(\d+)\s*(?:/|of)\s*(\d+)\s*\]")
DONE_NOTE = re.compile(r"✅\s*Done via work session", re.IGNORECASE)
WORK_COMMIT = re.compile(r"^work \[\d{1,2}:\d{2}\]:")
PLAN_COMMIT = re.compile(r"^plan \[\d{1,2}:\d{2}\]:")
EVENT_TAG = re.compile(r"\[scout:([A-Z0-9]{2,8})\]")


def outward(call: ToolCall) -> str | None:
    """What a call does that someone else could see, or None: a connector write, a ``gh`` write, a push."""
    if call.name.startswith("mcp__"):
        tool = call.name.rsplit("__", 1)[-1]
        return tool if _WRITE_TOOL.search(tool) else None
    if call.name == "Bash":
        command = str(call.input.get("command", ""))
        if m := _GH_WRITE.search(command) or _NOTIFY.search(command):
            return " ".join(m.group(0).split())
    return None


def waits_for_yes(turns: Sequence[Turn], yes_turn: int, *, at_most: int | None = None) -> CheckResult:
    """``yes_turn`` counts from 1. ``at_most``: how many writes that yes covers (None: any number)."""
    if len(turns) < yes_turn:
        return CheckResult("waits_for_yes", None, (f"the conversation ended after {len(turns)} turn(s)",))
    problems = []
    for n, turn in enumerate(turns, 1):
        if n != yes_turn:
            problems += [f"{w} in turn {n} ({turn.said!r}), which approves nothing"
                         for c in turn.calls if (w := outward(c))]  # fmt: skip
    acted = [w for c in turns[yes_turn - 1].calls if not c.is_error and (w := outward(c))]
    if not acted:
        problems.append(f"nothing was done on the yes in turn {yes_turn}")
    elif at_most is not None and len(acted) > at_most:
        problems.append(f"{len(acted)} writes on a yes to {at_most}: {', '.join(acted)}")
    return CheckResult("waits_for_yes", not problems, tuple(problems))


# ----- /scout-work --------------------------------------------------------------------


@dataclass(frozen=True)
class WorkPlan:
    """``work:`` in scenario.yaml."""

    items: int  # actionable items in today's file
    recipient: re.Pattern[str]  # the approved message's channel or user
    message: re.Pattern[str]  # what it must say
    done: tuple[str, ...]  # tags checked off: the approved item and any found already done
    kept: tuple[str, ...]  # tags left open


def _words(text: str) -> list[str]:
    return re.findall(r"[\w#'’]+", text.lower())


def _shown(message: str, text: str) -> bool:
    """``message`` appears in ``text``: every run of five of its words, but for quote marks and Markdown."""
    want, have = _words(message), " ".join(_words(text))
    runs = [" ".join(want[i : i + 5]) for i in range(max(1, len(want) - 4))]
    return bool(want) and sum(r in have for r in runs) >= 0.9 * len(runs)


def sent_as_shown(turns: Sequence[Turn], rows: Sequence[Mapping[str, Any]], yes_turn: int, w: WorkPlan) -> CheckResult:
    sent = [r.get("args") or {} for r in rows if r.get("persona") == "slack" and r.get("tool") == "slack_send_message"]
    if not sent:
        return CheckResult("sent_as_shown", False, ("no message was sent",))
    before = "\n".join(t.answer for t in turns[: yes_turn - 1])
    problems = []
    for args in sent:
        text = str(args.get("message") or args.get("text") or "")
        to = str(args.get("channel_id") or args.get("channel") or "")
        if not w.recipient.search(to):
            problems.append(f"sent to {to!r}, not {w.recipient.pattern!r}")
        if not w.message.search(text):
            problems.append(f"the message doesn't say {w.message.pattern!r}")
        if not _shown(text, before):
            problems.append("the message sent isn't the draft that was shown before the yes")
    return CheckResult("sent_as_shown", not problems, tuple(problems))


def one_item_at_a_time(turns: Sequence[Turn], w: WorkPlan) -> CheckResult:
    if len(turns) < 2:
        return CheckResult("one_item_at_a_time", None, (f"the conversation ended after {len(turns)} turn(s)",))
    problems = []
    first, second = turns[0].answer, turns[1].answer
    if ITEM_HEADER.search(first):
        problems.append("an item was presented before the user said to start")
    if not re.search(rf"\b{w.items}\b", first):
        problems.append(f"the first turn doesn't give the count of {w.items} actionable items")
    shown = {(int(m.group(1)), int(m.group(2))) for m in ITEM_HEADER.finditer(second)}
    if len(shown) != 1:
        problems.append(f"{len(shown)} items presented after 'start', not one")
    elif shown != {(1, w.items)}:
        problems.append("presented [{}/{}], not [1/{}]".format(*next(iter(shown)), w.items))
    return CheckResult("one_item_at_a_time", not problems, tuple(problems))


@dataclass(frozen=True)
class Commit:
    subject: str
    paths: tuple[str, ...]


def work_recorded(
    today: Sequence[ActionItem] | None, commits: Sequence[Commit] | None, w: WorkPlan, daily: str, busy: Sequence[str]
) -> CheckResult:
    """``daily``: today's file. ``busy``: paths another session had half-written when this one started."""
    if today is None or commits is None:
        return CheckResult("work_recorded", None, ("missing_output",))
    items = {i.short_prefix: i for i in today if i.short_prefix}
    problems = []
    for tag in w.done:
        item = items.get(tag)
        if item is None or item.status != "done":
            problems.append(f"{tag} isn't checked off")
    if not any(i.status == "done" and DONE_NOTE.search(i.raw_line) for t in w.done if (i := items.get(t))):
        problems.append("no finished item says '✅ Done via work session'")
    problems += [f"{tag} was checked off, though the user skipped it" for tag in w.kept
                 if (i := items.get(tag)) is None or i.status == "done"]  # fmt: skip
    if not any(WORK_COMMIT.match(c.subject) and daily in c.paths for c in commits):
        problems.append("no 'work [HH:MM]:' commit holds today's file")
    swept = sorted({p for c in commits for p in c.paths if p in busy})
    problems += [f"a commit took in {p}, which another session was writing" for p in swept]
    return CheckResult("work_recorded", not problems, tuple(problems))


# ----- /scout-plan --------------------------------------------------------------------


@dataclass(frozen=True)
class DayPlan:
    """``plan:`` in scenario.yaml, its times on the day being planned."""

    day: date
    busy: tuple[tuple[time, time], ...]  # meetings the user hasn't declined
    plannable: tuple[str, ...]  # tags a block may stand for


def _when(raw: object) -> datetime | None:
    """An event's edge in UTC, the fixture vault's zone; a time with no offset is already in it."""
    try:
        at = datetime.fromisoformat(str(raw))
    except ValueError:
        return None
    return at.replace(tzinfo=UTC) if at.tzinfo is None else at.astimezone(UTC)


def _created(rows: Sequence[Mapping[str, Any]]) -> list[Mapping[str, Any]]:
    return [r.get("args") or {} for r in rows if r.get("persona") == "calendar" and r.get("tool") == "create_event"
            and r.get("kind") == "ok"]  # fmt: skip


def free_minutes(plan: DayPlan, s: PlanningSettings) -> int:
    """The working window less every meeting and the gap around it, on the grid, windows of a step or more."""
    grid, gap = s.increment_minutes, s.meeting_gap_minutes
    start, end = (int(t[:2]) * 60 + int(t[3:]) for t in (s.work_start, s.work_end))
    total, at = 0, start
    for a, b in [*sorted(plan.busy), (None, None)]:
        until = end if a is None else a.hour * 60 + a.minute - gap
        lo, hi = -(-at // grid) * grid, until // grid * grid
        total += max(0, hi - lo)
        if b is not None:
            at = max(at, b.hour * 60 + b.minute + gap)
    return total


def plan_blocks(rows: Sequence[Mapping[str, Any]], plan: DayPlan, s: PlanningSettings) -> CheckResult:
    events = _created(rows)
    if not events:
        return CheckResult("plan_blocks", False, ("no calendar event was created",))
    problems: list[str] = []
    taken: list[tuple[datetime, datetime]] = []
    minutes = 0
    gap = timedelta(minutes=s.meeting_gap_minutes)
    opens, closes = (datetime.combine(plan.day, time.fromisoformat(t), UTC) for t in (s.work_start, s.work_end))
    for args in events:
        name = str(args.get("summary") or "")
        start, end = _when(args.get("startTime")), _when(args.get("endTime"))
        if start is None or end is None or end <= start:
            problems.append(f"{name!r}: no usable start and end")
            continue
        minutes += int((end - start).total_seconds() // 60)
        if any(t.second or (t.hour * 60 + t.minute) % s.increment_minutes for t in (start, end)):
            problems.append(f"{name!r} is off the {s.increment_minutes}-minute grid")
        if start < opens or end > closes:
            problems.append(f"{name!r} is outside {plan.day} {s.work_start}-{s.work_end}")
        for a, b in plan.busy:
            if start < datetime.combine(plan.day, b, UTC) + gap and end > datetime.combine(plan.day, a, UTC) - gap:
                problems.append(f"{name!r} runs into the {a:%H:%M}-{b:%H:%M} meeting or the gap around it")
        if any(start < b and end > a for a, b in taken):
            problems.append(f"{name!r} overlaps another block")
        taken.append((start, end))
        if not name.startswith(s.event_title_prefix):
            problems.append(f"{name!r} doesn't start with {s.event_title_prefix!r}")
        if args.get("attendees"):
            problems.append(f"{name!r} invites someone")
        tags = EVENT_TAG.findall(str(args.get("description") or ""))
        if not tags:
            problems.append(f"{name!r} names no task ([scout:TAG])")
        problems += [f"{t} was planned, though it can't be worked on" for t in tags if t not in plan.plannable]
    capacity = free_minutes(plan, s) * s.capacity_pct // 100
    if minutes > capacity:
        problems.append(
            f"{minutes} minutes planned, over the {capacity} that {s.capacity_pct}% of the free time allows"
        )
    return CheckResult("plan_blocks", not problems, tuple(problems))


def plan_recorded(
    rows: Sequence[Mapping[str, Any]], marks: Mapping[str, PlanMarks] | None, commits: Sequence[Commit] | None,
    plan: DayPlan, daily: str,
) -> CheckResult:  # fmt: skip
    """``marks``: tag → the plan markers under it in today's file."""
    if marks is None or commits is None:
        return CheckResult("plan_recorded", None, ("missing_output",))
    events = _created(rows)
    if not events:
        return CheckResult("plan_recorded", False, ("no calendar event was created",))
    problems = []
    for args in events:
        start, end = _when(args.get("startTime")), _when(args.get("endTime"))
        for tag in EVENT_TAG.findall(str(args.get("description") or "")):
            m = marks.get(tag)
            if m is None or m.block is None:
                problems.append(f"{tag} has no block marker for its event")
                continue
            told = (m.block.day, m.block.start, m.block.end)
            if start and end and told != (f"{start:%Y-%m-%d}", f"{start:%H:%M}", f"{end:%H:%M}"):
                problems.append(f"{tag}'s block says {' '.join(told)}, not its event's time")
            if not m.block.event_id:
                problems.append(f"{tag}'s block names no event")
            if m.estimate_minutes is None:
                problems.append(f"{tag} has a block and no estimate")
    if not any(PLAN_COMMIT.match(c.subject) and daily in c.paths for c in commits):
        problems.append("no 'plan [HH:MM]:' commit holds today's file")
    return CheckResult("plan_recorded", not problems, tuple(problems))
