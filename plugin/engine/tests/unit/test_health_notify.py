"""Notifier state machine: red / reminder / recovered, plus `scoutctl health notify`."""

from __future__ import annotations

import dataclasses
import fcntl
import json
import math
import time
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest
from typer.testing import CliRunner

from scout import health, health_notify
from scout.cli import app

runner = CliRunner()
NOW = datetime(2026, 10, 11, 12, 0, tzinfo=UTC)


def _finding(fid: str, severity: str = "red") -> health.Finding:
    return health.Finding(
        id=fid,
        severity=severity,
        since=NOW - timedelta(hours=3),
        summary=f"{fid} is broken",
        fix=f"fix {fid}",
        source="ledger",
    )


def _report(*findings: health.Finding, now: datetime = NOW) -> health.RunHealth:
    return health.build_report(list(findings), now=now, last_ok_at=None)


def _vault(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    v = tmp_path / "Scout"
    (v / ".scout-logs").mkdir(parents=True)
    monkeypatch.setenv("SCOUT_DATA_DIR", str(v))
    return v


def _run(report, state, now):
    pushes, new_state = health_notify.plan(report, state, now=now)
    return [p.kind for p in pushes], pushes, new_state


# state after a single red "a" was first pushed at NOW
_AFTER_RED_A = health_notify.plan(_report(_finding("a")), {}, now=NOW)[1]
_AFTER_TWO_REDS = health_notify.plan(_report(_finding("a"), _finding("b")), {}, now=NOW)[1]


@pytest.mark.parametrize(
    ("name", "report", "state", "delta", "expected_kinds"),
    [
        ("new red", _report(_finding("a")), {}, timedelta(0), ["new"]),
        ("same red 23h later", _report(_finding("a")), _AFTER_RED_A, timedelta(hours=23), []),
        ("same red 25h later", _report(_finding("a")), _AFTER_RED_A, timedelta(hours=25), ["reminder"]),
        ("red to green", _report(), _AFTER_RED_A, timedelta(hours=1), ["recovered"]),
        ("red to yellow", _report(_finding("y", "yellow")), _AFTER_RED_A, timedelta(hours=1), ["recovered"]),
        ("yellow only", _report(_finding("y", "yellow")), {}, timedelta(0), []),
        ("two reds", _report(_finding("a"), _finding("b")), {}, timedelta(0), ["new"]),
        ("one red gone, other stays", _report(_finding("b")), _AFTER_TWO_REDS, timedelta(hours=1), []),
    ],
    ids=lambda v: v if isinstance(v, str) else None,
)
def test_state_machine(name, report, state, delta, expected_kinds):
    now = NOW + delta
    kinds, pushes, new = _run(report, state, now)
    assert kinds == expected_kinds, name
    if name == "new red":
        assert pushes[0].finding_ids == ("a",)
        assert new["findings"]["a"]["pushes"] == 1
        assert new["findings"]["a"]["last_pushed"] == health.iso_z(NOW)
        assert pushes[0].title == "Scout: a is broken"
        assert pushes[0].body == "a is broken\nFix: fix a"
    if name == "same red 25h later":
        assert "1 day" in pushes[0].body
        assert pushes[0].body.startswith("Still failing after 1 day: a is broken\nFix: fix a")
        assert new["findings"]["a"]["pushes"] == 2
    if name == "red to green":
        assert new["findings"] == {}
        assert new["last_overall"] == "green"
        assert pushes[0].severity == "green"
        assert pushes[0].finding_id == "recovered"
        assert pushes[0].body == "Scout runs are healthy again."
    if name == "red to yellow":
        assert pushes[0].severity == "yellow"
        assert pushes[0].body == "Scout runs are healthy again; remaining warnings: 1"
        assert new["last_overall"] == "yellow"
        assert set(new["findings"]) == {"y"}
        assert new["findings"]["y"]["last_pushed"] is None
    if name == "yellow only":
        assert new["findings"]["y"]["last_pushed"] is None
        assert new["findings"]["y"]["first_seen"] == health.iso_z(now)
        assert new["last_overall"] == "yellow"
    if name == "two reds":
        assert pushes[0].finding_ids == ("a", "b")
        assert pushes[0].finding_id == "a"
        assert pushes[0].title == "Scout: 2 problems need attention"
        assert pushes[0].body == "• a is broken — Fix: fix a\n• b is broken — Fix: fix b"
        assert new["findings"]["a"]["pushes"] == new["findings"]["b"]["pushes"] == 1
    if name == "one red gone, other stays":
        assert set(new["findings"]) == {"b"}
        assert new["last_overall"] == "red"


def test_red_to_a_usage_limit_pause_says_paused_not_recovered():
    """#424: runs that failed on a usage limit were red until its reset was read.
    The drop to the pause is one push that says when Scout resumes, and the pause
    itself never pushes again."""
    pause = health.Finding(
        id=health.PAUSED_FINDING_ID,
        severity="yellow",
        since=None,
        summary="Claude usage limit — runs paused until 2026-10-15T12:00:00Z. The last 3 scheduled runs failed.",
        fix="Nothing to fix: the first scheduled run after the reset picks up.",
        source="ledger",
    )
    red = health_notify.plan(_report(_finding("runs.failing")), {}, now=NOW)[1]

    kinds, pushes, state = _run(_report(pause), red, NOW + timedelta(hours=1))

    assert kinds == ["recovered"]  # leaves red: the bookkeeping of any recovery
    assert pushes[0].title == "Scout: runs paused (Claude usage limit)"
    assert pushes[0].body == f"{pause.summary}\nFix: {pause.fix}"
    assert pushes[0].severity == "green"  # a pause is for your information (spec 2026-12-12)
    assert _run(_report(pause), state, NOW + timedelta(days=2))[0] == []


def _pause(until: str = "2026-10-15T12:00:00Z") -> health.Finding:
    return health.Finding(
        id=health.PAUSED_FINDING_ID,
        severity="yellow",
        since=None,
        summary=f"Claude usage limit — runs paused until {until}. The last scheduled run failed on the limit.",
        fix="Nothing to fix: the first scheduled run after the reset picks up.",
        source="ledger",
        until=datetime.fromisoformat(until.replace("Z", "+00:00")),
    )


def test_another_runtimes_limit_is_not_called_claudes():
    pause = dataclasses.replace(_pause(), summary="Codex usage limit — runs on Codex paused until later.")
    pushes = _run(_report(pause), {}, NOW)[1]
    assert pushes[0].title == "Scout: runs paused (usage limit)"


def test_a_pause_that_starts_paused_pushes_once():
    """A failure that names its reset is a pause from the start, never red, so the red-to-pause push never
    came: runs stopped for a day and a half with no push at all. Its first sweep says so, once."""
    kinds, pushes, state = _run(_report(_pause()), {}, NOW)

    assert kinds == ["info"]
    assert pushes[0].title == "Scout: runs paused (Claude usage limit)"
    assert pushes[0].body == f"{_pause().summary}\nFix: {_pause().fix}"
    assert pushes[0].severity == "yellow"  # runs are stopped: the app's "Runs paused" is a warning too
    assert pushes[0].finding_ids == (health.PAUSED_FINDING_ID,)
    entry = state["findings"][health.PAUSED_FINDING_ID]
    assert entry["last_pushed"] == health.iso_z(NOW) and entry["pushes"] == 1
    # Never again for the same pause, however long it lasts, and never as a reminder.
    assert _run(_report(_pause()), state, NOW + timedelta(hours=1))[0] == []
    assert _run(_report(_pause()), state, NOW + timedelta(days=3))[0] == []


def test_a_new_pause_after_one_lifted_pushes_again():
    _, _, paused = _run(_report(_pause()), {}, NOW)
    _, _, lifted = _run(_report(), paused, NOW + timedelta(days=1))
    assert health.PAUSED_FINDING_ID not in lifted["findings"]

    kinds, pushes, _ = _run(_report(_pause("2026-10-22T12:00:00Z")), lifted, NOW + timedelta(days=2))

    assert kinds == ["info"]
    assert "2026-10-22T12:00:00Z" in pushes[0].body


def test_a_pause_beside_a_red_pushes_both():
    kinds, pushes, _ = _run(_report(_finding("a"), _pause()), {}, NOW)
    assert kinds == ["new", "info"]
    assert pushes[0].finding_ids == ("a",)
    assert pushes[1].finding_ids == (health.PAUSED_FINDING_ID,)


def test_a_pause_push_that_reached_no_channel_is_tried_again(tmp_path, monkeypatch):
    vault = _vault(tmp_path, monkeypatch)
    report = _report(_pause())
    failed = health_notify.notify(vault, now=NOW, report=report, channels=[lambda p: {"ok": False}])
    assert [p.kind for p, _ in failed] == ["info"]
    sent = health_notify.notify(vault, now=NOW + timedelta(minutes=5), report=report, channels=[lambda p: {"ok": True}])
    assert [p.kind for p, _ in sent] == ["info"]
    assert health_notify.notify(vault, now=NOW + timedelta(minutes=10), report=report, channels=[]) == []


def test_a_new_limit_hit_right_after_the_reset_pushes_again():
    """A 5-hour limit lifts, and the next run hits the weekly one before any sweep saw runs resume: the pause never
    left the report, and the owner still believes the first time."""
    _, _, state = _run(_report(_pause("2026-10-11T15:00:00Z")), {}, NOW)

    weekly = _report(_pause("2026-10-15T12:00:00Z"))
    kinds, pushes, state = _run(weekly, state, datetime(2026, 10, 11, 15, 6, tzinfo=UTC))

    assert kinds == ["info"]
    assert "2026-10-15T12:00:00Z" in pushes[0].body
    assert state["findings"][health.PAUSED_FINDING_ID]["pushes"] == 2
    assert _run(weekly, state, NOW + timedelta(days=1))[0] == []


@pytest.mark.parametrize(
    ("until", "expected"),
    [
        ("2026-10-15T12:00:00Z", ["info"]),  # days later
        ("2026-10-11T15:30:00Z", ["info"]),
        ("2026-10-11T15:29:00Z", []),  # the same reset, read a little differently
        ("2026-10-11T14:00:00Z", []),  # sooner: nothing to plan around
    ],
)
def test_a_pause_pushes_again_only_when_its_end_moves_later(until, expected):
    _, _, state = _run(_report(_pause("2026-10-11T15:00:00Z")), {}, NOW)
    assert _run(_report(_pause(until)), state, NOW + timedelta(hours=1))[0] == expected


def test_an_unrelated_red_that_clears_does_not_announce_the_pause_again():
    _, _, state = _run(_report(_finding("a"), _pause()), {}, NOW)

    kinds, pushes, state = _run(_report(_pause()), state, NOW + timedelta(hours=1))

    assert kinds == ["recovered"]
    assert pushes[0].title == "Scout: runs still paused"
    assert pushes[0].body == f"{_pause().summary}\nNothing else needs attention."
    assert pushes[0].finding_ids == ()
    assert _run(_report(_pause()), state, NOW + timedelta(hours=2))[0] == []


@pytest.mark.parametrize("other", [_finding("b", "yellow"), _finding("scheduler.stalled")])
def test_still_paused_counts_what_else_is_wrong(other):
    """A warning, or a red still in its grace: the message must not say nothing else needs attention."""
    _, _, state = _run(_report(_finding("a"), _pause()), {}, NOW)

    kinds, pushes, _ = _run(_report(_pause(), other), state, NOW + timedelta(hours=1))

    assert kinds == ["recovered"]
    assert pushes[0].body == f"{_pause().summary}\nRemaining warnings: 1"


def test_a_stamp_without_a_zone_does_not_silence_the_notifier():
    _, _, state = _run(_report(_finding("a"), _pause()), {}, NOW)
    for entry in state["findings"].values():
        for key in ("first_seen", "last_pushed", "until"):
            if entry.get(key):
                entry[key] = entry[key].removesuffix("Z")

    assert _run(_report(_finding("a"), _pause()), state, NOW + timedelta(hours=1))[0] == []


@pytest.mark.parametrize("first", ["red", "pushed pause"])
def test_a_pause_push_nobody_got_is_owed_whatever_kind_it_was(tmp_path, monkeypatch, first):
    """Red to pause is a "recovered" push, which is not retried; the pause it told of still is. So is the push of a
    pause whose end moved, which gives back the end that was pushed."""
    vault = _vault(tmp_path, monkeypatch)
    before = _report(_finding("runs.failing") if first == "red" else _pause("2026-10-11T15:00:00Z"))

    def ok(push):
        return {"channel": "x", "ok": True}

    def down(push):
        return {"channel": "x", "ok": False}

    def sweep(report, minutes, channel):
        sent = health_notify.notify(vault, now=NOW + timedelta(minutes=minutes), report=report, channels=[channel])
        return [(p.kind, p.title) for p, _ in sent]

    title = "Scout: runs paused (Claude usage limit)"
    sweep(before, 0, ok)
    assert sweep(_report(_pause()), 5, down) == [("recovered" if first == "red" else "info", title)]
    assert sweep(_report(_pause()), 10, ok) == [("info", title)]
    assert sweep(_report(_pause()), 15, ok) == []


def test_a_lifted_pause_is_not_a_red_that_recovered():
    """The first sweep after a groups change says nothing for a red that is only graded lower. A pause pushed
    before it, and lifted since, doesn't make that a recovery."""
    _, _, state = _run(_report(_finding("a"), _pause()), {}, NOW)
    state = {**state, "groups_version": -1}
    assert _run(_report(_finding("a", "yellow")), state, NOW + timedelta(hours=1))[0] == []


def test_reminder_elapsed_wording():
    state = _AFTER_RED_A
    # 3 days later
    kinds, pushes, _ = _run(_report(_finding("a")), state, NOW + timedelta(days=3, hours=1))
    assert kinds == ["reminder"]
    assert "Still failing after 3 days" in pushes[0].body
    # first_seen recent but last_pushed just past 24h: hours wording when under a day
    state = json.loads(json.dumps(state))
    state["findings"]["a"]["first_seen"] = health.iso_z(NOW - timedelta(hours=1))
    state["findings"]["a"]["last_pushed"] = health.iso_z(NOW - timedelta(hours=25))
    sinceless = health.Finding("a", "red", None, "a is broken", "fix a", "ledger")
    _, pushes, _ = _run(_report(sinceless), state, NOW)
    assert "after 1 hour:" in pushes[0].body
    # ...and from the finding's own since when it has one (red 3 h, first seen 1 h ago)
    _, pushes, _ = _run(_report(_finding("a")), state, NOW)
    assert "after 3 hours:" in pushes[0].body


def test_reminder_reports_the_true_duration_of_a_long_outage():
    """A vault already red for weeks when the notifier first saw it says so (m1)."""
    old = health.Finding("auth.expired", "red", NOW - timedelta(days=20), "login expired", "log in", "ledger")
    _, state = health_notify.plan(_report(old), {}, now=NOW)
    pushes, _ = health_notify.plan(_report(old), state, now=NOW + timedelta(hours=25))
    assert pushes[0].body.startswith("Still failing after 21 days: login expired")


def test_title_truncates_summary():
    long = health.Finding("a", "red", None, "x" * 100, "f", "ledger")
    pushes, _ = health_notify.plan(_report(long), {}, now=NOW)
    assert pushes[0].title == "Scout: " + "x" * 59 + "…"


def test_title_cuts_a_long_summary_at_a_word_boundary():
    words = "The scheduler has not completed a tick since 2026-10-11T08:00:00Z, check it."
    f = health.Finding("a", "red", None, words, "f", "ledger")
    pushes, _ = health_notify.plan(_report(f), {}, now=NOW)
    title = pushes[0].title
    assert title == "Scout: The scheduler has not completed a tick since…"
    assert len(title.removeprefix("Scout: ")) <= 60


def test_a_short_summary_title_is_not_cut():
    f = health.Finding("a", "red", None, "y" * 60, "f", "ledger")
    pushes, _ = health_notify.plan(_report(f), {}, now=NOW)
    assert pushes[0].title == "Scout: " + "y" * 60


def test_unparseable_stamps_are_treated_as_new_pushes():
    state = {"findings": {"a": {"first_seen": "garbage", "last_pushed": "garbage", "pushes": "x"}}}
    pushes, new = health_notify.plan(_report(_finding("a")), state, now=NOW)
    assert [p.kind for p in pushes] == ["new"]
    assert new["findings"]["a"]["first_seen"] == health.iso_z(NOW)


def test_red_entry_never_pushed_pushes_new():
    state = {"findings": {"a": {"first_seen": health.iso_z(NOW), "last_pushed": None, "pushes": 0}}}
    pushes, new = health_notify.plan(_report(_finding("a")), state, now=NOW)
    assert [p.kind for p in pushes] == ["new"]
    assert new["findings"]["a"]["first_seen"] == health.iso_z(NOW)


def test_malformed_findings_in_state_ignored():
    pushes, _ = health_notify.plan(_report(_finding("a")), {"findings": "nope"}, now=NOW)
    assert [p.kind for p in pushes] == ["new"]
    pushes, _ = health_notify.plan(_report(_finding("a")), {"findings": {"a": "nope"}}, now=NOW)
    assert [p.kind for p in pushes] == ["new"]


# ----- state file ---------------------------------------------------------


def test_load_state_missing_and_non_dict(tmp_path):
    assert health_notify.load_state(tmp_path) == {}
    (tmp_path / ".scout-state").mkdir()
    (tmp_path / health_notify.STATE_FILE).write_text("[1]")
    assert health_notify.load_state(tmp_path) == {}


def test_save_state_roundtrip_and_oserror_swallowed(tmp_path):
    health_notify.save_state(tmp_path, {"last_overall": "red"})
    assert health_notify.load_state(tmp_path) == {"last_overall": "red"}
    blocker = tmp_path / "file"
    blocker.write_text("x")
    health_notify.save_state(blocker, {"a": 1})  # parent is a file: OSError, swallowed


def _fake_channel(name: str, ok: bool = True):
    def channel(push):
        return {"channel": name, "ok": ok, "detail": "sent"}

    channel.__name__ = f"{name}_channel"
    return channel


def test_corrupt_state_is_treated_as_empty(tmp_path):
    (tmp_path / ".scout-state").mkdir()
    (tmp_path / health_notify.STATE_FILE).write_text("{")
    out = health_notify.notify(tmp_path, now=NOW, channels=[_fake_channel("fake")], report=_report(_finding("a")))
    assert [p.kind for p, _ in out] == ["new"]


def test_notify_records_channel_results(tmp_path):
    chans = [_fake_channel("one"), _fake_channel("two", ok=False)]
    out = health_notify.notify(tmp_path, now=NOW, channels=chans, report=_report(_finding("a")))
    expected = [
        {"channel": "one", "ok": True, "detail": "sent"},
        {"channel": "two", "ok": False, "detail": "sent"},
    ]
    assert out[0][1] == expected
    state = health_notify.load_state(tmp_path)
    assert state["findings"]["a"]["last_results"] == expected
    # second call within 24h: nothing more is sent
    assert (
        health_notify.notify(tmp_path, now=NOW + timedelta(hours=1), channels=chans, report=_report(_finding("a")))
        == []
    )


def test_notify_records_recovered_results(tmp_path):
    chans = [_fake_channel("one")]
    health_notify.notify(tmp_path, now=NOW, channels=chans, report=_report(_finding("a")))
    out = health_notify.notify(tmp_path, now=NOW + timedelta(hours=1), channels=chans, report=_report())
    assert [p.kind for p, _ in out] == ["recovered"]
    state = health_notify.load_state(tmp_path)
    assert state["last_recovered"] == [{"channel": "one", "ok": True, "detail": "sent"}]
    assert state["last_overall"] == "green"


def test_notify_evaluates_when_no_report(tmp_path, monkeypatch):
    calls = []

    def fake_evaluate(vault, *, now=None):
        calls.append(vault)
        return _report(_finding("a"))

    monkeypatch.setattr(health, "evaluate", fake_evaluate)
    out = health_notify.notify(tmp_path, now=NOW, channels=[_fake_channel("fake")])
    assert calls == [tmp_path]
    assert [p.kind for p, _ in out] == ["new"]


def test_notify_never_raises(tmp_path, monkeypatch):
    def boom(vault, *, now=None):
        raise RuntimeError("evaluate exploded")

    monkeypatch.setattr(health, "evaluate", boom)
    assert health_notify.notify(tmp_path, now=NOW, channels=[_fake_channel("fake")]) == []


def test_notify_uses_default_now(tmp_path):
    out = health_notify.notify(tmp_path, channels=[_fake_channel("fake")], report=_report(_finding("a")))
    assert [p.kind for p, _ in out] == ["new"]


# ----- advisory lock ------------------------------------------------------


def test_held_lock_returns_empty_quickly_without_channel_calls(tmp_path):
    (tmp_path / ".scout-state").mkdir()
    lock_path = tmp_path / ".scout-state" / "health-notify.lock"
    calls = []

    def channel(push):
        calls.append(push)
        return {"channel": "x", "ok": True, "detail": "sent"}

    # Counted, not timed: every retry sleeps at least 0.05 s, so a wait that honours lock_timeout=0.3 retries at
    # most 7 times however loaded the machine is, where the 10 s default would retry about 200 times.
    retries: list[float] = []

    def sleep(s: float) -> None:
        retries.append(s)
        time.sleep(0.05)

    with lock_path.open("w") as held:
        fcntl.flock(held, fcntl.LOCK_EX)
        out = health_notify.notify(
            tmp_path,
            now=NOW,
            channels=[channel],
            report=_report(_finding("a")),
            lock_timeout=0.3,
            sleep=sleep,
        )
    assert 1 <= len(retries) <= math.ceil(0.3 / 0.05) + 1, len(retries)
    assert out == []
    assert calls == []
    assert lock_path.exists()  # never deleted
    assert not (tmp_path / health_notify.STATE_FILE).exists()


def test_lock_is_released_after_notify(tmp_path):
    health_notify.notify(tmp_path, now=NOW, channels=[_fake_channel("f")], report=_report())
    lock_path = tmp_path / ".scout-state" / "health-notify.lock"
    assert lock_path.exists()
    with lock_path.open("w") as again:
        fcntl.flock(again, fcntl.LOCK_EX | fcntl.LOCK_NB)  # would raise if still held


# ----- CLI ----------------------------------------------------------------


def _red_vault(tmp_path, monkeypatch) -> Path:
    v = _vault(tmp_path, monkeypatch)
    now = int(time.time())
    rows = [
        {
            "slot": "morning-briefing",
            "mode": "scout",
            "started_at": now - 600 * (i + 1),
            "finished_at": now - 600 * (i + 1) + 60,
            "duration_s": 60,
            "exit_code": 1,
            "failure_class": "unknown",
            "log": f"scout-{i}.log",
        }
        for i in range(2)
    ]
    (v / ".scout-logs" / "run-outcomes.jsonl").write_text("\n".join(json.dumps(r) for r in rows) + "\n")
    return v


def test_cli_notify_quiet_red_vault_exits_zero(tmp_path, monkeypatch):
    v = _red_vault(tmp_path, monkeypatch)
    sent = []

    def fake_fan_out(push, *, vault, now, channels=None):
        sent.append(push)
        return [{"channel": "fake", "ok": True, "detail": "sent"}]

    monkeypatch.setattr(health_notify, "fan_out", fake_fan_out)
    result = runner.invoke(app, ["health", "notify", "--quiet"])
    assert result.exit_code == 0, result.output
    assert sent
    assert "run health:" not in result.stdout
    assert health_notify.load_state(v)["last_overall"] == "red"


def test_cli_notify_prints_one_line_per_push(tmp_path, monkeypatch):
    _red_vault(tmp_path, monkeypatch)
    monkeypatch.setattr(
        health_notify,
        "fan_out",
        lambda push, *, vault, now, channels=None: [
            {"channel": "desktop", "ok": True, "detail": "sent"},
            {"channel": "telegram", "ok": False, "detail": "x"},
        ],
    )
    result = runner.invoke(app, ["health", "notify"])
    assert result.exit_code == 0, result.output
    lines = [ln for ln in result.stdout.splitlines() if ln.startswith("pushed ")]
    assert len(lines) >= 1
    assert lines[0].startswith("pushed new ")
    assert lines[0].endswith(": desktop")


def test_cli_notify_no_push_prints_nothing_with_quiet(tmp_path, monkeypatch):
    _vault(tmp_path, monkeypatch)
    result = runner.invoke(app, ["health", "notify", "--quiet"])
    assert result.exit_code == 0
    assert result.stdout.strip() == ""


def test_cli_notify_no_push_says_so_without_quiet(tmp_path, monkeypatch):
    _vault(tmp_path, monkeypatch)
    result = runner.invoke(app, ["health", "notify"])
    assert result.exit_code == 0
    assert "nothing to push" in result.stdout


def test_cli_notify_failing_fan_out_still_exits_zero(tmp_path, monkeypatch):
    _red_vault(tmp_path, monkeypatch)

    def broken(push, *, vault, now, channels=None):
        raise RuntimeError("every channel down")

    monkeypatch.setattr(health_notify, "fan_out", broken)
    result = runner.invoke(app, ["health", "notify", "--quiet"])
    assert result.exit_code == 0, result.output


def _failing_channel(push):
    return {"channel": "bad", "ok": False, "detail": "error"}


@pytest.mark.parametrize("channels", [[_failing_channel], []], ids=["all-fail", "no-channels"])
def test_undelivered_new_push_is_retried(tmp_path, channels):
    rep = _report(_finding("a"))
    first = health_notify.notify(tmp_path, now=NOW, channels=channels, report=rep)
    assert [p.kind for p, _ in first] == ["new"]
    entry = health_notify.load_state(tmp_path)["findings"]["a"]
    assert entry["last_pushed"] is None
    assert entry["pushes"] == 0
    again = health_notify.notify(tmp_path, now=NOW + timedelta(hours=1), channels=[_fake_channel("ok")], report=rep)
    assert [p.kind for p, _ in again] == ["new"]
    assert health_notify.load_state(tmp_path)["findings"]["a"]["pushes"] == 1


def test_undelivered_reminder_keeps_prior_stamp(tmp_path):
    rep = _report(_finding("a"))
    health_notify.notify(tmp_path, now=NOW, channels=[_fake_channel("ok")], report=rep)
    later = NOW + timedelta(hours=25)
    out = health_notify.notify(tmp_path, now=later, channels=[_failing_channel], report=rep)
    assert [p.kind for p, _ in out] == ["reminder"]
    entry = health_notify.load_state(tmp_path)["findings"]["a"]
    assert entry["last_pushed"] == health.iso_z(NOW)
    assert entry["pushes"] == 1
    retry = health_notify.notify(tmp_path, now=later + timedelta(hours=1), channels=[_fake_channel("ok")], report=rep)
    assert [p.kind for p, _ in retry] == ["reminder"]


def test_duplicate_telegram_result_counts_as_delivered(tmp_path):
    def dup(push):
        return {"channel": "telegram", "ok": True, "detail": "duplicate"}

    health_notify.notify(tmp_path, now=NOW, channels=[dup], report=_report(_finding("a")))
    entry = health_notify.load_state(tmp_path)["findings"]["a"]
    assert entry["last_pushed"] == health.iso_z(NOW)
    assert entry["pushes"] == 1


def test_undelivered_with_malformed_prior_state(tmp_path):
    (tmp_path / ".scout-state").mkdir()
    (tmp_path / health_notify.STATE_FILE).write_text(json.dumps({"findings": "bad"}))
    health_notify.notify(tmp_path, now=NOW, channels=[_failing_channel], report=_report(_finding("a")))
    assert health_notify.load_state(tmp_path)["findings"]["a"]["pushes"] == 0


def test_cli_notify_unresolvable_vault_exits_zero(monkeypatch):
    from scout import paths

    def boom(explicit=None):
        raise OSError("no home")

    monkeypatch.setattr(paths, "data_dir", boom)
    result = runner.invoke(app, ["health", "notify"])
    assert result.exit_code == 0, result.output
    assert "cannot resolve the vault" in result.output


def test_last_recovered_is_carried_forward():
    state = {"last_overall": "green", "last_recovered": [{"channel": "x", "ok": True, "detail": "sent"}]}
    _, new = health_notify.plan(_report(), state, now=NOW)
    assert new["last_recovered"] == state["last_recovered"]


def test_cli_notify_does_not_run_callback_evaluation(tmp_path, monkeypatch):
    _vault(tmp_path, monkeypatch)
    calls = []
    real = health.evaluate

    def counting(vault, *, now=None):
        calls.append(1)
        return real(vault, now=now)

    monkeypatch.setattr(health, "evaluate", counting)
    result = runner.invoke(app, ["health", "notify"])
    assert result.exit_code == 0
    assert "run health:" not in result.stdout
    assert len(calls) == 1  # notify's own evaluation only, not the group callback's


# ----- wake grace (I1) ------------------------------------------------------


@pytest.mark.parametrize("fid", ["scheduler.stalled", "slot.stale:morning-briefing"])
def test_a_graced_red_is_recorded_but_not_pushed_at_first_sight(fid):
    pushes, state = health_notify.plan(_report(_finding(fid)), {}, now=NOW)
    assert pushes == []
    assert state["findings"][fid] == {"first_seen": health.iso_z(NOW), "last_pushed": None, "pushes": 0}
    assert state["last_overall"] != "red"  # nothing announced, so nothing to recover from


@pytest.mark.parametrize("fid", ["scheduler.stalled", "slot.stale:morning-briefing"])
def test_a_graced_red_still_present_after_the_grace_pushes_once(fid):
    _, state = health_notify.plan(_report(_finding(fid)), {}, now=NOW)
    pushes, state = health_notify.plan(_report(_finding(fid)), state, now=NOW + timedelta(minutes=10))
    assert pushes == []
    pushes, state = health_notify.plan(_report(_finding(fid)), state, now=NOW + timedelta(minutes=21))
    assert [p.kind for p in pushes] == ["new"]
    assert state["findings"][fid]["first_seen"] == health.iso_z(NOW)
    assert state["findings"][fid]["pushes"] == 1
    assert state["last_overall"] == "red"
    pushes, _ = health_notify.plan(_report(_finding(fid)), state, now=NOW + timedelta(minutes=51))
    assert pushes == []


def test_a_graced_red_exactly_at_the_grace_pushes():
    _, state = health_notify.plan(_report(_finding("scheduler.stalled")), {}, now=NOW)
    pushes, _ = health_notify.plan(_report(_finding("scheduler.stalled")), state, now=NOW + health_notify.GRACE)
    assert [p.kind for p in pushes] == ["new"]


def test_a_graced_red_gone_within_the_grace_is_never_mentioned():
    """Laptop wake: the heartbeat sweep sees no tick, the tick lands minutes later."""
    _, state = health_notify.plan(_report(_finding("scheduler.stalled")), {}, now=NOW)
    pushes, state = health_notify.plan(_report(), state, now=NOW + timedelta(minutes=5))
    assert pushes == []
    assert state["findings"] == {}


def test_a_non_graced_red_still_pushes_at_once_beside_a_graced_one():
    rep = _report(_finding("auth.expired"), _finding("scheduler.stalled"))
    pushes, state = health_notify.plan(rep, {}, now=NOW)
    assert [(p.kind, p.finding_ids) for p in pushes] == [("new", ("auth.expired",))]
    assert state["findings"]["scheduler.stalled"]["last_pushed"] is None
    assert state["last_overall"] == "red"


def test_a_graced_red_in_its_grace_beside_a_yellow_reads_yellow():
    rep = _report(_finding("scheduler.stalled"), _finding("lock.skips", "yellow"))
    _, state = health_notify.plan(rep, {}, now=NOW)
    assert state["last_overall"] == "yellow"


# ----- one state entry per lane (I2) ----------------------------------------


def test_notify_key_folds_lane_findings_onto_their_lane():
    assert health_notify._notify_key("lane.silent:dreaming") == "lane:dreaming"
    assert health_notify._notify_key("lane.dark:dreaming") == "lane:dreaming"
    assert health_notify._notify_key("slot.stale:morning-briefing") == "slot.stale:morning-briefing"
    assert health_notify._notify_key("auth.expired") == "auth.expired"


def test_a_lane_flapping_silent_to_dark_pushes_once():
    pushes, state = health_notify.plan(_report(_finding("lane.silent:dreaming")), {}, now=NOW)
    assert [(p.kind, p.finding_id) for p in pushes] == [("new", "lane:dreaming")]
    pushes, state = health_notify.plan(_report(_finding("lane.dark:dreaming")), state, now=NOW + timedelta(hours=2))
    assert pushes == []
    pushes, state = health_notify.plan(_report(_finding("lane.silent:dreaming")), state, now=NOW + timedelta(hours=9))
    assert pushes == []
    assert set(state["findings"]) == {"lane:dreaming"}
    assert state["findings"]["lane:dreaming"]["pushes"] == 1
    assert state["findings"]["lane:dreaming"]["first_seen"] == health.iso_z(NOW)


# ----- coalesced pushes (I3) ------------------------------------------------


def test_one_outage_with_three_new_reds_is_one_push():
    rep = _report(_finding("lane.dark:research"), _finding("auth.expired"), _finding("lane.dark:dreaming"))
    pushes, state = health_notify.plan(rep, {}, now=NOW)
    assert len(pushes) == 1
    push = pushes[0]
    assert push.kind == "new"
    assert push.finding_ids == ("auth.expired", "lane:dreaming", "lane:research")
    assert push.finding_id == "auth.expired"
    assert push.title == "Scout: 3 problems need attention"
    assert push.body.splitlines() == [
        "• auth.expired is broken — Fix: fix auth.expired",
        "• lane.dark:dreaming is broken — Fix: fix lane.dark:dreaming",
        "• lane.dark:research is broken — Fix: fix lane.dark:research",
    ]
    assert all(state["findings"][k]["pushes"] == 1 for k in push.finding_ids)


def test_auth_expired_is_listed_first_even_when_another_red_sorts_before_it():
    pushes, _ = health_notify.plan(_report(_finding("a"), _finding("auth.expired")), {}, now=NOW)
    assert pushes[0].finding_ids == ("auth.expired", "a")


def _auth_failed_at(at: datetime, *extra: health.Finding, outcome: str = "failed") -> health.RunHealth:
    """auth.expired (plus ``extra``), with a scheduled run that ended ``outcome`` at ``at``."""
    row = health.OutcomeRow(
        slot="consolidation",
        mode="consolidation",
        started_at=at - timedelta(seconds=5),
        finished_at=at,
        exit_code=1,
        failure_class="oauth_expired" if outcome == "failed" else "budget",
        outcome=outcome,
        log=None,
        commits_in_window=0,
        newest_commit=None,
    )
    slot = health.SlotStatus(key="consolidation", type="consolidation", last_fire=at, last_outcome=row)
    return health.build_report([_finding("auth.expired"), *extra], now=at, last_ok_at=None, slots=(slot,))


def test_a_sign_in_failure_is_reminded_after_auth_remind_after_not_a_day():
    """A missed first alert must not mean a day of failed runs in silence."""
    _, state = health_notify.plan(_auth_failed_at(NOW), {}, now=NOW)
    again = _auth_failed_at(NOW + timedelta(minutes=90))  # the next slot fails too
    early = NOW + health_notify.AUTH_REMIND_AFTER - timedelta(minutes=1)
    assert _run(again, state, early)[0] == []
    kinds, pushes, state = _run(again, state, NOW + health_notify.AUTH_REMIND_AFTER)
    assert kinds == ["reminder"]
    assert pushes[0].body.startswith("Still failing after ")
    assert pushes[0].body.endswith("auth.expired is broken\nFix: fix auth.expired")
    assert state["findings"]["auth.expired"]["pushes"] == 2


def test_no_sooner_auth_reminder_when_no_run_failed_since_the_last_push():
    """Signed in again, no run since: auth.expired stays until a run succeeds, but
    nothing new failed, so the heartbeat must not say "Still failing" every 2 h."""
    first = _auth_failed_at(NOW)
    _, state = health_notify.plan(first, {}, now=NOW)
    for hours in (2, 4, 6, 8, 23):
        assert _run(first, state, NOW + timedelta(hours=hours))[0] == [], hours
    assert _run(first, state, NOW + health_notify.REMIND_AFTER)[0] == ["reminder"]


def test_a_skipped_run_since_the_last_push_is_not_a_new_sign_in_failure():
    _, state = health_notify.plan(_auth_failed_at(NOW), {}, now=NOW)
    skipped = _auth_failed_at(NOW + timedelta(hours=1), outcome="skipped_budget")
    assert _run(skipped, state, NOW + health_notify.AUTH_REMIND_AFTER)[0] == []


def test_the_shorter_auth_reminder_leaves_other_reds_on_the_daily_one():
    _, state = health_notify.plan(_auth_failed_at(NOW, _finding("a")), {}, now=NOW)
    pushes, _ = health_notify.plan(
        _auth_failed_at(NOW + timedelta(hours=1), _finding("a")), state, now=NOW + health_notify.AUTH_REMIND_AFTER
    )
    assert [(p.kind, p.finding_ids) for p in pushes] == [("reminder", ("auth.expired",))]


def test_a_desktop_only_vault_is_reminded_of_a_sign_in_failure_on_the_desktop(tmp_path, monkeypatch):
    """The incident, on a vault with only the desktop channel (no Telegram, no
    notify.command): the wrapper's own banner covers the first failure, and the
    notifier's desktop reminder follows AUTH_REMIND_AFTER later, not a day later."""
    from scout.errors import ConfigError

    vault = _vault(tmp_path, monkeypatch)
    (vault / ".scout-logs" / ".auth-alert-sent").write_text(str(int(NOW.timestamp())))
    desktop: list[str] = []
    monkeypatch.setattr(health_notify.notify_desktop, "send", lambda t, b: desktop.append(b) or True)

    def no_telegram(tier, body):
        raise ConfigError("telegram not configured")

    monkeypatch.setattr(health_notify.notify_telegram, "send", no_telegram)
    red = _report(_finding("auth.expired"))

    health_notify.notify(vault, now=NOW, report=red)  # the wrapper's banner already said it
    health_notify.notify(vault, now=NOW + timedelta(minutes=30), report=red)
    assert desktop == []
    health_notify.notify(vault, now=NOW + health_notify.AUTH_REMIND_AFTER, report=red)
    assert desktop == ["auth.expired is broken\nFix: fix auth.expired"]
    # the notifier's banner counts for the wrapper too, so its daily one won't double it
    marker = (vault / ".scout-logs" / ".auth-alert-sent").read_text()
    assert marker == str(int((NOW + health_notify.AUTH_REMIND_AFTER).timestamp()))
    health_notify.notify(vault, now=NOW + health_notify.AUTH_REMIND_AFTER + timedelta(minutes=30), report=red)
    assert len(desktop) == 1  # de-duplicated until the next reminder or recovery


def test_two_overdue_reminders_are_one_push():
    _, state = health_notify.plan(_report(_finding("a"), _finding("b")), {}, now=NOW)
    pushes, state = health_notify.plan(_report(_finding("a"), _finding("b")), state, now=NOW + timedelta(hours=25))
    assert [(p.kind, p.finding_ids) for p in pushes] == [("reminder", ("a", "b"))]
    assert pushes[0].title == "Scout: 2 problems need attention"
    assert pushes[0].body.splitlines() == [
        "• Still failing after 1 day: a is broken — Fix: fix a",
        "• Still failing after 1 day: b is broken — Fix: fix b",
    ]
    assert state["findings"]["a"]["pushes"] == state["findings"]["b"]["pushes"] == 2


def test_a_new_red_beside_an_overdue_one_is_one_new_push():
    _, state = health_notify.plan(_report(_finding("a")), {}, now=NOW)
    pushes, _ = health_notify.plan(_report(_finding("a"), _finding("b")), state, now=NOW + timedelta(hours=25))
    assert [(p.kind, p.finding_ids) for p in pushes] == [("new", ("a", "b"))]
    assert pushes[0].body.splitlines() == [
        "• Still failing after 1 day: a is broken — Fix: fix a",
        "• b is broken — Fix: fix b",
    ]


def test_a_red_not_yet_due_is_left_out_of_the_push():
    _, state = health_notify.plan(_report(_finding("a")), {}, now=NOW)
    pushes, state = health_notify.plan(_report(_finding("a"), _finding("b")), state, now=NOW + timedelta(hours=1))
    assert [(p.kind, p.finding_ids) for p in pushes] == [("new", ("b",))]
    assert pushes[0].title == "Scout: b is broken"
    assert state["findings"]["a"]["pushes"] == 1


def test_a_coalesced_push_and_a_recovered_never_share_a_call():
    _, state = health_notify.plan(_report(_finding("a")), {}, now=NOW)
    pushes, _ = health_notify.plan(_report(), state, now=NOW + timedelta(hours=1))
    assert [p.kind for p in pushes] == ["recovered"]
    assert pushes[0].finding_ids == ()


def test_an_undelivered_coalesced_push_restores_every_listed_key(tmp_path):
    rep = _report(_finding("a"), _finding("b"))
    out = health_notify.notify(tmp_path, now=NOW, channels=[_failing_channel], report=rep)
    assert [p.finding_ids for p, _ in out] == [("a", "b")]
    found = health_notify.load_state(tmp_path)["findings"]
    for key in ("a", "b"):
        assert (found[key]["last_pushed"], found[key]["pushes"]) == (None, 0)
        assert found[key]["last_results"] == [{"channel": "bad", "ok": False, "detail": "error"}]
    again = health_notify.notify(tmp_path, now=NOW + timedelta(hours=1), channels=[_fake_channel("ok")], report=rep)
    assert [p.finding_ids for p, _ in again] == [("a", "b")]
    found = health_notify.load_state(tmp_path)["findings"]
    assert found["a"]["pushes"] == found["b"]["pushes"] == 1


def test_cli_lists_every_key_of_a_coalesced_push(tmp_path, monkeypatch):
    _vault(tmp_path, monkeypatch)
    rep = _report(_finding("a"), _finding("b"))
    monkeypatch.setattr(health, "evaluate", lambda vault, *, now=None: rep)
    monkeypatch.setattr(
        health_notify, "fan_out", lambda push, *, vault, now, channels=None: [{"channel": "x", "ok": True}]
    )
    result = runner.invoke(app, ["health", "notify"])
    assert result.stdout.splitlines() == ["pushed new a,b: x"]


# ----- a crash inside the notifier is visible (I4) --------------------------


def test_notify_reports_an_internal_error_on_stderr(tmp_path, monkeypatch, capsys):
    def boom(vault, *, now=None):
        raise RuntimeError("evaluate exploded " + "z" * 300)

    monkeypatch.setattr(health, "evaluate", boom)
    assert health_notify.notify(tmp_path, now=NOW, channels=[_fake_channel("fake")]) == []
    err = capsys.readouterr().err
    assert err == "health notify: internal error RuntimeError: " + ("evaluate exploded " + "z" * 300)[:200] + "\n"


def test_cli_notify_internal_error_is_on_stderr_and_exits_zero(tmp_path, monkeypatch):
    _vault(tmp_path, monkeypatch)

    def boom(vault, *, now=None):
        raise ValueError("bad ledger")

    monkeypatch.setattr(health, "evaluate", boom)
    result = runner.invoke(app, ["health", "notify", "--quiet"])
    assert result.exit_code == 0
    assert "health notify: internal error ValueError: bad ledger" in result.stderr
    assert result.stdout == ""


# ----- a missing vault is left alone (m4) -----------------------------------


def test_notify_on_a_missing_vault_creates_nothing(tmp_path):
    gone = tmp_path / "no-such-vault"
    calls = []
    out = health_notify.notify(gone, now=NOW, channels=[lambda p: calls.append(p)], report=_report(_finding("a")))
    assert out == []
    assert calls == []
    assert not gone.exists()


# ----- the notifier's files are not vault content (m3) ----------------------


def test_the_vault_gitignore_ignores_the_notifier_state(tmp_path, monkeypatch):
    import os
    import subprocess

    for key in [k for k in os.environ if k.startswith("GIT_")]:
        monkeypatch.delenv(key)
    template = Path(__file__).resolve().parents[3] / "templates" / ".gitignore.tmpl"
    (tmp_path / ".gitignore").write_text(template.read_text(encoding="utf-8"), encoding="utf-8")
    subprocess.run(["git", "init", "-q", str(tmp_path)], check=True)
    paths = [
        health_notify.STATE_FILE,
        health_notify.STATE_FILE + ".tmp",
        health_notify.LOCK_FILE,
        ".scout-state/telegram-sent.jsonl",
        ".scout-state/telegram-sent.jsonl.tmp",
        # The inbound Telegram ledger: the owner's own messages and this host's poll offset, never committed.
        ".scout-state/telegram-inbound/messages.json",
        ".scout-state/telegram-inbound/replies.jsonl",
        ".scout-state/telegram-inbound/offset.json",
        ".scout-state/telegram-inbound/.lock",
    ]
    proc = subprocess.run(
        ["git", "-C", str(tmp_path), "check-ignore", "--no-index", *paths], capture_output=True, text=True
    )
    assert proc.stdout.split() == paths
    kept = subprocess.run(
        ["git", "-C", str(tmp_path), "check-ignore", "--no-index", ".scout-state/schedule.yaml"],
        capture_output=True,
        text=True,
    )
    assert kept.returncode == 1  # the vault's real state is still tracked


def test_two_findings_of_one_lane_in_one_report_share_one_entry():
    rep = _report(_finding("lane.dark:dreaming"), _finding("lane.silent:dreaming"))
    pushes, state = health_notify.plan(rep, {}, now=NOW)
    assert [p.finding_ids for p in pushes] == [("lane:dreaming",)]
    assert set(state["findings"]) == {"lane:dreaming"}
