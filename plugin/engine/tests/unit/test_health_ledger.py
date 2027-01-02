from __future__ import annotations

import json
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest

from scout import health

NOW = datetime(2026, 10, 11, 12, 0, tzinfo=UTC)


def _vault(tmp_path: Path) -> Path:
    v = tmp_path / "Scout"
    (v / ".scout-logs").mkdir(parents=True)
    return v


def _row(at: datetime, *, code: int = 0, klass: str = "ok", slot: str = "morning-briefing", **extra) -> dict:
    started = int((at - timedelta(minutes=5)).timestamp())
    return {
        "slot": slot,
        "mode": "scout",
        "started_at": started,
        "finished_at": int(at.timestamp()),
        "duration_s": 300,
        "exit_code": code,
        "failure_class": klass,
        "log": f"scout-{started}.log",
        **extra,
    }


def _ledger(vault: Path, rows: list[dict | str]) -> None:
    lines = [r if isinstance(r, str) else json.dumps(r) for r in rows]
    (vault / ".scout-logs" / "run-outcomes.jsonl").write_text("\n".join(lines) + "\n", encoding="utf-8")


def _ids(report: health.RunHealth) -> dict[str, str]:
    return {f.id: f.severity for f in report.findings}


def test_no_ledger_and_no_logs_is_green(tmp_path):
    report = health.evaluate(_vault(tmp_path), now=NOW)
    assert report.severity == "green" and report.findings == () and report.last_ok_at is None


def test_one_failure_is_yellow_two_are_red(tmp_path):
    v = _vault(tmp_path)
    _ledger(v, [_row(NOW - timedelta(hours=5)), _row(NOW - timedelta(hours=2), code=1, klass="network")])
    assert _ids(health.evaluate(v, now=NOW)) == {"runs.failing": "yellow"}
    _ledger(
        v,
        [
            _row(NOW - timedelta(hours=5)),
            _row(NOW - timedelta(hours=3), code=1, klass="network"),
            _row(NOW - timedelta(hours=2), code=1, klass="unknown"),
        ],
    )
    report = health.evaluate(v, now=NOW)
    assert _ids(report) == {"runs.failing": "red"}
    assert report.findings[0].since == NOW - timedelta(hours=5)
    assert "last 2 scheduled runs failed (unknown)" in report.findings[0].summary


def test_a_success_ends_the_streak(tmp_path):
    v = _vault(tmp_path)
    _ledger(v, [_row(NOW - timedelta(hours=3), code=1), _row(NOW - timedelta(hours=1))])
    assert health.evaluate(v, now=NOW).severity == "green"


def test_skips_neither_break_nor_extend_the_streak(tmp_path):
    v = _vault(tmp_path)
    _ledger(
        v,
        [
            _row(NOW - timedelta(hours=4), code=1),
            _row(NOW - timedelta(hours=3), outcome="skipped_lock"),
            _row(NOW - timedelta(hours=2), code=1),
        ],
    )
    assert _ids(health.evaluate(v, now=NOW)) == {"runs.failing": "red"}


def test_the_233_shape_is_one_auth_finding_with_the_count(tmp_path):
    """72 oauth_expired rows: one red finding (Q-C), carrying the count and last success."""
    v = _vault(tmp_path)
    ok_at = NOW - timedelta(days=21)
    rows = [_row(ok_at)] + [
        _row(ok_at + timedelta(hours=7 * (i + 1)), code=1, klass="oauth_expired") for i in range(72)
    ]
    _ledger(v, rows)
    report = health.evaluate(v, now=NOW)
    assert _ids(report) == {"auth.expired": "red"}
    f = report.findings[0]
    assert f.since == ok_at and "72 failed runs" in f.summary and health.iso_z(ok_at) in f.summary


def test_auth_is_judged_on_the_newest_non_skip_row(tmp_path):
    v = _vault(tmp_path)
    _ledger(
        v,
        [
            _row(NOW - timedelta(hours=3), code=1, klass="oauth_expired"),
            _row(NOW - timedelta(hours=2), code=1, klass="network"),
        ],
    )
    assert _ids(health.evaluate(v, now=NOW)) == {"runs.failing": "red"}


def _failing(report: health.RunHealth) -> health.Finding:
    (finding,) = [f for f in report.findings if f.id == "runs.failing"]
    return finding


