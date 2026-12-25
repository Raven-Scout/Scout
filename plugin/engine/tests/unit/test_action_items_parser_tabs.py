"""A tab is one indent level, as two spaces are: both give the same tasks and details."""

from __future__ import annotations

import dataclasses
import datetime as dt
from pathlib import Path
from typing import Any

import pytest

from scout.action_items.backfill import backfill_prefixes
from scout.action_items.day_counts import day_counts
from scout.action_items.materialize import materialize
from scout.action_items.parser import parse_lines

SPACED = """\
## 🔴 Urgent
- [ ] [#TASKA] 🔴 **Review the vendor contract**
  - Ask Priya about clause 4
  - [ ] Send the redlines
    - State: doing
    - a note on the sub-task
  - https://example.com/contract and [[vendor]]
  - **[TUI note 10:00]** called Sam
  - State: waiting
- [ ] [#TASKB] 🟡 Reply to Alex

## Done
- [x] [#TASKC] Submit the report
  - sent on Monday
"""
TABBED = SPACED.replace("  -", "\t-").replace("  \t", "\t\t")


def _parsed(text: str) -> list[dict[str, Any]]:
    return [dataclasses.asdict(item) for item in parse_lines(text.splitlines())]


def test_the_tabbed_text_is_the_spaced_one_with_tabs() -> None:
    assert "  " not in TABBED
    assert TABBED.replace("\t", "  ") == SPACED


def test_tabs_and_two_spaces_parse_the_same() -> None:
    assert _parsed(TABBED) == _parsed(SPACED)


def test_tabbed_lines_stay_with_their_task() -> None:
    items = parse_lines(TABBED.splitlines())
    assert [i.short_prefix for i in items] == ["TASKA", "TASKB", "TASKC"]
    task = items[0]
    assert task.details == [
        "- Ask Priya about clause 4",
        "- [ ] Send the redlines",
        "- a note on the sub-task",
        "- https://example.com/contract and [[vendor]]",
    ]
    assert task.context_links == ["https://example.com/contract", "kb://vendor"]
    assert task.notes == ["- **[TUI note 10:00]** called Sam"]
    assert task.fields.state == "waiting"


@pytest.mark.parametrize(
    ("indent", "own_task"),
    [("", True), (" ", True), ("  ", False), ("   ", False), ("\t", False), (" \t", False), ("\t\t", False)],
)
def test_how_deep_a_line_must_be_to_belong_to_the_task_above(indent: str, own_task: bool) -> None:
    items = parse_lines(["## To Do", "- [ ] Main", f"{indent}- [ ] Second"])
    assert [i.title for i in items] == (["Main", "Second"] if own_task else ["Main"])


def test_a_tabbed_line_with_no_task_above_it_is_still_a_task() -> None:
    assert [i.title for i in parse_lines(["## To Do", "\t- [ ] Alone"])] == ["Alone"]


def _vault(root: Path, text: str) -> tuple[Path, Path]:
    folder = root / "action-items"
    folder.mkdir(parents=True)
    daily = folder / "action-items-2026-07-05.md"
    daily.write_text("# Action Items — Sunday, Jul 5, 2026\n\n" + text, encoding="utf-8")
    return root, daily


def test_carrying_a_tabbed_file_into_the_next_day_keeps_its_tasks(tmp_path: Path) -> None:
    carried = {}
    for name, text in (("tabs", TABBED), ("spaces", SPACED)):
        vault, _ = _vault(tmp_path / name, text)
        created = materialize(data_dir=vault, date=dt.date(2026, 7, 6))
        assert created is not None
        carried[name] = created.read_text(encoding="utf-8")
    assert _parsed(carried["tabs"]) == _parsed(carried["spaces"])
    tasks = [i.short_prefix for i in parse_lines(carried["tabs"].splitlines()) if i.short_prefix]
    assert tasks == ["TASKA", "TASKB", "TASKC"]
    for line in TABBED.splitlines():
        assert line in carried["tabs"].splitlines()


def test_the_run_counts_a_tabbed_sub_task_with_its_task(tmp_path: Path) -> None:
    counts = [
        day_counts(_vault(tmp_path / name, text)[0], dt.date(2026, 7, 5))
        for name, text in (("tabs", TABBED), ("spaces", SPACED))
    ]
    assert counts[0] == counts[1]
    assert counts[0]["open"] == 2


def test_backfill_gives_no_tag_to_a_tabbed_sub_task(tmp_path: Path) -> None:
    vault, daily = _vault(tmp_path, TABBED)
    before = daily.read_text(encoding="utf-8")
    assert backfill_prefixes(target=daily, data_dir=vault) == []
    assert daily.read_text(encoding="utf-8") == before
