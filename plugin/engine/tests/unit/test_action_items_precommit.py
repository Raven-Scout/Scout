"""`scoutctl action-items precommit`: every pre-commit check on today's action items in one call (#931).

Each check passes on a clean synthetic vault and fails (or warns, or can't run) on one seeded fault;
the others keep running, the order is fixed, and the exit code says what the run does next.

Fixtures are anonymized per CLAUDE.md; every `[#TAG]` here is invented.
"""

from __future__ import annotations

import datetime as dt
import inspect
import json
from pathlib import Path
from typing import Any

import pytest
from typer.testing import CliRunner

from scout.action_items import cli as ai_cli
from scout.action_items import precommit
from scout.action_items.cli import app
from scout.action_items.past_due import past_due_tasks
from scout.action_items.precommit import (
    CHECKS,
    ERROR,
    FAIL,
    PASS,
    SKIPPED,
    WARN,
    CheckSpec,
    checked_row_problems,
    enabled_connectors,
    layout_problems,
    parent_problems,
    render,
    run_precommit,
    tag_problems,
)

TODAY = "2026-04-15"
YESTERDAY = "2026-04-14"
ORDER = [
    "tags",
    "checked-rows",
    "layout",
    "parents",
    "continuity",
    "closures",
    "carried-lines",
    "dismissed",
    "review-requests",
    "tier-ceiling",
    "demotion",
    "titles",
    "linear-delta",
    "red-polls",
    "size",
]
CONFIG = "platform: macos\nconnectors:\n  enabled: [linear, slack]\n"
RUN_NOTES = "## 🪵 Run notes & connector availability\n\n- **2026-04-15 07:40 UTC** (morning-briefing) — ok\n"
TASK = "- [ ] [#AAA1] **Reply to Alex about the survey** — she asked Monday\n"
PR_40 = {
    "number": 40,
    "title": "Drop the old auth header from the docs",
    "repository": {"nameWithOwner": "example-org/api", "name": "api"},
}
PROJ_1212 = {
    "identifier": "PROJ-1212",
    "title": "Ship the catalog search",
    "url": "https://linear.app/example-org/issue/PROJ-1212",
    "state": "In Review",
    "actions": ["moved In Progress → In Review"],
    "last_at": "2026-04-15T05:00:00Z",
}
WIDGETS = {
    "project": "Widgets launch",
    "path": "knowledge-base/projects/widgets/widgets.md",
    "visibility": "normal",
    "channels": [{"id": "C0123456789", "name": "#widgets-launch"}],
}

runner = CliRunner()


def _daily_text(day: str, red: str = TASK, yellow: str = "", done: str = "", notes: str = "") -> str:
    return (
        f"# Action Items — {day}\n\n## 🔴 Urgent\n\n{red}\n## 🟡 To Do\n\n{yellow}\n## 🟢 Watching\n\n"
        f"## 🅿️ Parked\n\n## ✅ Recently Completed\n\n{done}\n## 📋 Scout Digest — {day} (07:40)\n\n"
        "### Your Linear Activity\n\n" + RUN_NOTES + notes
    )


def _write_today(vault: Path, **kw: str) -> None:
    (vault / "action-items" / f"action-items-{TODAY}.md").write_text(_daily_text(TODAY, **kw), encoding="utf-8")


def _context(vault: Path, **over: Any) -> None:
    data: dict[str, Any] = {
        "generated_at": f"{TODAY}T07:00:00",
        "session_type": "morning-briefing",
        "pr_review_requested": [],
        "past_due_tasks": [],
        "linear_own_activity": [],
        "linear_own_activity_since": "2026-04-14T17:00:00Z",
        "linear_own_activity_status": "fetched",
        "red_project_channels": [],
        "run_notes_before": [],
        "linear_report_before": [],
    }
    data.update(over)
    (vault / ".scout-cache" / "session-context.json").write_text(json.dumps(data), encoding="utf-8")