@pytest.mark.parametrize(
    ("extra", "said", "unsaid"),
    [
        # #237: a run that committed before it died did not "produce nothing".
        (
            {"commits_in_window": 2, "newest_commit": "abc1234"},
            "2 commits in that run's window (newest abc1234).",
            "No commits",
        ),
        ({"commits_in_window": 0, "newest_commit": None}, "No commits in that run's window.", "commit(s)"),
        # Unmeasured: say nothing about output at all.
        ({"commits_in_window": None}, "", "commit"),
        ({}, "", "commit"),
    ],
)
def test_a_failing_run_states_only_what_was_measured_in_its_window(tmp_path, extra, said, unsaid):
    v = _vault(tmp_path)
    _ledger(v, [_row(NOW - timedelta(hours=1), code=1, klass="network", **extra)])

    summary = _failing(health.evaluate(v, now=NOW)).summary

    assert summary.startswith("The last scheduled run failed (network).")
    assert said in summary
    assert unsaid not in summary
    assert "by this run" not in summary


def _paused(report: health.RunHealth) -> health.Finding:
    (finding,) = [f for f in report.findings if f.id == "runs.paused"]
    return finding


def test_a_usage_limit_with_a_named_reset_is_one_paused_state(tmp_path):
    """#407, #424: a usage limit lifts on its own. Health says when Scout resumes,
    as one yellow pause rather than a failure that sends anyone to the doctor."""
    v = _vault(tmp_path)
    resets = int((NOW + timedelta(hours=3)).timestamp())
    _ledger(v, [_row(NOW - timedelta(hours=1), code=1, klass="rate_limited", resets_at=resets)])

    report = health.evaluate(v, now=NOW)

    assert _ids(report) == {"runs.paused": "note"}
    finding = _paused(report)
    assert finding.summary.startswith("Claude usage limit — runs paused until 2026-10-11T15:00:00Z.")
    assert finding.fix.startswith("Nothing to fix")
    assert finding.source == "ledger"


def test_a_pause_after_a_failing_streak_is_still_one_pause(tmp_path):
    """#424: the slots that failed on the limit before its reset was parsed, and the
    skips the budget gate records while it holds, read as one pause, not red."""
    v = _vault(tmp_path)
    resets = int((NOW + timedelta(days=3)).timestamp())
    _ledger(
        v,
        [
            _row(NOW - timedelta(hours=30)),
            _row(NOW - timedelta(hours=26), code=1, klass="rate_limited"),
            _row(NOW - timedelta(hours=22), code=1, klass="rate_limited"),
            _row(NOW - timedelta(hours=18), code=1, klass="rate_limited", resets_at=resets),
            {**_row(NOW - timedelta(hours=14)), "outcome": "skipped_budget"},
            {**_row(NOW - timedelta(hours=10)), "outcome": "skipped_budget"},
        ],
    )

    report = health.evaluate(v, now=NOW)

    # A pause clears by itself: for your information, not a problem (spec 2026-12-12).
    assert report.severity == "green"
    assert _ids(report) == {"runs.paused": "note"}
    summary = _paused(report).summary
    assert "paused until 2026-10-14T12:00:00Z" in summary
    assert "3 scheduled runs failed on the limit" in summary


@pytest.mark.parametrize(
    "resets_at",
    [
        pytest.param(int((NOW - timedelta(minutes=10)).timestamp()), id="already-passed"),
        pytest.param("later", id="unreadable"),
        pytest.param(10**20, id="out-of-range"),
        pytest.param(None, id="absent"),
    ],
)
def test_a_usage_limit_without_a_future_reset_reads_as_before(tmp_path, resets_at):
    v = _vault(tmp_path)
    extra = {} if resets_at is None else {"resets_at": resets_at}
    _ledger(v, [_row(NOW - timedelta(hours=1), code=1, klass="rate_limited", **extra)])

    finding = _failing(health.evaluate(v, now=NOW))

    assert finding.summary == "The last scheduled run failed (rate_limited)."
    assert finding.fix.startswith("Run scoutctl bootstrap doctor")


@pytest.mark.parametrize(("first", "severity"), [("rate_limited", "yellow"), ("network", "red")])
def test_two_limits_in_a_row_are_not_red_once_the_last_one_lifted(tmp_path, first, severity):
    """The budget gate lets the next run start, so there is nothing to repair; any other failure in the streak
    is still red."""
    v = _vault(tmp_path)
    _ledger(
        v,
        [
            _row(NOW - timedelta(hours=8), code=1, klass=first, resets_at=int((NOW - timedelta(hours=6)).timestamp())),
            _row(
                NOW - timedelta(hours=5),
                code=1,
                klass="rate_limited",
                resets_at=int((NOW - timedelta(minutes=10)).timestamp()),
            ),
        ],
    )

    assert _failing(health.evaluate(v, now=NOW)).severity == severity


