"""What a run must not lose from the tasks it closes and carries (``scout.action_items.carried``)."""

from __future__ import annotations

from datetime import date
from pathlib import Path

import pytest

from scout.action_items.carried import carried_line_problems, closure_problems, task_lines
from scout.scripts.pre_session_data import get_task_lines_before


def _lines(text: str) -> list[str]:
    return text.splitlines()


OPEN = """\
- [ ] [#REPLYX] **Reply to Alex** — today
  - estimate: 45m (raw: 30m, kind: comms)
  - block: 2026-09-30 10:00-10:45 (event: abc123)
  - Topic: #STRM
  - Parent: #RTALL
  - Refs: [[people/alex]]
- [ ] [#RTALL] **Ship the reattach work** — two parts
  - [ ] [#KIDA] **First part**
    - estimate: 2h
"""
BEFORE = {
    "REPLYX": {
        "estimate": "45m (raw: 30m, kind: comms)",
        "block": "2026-09-30 10:00-10:45 (event: abc123)",
        "topic": "STRM",
        "parent": "RTALL",
    },
    "KIDA": {"estimate": "2h"},
}


def _carried(
    text: str, backlog: str = "", before: dict | None = None, topics: tuple[str, ...] = ("STRM",)
) -> list[str]:
    return carried_line_problems(
        _lines(text), _lines(backlog), before=BEFORE if before is None else before, topics=set(topics)
    )


def test_task_lines_reads_markers_topic_and_parent_under_their_own_task() -> None:
    assert task_lines(_lines(OPEN)) == BEFORE


def test_task_lines_prefers_the_first_file_and_the_open_row() -> None:
    daily = (
        "- [x] [#AAA1] **Old**\n  - estimate: 1h\n- [ ] [#AAA1] **Again**\n  - estimate: 2h\n- [ ] [#BBB2] **Bare**\n"
    )
    backlog = "- [ ] [#AAA1] **Copy**\n  - estimate: 3h\n- [ ] [#BBB2] **Copy**\n  - estimate: 4h\n"
    assert task_lines(_lines(daily), _lines(backlog)) == {"AAA1": {"estimate": "2h"}}


def test_an_untouched_list_and_a_move_to_the_backlog_lose_nothing() -> None:
    assert _carried(OPEN) == []
    assert _carried("", backlog=OPEN) == []
    assert _carried(OPEN.replace("- estimate: 45m (raw: 30m,", "- estimate:  45m  (raw: 30m,")) == []


def test_each_lost_line_is_named_as_it_was() -> None:
    bare = "- [ ] [#REPLYX] **Reply to Alex** — today\n- [ ] [#RTALL] **Ship it** — x\n- [ ] [#KIDA] **First part**\n"
    assert _carried(bare) == [
        "[#KIDA] lost its line `- estimate: 2h`",
        "[#REPLYX] lost its line `- estimate: 45m (raw: 30m, kind: comms)`",
        "[#REPLYX] lost its line `- block: 2026-09-30 10:00-10:45 (event: abc123)`",
        "[#REPLYX] lost its line `- Topic: #STRM`",
        "[#REPLYX] lost its line `- Parent: #RTALL`",
    ]


def test_a_topic_or_parent_that_is_gone_is_not_missed() -> None:
    before = {"REPLYX": {"topic": "STRM", "parent": "RTALL"}}
    bare = "- [ ] [#REPLYX] **Reply to Alex** — today\n"
    assert _carried(bare, before=before, topics=()) == []
    assert _carried(bare + "- [x] [#RTALL] **Ship it** — done\n", before=before, topics=()) == []
    # Filed under another topic or parent on purpose: only a lost line is named.
    moved = bare + "  - Topic: #OTHR\n  - Parent: #NEWP\n- [ ] [#RTALL] **Ship it**\n"
    assert _carried(moved, before=before) == []


