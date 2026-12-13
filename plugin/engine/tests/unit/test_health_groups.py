"""Who has to act on a run-health finding, and what the fix is (spec 2026-12-12, health messages)."""

from __future__ import annotations

import json
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest

from scout import health, health_groups, health_notify
from scout.health import Finding
from scout.sandbox import engine_push

NOW = datetime(2026, 12, 12, 12, 0, tzinfo=UTC)


def _f(fid: str, severity: str = "yellow", **kw: object) -> Finding:
    return Finding(id=fid, severity=severity, since=None, summary="s", fix="f", source="state", **kw)  # type: ignore[arg-type]


def _classified(fid: str, severity: str = "yellow", **kw: object) -> Finding:
    return health_groups.classify(_f(fid, severity, **kw))


@pytest.mark.parametrize(
    ("group", "severity"),
    [("broken", "red"), ("waiting", "yellow"), ("fix", "yellow"), ("guarded", "note"), ("fyi", "note")],
)
def test_severity_follows_group(group: str, severity: str) -> None:
    assert health_groups.severity_for(group) == severity
    assert _classified("anything.new", "note", group=group).severity == severity


def test_an_unknown_group_reads_as_yellow_never_hidden() -> None:
    assert health_groups.severity_for("someday") == "yellow"


def test_table_defaults() -> None:
    paused = _classified("runs.paused", "yellow")
    assert (paused.group, paused.severity, paused.action) == ("fyi", "note", None)
    expired = _classified("auth.expired", "red")
    assert (expired.group, expired.action) == ("broken", {"kind": "sign_in", "target": None})
    inbox = _classified("delegate.inbox_waiting:agent-a")
    assert (inbox.group, inbox.action) == ("waiting", {"kind": "review_inbox", "target": "agent-a"})
    sandbox = _classified("runs.sandbox_env_off", "note")
    assert (sandbox.group, sandbox.severity) == ("fix", "yellow")
    assert sandbox.action == {"kind": "open_settings", "target": "run_protection"}
    asleep = _classified("slot.asleep_skipped:morning", "note")
    assert asleep.action == {"kind": "edit_schedule", "target": "morning"}


@pytest.mark.parametrize(
    ("fid", "severity", "group"),
    [
        ("runs.failing", "red", "broken"),
        ("runs.failing", "yellow", "fix"),
        ("lease.unavailable", "red", "broken"),
        ("lease.unavailable", "yellow", "fyi"),
        ("auth.login_ending", "red", "broken"),
        ("auth.login_ending", "yellow", "waiting"),
        ("slot.stale:morning", "yellow", "fix"),
    ],
)
def test_by_severity(fid: str, severity: str, group: str) -> None:
    assert _classified(fid, severity).group == group


def test_every_slot_stale_is_the_scheduler_not_one_slot() -> None:
    stale = _classified("slot.stale:morning", "red")
    assert (stale.group, stale.action) == ("broken", {"kind": "repair_engine", "target": None})


@pytest.mark.parametrize(("severity", "group"), [("red", "broken"), ("yellow", "waiting"), ("note", "fyi")])
def test_unknown_id_by_severity(severity: str, group: str) -> None:
    found = _classified("brand.new_check", severity)
    assert (found.group, found.action) == (group, {"kind": "investigate", "target": None})


def test_producer_group_and_action_win() -> None:
    found = _classified("runs.failing", "red", group="waiting")
    assert (found.group, found.severity, found.action) == ("waiting", "yellow", None)
    act = health_groups.action("review_drift", "scripts/x.sh")
    assert _classified("changes.unbrokered_attribution", action=act).action == act


def test_to_dict_carries_check_group_action() -> None:
    d = _classified("slot.stale:morning").to_dict()
    assert (d["check"], d["group"], d["action"]) == ("slot.stale", "fix", {"kind": "check_again", "target": None})