def test_a_reset_on_an_older_row_does_not_speak_for_a_newer_failure(tmp_path):
    v = _vault(tmp_path)
    resets = int((NOW + timedelta(hours=3)).timestamp())
    _ledger(
        v,
        [
            _row(NOW - timedelta(hours=2), code=1, klass="rate_limited", resets_at=resets),
            _row(NOW - timedelta(hours=1), code=1, klass="network"),
        ],
    )

    assert "resumes" not in _failing(health.evaluate(v, now=NOW)).summary


def test_log_fallback_only_without_a_ledger(tmp_path):
    v = _vault(tmp_path)
    (v / ".scout-logs" / "scout-2026-10-11_08-00.log").write_text(
        "...\nFailed to authenticate. API Error: 401\n", encoding="utf-8"
    )
    report = health.evaluate(v, now=NOW)
    assert _ids(report) == {"auth.expired": "red"} and report.findings[0].source == "log"
    _ledger(v, [_row(NOW - timedelta(hours=1))])
    assert health.evaluate(v, now=NOW).severity == "green"


@pytest.mark.parametrize(
    "marker",
    [
        "=== Authentication failure (HTTP 401/403)",
        "Failed to authenticate. API Error: 403",
        "Invalid authentication credentials",
        "Failed to authenticate: OAuth session expired and could not be refreshed",
    ],
)
def test_log_fallback_markers(tmp_path, marker):
    v = _vault(tmp_path)
    (v / ".scout-logs" / "dreaming-2026-10-11_22-00.log").write_text(f"x\n{marker}\n", encoding="utf-8")
    assert "auth.expired" in _ids(health.evaluate(v, now=NOW))


def test_a_session_quoting_an_error_mid_line_is_not_an_auth_failure(tmp_path):
    v = _vault(tmp_path)
    (v / ".scout-logs" / "scout-2026-10-11_08-00.log").write_text(
        "I saw 'Failed to authenticate' in a ticket\n", encoding="utf-8"
    )
    assert health.evaluate(v, now=NOW).severity == "green"


def test_a_bare_401_in_a_run_log_is_not_an_auth_failure(tmp_path):
    """Ported from the doctor's log check: a session that merely *writes about*
    HTTP 401 can't trip the detector (M8)."""
    v = _vault(tmp_path)
    (v / ".scout-logs" / "scout-2026-05-28.log").write_text(
        "The vendor API returned 401 for the old token; noted in the KB.\n", encoding="utf-8"
    )
    assert health.evaluate(v, now=NOW).findings == ()


def test_a_cloudflare_challenge_in_a_run_log_is_not_an_auth_failure(tmp_path):
    """Cloudflare's 403 challenge page reads like the CLI's auth error, but no credential
    was rejected; "log in again" would send the user to fix the wrong thing."""
    v = _vault(tmp_path)
    (v / ".scout-logs" / "scout-2026-10-11_08-00.log").write_text(
        "Failed to authenticate. API Error: 403 Attention Required! | Cloudflare\n", encoding="utf-8"
    )
    assert "auth.expired" not in {f.id for f in health.evaluate(v, now=NOW).findings}


def test_cloudflare_then_a_real_401_is_still_an_auth_failure(tmp_path):
    v = _vault(tmp_path)
    (v / ".scout-logs" / "scout-2026-10-11_08-00.log").write_text(
        "Failed to authenticate. API Error: 403 Attention Required! | Cloudflare\n"
        "=== Claude retry attempt 2/2 at now ===\n"
        "Failed to authenticate. API Error: 401\n"
        "=== Authentication failure (HTTP 401/403) — no retry (exit 1) ===\n",
        encoding="utf-8",
    )
    assert "auth.expired" in {f.id for f in health.evaluate(v, now=NOW).findings}


