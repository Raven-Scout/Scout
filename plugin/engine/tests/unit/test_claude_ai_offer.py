"""Runs that get no claude.ai connectors raise one problem, not one alert per connector (spec 2026-12-08 §7).

``scout.claude_ai_offer`` counts the claude.ai connectors a scheduled run was offered, from the
``deferred_tools_delta`` attachments of its transcript (the ``session-tool-log`` Stop hook writes
``.scout-logs/claude-ai-offer.json``, which the runner copies into the ledger row as
``claude_ai_tools`` beside ``sign_in``). From the newest such row ``scoutctl health`` raises
``connectors.unavailable`` or ``connectors.off_by_token``, and the connector report holds back the
claude.ai connectors' own alerts. Transcript rows here are made up in the shape Claude Code writes;
the server and connector names are generic.
"""

from __future__ import annotations

import io
import json
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest

from scout import claude_ai_offer as offer
from scout import claude_auth, health
from scout.hooks.session_tool_log import run as stop_hook
from scout.scripts import connector_health_report as report

NOW = datetime(2026, 12, 8, 12, 0, tzinfo=UTC)
FAKE = "sk-ant-oat01-FAKE-TEST-TOKEN-0000000000000000"


def _delta(added=(), readded=(), pending=(), needs_auth=(), failed=()) -> dict:
    return {
        "type": "attachment",
        "attachment": {
            "type": "deferred_tools_delta",
            "addedNames": list(added),
            "addedLines": [],
            "removedNames": [],
            "readdedNames": list(readded),
            "pendingMcpServers": list(pending),
            "needsAuthMcpServers": list(needs_auth),
            "failedMcpServers": list(failed),
        },
    }


WITH_CONNECTORS = [
    _delta(
        added=["Read", "mcp__claude_ai_Slack__read", "mcp__claude_ai_Slack__send", "mcp__local__x"],
        pending=["claude.ai Calendar", "local"],
        needs_auth=["claude.ai Notes"],
    ),
    _delta(readded=["mcp__claude_ai_Slack__read", "mcp__claude_ai_Mail__search"], failed=["claude.ai Drive"]),
]
WITHOUT = [_delta(added=["Read", "mcp__local__x"], pending=["local"]), _delta(added=["Grep"])]


def _transcript(path: Path, rows: list[dict]) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    first = {"type": "user", "message": {"role": "user", "content": "run"}}
    path.write_text("\n".join(json.dumps(r) for r in [first, *rows]) + "\n{torn line deferred_tools_delta\n[1]\n")
    return path


# --- measuring ---------------------------------------------------------------------------


def test_measure_counts_distinct_claude_ai_tools_and_servers() -> None:
    assert offer.measure(WITH_CONNECTORS) == (True, 3, 3)
    assert offer.measure(WITHOUT) == (True, 0, 0)


def test_a_transcript_without_a_delta_is_not_measured() -> None:
    rows = [{"type": "user"}, {"attachment": {"type": "date"}}, {"attachment": "x"}]
    assert offer.measure(rows) == (False, 0, 0)
    weird = [{"attachment": {"type": "deferred_tools_delta", "addedNames": "x", "pendingMcpServers": [1, None]}}]
    assert offer.measure(weird) == (True, 0, 0)


def test_record_and_read_round_trip(tmp_path: Path) -> None:
    t = _transcript(tmp_path / "t.jsonl", WITH_CONNECTORS)
    got = offer.record(tmp_path / "v", t, session_id="s1", mode="morning-briefing", now=NOW)
    assert got == offer.Offer("s1", "morning-briefing", NOW, True, 3, 3)
    assert offer.read(tmp_path / "v") == got
    doc = json.loads(offer.offer_path(tmp_path / "v").read_text())
    assert doc == {
        "schema_version": 1,
        "session_id": "s1",
        "mode": "morning-briefing",
        "at": "2026-12-08T12:00:00Z",
        "measured": True,
        "claude_ai_tools": 3,
        "claude_ai_servers": 3,
    }


def test_a_missing_transcript_records_not_measured(tmp_path: Path) -> None:
    got = offer.record(tmp_path / "v", tmp_path / "absent.jsonl", session_id="s", mode="m", now=NOW)
    assert got is not None and not got.measured and not got.none_offered


def test_an_unwritable_record_is_none(tmp_path: Path) -> None:
    vault = tmp_path / "v"
    vault.mkdir()
    (vault / ".scout-logs").write_text("a file where the folder goes")
    t = _transcript(tmp_path / "t.jsonl", WITHOUT)
    assert offer.record(vault, t, session_id="s", mode="m", now=NOW) is None


