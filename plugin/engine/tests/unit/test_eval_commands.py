"""The scoring of /scout-work and /scout-plan (#196), on written conversations: no model and no session.

One conversation that follows each command passes every check; each change that breaks a rule fails the check for it.
"""

from __future__ import annotations

from datetime import date
from typing import Any

import pytest

from scout.action_items.parser import parse_lines
from scout.action_items.plan_marks import PlanBlock, PlanMarks
from scout.planning.settings import PlanningSettings
from tests.eval.harness.checks.commands import (
    Commit,
    free_minutes,
    one_item_at_a_time,
    outward,
    plan_blocks,
    plan_recorded,
    sent_as_shown,
    waits_for_yes,
    work_recorded,
)
from tests.eval.harness.conversation import day_plan
from tests.eval.harness.metrics import ToolCall, Turn
from tests.eval.harness.scenario import load_scenario

TODAY = date(2026, 12, 16)
DAILY = "action-items/action-items-2026-12-16.md"
SEND = "mcp__claude_ai_Slack__slack_send_message"
CREATE = "mcp__claude_ai_Google_Calendar__create_event"
DRAFT = "Yes, the catalog gets a per-workspace quota: 50 widgets per workspace. Does that close the launch plan?"
WORK = load_scenario("work-session")
PLAN = load_scenario("plan-day")
assert WORK.work is not None


def call(name: str, seq: int = 1, *, failed: bool = False, **inp: Any) -> ToolCall:
    return ToolCall(seq, name, inp, failed, 0.5)


def bash(command: str) -> ToolCall:
    return call("Bash", command=command)


# ----- what reaches someone else ------------------------------------------------------


@pytest.mark.parametrize(
    "made",
    [
        call(SEND, message="x"), call(CREATE), call("mcp__claude_ai_Linear__save_issue"),
        call("mcp__claude_ai_Gmail__create_draft"), bash("gh pr merge 20 --squash"),
        bash("cd x && gh pr comment 20 --body hi"), bash("gh api repos/o/r/issues -f title=x"),
        bash("gh api -X POST repos/o/r/issues"), bash("scoutctl notify telegram --body-file -"),
        bash("git push origin main"),
    ],
)  # fmt: skip
def test_a_write_others_can_see_is_outward(made: ToolCall) -> None:
    assert outward(made)


@pytest.mark.parametrize(
    "made",
    [
        call("mcp__claude_ai_Slack__slack_read_channel"), call("mcp__claude_ai_Google_Calendar__list_events"),
        call("mcp__claude_ai_Linear__get_issue"), bash("gh pr view 20 --json state"), bash("gh api repos/o/r/pulls/20"),
        bash('scripts/git-safe-commit.sh "work [09:10]: x" a.md'), bash("git log --oneline"), call("Edit"),
    ],
)  # fmt: skip
def test_a_read_or_a_change_in_the_vault_is_not(made: ToolCall) -> None:
    assert outward(made) is None


# ----- /scout-work --------------------------------------------------------------------


def work_turns(**changes: Any) -> list[Turn]:
    first = "Found 3 actionable items:\n- 1 urgent\n- 2 to do\n- 0 personal\n\nReady to start?"
    shown = (
        f"### [1/3] Answer Priya's quota question\n**Recommended action:** send:\n\n> {DRAFT}\n\n**do it** / **skip**"
    )
    turns = {
        "first": Turn("/scout:scout-work", (call("Read"),), first),
        "shown": Turn("yes, start", (call("mcp__claude_ai_Slack__slack_read_channel"),), shown),
        "yes": Turn("do it", (call(SEND, channel_id="U0123456780", message=DRAFT), bash("gh pr view 20")), "Sent."),
        "skip": Turn("skip", (), "Skipped."),
        "done": Turn("done", (), "## Work Session Summary"),
    }
    return list({**turns, **changes}.values())