def test_three_lock_skips_in_a_day_are_yellow(tmp_path):
    v = _vault(tmp_path)
    _ledger(v, [_row(NOW - timedelta(hours=h), outcome="skipped_lock") for h in (20, 10, 1)])
    report = health.evaluate(v, now=NOW)
    assert _ids(report) == {"lock.skips": "yellow"}
    assert report.findings[0].fix == (
        "A long-running session is holding the vault lock; check .scout-logs/ for a run that took hours."
    )
    assert "#218" not in report.findings[0].fix


def test_queued_runs_count_toward_the_lock_warning(tmp_path):
    """#936: a wedged holder now shows as queued rows first; the warning doesn't wait for them to expire."""
    v = _vault(tmp_path)
    _ledger(
        v, [_row(NOW - timedelta(hours=h), outcome=o) for h, o in ((5, "queued"), (3, "queued"), (1, "skipped_lock"))]
    )
    report = health.evaluate(v, now=NOW)
    assert _ids(report) == {"lock.skips": "yellow"}
    assert report.findings[0].summary.startswith("3 runs waited out the vault lock")


def _lost(asked: datetime, finished: datetime, outcome: str, *, queued_since: datetime | None = None) -> dict:
    """A lost wait's ledger row as the runner (or the queue, for an expired run) writes it."""
    row = _row(finished, outcome=outcome)
    row["started_at"] = int(asked.timestamp())
    if queued_since is not None:
        row["queued_since"] = int(queued_since.timestamp())
    return row


def test_one_lost_run_counts_once_toward_the_lock_warning(tmp_path):
    """A queued run leaves a `queued` row (started when it asked for the lock). If the queue starts it and it loses
    the lock again, a second `queued` row under a new run id says `queued_since`; when it expires, a `skipped_lock`
    row does too. All of them are one run."""
    v = _vault(tmp_path)
    first, second = NOW - timedelta(hours=6), NOW - timedelta(hours=5)
    rows = [
        _lost(first, first + timedelta(minutes=30), "queued"),
        _lost(first + timedelta(hours=1), first + timedelta(hours=1, minutes=30), "queued", queued_since=first),
        _lost(first, first + timedelta(hours=2), "skipped_lock", queued_since=first),
        _lost(second, second + timedelta(minutes=30), "queued"),
        _lost(second, second + timedelta(hours=2), "skipped_lock", queued_since=second),
    ]
    _ledger(v, rows)
    assert health.evaluate(v, now=NOW).severity == "green"  # two runs, not five
    _ledger(v, [*rows, _lost(NOW - timedelta(hours=1), NOW - timedelta(minutes=30), "skipped_lock")])
    report = health.evaluate(v, now=NOW)
    assert _ids(report) == {"lock.skips": "yellow"}
    assert report.findings[0].summary.startswith("3 runs waited out the vault lock")


def test_two_lock_skips_are_fine(tmp_path):
    v = _vault(tmp_path)
    _ledger(v, [_row(NOW - timedelta(hours=h), outcome="skipped_lock") for h in (30, 10, 1)])
    assert health.evaluate(v, now=NOW).severity == "green"


def test_malformed_ledger_rows_are_skipped(tmp_path):
    v = _vault(tmp_path)
    _ledger(
        v,
        [
            "not json",
            "[1, 2]",
            json.dumps({"slot": "x"}),
            json.dumps({**_row(NOW), "started_at": "soon"}),
            _row(NOW - timedelta(hours=2), code=1),
            _row(NOW - timedelta(hours=1), code=1),
        ],
    )
    rows = health.read_outcomes(v)
    assert len(rows) == 2
    assert _ids(health.evaluate(v, now=NOW)) == {"runs.failing": "red"}


def test_outcome_field_is_normalised_from_exit_code_when_absent_or_unknown(tmp_path):
    v = _vault(tmp_path)
    _ledger(v, [_row(NOW, code=0), _row(NOW, code=3), _row(NOW, code=0, outcome="bogus")])
    assert [r.outcome for r in health.read_outcomes(v)] == ["ok", "failed", "ok"]


@pytest.mark.parametrize("bad", [[], {}, ["usage_limit"], 3])
@pytest.mark.parametrize("field", ["outcome", "skip_reason", "runner", "trigger", "sign_in", "agent_runtime_fallback"])
def test_a_non_string_where_a_code_belongs_reads_as_no_code(tmp_path, field, bad):
    """A hand-edited row with a list or an object in a coded field: membership in a set would raise
    TypeError and fail every ledger reader (#919 review). It reads as no value instead."""
    v = _vault(tmp_path)
    _ledger(v, [_row(NOW, **{"outcome": "skipped_budget", "skip_reason": "usage_limit", field: bad})])
    (row,) = health.read_outcomes(v)
    assert getattr(row, field) == ("ok" if field == "outcome" else None)
    health.evaluate(v, now=NOW)


