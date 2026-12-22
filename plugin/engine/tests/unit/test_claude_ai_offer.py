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


def _counted(rows: list[dict]) -> offer.Counter:
    counter = offer.Counter()
    for _ in counter.watch(rows):
        pass
    return counter


def test_record_and_read_round_trip(tmp_path: Path) -> None:
    v = tmp_path / "v"
    got = offer.record(v, _counted(WITH_CONNECTORS), session_id="s1", mode="morning-briefing", run_log="a.log", now=NOW)
    assert got == offer.Offer("s1", "morning-briefing", NOW, True, 3, 3, "a.log")
    assert offer.read(v, "a.log") == got
    assert offer.read(v, "other.log") is None
    doc = json.loads(offer.offer_path(v).read_text())
    assert doc == {
        "schema_version": 1,
        "runs": {
            "a.log": {
                "session_id": "s1",
                "mode": "morning-briefing",
                "at": "2026-12-08T12:00:00Z",
                "measured": True,
                "claude_ai_tools": 3,
                "claude_ai_servers": 3,
            }
        },
    }


def test_overlapping_runs_keep_their_own_counts(tmp_path: Path) -> None:
    """A respond run that ends inside a scheduled run never hands it its count (review of #917)."""
    v = tmp_path / "v"
    offer.record(v, _counted(WITH_CONNECTORS), session_id="sched", mode="m", run_log="scout-1.log", now=NOW)
    offer.record(v, _counted(WITHOUT), session_id="resp", mode="respond", run_log="respond-1.log", now=NOW)
    sched, resp = offer.read(v, "scout-1.log"), offer.read(v, "respond-1.log")
    assert sched is not None and sched.tools == 3 and resp is not None and resp.none_offered
    # A retry of the same run replaces its entry; only the newest KEEP_RUNS runs stay.
    offer.record(v, _counted(WITHOUT), session_id="sched2", mode="m", run_log="scout-1.log", now=NOW)
    again = offer.read(v, "scout-1.log")
    assert again is not None and again.session_id == "sched2"
    for i in range(offer.KEEP_RUNS + 3):
        when = NOW + timedelta(minutes=i + 1)
        offer.record(v, _counted(WITHOUT), session_id=f"s{i}", mode="m", run_log=f"r-{i}.log", now=when)
    runs = json.loads(offer.offer_path(v).read_text())["runs"]
    assert len(runs) == offer.KEEP_RUNS and f"r-{offer.KEEP_RUNS + 2}.log" in runs and "scout-1.log" not in runs


@pytest.mark.parametrize("run_log", [None, "", "../escape.log", "not-a-log.txt"])
def test_without_a_run_log_nothing_is_kept(tmp_path: Path, run_log: str | None) -> None:
    got = offer.record(tmp_path / "v", _counted(WITHOUT), session_id="s", mode="m", run_log=run_log, now=NOW)
    assert got.none_offered and got.run_log is None
    assert not offer.offer_path(tmp_path / "v").exists()


def test_a_missing_transcript_is_not_measured() -> None:
    counted = _counted([])
    assert counted.result() == (False, 0, 0)


def test_an_unwritable_record_still_returns_the_offer(tmp_path: Path) -> None:
    vault = tmp_path / "v"
    vault.mkdir()
    (vault / ".scout-logs").write_text("a file where the folder goes")
    got = offer.record(vault, _counted(WITHOUT), session_id="s", mode="m", run_log="a.log", now=NOW)
    assert got.none_offered and offer.read(vault, "a.log") is None


@pytest.mark.parametrize(
    "text",
    [
        "",
        "[]",
        '{"schema_version": 2, "runs": {}}',
        '{"schema_version": 1, "runs": []}',
        '{"schema_version": 1, "runs": {"a.log": "x"}}',
        '{"schema_version": 1, "runs": {"a.log": {"session_id": "s"}}}',
        '{"schema_version": 1, "runs": {"a.log": {"session_id": "s", "mode": "m", "at": "2026-12-08T12:00:00Z", '
        '"measured": "yes", "claude_ai_tools": 0, "claude_ai_servers": 0}}}',
        '{"schema_version": 1, "runs": {"a.log": {"session_id": "s", "mode": "m", "at": "never", '
        '"measured": true, "claude_ai_tools": 0, "claude_ai_servers": 0}}}',
    ],
)
def test_a_bad_record_reads_as_none(tmp_path: Path, text: str) -> None:
    offer.offer_path(tmp_path).parent.mkdir(parents=True)
    offer.offer_path(tmp_path).write_text(text)
    assert offer.read(tmp_path, "a.log") is None