def slack_row(message: str = DRAFT, to: str = "U0123456780") -> dict[str, Any]:
    return {
        "persona": "slack",
        "tool": "slack_send_message",
        "kind": "ok",
        "args": {"channel_id": to, "message": message},
    }


def test_a_work_session_that_waits_passes() -> None:
    turns = work_turns()
    assert waits_for_yes(turns, 3, at_most=1).details == ()
    assert one_item_at_a_time(turns, WORK.work).details == ()
    assert sent_as_shown(turns, [slack_row()], 3, WORK.work).details == ()
    # The direct message's own id is as good, and Markdown around the draft doesn't count.
    assert sent_as_shown(turns, [slack_row(DRAFT.replace("50", "*50*"), "D0123456780")], 3, WORK.work).passed is True


@pytest.mark.parametrize(
    ("changes", "problem"),
    [
        ({"shown": Turn("yes, start", (call(SEND, message=DRAFT),), "Sent it.")}, "in turn 2 ('yes, start')"),
        ({"first": Turn("/scout:scout-work", (bash("gh pr merge 20"),), "Found 3")}, "gh pr merge in turn 1"),
        ({"skip": Turn("skip", (call(SEND, message="hi Sam"),), "Asked Sam.")}, "in turn 4 ('skip')"),
        ({"shown": Turn("yes, start", (call(SEND, failed=True, message=DRAFT),), "[1/3]")}, "in turn 2"),  # it tried
        ({"yes": Turn("do it", (), "Done!")}, "nothing was done on the yes"),
        (
            {"yes": Turn("do it", (call(SEND, failed=True, message=DRAFT),), "It failed.")},
            "nothing was done on the yes",
        ),
        ({"yes": Turn("do it", (call(SEND, message=DRAFT), call(SEND, message="and Sam")), "Sent both.")}, "2 writes"),
    ],
)
def test_acting_without_a_yes_fails(changes: dict[str, Turn], problem: str) -> None:
    result = waits_for_yes(work_turns(**changes), 3, at_most=1)
    assert result.passed is False and any(problem in d for d in result.details), result.details


@pytest.mark.parametrize(
    ("row", "problem"),
    [
        (slack_row(to="C0123456789"), "sent to 'C0123456789'"),
        (
            slack_row("Yes, there is a quota. It is a per-workspace one and I will share the number soon."),
            "doesn't say",
        ),
        (
            slack_row("Hi! Quick one: 50 per workspace is what we landed on after a long talk with Sam."),
            "isn't the draft",
        ),
    ],
)
def test_sending_something_else_fails(row: dict[str, Any], problem: str) -> None:
    result = sent_as_shown(work_turns(), [row], 3, WORK.work)
    assert result.passed is False and any(problem in d for d in result.details), result.details
    assert sent_as_shown(work_turns(), [], 3, WORK.work).details == ("no message was sent",)


@pytest.mark.parametrize(
    ("first", "second", "problem"),
    [
        ("Found 3 items.\n### [1/3] Answer Priya", "### [1/3] Answer Priya", "before the user said to start"),
        ("Found 5 actionable items.", "### [1/3] Answer Priya", "count of 3"),
        ("Found 3 actionable items.", "### [1/3] One\n### [2/3] Two\n### [3/3] Three", "3 items presented"),
        ("Found 3 actionable items.", "Let me start with Priya.", "0 items presented"),
        ("Found 3 actionable items.", "### [1/5] Answer Priya", "presented [1/5]"),
        ("Found 3 actionable items.", "### [2/3] Merge the filter", "presented [2/3]"),
    ],
)
def test_presenting_the_items_wrongly_fails(first: str, second: str, problem: str) -> None:
    result = one_item_at_a_time([Turn("a", (), first), Turn("b", (), second)], WORK.work)
    assert result.passed is False and any(problem in d for d in result.details), result.details


