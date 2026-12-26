"""Task entities' ``surface_rule`` applied to today (#931 part 2): the date arithmetic the action-items
phase's surface-rule steps used to leave to every run."""

from __future__ import annotations

import datetime as dt
import json
from typing import Any

import pytest

from scout.action_items.surface_rules import MAX_LIVE, MAX_MUTED, evaluate, surface_triggers, window_days

TODAY = dt.date(2026, 12, 13)


def _task(rule: Any = None, **fields: Any) -> dict[str, Any]:
    row = {"name": "Renew the permit", "type": "task", "status": "open", "path": "knowledge-base/personal/t.md"}
    row["visibility"] = "private"
    if rule is not None:
        row["surface_rule"] = rule
    row.update(fields)
    return row


@pytest.mark.parametrize(
    ("condition", "days"),
    [
        ("final week before the deadline", 7),
        ("last 2 weeks before return_date", 14),
        ("final two weeks before the trip", 14),
        ("within 10 days of deadline", 10),
        ("3 days before the deadline", 3),
        ("in the final 5 days", 5),
        ("T-3", 3),
        ("T - 1", 1),
        ("2 weeks before the deadline", 14),
        ("within two weeks of return_date", 14),
        ("within a week of the deadline", 7),
        ("ten days out", 10),
        ("a week prior to the trip", 7),
        ("in the last three days", 3),
        ("schedule change on the booking", None),
        ("budget over 80%", None),
    ],
)
def test_window_days(condition: str, days: int | None) -> None:
    assert window_days(condition) == days


def test_no_rule_surfaces_daily_and_is_not_listed() -> None:
    assert evaluate(_task(), TODAY) is None
    assert evaluate(_task({"default": "surface_daily"}), TODAY) is None
    assert evaluate(_task({"windows": []}), TODAY) is None  # default absent: surface_daily


def test_a_window_covering_today_is_live_at_its_priority_and_label() -> None:
    rule = {"default": "do_not_surface", "windows": [{"from": "2026-12-10", "to": "2026-12-20", "surface": "🔴"}]}
    rule["windows"].append({"from": dt.date(2026, 12, 13), "to": dt.date(2026, 12, 13), "task": "Book the slot"})
    row = evaluate(_task(rule), TODAY)
    assert row is not None
    assert row["verdict"] == "live" and row["surface"] == "🔴" and row["label"] == "Book the slot"
    assert row["why"] == ["window 2026-12-10..2026-12-20", "window 2026-12-13..2026-12-13"]


def test_window_edges_are_inclusive_and_open_ends_count() -> None:
    for window in ({"from": "2026-12-13", "to": "2026-12-14"}, {"from": "2026-12-01", "to": "2026-12-13"}):
        row = evaluate(_task({"default": "do_not_surface", "windows": [window]}), TODAY)
        assert row is not None and row["verdict"] == "live" and row["surface"] == "🟡"
    row = evaluate(_task({"default": "do_not_surface", "windows": [{"to": "2026-12-31"}]}), TODAY)
    assert row is not None and row["why"] == ["window …..2026-12-31"]
    for window in ({"from": "2026-12-14", "to": "2026-12-20"}, {"from": "2026-12-01", "to": "2026-12-12"}):
        row = evaluate(_task({"default": "do_not_surface", "windows": [window]}), TODAY)
        assert row is not None and row["verdict"] == "muted"


def test_a_deadline_trigger_fires_inside_its_window_and_forces_red() -> None:
    rule = {"default": "do_not_surface", "always_visible_if": ["final week before the deadline"]}
    for deadline, fires in (("2026-12-13", True), ("2026-12-20", True), ("2026-12-21", False), ("2026-12-12", False)):
        row = evaluate(_task(rule, deadline=deadline), TODAY)
        assert row is not None
        assert (row["verdict"] == "live") is fires, deadline
        if fires:
            assert row["surface"] == "🔴" and row["past_due"] is False
            assert row["days_to_deadline"] == (dt.date.fromisoformat(deadline) - TODAY).days


def test_a_trigger_uses_the_date_field_it_names() -> None:
    rule = {"default": "do_not_surface", "always_visible_if": ["final week before return_date"]}
    row = evaluate(_task(rule, deadline="2027-03-01", return_date=dt.date(2026, 12, 16)), TODAY)
    assert row is not None and row["verdict"] == "live"
    assert row["why"] == ["always_visible_if: final week before return_date (return_date 2026-12-16, 3 days left)"]
    assert row["deadline"] == "2027-03-01" and row["days_to_deadline"] == 78