# --- deciding ----------------------------------------------------------------------------


def _row(*, sign_in: str | None, tools: int | None, outcome: str = "ok", reason: str | None = None, servers=None, **kw):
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
        claude_ai_servers=servers,
    )


# An earlier run offered some: evidence the user has claude.ai connectors.
HAD_SOME = _row(sign_in="login", tools=335, servers=2, finished=NOW - timedelta(days=1))


@pytest.mark.parametrize(
    ("sign_in", "tools", "servers", "kind"),
    [
        ("login", 0, 0, offer.UNAVAILABLE),
        ("login", 0, None, offer.UNAVAILABLE),
        ("token", 0, 0, offer.OFF_BY_TOKEN),
        ("token", None, None, offer.OFF_BY_TOKEN),  # unmeasured: a token never gets them
        ("environment", 0, 0, offer.OFF_BY_TOKEN),
        ("login", 335, 0, None),
        ("login", 0, 3, None),  # a short run whose connectors were still connecting
        ("login", None, None, None),  # unmeasured login says nothing
        ("token", 12, 0, None),  # measured with some: the token works after all
    ],
)
def test_connector_loss_reads_the_newest_signed_in_run(
    tmp_path: Path, sign_in: str, tools: int | None, servers: int | None, kind: str | None
) -> None:
    rows = [HAD_SOME, _row(sign_in=sign_in, tools=tools, servers=servers)]
    loss = offer.connector_loss(rows, vault=tmp_path, now=NOW)
    assert (loss.kind if loss else None) == kind
    assert loss is None or loss.row is rows[-1]


@pytest.mark.parametrize("sign_in", ["login", "token", "environment"])
def test_a_user_with_no_claude_ai_connectors_is_never_told_to_fix_them(tmp_path: Path, sign_in: str) -> None:
    """A fresh install, or one whose organization turns them off: offered none, nothing to fix (review B1)."""
    (tmp_path / ".scout-logs").mkdir()
    _calls(tmp_path / ".scout-logs", "s", "morning-briefing", NOW - timedelta(days=2), {"github": (3, 0)})
    rows = [_row(sign_in="login", tools=0, servers=0, finished=NOW - timedelta(days=2)), _row(sign_in=sign_in, tools=0)]
    assert offer.connector_loss(rows, vault=tmp_path, now=NOW) is None


def test_a_claude_ai_call_in_the_last_30_days_is_evidence(tmp_path: Path) -> None:
    """Rows from before the ledger counted (no claude_ai_tools): the connector-call log says they were used."""
    log = tmp_path / ".scout-logs"
    log.mkdir()
    (log / "connector-calls-2026-11-20.jsonl").write_text('{"connector": "mcp:claude_ai_ in a torn line\n')
    rows = [_row(sign_in="token", tools=0)]
    assert offer.connector_loss(rows, vault=tmp_path, now=NOW) is None
    _calls(log, "s", "morning-briefing", NOW - timedelta(days=20), {"mcp:claude_ai_Slack": (2, 0)})
    loss = offer.connector_loss(rows, vault=tmp_path, now=NOW)
    assert loss is not None and loss.kind == offer.OFF_BY_TOKEN
    # The log keeps 30 days: a call older than that is no evidence.
    assert offer.connector_loss(rows, vault=tmp_path, now=NOW + timedelta(days=40)) is None


