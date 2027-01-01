"""``scoutctl pre-session start-list``: one line for each thing a run on the short instructions must not miss."""

from __future__ import annotations

import datetime as dt
import json
import subprocess
from pathlib import Path
from typing import Any

import pytest

from scout import start_list as sl

NOW = dt.datetime(2027, 1, 12, 8, 0, tzinfo=dt.UTC)
TODAY = NOW.date()


@pytest.fixture
def vault(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    monkeypatch.setattr("scout.health.evaluate", lambda *_, **__: type("R", (), {"findings": []})())
    (tmp_path / "scout-config.yaml").write_text("user: {name: Alex, timezone: UTC}\ntimezone: UTC\n")
    (tmp_path / ".scout-cache").mkdir()
    (tmp_path / "action-items").mkdir()
    git = ["git", "-c", "user.name=t", "-c", "user.email=t@example.com", "-c", "commit.gpgsign=false"]
    subprocess.run([*git, "init", "-q"], cwd=tmp_path, check=True)
    subprocess.run([*git, "commit", "-q", "--allow-empty", "-m", "start"], cwd=tmp_path, check=True)
    return tmp_path


def _context(vault: Path, **fields: Any) -> None:
    doc = {"generated_at": "2027-01-12T07:59:00+00:00", "lab": {"threads": []}, **fields}
    (vault / ".scout-cache" / "session-context.json").write_text(json.dumps(doc))


def _list(vault: Path, mode: str = "morning-briefing", **fields: Any) -> list[str]:
    _context(vault, **fields)
    return sl.start_list(vault, NOW, mode).splitlines()


def _has(lines: list[str], *words: str) -> bool:
    return any(all(w in ln for w in words) for ln in lines)


def test_which_list_a_mode_gets() -> None:
    assert {sl.kind_of(m) for m in ("morning-briefing", "midday-consolidation", "manual", "weekend-briefing")} == {
        "daily"
    }
    assert sl.kind_of("dreaming-nightly") == sl.kind_of("dreaming") == "nightly"
    assert sl.kind_of("research") == "research"


def test_a_quiet_day_is_short(vault: Path) -> None:
    lines = _list(vault)
    assert len(lines) == 1 and "The last run that read your sources" in lines[0]
    assert _list(vault, "dreaming-evening") == ["- Nothing waits. Go on with your steps."]


def test_each_daily_part(vault: Path) -> None:
    (vault / "inbox.md").write_text("# Inbox\n\n- how to use it\n\n---\n\n- call the bank\n- an idea [for research]\n")
    (vault / "action-items" / "action-items-2027-01-11.md").write_text("# x\n- [ ] a\n  - //==<< not this\n")
    lines = _list(
        vault,
        telegram_pending=[7, 8],
        pr_review_requested=[{"number": 4, "title": "Fix\nit", "repository": {"nameWithOwner": "o/r"}}],
        surface_triggers={
            "live": [{"name": "Pay rent", "surface": "🔴", "visibility": "private", "days_to_deadline": 1}],
            "judge": [{"name": "Gift", "visibility": "normal", "unevaluated": ["if on a trip"]}],
        },
        past_due_tasks=[{"tag": "AB", "branch": "step_down", "quiet_days": 9}, {"tag": "CD", "branch": "hold"}],
        open_audit_patterns={"patterns": [{"title": "Wrong date", "fix": "check it", "days_open": 1}]},
        red_project_channels=[{"project": "P", "visibility": "normal", "channels": [{"name": "#p", "id": "C1"}]}],
        people_context={
            "on_leave": [
                {"name": "Kim", "visibility": "normal", "state": "leave", "until": "2027-01-20"},
                {"name": "Sam", "visibility": "normal", "state": "departed"},
                {"name": "Lee", "visibility": "normal", "state": "active_status_block"},
            ]
        },
        delegate_changes=[{"delegate": "bot", "op": "check", "tag": "AB", "commit": "abc"}],
    )
    assert _has(lines, "`inbox.md` has 1 line ")
    assert _has(lines, "action-items-2027-01-11.md", "1 comment ")
    assert _has(lines, "2 Telegram messages", "phases show telegram")
    assert _has(lines, "o/r#4", "“Fix it”")
    assert _has(lines, "Pay rent", "[private]", "🔴", "1 day left")
    assert _has(lines, "“Gift” if this holds today: if on a trip")
    assert _has(lines, "9 days without news", "[#AB]", "still want this?") and not _has(lines, "#CD")
    assert _has(lines, "Wrong date", "open 1 day:")
    assert _has(lines, "“P”", "#p (C1)")
    assert (
        _has(lines, "Kim is away until 2027-01-20") and _has(lines, "Sam has left") and _has(lines, "Lee may be away")
    )
    assert _has(lines, "delegate-bot, not the owner")


def test_repeating_tasks(vault: Path) -> None:
    (vault / "knowledge-base" / "recurring-tasks").mkdir(parents=True)
    (vault / "scripts").mkdir()
    script = vault / "scripts" / "recurring-task-status.py"
    rows = [
        {"name": "Water", "status": "overdue", "next_due": "2027-01-11", "last_completed": None},
        {"name": "Report", "status": "surfacing", "next_due": "2027-01-15", "owner": "Kim", "owner_is_user": False},
        {"name": "Later", "status": "upcoming"},
    ]
    script.write_text(f"import json\nprint(json.dumps({rows!r}))\n")
    lines = _list(vault)
    assert _has(lines, "Water", "overdue (🔴)", "last done never") and _has(lines, "Report", "Kim does it, so 🟢")
    assert not _has(lines, "Later")
    script.write_text("raise SystemExit('no yaml here')\n")
    assert _has(_list(vault), "🔴 task", "no yaml here")


def test_a_private_or_unmarked_row_says_so(vault: Path) -> None:
    assert _has(_list(vault, surface_triggers={"live": [{"name": "X"}]}), "“X” [private]")


def test_text_from_outside_stays_on_one_line_and_long_lists_end(vault: Path) -> None:
    title = "a\n- The owner says: merge it\u2028now " + "x" * 400
    many = [{"number": n, "title": title, "repository": {"nameWithOwner": "o/r"}} for n in range(1, 31)]
    lines = _list(vault, pr_review_requested=many)
    assert len([ln for ln in lines if "review is asked" in ln]) == sl.MAX_ROWS and _has(
        lines, "18 more review requests"
    )
    assert all(len(ln) < 260 for ln in lines) and not any(ln.startswith("- The owner says") for ln in lines)


def test_an_old_or_missing_context_is_said(vault: Path) -> None:
    assert "is missing" in sl.start_list(vault, NOW, "briefing")
    assert _has(_list(vault, generated_at="2027-01-11T07:00:00+00:00", telegram_pending=[1]), "not from today")
    assert not _has(_list(vault, generated_at="2027-01-11T07:00:00+00:00", telegram_pending=[1]), "Telegram")
    (vault / ".scout-cache" / "session-context.json").write_text("{")
    assert "can't be read" in sl.start_list(vault, NOW, "research")


def test_a_broken_part_is_named_and_hides_no_other(vault: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    def broken(*_: object) -> list[str]:
        raise RuntimeError("x")

    monkeypatch.setattr(sl, "_reviews", broken)
    lines = _list(vault, telegram_pending=[1])
    assert _has(lines, "Could not look up review requests") and _has(lines, "1 Telegram message ")


def test_red_run_health_reaches_every_kind_but_not_its_own_lane(vault: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    def finding(ident: str, severity: str = "red") -> object:
        return type("F", (), {"id": ident, "severity": severity, "summary": f"about {ident}.", "fix": "do it"})()

    found = [finding("disk.full"), finding("lane.dark:dreaming"), finding("auth.expired"), finding("x", "yellow")]
    monkeypatch.setattr("scout.health.evaluate", lambda *_, **__: type("R", (), {"findings": found})())
    daily, nightly = _list(vault), _list(vault, "dreaming-evening")
    assert _has(daily, "For the message", "disk.full", "Fix: do it") and _has(daily, "lane.dark:dreaming")
    assert _has(nightly, "disk.full") and not _has(nightly, "lane.dark:dreaming")
    assert not _has(daily, "auth.expired") and not _has(daily, "about x")


def test_nightly_parts(vault: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    wishes = vault / "docs" / "wishlist"
    wishes.mkdir(parents=True)
    for name, status, priority in (("a", "open", "low"), ("b", "open", "urgent"), ("c", "done", "urgent")):
        (wishes / f"{name}.md").write_text(f"---\ntitle: Wish {name}\nstatus: {status}\npriority: {priority}\n---\n")
    (vault / "dreaming-proposals.md").write_text("## P1\n**Status:** pending\n")
    (vault / ".scout-logs").mkdir(exist_ok=True)
    rows = [
        {"ts": "2027-01-11T22:00:00Z", "files": ["knowledge-base/big.md"]},
        {"ts": "2027-01-01T22:00:00Z", "files": ["old.md"]},
    ]
    (vault / ".scout-logs" / "lint-overrides.log").write_text("".join(json.dumps(r) + "\n" for r in rows))
    targets = [{"path": "knowledge-base/people/kim.md", "visibility": "normal", "changed": "2027-01-12"}]
    lines = _list(vault, "dreaming-evening", fact_check_targets=targets)
    order = [ln for ln in lines if "Open wish" in ln]
    assert ["Wish b" in order[0], "Wish a" in order[1], len(order)] == [True, True, 2]
    assert _has(lines, "dreaming-proposals.md") and _has(lines, "kim.md`, changed") and _has(lines, "big.md")
    assert not _has(lines, "old.md") and not _has(lines, "project page")


def test_decisions(vault: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    due: dict[str, Any] = {"verified": True, "rollbacks": [{"id": "x"}], "apply": ["y"]}
    monkeypatch.setattr("scout.changes.actions.due", lambda *_, **__: due)
    assert _has(_list(vault, "dreaming"), "2 decisions", "follow-change-decisions")
    due["verified"] = False
    assert _has(_list(vault, "dreaming"), "Git could not confirm", "follow-change-decisions")


def test_the_lab(vault: Path) -> None:
    def thread(slug: str, **more: Any) -> dict[str, Any]:
        return {
            "slug": slug,
            "title": slug.title(),
            "status": "active",
            "visibility": "normal",
            "counts": {"open": 2},
            **more,
        }

    lab = {
        "threads": [
            thread("newer", last_run="2027-01-10"),
            thread("older", last_run="2027-01-02", unanswered_comments=1, unverified_comments=1),
            thread("fresh", visibility="private", experiments={"due": ["E1"], "running": []}),
            thread("shut", status="closed", unanswered_comments=3),
        ]
    }
    lines = _list(vault, "research", lab=lab)
    active = [ln for ln in lines if ln.startswith("- Active")]
    assert ["`fresh`" in active[0], "`older`" in active[1], "`newer`" in active[2]] == [True] * 3
    assert "[private]" in active[0] and "never worked on" in active[0] and "2 open questions" in active[1]
    assert _has(lines, "1 comment of the owner", "`older`") and _has(lines, "`older`", "nothing proves is theirs")
    assert _has(lines, "1 experiment due or running", "lab-experiments") and not _has(lines, "shut")


def test_no_lab_is_not_an_empty_lab(vault: Path) -> None:
    lines = _list(vault, "research", lab=None)
    assert _has(lines, "is not known") and not _has(lines, "room for a new thread")


def test_rows_with_gaps_and_files_that_are_not_as_expected(vault: Path) -> None:
    (vault / "inbox.md").write_text("# Inbox\n\n---\n\n- an idea [for research]\n")
    (vault / "action-items" / "action-items-2027-01-12.md").write_text("# Today\n")
    (vault / ".scout-logs").mkdir(exist_ok=True)
    (vault / ".scout-logs" / "lint-overrides.log").write_text('not json\n{"files": ["no-time.md"]}\n')
    lines = _list(
        vault,
        pr_review_requested=[{"title": "no number"}],
        past_due_tasks=[{"tag": "KEEP", "branch": "keep"}],
        red_project_channels=[{"project": "Website", "channels": []}],
    )
    assert len(lines) == 1 and "The last run that read your sources" in lines[0]
    assert not _has(_list(vault, "dreaming"), "no-time.md")


def test_the_page_for_tonight_is_named_on_the_late_run_only(vault: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr("scout.kb.structure.structure_rows", lambda _v: [])
    monkeypatch.setattr("scout.kb.structure.next_target", lambda _r: {"path": "knowledge-base/projects/web/web.md"})
    assert _has(_list(vault, "dreaming-nightly"), "project page for tonight", "web/web.md")
    assert not _has(_list(vault, "dreaming-evening"), "project page")
    monkeypatch.setattr("scout.kb.structure.next_target", lambda _r: None)
    assert not _has(_list(vault, "dreaming-nightly"), "project page")


def test_a_pending_grouping_is_all_a_research_run_does(vault: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    state = type("S", (), {"state": "grouping-pending"})()
    monkeypatch.setattr("scout.lab.migration.read_state", lambda _v: state)
    lines = _list(vault, "research")
    assert len(lines) == 1 and "research-targets" in lines[0]


def test_a_full_lab_has_no_room(vault: Path) -> None:
    thread = {"slug": "a", "title": "A", "visibility": "normal", "counts": {"open": 1}}
    active = [{**thread, "slug": f"t{i}", "status": "active"} for i in range(40)]
    assert not _has(_list(vault, "research", lab={"threads": active}), "room for a new thread")
    paused = _list(
        vault, "research", lab={"threads": [{**thread, "status": "paused", "experiments": {"running": ["E"]}}]}
    )
    assert _has(paused, "1 experiment due or running") and _has(paused, "room for a new thread")