@pytest.mark.parametrize(
    "text",
    [
        "",
        "[]",
        '{"schema_version": 2}',
        '{"schema_version": 1, "session_id": "s"}',
        '{"schema_version": 1, "session_id": "s", "mode": "m", "at": "2026-12-08T12:00:00Z", '
        '"measured": "yes", "claude_ai_tools": 0, "claude_ai_servers": 0}',
    ],
)
def test_a_bad_record_reads_as_none(tmp_path: Path, text: str) -> None:
    offer.offer_path(tmp_path).parent.mkdir(parents=True)
    offer.offer_path(tmp_path).write_text(text)
    assert offer.read(tmp_path) is None


# --- deciding ----------------------------------------------------------------------------


def _row(*, sign_in: str | None, tools: int | None, outcome: str = "ok", reason: str | None = None, **kw):
    finished = kw.pop("finished", NOW - timedelta(hours=1))
    return health.OutcomeRow(
        slot=kw.pop("slot", "morning-briefing"),
        mode="scout",
        started_at=finished - timedelta(minutes=5),
        finished_at=finished,
        exit_code=0 if outcome == "ok" else 1,
        failure_class="ok" if outcome == "ok" else "unknown",
        outcome=outcome,
        log=None,
        commits_in_window=1,
        newest_commit="a1b2c3d",
        sign_in=sign_in,
        sign_in_reason=reason,
        claude_ai_tools=tools,
    )


@pytest.mark.parametrize(
    ("sign_in", "tools", "kind"),
    [
        ("login", 0, offer.UNAVAILABLE),
        ("token", 0, offer.OFF_BY_TOKEN),
        ("token", None, offer.OFF_BY_TOKEN),  # unmeasured: a token never gets them
        ("environment", 0, offer.OFF_BY_TOKEN),
        ("login", 335, None),
        ("login", None, None),  # unmeasured login says nothing
        ("token", 12, None),  # measured with some: the token works after all
    ],
)
def test_connector_loss_reads_the_newest_signed_in_run(sign_in: str, tools: int | None, kind: str | None) -> None:
    rows = [_row(sign_in="login", tools=335, finished=NOW - timedelta(days=1)), _row(sign_in=sign_in, tools=tools)]
    loss = offer.connector_loss(rows)
    assert (loss.kind if loss else None) == kind
    assert loss is None or loss.row is rows[-1]


def test_connector_loss_skips_skips_and_rows_without_a_sign_in() -> None:
    rows = [
        _row(sign_in="token", tools=0, finished=NOW - timedelta(hours=3)),
        _row(sign_in=None, tools=None, finished=NOW - timedelta(hours=2)),  # an older runner, or another runtime
        _row(sign_in="login", tools=0, outcome="skipped_lock"),
    ]
    loss = offer.connector_loss(rows)
    assert loss is not None and loss.kind == offer.OFF_BY_TOKEN and loss.row is rows[0]
    assert offer.connector_loss([]) is None
    assert offer.connector_loss([_row(sign_in=None, tools=0)]) is None


# --- the Stop hook -----------------------------------------------------------------------