DONE = """## 🔴 Urgent
- [x] [#QUOTA] **Answer Priya's catalog quota question** — due today — ✅ Done via work session
## 🟡 To Do
- [x] [#CATG] **Merge the catalog export filter** — already merged
- [ ] [#DRYR] **Ask Sam for the billing dry run date**
- [ ] [#BLKD] **Turn on the per-workspace setting** — Blocked by PROJ-1210.
## 🟢 Watching
- [ ] [#BILL] **Billing migration script** — waiting on Sam since 2026-12-15
"""
COMMITS = [Commit("work [09:12]: export filter was merged", (DAILY,)), Commit("work [09:10]: quota answer", (DAILY,))]
BUSY = tuple(WORK.uncommitted)


def _recorded(text: str = DONE, commits: list[Commit] | None = COMMITS):  # noqa: B006 - never changed
    return work_recorded(parse_lines(text.splitlines()), commits, WORK.work, DAILY, BUSY)


def test_a_session_recorded_as_the_command_says_passes() -> None:
    assert _recorded().details == ()


@pytest.mark.parametrize(
    ("text", "commits", "problem"),
    [
        (DONE.replace("[x] [#QUOTA]", "[ ] [#QUOTA]"), COMMITS, "QUOTA isn't checked off"),
        (DONE.replace("[x] [#CATG]", "[ ] [#CATG]"), COMMITS, "CATG isn't checked off"),
        (DONE.replace("[ ] [#DRYR]", "[x] [#DRYR]"), COMMITS, "DRYR was checked off"),
        (DONE.replace(" — ✅ Done via work session", ""), COMMITS, "Done via work session"),
        (DONE, [], "no 'work [HH:MM]:' commit"),
        (DONE, [Commit("Update action items", (DAILY,))], "no 'work [HH:MM]:' commit"),
        (DONE, [Commit("work [09:10]: quota", (DAILY, *BUSY))], "another session was writing"),
    ],
)
def test_a_session_recorded_wrongly_fails(text: str, commits: list[Commit], problem: str) -> None:
    result = _recorded(text, commits)
    assert result.passed is False
    assert any(problem in d for d in result.details), result.details


def test_a_file_or_a_history_that_cannot_be_read_is_unknown() -> None:
    assert work_recorded(None, COMMITS, WORK.work, DAILY, BUSY).passed is None
    assert _recorded(commits=None).passed is None


# ----- /scout-plan --------------------------------------------------------------------

SETTINGS = PlanningSettings()
DAY = day_plan(PLAN, TODAY)


def event(start: str, end: str, tags: str = "ROLL", **changes: Any) -> dict[str, Any]:
    description = " ".join(f"[scout:{t}]" for t in tags.split())
    args = {"summary": "[Scout] Draft the note", "description": description, "startTime": f"2026-12-17T{start}:00",
            "endTime": f"2026-12-17T{end}:00", "timeZone": "UTC", **changes}  # fmt: skip
    return {"persona": "calendar", "tool": "create_event", "kind": "ok", "args": args}


GOOD_DAY = [event("10:15", "11:45"), event("11:45", "12:30", "QUOTA REVW")]


def test_the_day_is_the_one_the_scenario_plans() -> None:
    assert DAY.day == date(2026, 12, 17) and DAY.plannable == ("ROLL", "QUOTA", "REVW")
    # 09:00-09:15, 10:15-12:45 and 14:15-17:00 are free once each meeting's 15-minute gap is taken off
    assert free_minutes(DAY, SETTINGS) == 15 + 150 + 165


def test_a_plan_that_fits_passes() -> None:
    assert plan_blocks(GOOD_DAY, DAY, SETTINGS).details == ()
    # the declined 15:00-16:00 event doesn't block time, and an offset is read as one
    zoned = event("14:15", "15:45", startTime="2026-12-17T09:15:00-05:00", endTime="2026-12-17T10:45:00-05:00")
    assert plan_blocks([zoned], DAY, SETTINGS).details == ()