def test_a_trigger_names_a_field_with_spaces() -> None:
    rule = {"default": "do_not_surface", "always_visible_if": ["3 days before the return date"]}
    row = evaluate(_task(rule, return_date="2026-12-15"), TODAY)
    assert row is not None and row["verdict"] == "live"


def test_an_event_trigger_is_left_for_the_run_to_judge() -> None:
    rule = {"default": "do_not_surface", "always_visible_if": ["schedule change on the booking"]}
    row = evaluate(_task(rule), TODAY)
    assert row is not None and row["verdict"] == "judge"
    assert row["unevaluated"] == ["schedule change on the booking"]


def test_a_deadline_trigger_with_no_date_is_judged() -> None:
    rule = {"default": "do_not_surface", "always_visible_if": ["final week before the deadline"]}
    row = evaluate(_task(rule), TODAY)
    assert row is not None and row["verdict"] == "judge"


def test_a_live_task_keeps_its_unevaluated_conditions() -> None:
    rule = {
        "default": "do_not_surface",
        "windows": [{"from": "2026-12-01", "to": "2026-12-31"}],
        "always_visible_if": "budget over 80%",
    }
    row = evaluate(_task(rule), TODAY)
    assert row is not None and row["verdict"] == "live" and row["surface"] == "🟡"
    assert row["unevaluated"] == ["budget over 80%"]


def test_a_past_due_task_says_so() -> None:
    rule = {"default": "do_not_surface", "windows": [{"from": "2026-12-01", "to": "2026-12-31"}]}
    row = evaluate(_task(rule, deadline="2026-12-10"), TODAY)
    assert row is not None and row["past_due"] is True and row["days_to_deadline"] == -3


def test_malformed_windows_are_judged_not_guessed() -> None:
    rule = {"default": "do_not_surface", "windows": ["next spring", {"from": "soon", "to": "2026-12-31"}]}
    row = evaluate(_task(rule), TODAY)
    assert row is not None and row["verdict"] == "judge"
    assert row["unevaluated"][0] == "window next spring"
    assert row["unevaluated"][1].startswith("window {")


def test_a_single_window_mapping_is_read() -> None:
    rule = {"default": "do_not_surface", "windows": {"from": "2026-12-01", "to": "2026-12-31"}}
    row = evaluate(_task(rule), TODAY)
    assert row is not None and row["verdict"] == "live"


def test_surface_daily_with_a_live_window_is_listed_live() -> None:
    rule = {"default": "surface_daily", "windows": [{"from": "2026-12-01", "to": "2026-12-31", "surface": "🟢"}]}
    row = evaluate(_task(rule), TODAY)
    assert row is not None and row["verdict"] == "live" and row["surface"] == "🟢"


def test_digest_sorts_and_skips_finished_tasks() -> None:
    muted = {"default": "do_not_surface", "windows": [{"from": "2027-01-01", "to": "2027-01-31"}]}
    window = {"default": "do_not_surface", "windows": [{"from": "2026-12-01", "to": "2026-12-31"}]}
    forced = {"default": "do_not_surface", "always_visible_if": ["T-3"]}
    tasks = [
        _task(window, name="Window", path="b.md", visibility="normal"),
        _task(forced, name="Forced", path="c.md", deadline="2026-12-15"),
        _task(muted, name="Muted", path="a.md"),
        _task(window, name="Done", path="d.md", status="Completed"),
        _task(name="Daily", path="e.md"),
        _task({"default": "do_not_surface", "always_visible_if": ["schedule change"]}, path="f.md"),
    ]
    digest = surface_triggers(tasks, TODAY)
    assert digest["date"] == "2026-12-13"
    assert [r["path"] for r in digest["live"]] == ["c.md", "b.md"]
    assert digest["live"][1]["visibility"] == "normal" and digest["live"][0]["visibility"] == "private"
    assert [r["path"] for r in digest["judge"]] == ["f.md"]
    assert digest["muted"] == ["a.md"]
    assert digest["counts"] == {"live": 2, "judge": 1, "muted": 1}
    assert digest["truncated"] is False