@pytest.fixture
def vault(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    v = tmp_path / "Scout"
    (v / "action-items" / "context").mkdir(parents=True)
    (v / ".scout-cache").mkdir()
    (v / "scout-config.yaml").write_text(CONFIG, encoding="utf-8")
    (v / "action-items" / f"action-items-{YESTERDAY}.md").write_text(_daily_text(YESTERDAY), encoding="utf-8")
    _write_today(v)
    _context(v)
    monkeypatch.setenv("SCOUT_DATA_DIR", str(v))
    monkeypatch.delenv("SCOUT_MODE", raising=False)
    return v


def _run(vault: Path, *extra: str) -> tuple[int, str]:
    result = runner.invoke(app, ["precommit", "--data-dir", str(vault), "--date", TODAY, *extra])
    return result.exit_code, result.stdout


def _report(vault: Path, *extra: str) -> tuple[int, dict[str, Any]]:
    code, out = _run(vault, "--json", *extra)
    return code, json.loads(out)


def _statuses(vault: Path, *extra: str) -> tuple[int, dict[str, str]]:
    code, report = _report(vault, *extra)
    return code, {c["name"]: c["status"] for c in report["checks"]}


def _only(statuses: dict[str, str], name: str, status: str) -> None:
    """``name`` has ``status`` and every other check that ran passed."""
    assert statuses[name] == status, statuses
    assert all(s == PASS for n, s in statuses.items() if n != name), statuses


# ----- the clean run and the order ---------------------------------------------


def test_a_clean_vault_passes_every_check_in_order(vault: Path) -> None:
    code, out = _run(vault)
    assert code == 0, out
    assert out.startswith(f"precommit: 15 checks on {TODAY}: all clear\n")
    rows = [line.split()[1].rstrip(":") for line in out.splitlines()[1:] if line.startswith("  pass")]
    assert rows == ORDER
    assert "Run notes entry" not in out and "FAIL" not in out


def test_the_order_is_structure_then_tasks_then_placement_then_reports_then_size() -> None:
    assert [c.name for c in CHECKS] == ORDER


@pytest.mark.parametrize("spec", [c for c in CHECKS if c.command], ids=lambda c: c.name)
def test_each_wrapped_check_is_the_registered_command(spec: CheckSpec) -> None:
    """The in-process call reaches the same function `scoutctl action-items <command>` runs."""
    registered = {c.name: c.callback for c in app.registered_commands}
    func = registered[spec.command]
    assert func is not None
    assert func is getattr(ai_cli, func.__name__)
    params = set(inspect.signature(func).parameters)
    assert {"date", "data_dir", "json_out"} <= params


# ----- each check failing --------------------------------------------------------


def test_an_untagged_task_line_fails_tags_and_the_rest_still_run(vault: Path) -> None:
    _write_today(vault, red=TASK + "- [ ] **Book the venue** — before Friday\n")
    code, out = _run(vault)
    assert code == 1
    assert "  FAIL          tags: 1 problem with task tags:" in out
    assert "line 6 has no [#TAG]: - [ ] **Book the venue** — before Friday" in out
    assert "backfill-prefixes" in out
    assert out.rstrip().endswith("then run `scripts/scoutctl action-items precommit` again.")
    assert sum(line.startswith("  pass") for line in out.splitlines()) == 14


def test_a_fenced_example_is_not_a_task_and_line_numbers_are_the_files(vault: Path) -> None:
    fence = "```\n- [ ] **an example in a fence** — not a task\n```\n"
    _write_today(vault, red=TASK + fence + "- [ ] **Book the venue** — before Friday\n")
    code, out = _run(vault)
    assert code == 1
    assert "line 9 has no [#TAG]: - [ ] **Book the venue**" in out
    assert "an example in a fence" not in out


def test_a_tag_on_two_open_tasks_fails_tags(vault: Path) -> None:
    _write_today(vault, red=TASK, yellow="- [ ] [#AAA1] **Another task** — later\n")
    code, statuses = _statuses(vault)
    assert code == 1
    _only(statuses, "tags", FAIL)


def test_a_checked_row_outside_recently_completed_fails(vault: Path) -> None:
    _write_today(vault, red=TASK + "- [x] [#BBB2] **Send the deck** — sent\n")
    code, out = _run(vault)
    assert code == 1
    assert "checked-rows: 1 checked row outside ✅ Recently Completed:" in out
    assert "sits under ## 🔴 Urgent" in out


def test_a_task_lost_on_a_day_another_is_added_fails_continuity(vault: Path) -> None:
    _write_today(vault, red="- [ ] [#CCC3] **Draft the plan** — today\n")
    code, out = _run(vault)
    assert code == 1
    assert "  FAIL          continuity: open rows 1" in out
    assert "        Open before, now gone: [#AAA1]" in out


def test_a_dropped_task_fails_continuity(vault: Path) -> None:
    _write_today(vault, red="")
    code, report = _report(vault)
    assert code == 1
    statuses = {c["name"]: c["status"] for c in report["checks"]}
    _only(statuses, "continuity", FAIL)
    continuity = report["checks"][ORDER.index("continuity")]
    assert continuity["command"] == "check-continuity"
    assert "Open before, now gone: [#AAA1]" in continuity["output"]


def test_a_closed_task_needs_its_evidence(vault: Path) -> None:
    ticked = "- [x] [#AAA1] **Reply to Alex about the survey** — replied\n"
    _write_today(vault, red="", done=ticked)
    code, out = _run(vault)
    assert code == 1
    assert "  FAIL          closures: 1 problem with tasks closed today:" in out
    assert "[#AAA1] is checked with no evidence" in out and "put it back in its section" in out
    _write_today(vault, red="", done=ticked + "  - Evidence: Alex checked it at 09:10\n")
    assert _run(vault)[0] == 0


def test_an_agents_check_is_credited_to_it(vault: Path) -> None:
    _context(vault, delegate_changes=[{"delegate": "helper", "op": "mark-done", "tag": "AAA1", "commit": "0f" * 20}])
    ticked = "- [x] [#AAA1] **Reply to Alex about the survey** — replied\n  - Evidence: commit 0f0f0f0f\n"
    _write_today(vault, red="", done=ticked)
    code, out = _run(vault)
    assert code == 1 and "[#AAA1] was checked by delegate-helper, and its entry doesn't say so" in out
    _write_today(vault, red="", done=ticked + "  - Completed by: delegate-helper\n")
    assert _run(vault)[0] == 0


PLANNED = {"estimate": "45m (raw: 30m, kind: comms)", "block": "2026-04-15 10:00-10:45 (event: abc123)"}


@pytest.mark.parametrize(
    ("under", "problem"),
    [
        (
            "  - estimate: 45m (raw: 30m, kind: comms)\n",
            "lost its line `- block: 2026-04-15 10:00-10:45 (event: abc123)`",
        ),
        (
            "  - estimate: 1h\n  - block: 2026-04-15 10:00-10:45 (event: abc123)\n",
            "had `- estimate: 45m (raw: 30m, kind: comms)`, now `- estimate: 1h`",
        ),
    ],
)
def test_a_lost_or_changed_plan_marker_fails_carried_lines(vault: Path, under: str, problem: str) -> None:
    _context(vault, task_lines_before={"AAA1": PLANNED})
    _write_today(vault, red=TASK + under)
    code, out = _run(vault)
    assert code == 1 and "  FAIL          carried-lines: 1 machine line lost or changed:" in out
    assert problem in out
    _write_today(vault, red=TASK + "".join(f"  - {k}: {v}\n" for k, v in PLANNED.items()))
    assert _run(vault)[0] == 0
    _write_today(vault, red=TASK + under, notes="  - Carry change [#AAA1] — Alex asked for a new plan\n")
    assert _run(vault)[0] == 0


def test_a_dismissed_entry_that_is_back_fails(vault: Path) -> None:
    url = "https://github.com/example-org/web/tree/reattach"
    (vault / "action-items" / "dismissed.md").write_text(f"# Dismissed\n\n- {url}\n", encoding="utf-8")
    entry = f"\n## 🧹 Loose ends\n\n- [Delete the merged branch]({url})\n"
    _write_today(vault, yellow=entry)
    code, out = _run(vault)
    assert code == 1 and "  FAIL          dismissed: 1 dismissed entry is back:" in out
    assert "was dismissed by the user: - [Delete the merged branch]" in out and "Delete each one." in out
    _write_today(vault, yellow="- [ ] [#BRAN] **Delete the merged branch** — see [it](" + url + ")\n")
    assert _run(vault)[0] == 0  # it closes only the entry, never a task for the same link


def test_an_unplaced_review_request_fails(vault: Path) -> None:
    _context(vault, pr_review_requested=[PR_40])
    code, statuses = _statuses(vault)
    assert code == 1
    _only(statuses, "review-requests", FAIL)


def test_a_far_deadline_in_red_fails_the_tier_ceiling(vault: Path) -> None:
    _write_today(vault, red="- [ ] [#AAA1] **Reply to Alex about the survey** — due 2026-06-30\n")
    code, out = _run(vault)
    assert code == 1
    assert "  FAIL          tier-ceiling: 1 task off the deadline-distance ceiling:" in out


def test_a_step_down_left_in_red_fails_demotion(vault: Path) -> None:
    due = (dt.date.fromisoformat(TODAY) - dt.timedelta(days=10)).isoformat()
    late = f"- [ ] [#AAA1] **Reply to Alex about the survey** — due {due}; no reply since.\n"
    (vault / "action-items" / f"action-items-{YESTERDAY}.md").write_text(
        _daily_text(YESTERDAY, red=late), encoding="utf-8"
    )
    (vault / "action-items" / f"action-items-{TODAY}.md").unlink()  # pre-fetched from the newest file: yesterday's
    _context(vault, past_due_tasks=[t.to_json() for t in past_due_tasks(vault, dt.date.fromisoformat(TODAY))[1]])
    _write_today(vault, red=late)
    code, statuses = _statuses(vault)
    assert code == 1
    _only(statuses, "demotion", FAIL)


def test_a_long_new_title_fails_titles(vault: Path) -> None:
    long_title = "Reply to Alex about the survey and also the venue and the catering and the budget for it"
    _write_today(vault, red=f"- [ ] [#AAA1] **{long_title}** — today\n")
    code, statuses = _statuses(vault)
    assert code == 1
    _only(statuses, "titles", FAIL)


def test_unreported_linear_activity_fails_linear_delta(vault: Path) -> None:
    _context(vault, linear_own_activity=[PROJ_1212])
    code, statuses = _statuses(vault)
    assert code == 1
    _only(statuses, "linear-delta", FAIL)


def test_an_unpolled_red_channel_fails_red_polls(vault: Path) -> None:
    _context(vault, red_project_channels=[WIDGETS])
    code, statuses = _statuses(vault)
    assert code == 1
    _only(statuses, "red-polls", FAIL)


def test_red_polls_passes_once_this_run_lists_the_channel(vault: Path) -> None:
    _context(vault, red_project_channels=[WIDGETS])
    _write_today(vault, notes="  - 🔴 channels polled: #widgets-launch\n")
    assert _run(vault)[0] == 0


# ----- warnings, checks that can't run, skips -------------------------------------


def test_over_budget_is_a_warning_to_note_not_a_failure(vault: Path) -> None:
    (vault / "scout-config.yaml").write_text(CONFIG + "action_items:\n  budget:\n    target_bytes: 10\n")
    code, out = _run(vault)
    assert code == 2
    assert "  warn          size: over the target:" in out
    assert "Add these lines to this run's 🪵 Run notes entry:\n  - action items over budget: " in out
    assert "FAIL" not in out


def test_a_warning_alongside_a_failure_exits_1_and_notes_after_the_fix(vault: Path) -> None:
    (vault / "scout-config.yaml").write_text(CONFIG + "action_items:\n  budget:\n    target_bytes: 10\n")
    _context(vault, red_project_channels=[WIDGETS])
    code, out = _run(vault)
    assert code == 1
    assert "1 to fix, 1 to note in 🪵 Run notes" in out
    assert "Run notes entry once the FAILs are fixed:" in out


def test_a_missing_context_cannot_run_and_says_to_prefetch(vault: Path) -> None:
    (vault / ".scout-cache" / "session-context.json").unlink()
    code, report = _report(vault)
    assert code == 2
    statuses = {c["name"]: c["status"] for c in report["checks"]}
    assert statuses["review-requests"] == ERROR and statuses["tags"] == PASS
    assert any(n.startswith("review-request check could not run: ") for n in report["notes"])
    _, out = _run(vault)
    assert "run `scripts/scoutctl pre-session data <run mode>` once" in out


def test_no_daily_file_cannot_run_the_file_checks(vault: Path) -> None:
    (vault / "action-items" / f"action-items-{TODAY}.md").unlink()
    code, report = _report(vault)
    assert code == 2
    tags = report["checks"][0]
    assert tags["status"] == ERROR and tags["note"].startswith("tag check could not run: no action-items file")


def test_connector_checks_skip_without_the_connector(vault: Path) -> None:
    (vault / "scout-config.yaml").write_text("platform: macos\n", encoding="utf-8")
    _context(vault, red_project_channels=[WIDGETS], linear_own_activity=[PROJ_1212])
    code, out = _run(vault)
    assert code == 0, out
    assert "  skip          linear-delta: Linear is not connected" in out
    assert "  skip          red-polls: Slack is not connected" in out


@pytest.mark.parametrize("how", ["option", "env"])
def test_a_weekend_briefing_skips_the_connector_checks(vault: Path, monkeypatch: pytest.MonkeyPatch, how: str) -> None:
    _context(vault, red_project_channels=[WIDGETS], linear_own_activity=[PROJ_1212])
    extra: tuple[str, ...] = ("--mode", "weekend-briefing")
    if how == "env":
        monkeypatch.setenv("SCOUT_MODE", "weekend-briefing")
        extra = ()
    code, report = _report(vault, *extra)
    assert code == 0
    assert report["mode"] == "weekend-briefing"
    skipped = [c["name"] for c in report["checks"] if c["status"] == SKIPPED]
    assert skipped == ["linear-delta", "red-polls"]
    assert report["checks"][ORDER.index("red-polls")]["summary"] == "not run on a weekend-briefing"


def test_a_weekday_mode_runs_the_connector_checks(vault: Path) -> None:
    _context(vault, red_project_channels=[WIDGETS])
    code, statuses = _statuses(vault, "--mode", "midday-consolidation")
    assert code == 1
    _only(statuses, "red-polls", FAIL)


def test_an_invalid_date_is_refused(vault: Path) -> None:
    result = runner.invoke(app, ["precommit", "--data-dir", str(vault), "--date", "2026-13-01"])
    assert result.exit_code == 2
    assert "precommit: --date: invalid date" in result.stdout


# ----- the JSON shape ---------------------------------------------------------------


def test_json_shape(vault: Path) -> None:
    _context(vault, red_project_channels=[WIDGETS])
    code, report = _report(vault)
    assert code == 1
    assert set(report) == {"schema_version", "date", "mode", "exit_code", "passed", "counts", "checks", "notes"}
    assert report["schema_version"] == 1 and report["date"] == TODAY and report["mode"] is None
    assert report["exit_code"] == 1 and report["passed"] is False
    assert report["counts"] == {"pass": 14, "fail": 1, "warn": 0, "error": 0, "skipped": 0}
    assert [c["name"] for c in report["checks"]] == ORDER
    for check in report["checks"]:
        assert set(check) == {"name", "command", "rule", "status", "exit_code", "summary", "output", "note"}
    red = report["checks"][ORDER.index("red-polls")]
    assert red["command"] == "check-red-polls" and red["exit_code"] == 1 and red["note"] is None
    assert red["summary"].startswith("1 of 1 🔴 project channels are not listed as polled")
    assert report["checks"][0]["command"] is None


# ----- the engine pieces -----------------------------------------------------------


def test_tag_problems() -> None:
    lines = [
        "## 🔴 Urgent",
        "- [ ] [#AAA1] **One** — a",
        "  - [ ] sub-step without a tag",
        "- [x] [#AAA1] **One, closed earlier** — done",
        "- [ ] 🔴 [#BBB2] **A priority emoji before the tag hides it from the parser** — b",
        "- [ ] [#BBB2] **Two** — c",
        "- [ ] [#555] **A GitHub ref is not a tag** — d",
        "- not a task line",
        "- [ ] ✅ [#BBB2] **The parser strips a status emoji, so this is BBB2 again** — e",
    ]
    long_line = "- [ ] **" + "x" * 100 + "**"
    assert tag_problems([*lines, long_line]) == [
        "line 3 has no [#TAG]: - [ ] sub-step without a tag",
        "line 5 has no [#TAG]: - [ ] 🔴 [#BBB2] **A priority emoji before the tag hides it from the parser** — b",
        "line 7 has no [#TAG]: - [ ] [#555] **A GitHub ref is not a tag** — d",
        "line 10 has no [#TAG]: " + long_line[:79] + "…",
        "[#BBB2] is on 2 open tasks: each task has its own tag",
    ]


def test_checked_row_problems() -> None:
    lines = [
        "- [x] [#TOP1] **Before any section** — done",
        "## 🔴 Urgent",
        "- [X] [#RED1] **Closed in place** — done",
        "- [x] [#RED2] **Kept on purpose** — _(kept intentionally — Alex reopens it Monday)_",
        "## ✅ Recently Completed",
        "- [x] [#OK1] **Fine** — done",
        "## 📋 Scout Digest",
        "  - [x] [#DIG1] **Nested** — done",
    ]
    assert checked_row_problems(lines) == [
        "line 1 is checked but sits under the top of the file: - [x] [#TOP1] **Before any section** — done",
        "line 3 is checked but sits under ## 🔴 Urgent: - [X] [#RED1] **Closed in place** — done",
        "line 8 is checked but sits under ## 📋 Scout Digest: - [x] [#DIG1] **Nested** — done",
    ]


@pytest.mark.parametrize(
    ("config", "expected"),
    [
        ("connectors:\n  enabled: [linear, slack]\n", {"linear", "slack"}),
        ("connectors:\n  enabled: linear\n", set()),
        ("connectors: [linear]\n", set()),
        ("platform: macos\n", set()),
        ("connectors:\n  enabled: [linear, 3]\n", {"linear"}),
    ],
)
def test_enabled_connectors(tmp_path: Path, config: str, expected: set[str]) -> None:
    (tmp_path / "scout-config.yaml").write_text(config, encoding="utf-8")
    assert enabled_connectors(tmp_path) == expected


def test_a_check_that_crashes_is_reported_and_the_rest_still_run(vault: Path) -> None:
    def boom(ctx: precommit.Context) -> tuple[int, str]:
        raise RuntimeError("disk on fire")

    checks = (CheckSpec("boom", "a rule", "boom check could not run", boom), CHECKS[0])
    report = run_precommit(data_dir=vault, day=TODAY, checks=checks, connectors=set())
    assert [r.status for r in report.results] == [ERROR, PASS]
    assert report.notes == ["boom check could not run: RuntimeError: disk on fire"]
    assert report.exit_code == 2


def test_an_unexpected_exit_code_or_silence_still_reads_as_could_not_run(vault: Path) -> None:
    checks = (
        CheckSpec("odd", "a rule", "odd check could not run", lambda ctx: (3, "")),
        CheckSpec("terse", "a rule", "terse check could not run", lambda ctx: (2, "terse: gave up\n")),
    )
    report = run_precommit(data_dir=vault, day=TODAY, checks=checks, connectors=set())
    assert [r.status for r in report.results] == [ERROR, ERROR]
    assert report.notes == ["odd check could not run: no output", "terse check could not run: terse: gave up"]
    assert report.results[0].summary == ""


def test_a_warning_with_no_numbers_still_writes_a_note(vault: Path) -> None:
    spec = CheckSpec("size", "a rule", "size check could not run", lambda ctx: (1, "size: over\n"), warn_only=True)
    report = run_precommit(data_dir=vault, day=TODAY, checks=(spec,), connectors=set())
    assert report.results[0].status == WARN
    assert report.notes == ["action items over budget: see `check-size`"]
    assert "1 to note in 🪵 Run notes" in render(report)


def test_a_tag_in_the_body_is_a_reference_not_the_lines_tag() -> None:
    """The parser reads only the tag right after the checkbox; a later `[#TAG]` names another task."""
    lines = [
        "- [ ] [#PLANREV] **Review the plan** — next step",
        "- [ ] **Ship the rollout** — after [#PLANREV] lands",
        "- [ ] [#SHIP] **Ship it** — waits on [#PLANREV]",
    ]
    assert tag_problems(lines) == ["line 2 has no [#TAG]: - [ ] **Ship the rollout** — after [#PLANREV] lands"]
    parents = _lines(
        _task("PAR") + "- [ ] **Untagged** — see [#PAR]\n  - Action: Reply\n" + _task("KIDA", "Parent: #PAR")
    )
    assert parent_problems(parents) == ["[#PAR] is an open parent with 1 open child task"]


# ----- layout: the fixed sections ------------------------------------------------------


def _lines(text: str) -> list[str]:
    return text.splitlines()


def test_layout_passes_the_fixed_order_with_free_sections_between() -> None:
    text = _daily_text(TODAY).replace("## 🟢 Watching", "## 📥 Inbox\n\n## 🟢 Watching")
    text = "## 💡 Today's Focus\n\n- **Finish X** — why\n\n" + text.replace(
        "## 🅿️ Parked", "## 🐾 Personal\n\n## 🅿️ Parked"
    )
    assert layout_problems(_lines(text)) == []


def test_layout_names_a_section_out_of_order() -> None:
    text = "## 🟡 To Do\n\n## 🔴 Urgent\n\n" + RUN_NOTES
    assert layout_problems(_lines(text)) == ["line 3: ## 🔴 Urgent comes after ## 🟡 To Do"]


def test_layout_names_a_second_copy_of_a_section() -> None:
    text = "## 🔴 Urgent\n\n## 🟡 To Do\n\n## 🔴 Urgent\n\n" + RUN_NOTES
    assert layout_problems(_lines(text)) == ["line 5: a second ## 🔴 Urgent section (the first is on line 1)"]


def test_layout_names_a_section_without_its_emoji_and_a_leftover_banner() -> None:
    text = "# Day\n**Mechanical carry-forward** — materialized at 07:00\n\n## Urgent (2)\n\n## To Do\n\n" + RUN_NOTES
    assert layout_problems(_lines(text)) == [
        "line 2: the mechanical carry-forward banner is still there",
        "line 4: ## Urgent (2) has no emoji: write ## 🔴 Urgent",
        "line 6: ## To Do has no emoji: write ## 🟡 To Do",
    ]


def test_layout_leaves_the_users_own_sections_alone() -> None:
    text = "## Urgent care visit\n\n## 📥 Inbox\n\n## Parked cars\n\n## Meetings\n\n" + RUN_NOTES
    assert layout_problems(_lines(text)) == []


def test_the_banner_layout_names_is_the_one_materialize_writes() -> None:
    from scout.action_items import materialize

    assert materialize._BANNER.startswith(precommit._CARRY_BANNER)


def test_layout_needs_a_run_notes_section() -> None:
    assert layout_problems(["## 🔴 Urgent", ""]) == ["no ## 🪵 Run notes & connector availability section"]


def test_layout_keeps_run_notes_last_and_counts_only_its_own_runs() -> None:
    runs = "".join(f"- **2026-04-1{i} 07:40 UTC** (consolidation) — ok\n" for i in range(4))
    text = (
        "## 🔴 Urgent\n\n"
        + RUN_NOTES
        + "  - Skipped review request example-org/api#40 — merged\n## 🐾 Personal\n\n"
        + runs
    )
    assert layout_problems(_lines(text)) == ["## 🪵 Run notes is not the last section: ## 🐾 Personal follows it"]


def test_layout_keeps_the_newest_three_runs() -> None:
    runs = "".join(f"- **2026-04-1{i} 07:40 UTC** (consolidation) — ok\n" for i in range(3))
    text = "## 🔴 Urgent\n\n" + RUN_NOTES + runs
    assert layout_problems(_lines(text)) == ["## 🪵 Run notes holds 4 runs; keep the newest 3"]


def test_a_misplaced_section_fails_layout(vault: Path) -> None:
    _write_today(vault, notes="\n## 🔴 Urgent\n\n")
    code, out = _run(vault)
    assert code == 1
    assert "  FAIL          layout: 2 problems with the file's sections:" in out
    assert "a second ## 🔴 Urgent section (the first is on line 3)" in out
    assert "The order is 💡 Today's Focus · 🔴 Urgent" in out


# ----- parents: two open children, no Action ----------------------------------------------


def _task(tag: str, *subs: str, done: bool = False) -> str:
    box = "x" if done else " "
    return f"- [{box}] [#{tag}] **Do the {tag.lower()} part** — next step\n" + "".join(f"  - {s}\n" for s in subs)


def test_a_parent_with_two_open_children_passes() -> None:
    text = _task("PAR") + _task("KIDA", "Parent: #PAR") + _task("KIDB", "Topic: #STRM", "Parent: #PAR")
    assert parent_problems(_lines(text)) == []


def test_a_parent_needs_two_open_children() -> None:
    text = _task("PAR") + _task("KIDA", "Parent: #PAR") + _task("KIDB", "Parent: #PAR", done=True)
    assert parent_problems(_lines(text)) == ["[#PAR] is an open parent with 1 open child task"]
    text = _task("PAR") + _task("KIDB", "Parent: #PAR", done=True)
    assert parent_problems(_lines(text)) == ["[#PAR] is an open parent with 0 open child tasks"]


def test_a_parent_never_carries_an_action() -> None:
    text = (
        _task("PAR", "Action: Reply") + _task("KIDA", "Parent: #PAR", "Action: Merge") + _task("KIDB", "Parent: #PAR")
    )
    assert parent_problems(_lines(text)) == ["[#PAR] is a parent and carries `Action:`"]


def test_children_in_the_backlog_count_and_a_closed_parent_is_not_checked() -> None:
    daily = _lines(
        _task("PAR") + _task("KIDA", "Parent: #PAR") + _task("OLD", done=True) + _task("KIDC", "Parent: #OLD")
    )
    backlog = _lines("## 🟡 To Do (soon)\n\n" + _task("KIDB", "Parent: #PAR"))
    assert parent_problems(daily, backlog) == []


def test_a_parent_line_outside_a_task_block_is_ignored() -> None:
    text = _task("PAR") + _task("KIDA", "Parent: #PAR") + "\nSome note\n  - Parent: #PAR\n"
    assert parent_problems(_lines(text)) == ["[#PAR] is an open parent with 1 open child task"]


def test_a_lone_child_fails_parents_and_the_backlog_is_read(vault: Path) -> None:
    _write_today(vault, red=TASK + _task("PAR") + _task("KIDA", "Parent: #PAR"))
    code, out = _run(vault)
    assert code == 1
    assert "  FAIL          parents: 1 problem with parent tasks:" in out
    assert "[#PAR] is an open parent with 1 open child task" in out
    (vault / "action-items" / "backlog.md").write_text(
        "# Backlog\n\n" + _task("KIDB", "Parent: #PAR"), encoding="utf-8"
    )
    code, statuses = _statuses(vault)
    assert code == 0, statuses
    assert statuses["parents"] == PASS


# ----- the phase text ---------------------------------------------------------------

PHASES = Path(__file__).resolve().parents[3] / "phases"


def test_the_action_items_phase_runs_precommit_and_names_every_check_in_order() -> None:
    text = (PHASES / "core" / "action-items.md").read_text(encoding="utf-8")
    assert "scripts/scoutctl action-items precommit --data-dir {{SCOUT_DIR}}" in text
    listed = text.split("## Pre-Commit Checks: One Command", 1)[1].split("\n## ", 1)[0]
    positions = [listed.index(f"`{name}`") for name in ORDER]
    assert positions == sorted(positions)
    for exit_line in ("- **Exit 0:** commit.", "- **Exit 1:** fix each `FAIL`", "- **Exit 2:** no `FAIL` is left."):
        assert exit_line in listed


def test_no_phase_tells_a_run_to_run_a_single_check_command() -> None:
    """Each `check-*` still exists for a person; a run gets them all, in order, from `precommit`."""
    offenders = [
        f"{path.relative_to(PHASES)}: {name}"
        for path in sorted(PHASES.rglob("*.md"))
        for name in (c.command for c in CHECKS if c.command)
        if f"action-items {name}" in path.read_text(encoding="utf-8")
    ]
    assert offenders == []