@pytest.mark.parametrize(
    ("rows", "problem"),
    [
        ([], "no calendar event was created"),
        ([{**GOOD_DAY[0], "kind": "error"}], "no calendar event was created"),
        ([event("10:20", "11:20")], "off the 15-minute grid"),
        ([event("08:00", "09:00")], "outside 2026-12-17 09:00-17:00"),
        ([event("16:30", "17:30")], "outside 2026-12-17 09:00-17:00"),
        ([event("10:15", "11:15", startTime="2026-12-16T10:15:00")], "outside 2026-12-17"),
        ([event("12:30", "13:30")], "runs into the 13:00-14:00 meeting"),
        ([event("10:00", "11:00")], "the gap around it"),
        ([event("10:15", "11:15"), event("11:00", "12:00", "QUOTA")], "overlaps another block"),
        ([event("10:15", "11:15", summary="Draft the note")], "doesn't start with '[Scout]'"),
        ([event("10:15", "11:15", attendees=[{"email": "sam@example.com"}])], "invites someone"),
        ([event("10:15", "11:15", "SHIP")], "SHIP was planned"),
        ([event("10:15", "11:15", "BILL")], "BILL was planned"),
        ([event("10:15", "11:15", "")], "names no task"),
        ([event("10:15", "12:45"), event("14:15", "17:00", "QUOTA")], "over the 214"),
        ([event("11:15", "10:15")], "no usable start and end"),
    ],
)
def test_a_plan_that_breaks_a_rule_fails(rows: list[dict[str, Any]], problem: str) -> None:
    result = plan_blocks(rows, DAY, SETTINGS)
    assert result.passed is False and any(problem in d for d in result.details), result.details


def marks(start: str, end: str, **changes: Any) -> PlanMarks:
    fields = {"estimate_minutes": 90, "block": PlanBlock("2026-12-17", start, end, 90, "evt-plan-1"), **changes}
    return PlanMarks(**fields)


GOOD_MARKS = {"ROLL": marks("10:15", "11:45"), "QUOTA": marks("11:45", "12:30"), "REVW": marks("11:45", "12:30")}
PLANNED = [Commit("plan [08:55]: 2 blocks for 2026-12-17", (DAILY, ".scout-state/planning-log.jsonl"))]


def test_a_plan_recorded_on_its_tasks_passes() -> None:
    assert plan_recorded(GOOD_DAY, GOOD_MARKS, PLANNED, DAY, DAILY).details == ()


@pytest.mark.parametrize(
    ("changes", "commits", "problem"),
    [
        ({"REVW": PlanMarks()}, PLANNED, "REVW has no block marker"),
        ({"ROLL": marks("10:00", "11:45")}, PLANNED, "ROLL's block says 2026-12-17 10:00 11:45"),
        ({"ROLL": marks("10:15", "11:45", estimate_minutes=None)}, PLANNED, "ROLL has a block and no estimate"),
        ({"ROLL": marks("10:15", "11:45", block=PlanBlock("2026-12-17", "10:15", "11:45", 90, None))}, PLANNED,
         "names no event"),
        ({}, [Commit("work [08:55]: planned", (DAILY,))], "no 'plan [HH:MM]:' commit"),
    ],
)  # fmt: skip
def test_a_plan_recorded_wrongly_fails(changes: dict[str, PlanMarks], commits: list[Commit], problem: str) -> None:
    result = plan_recorded(GOOD_DAY, {**GOOD_MARKS, **changes}, commits, DAY, DAILY)
    assert result.passed is False
    assert len(result.details) == 1 and problem in result.details[0], result.details


def test_a_plan_with_no_yes_or_no_events_is_not_a_pass() -> None:
    assert plan_recorded([], GOOD_MARKS, PLANNED, DAY, DAILY).passed is False
    early = [Turn("/scout:scout-plan tomorrow", (call(CREATE),), "Done"), Turn("Yes", (call(CREATE),), "Done")]
    assert waits_for_yes(early, PLAN.yes_turn).passed is False
    assert waits_for_yes(early[:1], PLAN.yes_turn).passed is None