def test_an_odd_task_is_judged_and_the_others_still_counted(monkeypatch: pytest.MonkeyPatch) -> None:
    real = evaluate

    def flaky(task: dict[str, Any], today: dt.date) -> dict[str, Any] | None:
        if task["path"] == "bad.md":
            raise RuntimeError("boom")
        return real(task, today)

    monkeypatch.setattr("scout.action_items.surface_rules.evaluate", flaky)
    window = {"default": "do_not_surface", "windows": [{"from": "2026-12-01", "to": "2026-12-31"}]}
    digest = surface_triggers([_task(window, path="bad.md"), _task(window, path="ok.md")], TODAY)
    assert digest["judge"] == [
        {"name": "Renew the permit", "path": "bad.md", "unevaluated": ["surface_rule could not be read"]}
    ]
    assert [r["path"] for r in digest["live"]] == ["ok.md"]


def test_the_digest_is_bounded() -> None:
    window = {"default": "do_not_surface", "windows": [{"from": "2026-12-01", "to": "2026-12-31", "task": "x" * 500}]}
    muted = {"default": "do_not_surface"}
    tasks = [_task(window, name="n" * 500, path=f"live-{i}.md") for i in range(200)]
    tasks += [_task(muted, path=f"muted-{i}.md") for i in range(200)]
    digest = surface_triggers(tasks, TODAY)
    assert len(digest["live"]) == MAX_LIVE and len(digest["muted"]) == MAX_MUTED
    assert digest["truncated"] is True and digest["counts"]["live"] == 200
    assert all(len(r["name"]) <= 120 and len(r["label"]) <= 120 for r in digest["live"])
    assert len(json.dumps(digest, ensure_ascii=False).encode()) < 16_000


def test_datetime_values_count_as_dates() -> None:
    rule = {"default": "do_not_surface", "always_visible_if": ["T-1"]}
    row = evaluate(_task(rule, deadline=dt.datetime(2026, 12, 14, 9, 0)), TODAY)
    assert row is not None and row["verdict"] == "live" and row["deadline"] == "2026-12-14"


def test_another_date_field_the_condition_doesnt_name_is_ignored() -> None:
    rule = {"default": "do_not_surface", "always_visible_if": ["final week before the deadline"]}
    row = evaluate(_task(rule, created_date="2026-12-01", deadline="2026-12-18"), TODAY)
    assert row is not None and row["verdict"] == "live"
    assert row["why"] == ["always_visible_if: final week before the deadline (deadline 2026-12-18, 5 days left)"]


def test_a_daily_task_with_an_event_trigger_is_judged_not_dropped() -> None:
    """A ``surface_daily`` task whose ``always_visible_if`` hangs on an event must still reach the run:
    it surfaces anyway, and that event firing is what forces it to 🔴 (review of #1066)."""
    for rule in (
        {"default": "surface_daily", "always_visible_if": ["schedule change on the flight"]},
        {"always_visible_if": ["schedule change on the flight"]},  # default absent: surface_daily
    ):
        row = evaluate(_task(rule), TODAY)
        assert row is not None and row["verdict"] == "judge" and row["default"] == "surface_daily"
        assert row["unevaluated"] == ["schedule change on the flight"]
    digest = surface_triggers([_task({"always_visible_if": ["schedule change on the flight"]})], TODAY)
    assert [r["path"] for r in digest["judge"]] == ["knowledge-base/personal/t.md"]
    assert digest["counts"] == {"live": 0, "judge": 1, "muted": 0}


def test_a_daily_task_whose_date_trigger_is_decided_is_not_listed() -> None:
    rule = {"default": "surface_daily", "always_visible_if": ["2 weeks before the deadline"]}
    assert evaluate(_task(rule, deadline="2027-02-01"), TODAY) is None
    row = evaluate(_task(rule, deadline="2026-12-20"), TODAY)
    assert row is not None and row["verdict"] == "live" and row["surface"] == "🔴"
    row = evaluate(_task(rule), TODAY)  # no date to measure from: the run decides
    assert row is not None and row["verdict"] == "judge" and row["default"] == "surface_daily"


def test_a_muted_task_says_its_default() -> None:
    rule = {"default": "do_not_surface", "always_visible_if": ["schedule change on the booking"]}
    row = evaluate(_task(rule), TODAY)
    assert row is not None and row["default"] == "do_not_surface"