@pytest.mark.parametrize(
    ("newest", "red"),
    [
        ([], True),
        ([{"outcome": "skipped_lock"}], True),  # says nothing about the check
        ([{"outcome": "skipped_budget", "skip_reason": "cost_cap"}], False),  # the check answered
        ([{}], False),
    ],
)
def test_a_budget_check_that_crashed_is_red_until_it_works(tmp_path, newest, red):
    v = _vault(tmp_path)
    crashed = {"outcome": "skipped_budget", "skip_reason": "check_failed"}
    rows = [{}, crashed, crashed, *newest]
    _ledger(v, [_row(NOW - timedelta(hours=len(rows) - i), **extra) for i, extra in enumerate(rows)])
    found = {f.id: f for f in health.evaluate(v, now=NOW).findings}
    assert ("runs.budget_check_failed" in found) is red
    if red:
        finding = found["runs.budget_check_failed"]
        assert finding.severity == "red" and "The last 2 scheduled runs were skipped" in finding.summary


def test_report_to_dict_shape(tmp_path):
    v = _vault(tmp_path)
    _ledger(v, [_row(NOW - timedelta(hours=1), code=1, klass="network")])
    d = health.evaluate(v, now=NOW).to_dict()
    assert d["severity"] == "yellow" and d["evaluated_at"] == "2026-10-11T12:00:00Z" and d["last_ok_at"] is None
    assert d["findings"] == [
        {
            "id": "runs.failing",
            "check": "runs.failing",
            "group": "fix",
            "action": {"kind": "investigate", "target": None},
            "severity": "yellow",
            "since": None,
            "summary": "The last scheduled run failed (network).",
            "fix": d["findings"][0]["fix"],
            "source": "ledger",
            # The row's log isn't on disk, so there is no line to quote and no log to open (#445).
            "detail": None,
            "log": None,
            "until": None,
            "cause": None,
        }
    ]
    assert set(d) == {"severity", "evaluated_at", "last_ok_at", "findings", "slots"}


def test_notes_never_raise_severity():
    note = health.Finding(id="update.last", severity="note", since=None, summary="s", fix="f", source="x")
    assert health.build_report([note], now=NOW, last_ok_at=None).severity == "green"
    assert health.build_report([note], now=NOW, last_ok_at=None).exit_code == 0


def test_slot_status_to_dict():
    row = health.OutcomeRow(
        slot="morning-briefing",
        mode="scout",
        started_at=NOW - timedelta(minutes=5),
        finished_at=NOW,
        exit_code=1,
        failure_class="network",
        outcome="failed",
        log=None,
        commits_in_window=None,
        newest_commit=None,
    )
    assert health.SlotStatus("morning-briefing", "scout", NOW, row).to_dict() == {
        "key": "morning-briefing",
        "type": "scout",
        "last_fire": "2026-10-11T12:00:00Z",
        "last_outcome": {"outcome": "failed", "finished_at": "2026-10-11T12:00:00Z", "failure_class": "network"},
    }
    assert health.SlotStatus("k", "t", None, None).to_dict() == {
        "key": "k",
        "type": "t",
        "last_fire": None,
        "last_outcome": None,
    }


def test_optional_commit_fields_blank_lines_and_mode_fallback(tmp_path):
    v = _vault(tmp_path)
    mode_only = {k: val for k, val in _row(NOW).items() if k != "slot"}
    _ledger(
        v,
        [
            "",
            _row(NOW, commits_in_window=2, newest_commit="abc1234"),
            _row(NOW, commits_in_window="many"),
            mode_only,
        ],
    )
    rows = health.read_outcomes(v)
    assert [(r.commits_in_window, r.newest_commit) for r in rows] == [(2, "abc1234"), (None, None), (None, None)]
    assert rows[2].slot == "scout"


def test_row_without_slot_or_mode_is_skipped(tmp_path):
    v = _vault(tmp_path)
    bare = {k: val for k, val in _row(NOW).items() if k not in ("slot", "mode")}
    _ledger(v, [bare])
    assert health.read_outcomes(v) == []