def test_build_report_classifies_and_sorts_by_the_new_severity() -> None:
    report = health.build_report(
        [_f("runs.paused", "yellow"), _f("engine.push_refused", "red", group="guarded")], now=NOW, last_ok_at=None
    )
    assert report.severity == "green"
    assert {f.id: f.severity for f in report.findings} == {"runs.paused": "note", "engine.push_refused": "note"}


# -- engine pushes -------------------------------------------------------------------------------------------------


def _push_events(home: Path, events: list[dict]) -> None:
    folder = engine_push.push_dir({"HOME": str(home)})
    folder.mkdir(parents=True, exist_ok=True)
    lines = [json.dumps({"ts": (NOW - timedelta(hours=1)).isoformat(), "payload": e}) for e in events]
    (folder / engine_push.EVENTS_NAME).write_text("\n".join(lines) + "\n", encoding="utf-8")


def _pushes(home: Path) -> dict[str, Finding]:
    return {f.id: health_groups.classify(f) for f in health.engine_push_findings(home=home, now=NOW)}


def test_engine_push_refused_by_names_is_guarded(tmp_path: Path) -> None:
    _push_events(tmp_path, [{"status": "refused", "check": "names", "run": "r1"}] * 2)
    found = _pushes(tmp_path)["engine.push_refused"]
    assert (found.group, found.severity, found.action) == ("guarded", "note", None)


def test_engine_push_refused_three_times_from_one_run_waits(tmp_path: Path) -> None:
    _push_events(tmp_path, [{"status": "refused", "check": "names", "run": "r1"}] * 3)
    found = _pushes(tmp_path)["engine.push_refused"]
    assert (found.group, found.action) == ("waiting", {"kind": "investigate", "target": None})
    assert "r1 asked 3 times" in found.summary


def test_engine_push_refused_with_no_run_never_repeats(tmp_path: Path) -> None:
    _push_events(tmp_path, [{"status": "refused", "check": "vault_content", "run": ""}] * 3 + [{"status": "refused"}])
    assert _pushes(tmp_path)["engine.push_refused"].group == "guarded"


def test_engine_push_refused_by_secrets_is_a_credential(tmp_path: Path) -> None:
    _push_events(tmp_path, [{"status": "refused", "check": "secrets", "run": "r1"}])
    found = _pushes(tmp_path)
    assert set(found) == {"engine.push_credential"}
    assert (found["engine.push_credential"].group, found["engine.push_credential"].severity) == ("waiting", "yellow")


def test_engine_push_failed_is_a_fix(tmp_path: Path) -> None:
    _push_events(tmp_path, [{"status": "failed", "check": "push"}, {"status": "refused", "check": "paths"}])
    found = _pushes(tmp_path)
    assert (found["engine.push_failed"].group, found["engine.push_failed"].action) == (
        "fix",
        {"kind": "check_again", "target": None},
    )
    assert "were failed" not in found["engine.push_failed"].summary
    assert "1 engine push a run asked for in the last 7 days was failed" in found["engine.push_failed"].summary
    assert found["engine.push_refused"].group == "guarded"


def test_engine_review_pending_names_its_branch(tmp_path: Path) -> None:
    review = engine_push.push_dir({"HOME": str(tmp_path)}) / engine_push.REVIEW_DIR
    review.mkdir(parents=True)
    record = {"name": "fix-a", "branch": "scout/fix-a", "status": "pending", "at": NOW.isoformat(), "commits": 1}
    (review / "fix-a.json").write_text(json.dumps(record), encoding="utf-8")
    found = _pushes(tmp_path)["engine.review_pending"]
    assert (found.group, found.action) == ("waiting", {"kind": "review_engine_branch", "target": "fix-a"})


# -- the changes map, integrity, recurring failures ----------------------------------------------------------------


def _unbrokered(monkeypatch: pytest.MonkeyPatch, vault: Path, why: str) -> Finding:
    from scout.changes import run_commits

    monkeypatch.setattr(run_commits, "unbrokered_since", lambda _v, _since: [(NOW, why)])
    (found,) = health.unbrokered_attribution_findings(vault=vault, now=NOW)
    return health_groups.classify(found)