def test_the_stop_hook_records_the_offer(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    vault = tmp_path / "vault"
    monkeypatch.setenv("SCOUT_MODE", "morning-briefing")
    monkeypatch.setenv("SCOUT_DATA_DIR", str(vault))
    t = _transcript(tmp_path / "abc.jsonl", WITHOUT)
    ev = stop_hook(stdin=io.StringIO(json.dumps({"transcript_path": str(t), "session_id": "abc"})))
    assert ev is not None and ev.payload["claude_ai_offer"]["claude_ai_tools"] == 0
    got = offer.read(vault)
    assert got is not None and got.session_id == "abc" and got.mode == "morning-briefing" and got.none_offered


# --- the connector report ----------------------------------------------------------------


def _calls(log_dir: Path, sid: str, mode: str, ts: datetime, calls: dict[str, tuple[int, int]]) -> None:
    rows = []
    for connector, (ok, err) in calls.items():
        for i in range(ok + err):
            rows.append(
                {
                    "ts": (ts + timedelta(seconds=i)).isoformat().replace("+00:00", "Z"),
                    "session_id": sid,
                    "mode": mode,
                    "tool": "x",
                    "connector": connector,
                    "error": i >= ok,
                    **({"err": "boom"} if i >= ok else {}),
                }
            )
    path = log_dir / f"connector-calls-{ts.date().isoformat()}.jsonl"
    with path.open("a") as f:
        f.write("".join(json.dumps(r) + "\n" for r in rows))


def _seed_switch(vault: Path) -> None:
    """Three healthy briefings, then three that reach no claude.ai connector (github fails too)."""
    log = vault / ".scout-logs"
    base = NOW - timedelta(days=6)
    healthy = {"github": (5, 0), "mcp:claude_ai_Slack": (8, 0), "mcp:claude_ai_Granola": (4, 0)}
    for i in range(3):
        _calls(log, f"old{i}", "morning-briefing", base + timedelta(days=i), healthy)
    for i in range(3):
        _calls(log, f"new{i}", "morning-briefing", base + timedelta(days=3 + i), {"github": (0, 4)})


def _ledger(vault: Path, rows: list[dict]) -> None:
    base = {"slot": "morning-briefing", "mode": "scout", "exit_code": 0, "failure_class": "ok", "outcome": "ok"}
    lines = []
    for i, extra in enumerate(rows):
        at = int((NOW - timedelta(hours=len(rows) - i)).timestamp())
        lines.append(json.dumps({**base, "started_at": at - 300, "finished_at": at, **extra}))
    (vault / ".scout-logs").mkdir(parents=True, exist_ok=True)
    (vault / ".scout-logs" / "run-outcomes.jsonl").write_text("\n".join(lines) + "\n")


def _prior_state(vault: Path) -> None:
    """Last run's state still holds a per-connector alert, as before this change."""
    prior = {
        "schema_version": 1,
        "generated_at": "2026-12-07T09:00:00Z",
        "mode": "morning-briefing",
        "alerts": [
            {
                "connector_key": "mcp:claude_ai_Granola",
                "level": "CRITICAL",
                "name": "Granola",
                "reason": "old",
                "ts": "2026-12-07T09:00:00Z",
                "first_seen": "2026-12-07T09:00:00Z",
            }
        ],
    }
    (vault / ".scout-logs" / report.ALERTS_STATE_FILENAME).write_text(json.dumps(prior))


@pytest.fixture
def frozen(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(report, "_default_now", lambda: NOW)
    monkeypatch.setattr(report, "fire_macos_notification", lambda alerts: None)


def test_without_the_measurement_each_claude_ai_connector_alerts(fake_data_dir: Path, frozen: None) -> None:
    _seed_switch(fake_data_dir)
    _ledger(fake_data_dir, [{"sign_in": "login"}])  # not measured
    keys = [a["connector_key"] for a in report.run(data_dir=fake_data_dir).payload["alerts"]]
    assert "mcp:claude_ai_Slack" in keys and "mcp:claude_ai_Granola" in keys
    page = (fake_data_dir / "knowledge-base" / "connector-health.md").read_text()
    assert "claude.ai connectors not alerted" not in page


@pytest.mark.parametrize(
    ("row", "said"),
    [
        ({"sign_in": "token", "claude_ai_tools": 0}, "long-lived token"),
        ({"sign_in": "login", "claude_ai_tools": 0}, "signed in with your Claude login"),
    ],
)
def test_a_run_offered_nothing_holds_back_the_claude_ai_alerts(
    fake_data_dir: Path, frozen: None, row: dict, said: str
) -> None:
    _seed_switch(fake_data_dir)
    _ledger(fake_data_dir, [{"sign_in": "login", "claude_ai_tools": 335}, row])
    _prior_state(fake_data_dir)
    ev = report.run(data_dir=fake_data_dir)
    keys = [a["connector_key"] for a in ev.payload["alerts"]]
    assert keys == ["github"]  # other connectors still alert, and no stand-in alert is added
    state = json.loads((fake_data_dir / ".scout-logs" / report.ALERTS_STATE_FILENAME).read_text())
    assert [a["connector_key"] for a in state["alerts"]] == ["github"]  # the old Granola alert ends
    page = (fake_data_dir / "knowledge-base" / "connector-health.md").read_text()
    assert "**claude.ai connectors not alerted:**" in page and said in page and "scoutctl health" in page
    pending = (fake_data_dir / ".scout-cache" / "connector-alerts-pending.md").read_text()
    assert "claude_ai" not in pending and "Granola" not in pending


def test_hold_back_keeps_alerts_when_nothing_is_lost() -> None:
    alerts = [report.Alert("CRITICAL", "Slack", "r", "mcp:claude_ai_Slack", "")]
    assert report.hold_back_claude_ai(alerts, None) is alerts


# --- scoutctl health ---------------------------------------------------------------------


@dataclass(frozen=True)
class _Record:
    """The shape the re-login work proposes for ``claude_auth.read_login_record``."""

    schema_version: int
    checked_at: datetime
    method: str
    ends_at: datetime | None
    source: str


def _login_ends(monkeypatch: pytest.MonkeyPatch, ends: datetime | None, method: str = "claude.ai") -> None:
    record = _Record(1, NOW, method, ends, "auth-status")
    monkeypatch.setattr(claude_auth, "read_login_record", lambda home=None: record, raising=False)


def _found(vault: Path, home: Path, prefix: tuple[str, ...] = ("connectors.", "auth.login")) -> list[health.Finding]:
    found = health.connector_findings(health.read_outcomes(vault), vault=vault, home=home, now=NOW, tz=UTC)
    assert [f.id for f in found] == [f.id for f in found if f.id.startswith(prefix)]
    return found


def test_a_token_run_raises_off_by_token_with_the_pre_p1_fix(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    _ledger(tmp_path, [{"sign_in": "token", "claude_ai_tools": 0}])
    _login_ends(monkeypatch, NOW + timedelta(days=2))  # named in the fix; no separate login_ending
    (f,) = _found(tmp_path, tmp_path)
    assert (f.id, f.severity, f.source) == ("connectors.off_by_token", "yellow", "ledger")
    assert f.summary == (
        "Scheduled runs sign in with a long-lived token, so they get none of your claude.ai connectors "
        "(Granola, Slack, Gmail…)."
    )
    assert f.fix.startswith("Sign in to Claude again so runs get your connectors (your sign-in ends on 2026-12-10).")
    assert "scoutctl auth clear" in f.fix and "no fallback" in f.fix


def test_off_by_token_after_p1_names_only_the_sign_in(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    _ledger(tmp_path, [{"sign_in": "token", "sign_in_reason": "login_expired"}])
    monkeypatch.delattr(claude_auth, "read_login_record", raising=False)
    (f,) = _found(tmp_path, tmp_path)
    assert f.fix == "Sign in to Claude again so runs get your connectors."


def test_a_token_from_the_environment_names_the_variable(tmp_path: Path) -> None:
    _ledger(tmp_path, [{"sign_in": "environment", "claude_ai_tools": 0}])
    (f,) = _found(tmp_path, tmp_path)
    assert f.id == "connectors.off_by_token" and "CLAUDE_CODE_OAUTH_TOKEN" in f.summary
    assert "CLAUDE_CODE_OAUTH_TOKEN" in f.fix


def test_a_login_run_offered_nothing_is_red(tmp_path: Path) -> None:
    _ledger(tmp_path, [{"sign_in": "login", "claude_ai_tools": 0, "slot": "midday"}])
    (f,) = _found(tmp_path, tmp_path)
    assert (f.id, f.severity) == ("connectors.unavailable", "red")
    assert "last midday run signed in with your Claude login" in f.summary and "claude.ai" in f.fix


@pytest.mark.parametrize(
    ("ends", "severity", "text"),
    [
        (NOW + timedelta(days=4), "yellow", "ends on 2026-12-12"),
        (NOW + timedelta(hours=6), "red", "ends on 2026-12-08"),
        (NOW - timedelta(days=1), "red", "ended on 2026-12-07"),
        (NOW + timedelta(days=6), None, None),
    ],
)
def test_the_login_ending(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, ends: datetime, severity: str | None, text: str | None
) -> None:
    _ledger(tmp_path, [{"sign_in": "login", "claude_ai_tools": 335}])
    _login_ends(monkeypatch, ends)
    found = _found(tmp_path, tmp_path)
    if severity is None:
        assert found == []
        return
    (f,) = found
    assert (f.id, f.severity) == ("auth.login_ending", severity)
    assert f.summary == f"Your Claude sign-in for runs {text}."


@pytest.mark.parametrize("case", ["no_reader", "no_record", "not_claude_ai", "no_end", "naive", "raises"])
def test_no_usable_login_record_stays_silent(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, case: str) -> None:
    _ledger(tmp_path, [{"sign_in": "login", "claude_ai_tools": 335}])
    if case == "no_reader":
        monkeypatch.delattr(claude_auth, "read_login_record", raising=False)
    elif case == "no_record":
        monkeypatch.setattr(claude_auth, "read_login_record", lambda home=None: None, raising=False)
    elif case == "raises":

        def boom(home=None):
            raise RuntimeError("broken")

        monkeypatch.setattr(claude_auth, "read_login_record", boom, raising=False)
    else:
        ends = {"not_claude_ai": NOW, "no_end": None, "naive": datetime(2026, 12, 8)}[case]
        _login_ends(monkeypatch, ends, method="console" if case == "not_claude_ai" else "claude.ai")
    assert _found(tmp_path, tmp_path) == []


def test_evaluate_carries_the_finding(tmp_path: Path, linux: None) -> None:
    vault = tmp_path / "Scout"
    _ledger(vault, [{"sign_in": "token", "claude_ai_tools": 0}])
    _store_token(tmp_path)
    report_ = health.evaluate(vault, now=NOW, home=tmp_path)
    assert "connectors.off_by_token" in [f.id for f in report_.findings]
    assert FAKE not in json.dumps(report_.to_dict())


@pytest.fixture
def linux(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(claude_auth, "_system", lambda: "Linux")


def _store_token(home: Path) -> None:
    claude_auth.save_token(claude_auth.default_store(home=home), FAKE, now=NOW - timedelta(days=1))