def test_a_finished_task_keeps_its_plan_until_the_time_is_logged() -> None:
    done = "- [x] [#REPLYX] **Reply to Alex** — sent\n"
    plan = {"estimate": "45m", "block": "2026-09-30 10:00-10:45"}
    assert len(_carried(done, before={"REPLYX": plan})) == 2
    assert _carried(done, before={"REPLYX": {**plan, "actual": "1h (2026-09-30)"}}) == []
    assert _carried(done, before={"REPLYX": {"topic": "STRM"}}) == []


def test_a_task_that_left_is_continuitys_to_name() -> None:
    assert _carried("- [ ] [#OTHER] **Else** — x\n") == []


def test_a_broken_record_is_ignored() -> None:
    assert _carried(OPEN, before={"REPLYX": "x", "KIDA": {"estimate": 3}}) == []


@pytest.mark.parametrize(
    "entry",
    [
        "- [x] [#AAA1] **Send it** — sent\n  - Evidence: Alex said so at 09:10",
        "- [x] [#AAA1] **Send it** — sent\n\n  - evidence: checked by Alex",
        "- [x] [#AAA1] **Send it** — merged in example-org/api#40",
        "- [x] [#AAA1] **Send it** — merged into [#BBB2]",
        "- [x] [#AAA1] **Send it** — PROJ-12 is Done",
        "- [x] [#AAA1] **Send it** — commit 1a2b3c4d",
        "- [x] [#AAA1] **Send it** — [thread](https://example.com/1)",
        "- [x] [#AAA1] **Send it** — see [[projects/widgets]]",
    ],
)
def test_any_kind_of_evidence_will_do(entry: str) -> None:
    assert closure_problems(_lines(entry + "\n- [ ] [#CCC3] **Next**"), before={"AAA1"}) == []


def test_a_closure_without_evidence_is_named_once() -> None:
    lines = _lines("- [x] [#AAA1] **Send it** — sent\n- [x] [#BBB2] **Other** — [link](https://example.com)\n")
    assert closure_problems(lines, before={"AAA1", "BBB2"}) == ["[#AAA1] is checked with no evidence"]


def test_only_todays_closures_need_evidence() -> None:
    lines = _lines(
        "- [x] [#OLD9] **Closed on an earlier day** — done\n"
        "- [x] [#AAA1] **A round of it** — done\n- [ ] [#AAA1] **The next round** — later\n"
        "- [ ] [#BBB2] **Parent** — x\n  - [x] [#STEP] **A step** — done\n"
    )
    assert closure_problems(lines, before={"AAA1", "BBB2", "STEP"}) == []


def test_only_a_mark_done_is_credited() -> None:
    lines = _lines("- [x] [#AAA1] **Send it** — sent\n  - Evidence: x\n")
    rows = [{"delegate": "helper", "op": "snooze", "tag": "AAA1"}]
    assert closure_problems(lines, before={"AAA1"}, delegate_changes=rows) == []


def test_the_record_is_taken_from_the_newest_file_and_the_backlog(tmp_path: Path) -> None:
    """Before the day's file exists it is the file that will be carried; after, today's own, re-planned or not."""
    folder = tmp_path / "action-items"
    folder.mkdir()
    (folder / "backlog.md").write_text("- [ ] [#BKL1] **Later**\n  - Topic: #STRM\n", encoding="utf-8")
    (folder / "action-items-2026-09-28.md").write_text(OPEN, encoding="utf-8")
    day = date(2026, 9, 30)
    assert get_task_lines_before(tmp_path, day) == {**BEFORE, "BKL1": {"topic": "STRM"}}
    (folder / "action-items-2026-09-30.md").write_text("- [ ] [#REPLYX] **Reply**\n  - estimate: 1h\n", "utf-8")
    assert get_task_lines_before(tmp_path, day) == {"REPLYX": {"estimate": "1h"}, "BKL1": {"topic": "STRM"}}
    assert get_task_lines_before(tmp_path / "nowhere", day) == {}