def test_missing_vault_and_empty_logs_dir_are_green(tmp_path):
    assert health.evaluate(tmp_path / "nowhere", now=NOW).severity == "green"
    (tmp_path / "empty" / ".scout-logs").mkdir(parents=True)
    assert health.evaluate(tmp_path / "empty", now=NOW).severity == "green"


def test_log_fallback_reads_only_the_tail_and_survives_unreadable_logs(tmp_path):
    v = _vault(tmp_path)
    log = v / ".scout-logs" / "scout-2026-10-11_08-00.log"
    log.write_text("Failed to authenticate. API Error: 401\n" + "x" * 70000 + "\n", encoding="utf-8")
    assert health.evaluate(v, now=NOW).severity == "green"  # marker is outside the last 64 KiB
    assert health._tail_text(v / ".scout-logs" / "gone.log") == ""
    broken = v / ".scout-logs" / "dreaming-broken.log"
    broken.symlink_to(v / "does-not-exist")  # glob finds it; stat() raises
    assert health.evaluate(v, now=NOW).severity == "green"


def _recurring(report: health.RunHealth) -> health.Finding:
    (f,) = [f for f in report.findings if f.id == "runs.recurring"]
    return f


def test_failures_with_successes_between_them_stay_visible(tmp_path):
    """A vault failing about twice a day must not read green after each success (runs.failing alone does)."""
    v = _vault(tmp_path)
    _ledger(
        v,
        [
            _row(NOW - timedelta(hours=40), code=1, klass="budget", slot="morning-consolidation"),
            _row(NOW - timedelta(hours=38)),
            _row(NOW - timedelta(hours=26), code=1, klass="budget", slot="evening-consolidation"),
            _row(NOW - timedelta(hours=24)),
            _row(NOW - timedelta(hours=9), code=1, klass="budget", slot="morning-consolidation"),
            _row(NOW - timedelta(hours=3), outcome="skipped_lock"),
            _row(NOW - timedelta(hours=1)),
        ],
    )
    report = health.evaluate(v, now=NOW)
    assert _ids(report) == {"runs.recurring": "yellow"}
    f = _recurring(report)
    assert f.summary == (
        "3 of the last 6 scheduled runs failed in the past 48 h, with successes in between (budget ×3). "
        "Failed slots: evening-consolidation, morning-consolidation."
    )
    assert f.since == NOW - timedelta(hours=40)
    assert "connectors.inputs.max_budget" in f.fix and "claude --max-budget-usd" in f.fix


def test_two_failures_in_two_days_are_not_a_pattern(tmp_path):
    v = _vault(tmp_path)
    _ledger(
        v,
        [
            _row(NOW - timedelta(hours=30), code=1),
            _row(NOW - timedelta(hours=20)),
            _row(NOW - timedelta(hours=10), code=1),
            _row(NOW - timedelta(hours=1)),
        ],
    )
    assert health.evaluate(v, now=NOW).severity == "green"


def test_recurring_failures_name_every_class_and_point_at_the_newest_log(tmp_path):
    v = _vault(tmp_path)
    rows = [
        _row(NOW - timedelta(hours=10), code=1, klass="network"),
        _row(NOW - timedelta(hours=8)),
        _row(NOW - timedelta(hours=6), code=1, klass="network"),
        _row(NOW - timedelta(hours=4), code=1, klass="budget"),
        _row(NOW - timedelta(hours=2)),
    ]
    _ledger(v, rows)
    f = _recurring(health.evaluate(v, now=NOW))
    assert "(network ×2, budget ×1)" in f.summary
    assert f.fix == f"Run scoutctl bootstrap doctor and read the newest failed log: .scout-logs/{rows[3]['log']}"


def test_an_unbroken_streak_is_runs_failing_only(tmp_path):
    v = _vault(tmp_path)
    _ledger(v, [_row(NOW - timedelta(hours=h), code=1) for h in (6, 4, 2)])
    assert _ids(health.evaluate(v, now=NOW)) == {"runs.failing": "red"}


def test_a_failing_last_run_after_earlier_failures_is_both(tmp_path):
    v = _vault(tmp_path)
    _ledger(
        v,
        [
            _row(NOW - timedelta(hours=10), code=1),
            _row(NOW - timedelta(hours=9)),
            _row(NOW - timedelta(hours=8), code=1),
            _row(NOW - timedelta(hours=6), code=1),
            _row(NOW - timedelta(hours=4)),
            _row(NOW - timedelta(hours=2), code=1),
        ],
    )
    report = health.evaluate(v, now=NOW)
    assert _ids(report) == {"runs.failing": "yellow", "runs.recurring": "yellow"}
    # The trailing failure is runs.failing's, not counted again here.
    assert _recurring(report).summary.startswith("3 of the last 5 scheduled runs failed")