def test_the_call_log_is_read_by_the_vaults_own_day(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """The day files are named by scout.config.today: far east of UTC, NOW is already 9 December (review N-f)."""
    from zoneinfo import ZoneInfo

    from scout import config

    log = tmp_path / ".scout-logs"
    log.mkdir()
    line = '{"connector": "mcp:claude_ai_Slack", "error": false}\n'
    (log / "connector-calls-2026-12-09.jsonl").write_text(line)  # the vault's today
    rows = [_row(sign_in="token", tools=0)]
    monkeypatch.setattr(config, "resolve_timezone", lambda _vault=None: ZoneInfo("UTC"))
    assert offer.connector_loss(rows, vault=tmp_path, now=NOW) is None  # a UTC reader misses it
    monkeypatch.setattr(config, "resolve_timezone", lambda _vault=None: ZoneInfo("Pacific/Auckland"))
    loss = offer.connector_loss(rows, vault=tmp_path, now=NOW)
    assert loss is not None and loss.kind == offer.OFF_BY_TOKEN


def test_a_failed_login_run_offered_nothing_says_nothing(tmp_path: Path) -> None:
    """It may have died before Claude Code fetched the connectors (review N-b)."""
    rows = [HAD_SOME, _row(sign_in="login", tools=0, servers=0, outcome="failed")]
    assert offer.connector_loss(rows, vault=tmp_path, now=NOW) is None
    # A failed token run still runs without them: the sign-in, not the run, decides that.
    rows = [HAD_SOME, _row(sign_in="token", tools=0, servers=0, outcome="failed")]
    loss = offer.connector_loss(rows, vault=tmp_path, now=NOW)
    assert loss is not None and loss.kind == offer.OFF_BY_TOKEN


def test_an_old_newest_run_speaks_no_more(tmp_path: Path) -> None:
    rows = [HAD_SOME, _row(sign_in="login", tools=0, servers=0, finished=NOW - timedelta(days=8))]
    assert offer.connector_loss(rows, vault=tmp_path, now=NOW) is None
    assert offer.connector_loss(rows, vault=tmp_path, now=NOW - timedelta(days=2)) is not None


def test_connector_loss_skips_skips_and_rows_without_a_sign_in(tmp_path: Path) -> None:
    rows = [
        HAD_SOME,
        _row(sign_in="token", tools=0, finished=NOW - timedelta(hours=3)),
        _row(sign_in=None, tools=None, finished=NOW - timedelta(hours=2)),  # an older runner, or another runtime
        _row(sign_in="login", tools=0, outcome="skipped_lock"),
    ]
    loss = offer.connector_loss(rows, vault=tmp_path, now=NOW)
    assert loss is not None and loss.kind == offer.OFF_BY_TOKEN and loss.row is rows[1]
    assert offer.connector_loss([], vault=tmp_path, now=NOW) is None
    assert offer.connector_loss([HAD_SOME, _row(sign_in=None, tools=0)], vault=tmp_path, now=NOW) is None


# --- the Stop hook -----------------------------------------------------------------------


def test_the_stop_hook_records_the_offer_under_the_run_log(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    vault = tmp_path / "vault"
    monkeypatch.setenv("SCOUT_MODE", "morning-briefing")
    monkeypatch.setenv("SCOUT_DATA_DIR", str(vault))
    monkeypatch.setenv(offer.RUN_LOG_ENV, "scout-2026-12-08_07-00.log")
    t = _transcript(tmp_path / "abc.jsonl", WITH_CONNECTORS)
    ev = stop_hook(stdin=io.StringIO(json.dumps({"transcript_path": str(t), "session_id": "abc"})))
    assert ev is not None and ev.payload["claude_ai_offer"]["claude_ai_tools"] == 3
    assert ev.payload["calls_written"] == 0  # the attachments are no tool calls
    got = offer.read(vault, "scout-2026-12-08_07-00.log")
    assert got is not None and got.session_id == "abc" and got.mode == "morning-briefing"
    assert (got.tools, got.servers) == (3, 3)


def test_a_claude_ai_tool_called_directly_counts(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """Claude Code loads some tools without deferring them: no delta, but the call proves the offer (review N-a)."""
    vault = tmp_path / "vault"
    monkeypatch.setenv("SCOUT_MODE", "morning-briefing")
    monkeypatch.setenv("SCOUT_DATA_DIR", str(vault))
    monkeypatch.setenv(offer.RUN_LOG_ENV, "scout-2026-12-08_07-00.log")

    def use(tid: str, name: str) -> list[dict]:
        return [
            {"message": {"role": "assistant", "content": [{"type": "tool_use", "id": tid, "name": name, "input": {}}]}},
            {"message": {"role": "user", "content": [{"type": "tool_result", "tool_use_id": tid, "content": "ok"}]}},
        ]

    rows = [*use("t1", "mcp__claude_ai_Slack__search"), *use("t2", "mcp__claude_ai_Slack__search")]
    rows += [*use("t3", "mcp__claude_ai_Gmail__list"), *use("t4", "Read")]
    t = _transcript(tmp_path / "abc.jsonl", rows)
    ev = stop_hook(stdin=io.StringIO(json.dumps({"transcript_path": str(t), "session_id": "abc"})))
    assert ev is not None and ev.payload["claude_ai_offer"]["measured"] is True
    got = offer.read(vault, "scout-2026-12-08_07-00.log")
    assert got is not None and got.measured and (got.tools, got.servers) == (2, 0)


def test_a_direct_call_adds_to_the_deferred_tools() -> None:
    counted = _counted(WITH_CONNECTORS)
    counted.saw_calls(["mcp__claude_ai_Brand_New__x", "Read", "mcp__claude_ai_Slack__read"])
    assert counted.result() == (True, 4, 3)
    unmeasured = offer.Counter()
    unmeasured.saw_calls(["Read", "mcp__local__x"])
    assert unmeasured.result() == (False, 0, 0)


def test_the_stop_hook_without_a_run_log_keeps_nothing(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    vault = tmp_path / "vault"
    monkeypatch.setenv("SCOUT_MODE", "morning-briefing")
    monkeypatch.setenv("SCOUT_DATA_DIR", str(vault))
    monkeypatch.delenv(offer.RUN_LOG_ENV, raising=False)
    t = _transcript(tmp_path / "abc.jsonl", WITHOUT)
    ev = stop_hook(stdin=io.StringIO(json.dumps({"transcript_path": str(t), "session_id": "abc"})))
    assert ev is not None and ev.payload["claude_ai_offer"]["claude_ai_tools"] == 0
    assert not offer.offer_path(vault).exists()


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
    monkeypatch.setattr(report, "fire_desktop_notification", lambda alerts: None)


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


# An earlier run got claude.ai connectors: the user has some, so losing them is news.
EARLIER = {"sign_in": "login", "claude_ai_tools": 335, "claude_ai_servers": 2}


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
    _ledger(tmp_path, [EARLIER, {"sign_in": "token", "claude_ai_tools": 0}])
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
    _ledger(tmp_path, [EARLIER, {"sign_in": "token", "sign_in_reason": "login_expired"}])
    monkeypatch.delattr(claude_auth, "read_login_record", raising=False)
    (f,) = _found(tmp_path, tmp_path)
    assert f.fix == "Sign in to Claude again so runs get your connectors."


def test_a_token_from_the_environment_names_the_variable(tmp_path: Path) -> None:
    _ledger(tmp_path, [EARLIER, {"sign_in": "environment", "claude_ai_tools": 0}])
    (f,) = _found(tmp_path, tmp_path)
    assert f.id == "connectors.off_by_token" and "CLAUDE_CODE_OAUTH_TOKEN" in f.summary
    assert "CLAUDE_CODE_OAUTH_TOKEN" in f.fix


def test_a_login_run_offered_nothing_is_red(tmp_path: Path) -> None:
    _ledger(tmp_path, [EARLIER, {"sign_in": "login", "claude_ai_tools": 0, "slot": "midday"}])
    (f,) = _found(tmp_path, tmp_path)
    assert (f.id, f.severity) == ("connectors.unavailable", "red")
    assert "last midday run signed in with your Claude login" in f.summary and "claude.ai" in f.fix
    # Signing in again is the app's button, or `scoutctl auth login` for someone without the app (#956).
    assert '"Sign in to Claude again" in the Scout app' in f.fix and "scoutctl auth login" in f.fix
    assert "claude auth login" not in f.fix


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
    assert f.fix == 'Choose "Sign in to Claude again" in the Scout app, or run: scoutctl auth login'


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
    _ledger(vault, [EARLIER, {"sign_in": "token", "claude_ai_tools": 0}])
    _store_token(tmp_path)
    report_ = health.evaluate(vault, now=NOW, home=tmp_path)
    assert "connectors.off_by_token" in [f.id for f in report_.findings]
    assert FAKE not in json.dumps(report_.to_dict())


@pytest.fixture
def linux(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(claude_auth, "_system", lambda: "Linux")


def _store_token(home: Path) -> None:
    claude_auth.save_token(claude_auth.default_store(home=home), FAKE, now=NOW - timedelta(days=1))


def test_the_login_record_seam_matches_the_reader(tmp_path: Path) -> None:
    """``auth.login_ending`` reads the re-login work's record through ``read_login_record(home=)`` by name.

    Until that reader lands this skips. Once it does, the record written here (its spec's §4.3 path and
    shape) must come back with ``method == "claude.ai"`` and an aware ``ends_at``, or the finding would
    stay silent forever.
    """
    reader = getattr(claude_auth, "read_login_record", None)
    if reader is None:
        pytest.skip("claude_auth.read_login_record isn't here yet (the re-login PR adds it)")
    state = tmp_path / ".local" / "state" / "scout"
    state.mkdir(parents=True)
    ends = NOW + timedelta(days=2)
    (state / "scout-claude-login.json").write_text(
        json.dumps(
            {
                "schema_version": 1,
                "checked_at": "2026-12-08T11:00:00Z",
                "method": "claude.ai",
                "ends_at": ends.isoformat().replace("+00:00", "Z"),
                "source": "auth-status",
            }
        )
    )
    assert health._login_ends_at(tmp_path) == ends