def test_unbrokered_broker_gap_updates_scout(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    found = _unbrokered(monkeypatch, tmp_path, "broker-gap")
    assert (found.group, found.action) == ("fix", {"kind": "update_scout", "target": None})
    assert found.fix.startswith("Run /scout-update")


def test_unbrokered_broker_gap_with_a_kept_edit_compares_it(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    from scout.scripts.vault_drift import SNAPSHOT_DIR

    script = tmp_path / health.SAFE_COMMIT_SCRIPT
    snap = tmp_path / SNAPSHOT_DIR / health.SAFE_COMMIT_SCRIPT
    for path, text in ((script, "#!/bin/sh\n# edited\n"), (snap, "#!/bin/sh\n")):
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text, encoding="utf-8")
    found = _unbrokered(monkeypatch, tmp_path, "broker-gap")
    assert found.action == {"kind": "review_drift", "target": "scripts/git-safe-commit.sh"}
    assert "carries this vault's own edit" in found.fix and "drift --diff" in found.fix


def test_kept_vault_edit_is_false_when_the_copy_matches_or_is_missing(tmp_path: Path) -> None:
    assert not health.kept_vault_edit(tmp_path, health.SAFE_COMMIT_SCRIPT)


def test_unbrokered_without_a_broker_waits(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    found = _unbrokered(monkeypatch, tmp_path, "no-broker")
    assert (found.group, found.action) == ("waiting", {"kind": "investigate", "target": None})


def _row(**kw: object) -> health.OutcomeRow:
    base: dict[str, object] = {
        "slot": "morning",
        "mode": "briefing",
        "started_at": NOW,
        "finished_at": NOW,
        "exit_code": 1,
        "failure_class": "rate_limited",
        "outcome": "failed",
        "log": None,
        "commits_in_window": None,
        "newest_commit": None,
    }
    return health.OutcomeRow(**{**base, **kw})  # type: ignore[arg-type]


@pytest.mark.parametrize(("integrity", "group"), [("restored", "waiting"), ("unrestored", "broken")])
def test_integrity_put_back_waits_and_still_there_is_broken(tmp_path: Path, integrity: str, group: str) -> None:
    rows = [_row(outcome="ok", failure_class="ok", integrity=integrity)]
    (found,) = health.integrity_findings(rows, vault=tmp_path, now=NOW)
    assert health_groups.classify(found).group == group


@pytest.mark.parametrize(("klass", "group"), [("rate_limited", "fyi"), ("timeout", "fix")])
def test_recurring_usage_limits_clear_by_themselves(tmp_path: Path, klass: str, group: str) -> None:
    rows = []
    for hours in (30, 20, 10):
        rows.append(_row(failure_class=klass, finished_at=NOW - timedelta(hours=hours)))
        rows.append(_row(outcome="ok", failure_class="ok", finished_at=NOW - timedelta(hours=hours - 1)))
    found = health.recurring_failures(rows, vault=tmp_path, now=NOW)
    assert found is not None and health_groups.classify(found).group == group


# -- the notifier --------------------------------------------------------------------------------------------------


def _state(key: str) -> dict:
    stamp = health.iso_z(NOW - timedelta(days=1))
    return {"last_overall": "red", "findings": {key: {"first_seen": stamp, "last_pushed": stamp, "pushes": 1}}}


def test_downgraded_red_sends_no_recovered() -> None:
    report = health.build_report([_f("engine.push_refused", "red", group="guarded")], now=NOW, last_ok_at=None)
    pushes, state = health_notify.plan(report, _state("engine.push_refused"), now=NOW)
    assert pushes == [] and state["last_overall"] == "green"


def test_cleared_red_still_recovers() -> None:
    report = health.build_report([], now=NOW, last_ok_at=None)
    pushes, _ = health_notify.plan(report, _state("engine.push_refused"), now=NOW)
    assert [p.kind for p in pushes] == ["recovered"]