def test_a_streak_that_has_ended_is_green(tmp_path):
    """A login that expired for three runs and was renewed is fixed, not recurring."""
    v = _vault(tmp_path)
    _ledger(
        v,
        [
            _row(NOW - timedelta(hours=20)),
            *[_row(NOW - timedelta(hours=h), code=1, klass="oauth_expired") for h in (16, 12, 8)],
            *[_row(NOW - timedelta(hours=h)) for h in (6, 4, 2)],
        ],
    )
    assert health.evaluate(v, now=NOW).severity == "green"


def test_a_trailing_streak_is_left_to_its_own_finding(tmp_path):
    """A usage-limit pause stays the only finding (#424), and a trailing login
    failure isn't counted as one more class of the recurring pattern."""
    v = _vault(tmp_path)
    resets = int((NOW + timedelta(hours=3)).timestamp())
    _ledger(
        v,
        [
            _row(NOW - timedelta(hours=10), code=1, klass="network"),
            _row(NOW - timedelta(hours=8)),
            _row(NOW - timedelta(hours=4), code=1, klass="rate_limited"),
            _row(NOW - timedelta(hours=2), code=1, klass="rate_limited", resets_at=resets),
        ],
    )
    assert _ids(health.evaluate(v, now=NOW)) == {"runs.paused": "note"}

    budget = [
        _row(NOW - timedelta(hours=h), code=1, klass="budget") if h % 2 == 0 else _row(NOW - timedelta(hours=h))
        for h in (30, 29, 28, 27, 26, 25)
    ]
    oauth = [_row(NOW - timedelta(hours=h), code=1, klass="oauth_expired") for h in (6, 4, 2)]
    _ledger(v, [*budget, *oauth])
    report = health.evaluate(v, now=NOW)
    assert _ids(report) == {"auth.expired": "red", "runs.recurring": "yellow"}
    assert "(budget ×3)" in _recurring(report).summary


def test_failures_older_than_two_days_do_not_recur(tmp_path):
    v = _vault(tmp_path)
    _ledger(
        v,
        [
            _row(NOW - timedelta(hours=60), code=1),
            _row(NOW - timedelta(hours=50), code=1),
            _row(NOW - timedelta(hours=20)),
            _row(NOW - timedelta(hours=10), code=1),
            _row(NOW - timedelta(hours=1)),
        ],
    )
    assert health.evaluate(v, now=NOW).severity == "green"


def test_three_lifted_limits_in_a_row_are_red(tmp_path):
    """No run has got through for three tries: that is no pause any more."""
    v = _vault(tmp_path)
    rows = [
        _row(
            NOW - timedelta(hours=h),
            code=1,
            klass="rate_limited",
            resets_at=int((NOW - timedelta(hours=h - 2)).timestamp()),
        )
        for h in (12, 8, 4)
    ]
    _ledger(v, rows)
    assert _failing(health.evaluate(v, now=NOW)).severity == "red"


def test_runs_cut_off_partway_say_so_and_stay_yellow_until_three(tmp_path):
    """#1181: scout.lost_runs writes the row of a run that a restart ended. Nothing to repair in Scout."""
    v = _vault(tmp_path)
    rows = [
        _row(NOW - timedelta(hours=9 - n), code=1, klass="interrupted", lost_commits=n, slot=f"s{n}") for n in range(3)
    ]
    for count, severity in ((1, "yellow"), (2, "yellow"), (3, "red")):
        _ledger(v, rows[:count])
        report = health.evaluate(v, now=NOW)
        finding = next(f for f in report.findings if f.id == "runs.failing")
        assert finding.severity == severity
        assert "cut off partway" in finding.fix and "tries such a run once more" in finding.fix
    assert [r.lost_commits for r in health.read_outcomes(v)] == [0, 1, 2]


def test_a_lost_commit_count_that_is_no_count_is_unknown(tmp_path):
    v = _vault(tmp_path)
    _ledger(v, [_row(NOW, code=1, klass="interrupted", lost_commits=bad) for bad in (None, -1, "two", True)])
    assert [r.lost_commits for r in health.read_outcomes(v)] == [None] * 4
