"""Runs that died partway get the ledger row they couldn't write (#1181; scout/lost_runs.py), and only those.

The vaults are temporary and the clock is given. One test starts a process; elsewhere a dead PID
is one far above any real one.
"""

from __future__ import annotations

import json
import os
import signal
import subprocess
import sys
import time
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest

from scout import lost_runs
from scout.health import OutcomeRow, read_outcomes
from scout.scripts import bootstrap_lock, run_cost

DEAD = 4_000_000  # above Linux's and macOS's pid ceilings in a test machine: no process, no process group
RUN = "01LOSTRUNAAAAAAAAAAAAAAAAA"
NEXT = "01NEXTRUNBBBBBBBBBBBBBBBBB"
SEC, MIN, HOUR = timedelta(seconds=1), timedelta(minutes=1), timedelta(hours=1)
NOW = datetime.now(UTC).replace(microsecond=0)
START = NOW - 40 * MIN  # the runner's start; its session starts a minute later
SESSION = START + MIN
MODE = "morning-briefing"
REAL_BOOT_TIME = lost_runs.boot_time  # before the fixture below replaces it
BEFORE_SESSION = ("lock", "redundant_wait", "lease", "budget_check", "gate_probe")


@pytest.fixture(autouse=True)
def _alone(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    """No restart unless a test says so, and nothing of the person running the tests is read."""
    monkeypatch.setattr(lost_runs, "boot_time", lambda: NOW - timedelta(days=9))
    monkeypatch.setenv("SCOUT_STATE_DIR", str(tmp_path / "state"))
    monkeypatch.setenv("CLAUDE_CONFIG_DIR", str(tmp_path / "claude"))
    for name in ("SCOUT_RUN_ID", "SCOUT_RETRY_RESUME", "SCOUT_RETRY_MAX", "SCOUT_RETRY_DISABLE"):
        monkeypatch.delenv(name, raising=False)


@pytest.fixture
def vault(tmp_path: Path) -> Path:
    v = tmp_path / "Scout"
    (v / ".scout-logs").mkdir(parents=True)
    for args in (["init", "-q"], ["config", "user.email", "test@example.com"], ["config", "user.name", "Test"]):
        _git(v, *args)
    _commit(v, "before", START - HOUR)
    return v


def _git(vault: Path, *args: str, at: datetime | None = None) -> str:
    env = dict(os.environ)
    if at is not None:
        env |= {
            "GIT_AUTHOR_DATE": f"@{int(at.timestamp())} +0000",
            "GIT_COMMITTER_DATE": f"@{int(at.timestamp())} +0000",
        }
    return subprocess.run(["git", "-C", str(vault), *args], check=True, capture_output=True, text=True, env=env).stdout


def _commit(vault: Path, message: str, at: datetime) -> str:
    _git(vault, "commit", "-q", "--allow-empty", "-m", message, at=at)
    return _git(vault, "rev-parse", "HEAD").strip()


def _ts(at: datetime) -> str:
    return at.strftime("%Y-%m-%dT%H:%M:%S.000Z")


def _ev(at: datetime, step: str, event: str = "start", *, run: str = RUN, pid: int = DEAD, **extra) -> dict:
    return {
        "ts": _ts(at),
        "event": event,
        "step": step,
        "run_id": run,
        "runner": "scout",
        "mode": MODE,
        "pid": pid,
    } | extra


def _run_events(
    *tail: dict, run: str = RUN, pid: int = DEAD, start: datetime = START, session: bool = True
) -> list[dict]:
    """What a runner writes up to its session, then ``tail``."""
    rows = [_ev(start, "run", run=run, pid=pid)]
    for n, step in enumerate(BEFORE_SESSION, start=1):
        rows += [_ev(start + n * SEC, step, run=run, pid=pid), _ev(start + n * SEC, step, "end", run=run, pid=pid)]
    if session:
        rows.append(_ev(start + MIN, "session", run=run, pid=pid))
    return [*rows, *tail]


def _write(vault: Path, name: str, rows: list[dict]) -> None:
    text = "".join(json.dumps(r) + "\n" for r in rows)
    (vault / ".scout-logs" / name).write_text(text, encoding="utf-8")


def _lock(vault: Path, *, pid: int = DEAD, taken: datetime = START + SEC, suffix: str = "") -> Path:
    path = vault / ".scout-logs" / f".scout-session.lock{suffix}"
    path.write_text(f"{pid}\n", encoding="utf-8")
    os.utime(path, (taken.timestamp(), taken.timestamp()))
    return path


def _settle(vault: Path, now: datetime = NOW) -> list[str]:
    return lost_runs.settle(vault, now=now, notify=lambda _v: None)


def _raw_rows(vault: Path) -> list[dict]:
    path = vault / ".scout-logs" / "run-outcomes.jsonl"
    return [json.loads(line) for line in path.read_text(encoding="utf-8").splitlines()] if path.exists() else []


# ----- found -----------------------------------------------------------------


def test_a_run_whose_lock_was_left_behind_gets_its_row(vault: Path) -> None:
    _write(vault, "run-events.jsonl", _run_events())
    _lock(vault)
    sha = _commit(vault, "kb: update", SESSION + 5 * MIN)
    assert _settle(vault) == [RUN]
    (row,) = read_outcomes(vault)
    assert (row.slot, row.mode, row.runner, row.run_id) == (MODE, MODE, "scout", RUN)
    assert (row.outcome, row.failure_class, row.resumed) == ("failed", "interrupted", False)
    assert (row.started_at, row.finished_at) == (SESSION, NOW)
    assert (row.lost_commits, row.commits_in_window) == (1, 1)
    assert row.newest_commit is not None and sha.startswith(row.newest_commit)


def test_the_finding_is_recorded_in_the_run_events_and_once_only(vault: Path) -> None:
    _write(vault, "run-events.jsonl", _run_events())
    _lock(vault)
    told: list[Path] = []
    assert lost_runs.settle(vault, now=NOW, notify=told.append) == [RUN]
    for later in (1, 2, 3):
        assert lost_runs.settle(vault, now=NOW + later * 5 * MIN, notify=told.append) == []
    assert len(_raw_rows(vault)) == 1 and told == [vault]
    text = (vault / ".scout-logs" / "run-events.jsonl").read_text(encoding="utf-8")
    ends = [r for r in map(json.loads, text.splitlines()) if (r["step"], r["event"]) == ("interrupted", "end")]
    assert [(r["run_id"], r["mode"], r["commits"]) for r in ends] == [(RUN, MODE, 0)]


def test_a_lock_the_next_run_took_over_still_names_the_dead_one(vault: Path) -> None:
    # The next runner found the dead holder within seconds, before any tick, and is going now.
    _write(vault, "run-events.jsonl", _run_events() + _run_events(run=NEXT, pid=os.getpid(), start=START + 20 * MIN))
    _lock(vault, suffix=".died")
    _lock(vault, pid=os.getpid(), taken=START + 21 * MIN)
    assert _settle(vault) == [RUN]


def test_the_engines_takeover_keeps_the_dead_lock(vault: Path) -> None:
    _write(vault, "run-events.jsonl", _run_events())
    lock = _lock(vault)
    bootstrap_lock.acquire_lock(lock)
    assert lock.with_name(lock.name + ".died").read_text(encoding="utf-8").strip() == str(DEAD)
    bootstrap_lock.release_lock(lock)
    assert _settle(vault) == [RUN]


def test_a_run_cut_off_before_its_session_made_no_commits(vault: Path) -> None:
    _write(vault, "run-events.jsonl", _run_events(session=False))
    _lock(vault)
    _commit(vault, "the owner's", START + 5 * MIN)
    assert _settle(vault) == [RUN]
    assert read_outcomes(vault)[0].lost_commits == 0


def test_a_restart_that_ended_the_run_through_its_trap(vault: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    ended = SESSION + 10 * MIN
    _write(vault, "run-events.jsonl", _run_events(_ev(ended, "run", "end", status="ok", exit_code=0)))
    monkeypatch.setattr(lost_runs, "boot_time", lambda: ended + 2 * MIN)
    assert _settle(vault) == [RUN]
    assert read_outcomes(vault)[0].finished_at == ended


def test_after_a_power_cut_the_run_ended_when_its_watcher_last_wrote(
    vault: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    # Found the next morning: it died last night, and what its owner committed since the restart is not its own.
    night = timedelta(hours=9)
    _write(vault, "run-events.jsonl", _run_events())
    lock = _lock(vault)
    alive = lock.with_name(lock.name + ".alive")
    alive.write_text(f"1 {DEAD} 0 0 200 run.log\n", encoding="utf-8")
    seen = SESSION + 10 * MIN
    os.utime(alive, (seen.timestamp(), seen.timestamp()))
    _commit(vault, "in the last minute", seen + MIN)
    boot = NOW + night
    monkeypatch.setattr(lost_runs, "boot_time", lambda: boot)
    assert _settle(vault, boot + 5 * MIN) == [RUN]
    row = read_outcomes(vault)[0]
    assert seen <= row.finished_at <= seen + 5 * MIN and row.lost_commits == 1


def test_found_days_later_when_the_mac_was_off(vault: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    _write(vault, "run-events.jsonl", [])
    assert _settle(vault, START - MIN) == []
    _write(vault, "run-events.jsonl", _run_events())
    _lock(vault)
    monkeypatch.setattr(lost_runs, "boot_time", lambda: NOW + timedelta(days=3))
    assert _settle(vault, NOW + timedelta(days=3, minutes=5)) == [RUN]


def test_a_dead_resume_says_it_was_resumed(vault: Path) -> None:
    resume = _ev(SESSION + SEC, "resume", pid=77, action="resume", commits=1)
    _write(vault, "run-events.jsonl", _run_events(resume))
    _lock(vault)
    assert _settle(vault) == [RUN]
    assert read_outcomes(vault)[0].resumed is True


# ----- left alone ------------------------------------------------------------


@pytest.mark.parametrize(
    "tail",
    [
        [("session", "end")],  # its session finished: the work is done
        [("session", "end"), ("integrity_verify", "start")],
        [("outcome", "start")],
        [("connector_health", "start")],  # its session's end was lost, and more besides
    ],
)
def test_a_run_that_got_past_its_session_is_left_alone(vault: Path, tail: list[tuple[str, str]]) -> None:
    _write(vault, "run-events.jsonl", _run_events(*(_ev(SESSION + MIN, s, e) for s, e in tail)))
    _lock(vault)
    assert _settle(vault) == [] and _raw_rows(vault) == []


def test_missing_events_alone_never_make_a_run_dead(vault: Path) -> None:
    # A completed run on a full disk: its later events and its row are gone, but it removed its lock.
    _write(vault, "run-events.jsonl", _run_events())
    assert _settle(vault) == []


@pytest.mark.parametrize("taken", [START - HOUR, SESSION + HOUR / 2])
def test_another_holders_lock_with_the_same_pid_is_no_evidence(vault: Path, taken: datetime) -> None:
    _write(vault, "run-events.jsonl", _run_events())
    _lock(vault, taken=taken)
    assert _settle(vault) == []


def test_a_live_run_is_left_alone(vault: Path) -> None:
    _write(vault, "run-events.jsonl", _run_events(pid=os.getpid()))
    _lock(vault, pid=os.getpid())
    assert _settle(vault) == []


def test_a_run_that_wrote_its_row_is_left_alone(vault: Path) -> None:
    _write(vault, "run-events.jsonl", _run_events())
    _lock(vault)
    done = {"slot": MODE, "started_at": 1, "finished_at": 2, "exit_code": 0, "run_id": RUN}
    _write(vault, "run-outcomes.jsonl", [done])
    assert _settle(vault) == [] and _raw_rows(vault) == [done]


def test_a_session_that_outlives_its_runner_is_waited_for(vault: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    _write(vault, "run-events.jsonl", _run_events())
    _lock(vault)
    monkeypatch.setattr(lost_runs, "_group_alive", lambda _pid: True)
    assert _settle(vault) == []
    monkeypatch.setattr(lost_runs, "_group_alive", lambda _pid: False)
    assert _settle(vault, NOW + 5 * MIN) == [RUN]  # nothing else changed, and it was looked at again


def test_a_session_in_its_own_process_group_is_waited_for(vault: Path) -> None:
    """``agent-runtime exec`` starts the CLI in a session of its own, which outlives a runner killed with its whole
    group. Real processes: the parent below is exec's own code, and dies as a killed runner does."""
    code = (
        "import os, sys; from pathlib import Path; from scout.agent_runtimes import exec as e; "
        "from scout.agent_runtimes.base import Launch; "
        "e.run_with_timeout(Launch(argv=('/bin/sleep', '60')), dict(os.environ), timeout_s=60, runtime_name='Q', "
        "on_start=e._record_group(Path(sys.argv[1])))"
    )
    env = {**os.environ, "SCOUT_RUN_ID": RUN}
    parent = subprocess.Popen([sys.executable, "-c", code, str(vault)], env=env, start_new_session=True)
    path = vault / ".scout-logs" / "run-events.jsonl"
    end = time.monotonic() + 30
    while not path.exists() or '"end"' not in path.read_text(encoding="utf-8"):
        assert time.monotonic() < end, "the session's group was never recorded"
        time.sleep(0.05)
    group = json.loads(path.read_text(encoding="utf-8").splitlines()[0])["pgid"]
    try:
        os.killpg(parent.pid, signal.SIGKILL)
        parent.wait()
        marks = [_ev(SESSION + SEC, "session_group", e, pid=parent.pid, pgid=group) for e in ("start", "end")]
        _write(vault, "run-events.jsonl", [*_run_events(), *marks])
        _lock(vault)
        assert _settle(vault) == [] and _raw_rows(vault) == []
    finally:
        os.killpg(group, signal.SIGKILL)
    while lost_runs._group_alive(group):
        assert time.monotonic() < end, "the session is still there"
        time.sleep(0.05)
    assert _settle(vault, NOW + 5 * MIN) == [RUN]


def test_a_run_a_person_stopped_stays_stopped_after_a_restart(vault: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    ended = SESSION + 10 * MIN
    _write(vault, "run-events.jsonl", _run_events(_ev(ended, "run", "end", status="failed", exit_code=143)))
    assert _settle(vault, ended + 5 * MIN) == []
    monkeypatch.setattr(lost_runs, "boot_time", lambda: NOW)
    assert _settle(vault, NOW + 5 * MIN) == []


def test_old_runs_are_not_dug_up_after_an_update(vault: Path) -> None:
    _write(vault, "run-events.jsonl", _run_events())
    _lock(vault)
    assert _settle(vault, NOW + timedelta(days=2)) == []


def test_a_row_that_cannot_be_written_is_tried_again(vault: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    _write(vault, "run-events.jsonl", _run_events())
    _lock(vault)
    with monkeypatch.context() as m:
        m.setattr(lost_runs, "_append_row", lambda _v, _r: False)
        assert _settle(vault) == []
    assert _settle(vault, NOW + 5 * MIN) == [RUN]


def test_the_events_are_read_only_when_something_changed(vault: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    _write(vault, "run-events.jsonl", _run_events())
    reads: list[int] = []
    real = lost_runs.run_steps.read
    monkeypatch.setattr(lost_runs.run_steps, "read", lambda v=None: reads.append(1) or real(v))
    for n in range(4):
        _settle(vault, NOW + n * 5 * MIN)
    assert len(reads) == 1


# ----- its log, trigger and spend ----------------------------------------------


def _log(vault: Path, *lines: str) -> None:
    text = "\n".join([f"=== run id: {RUN} ===", *lines]) + "\n"
    (vault / ".scout-logs" / "scout-2026-05-28_08-30.log").write_text(text, encoding="utf-8")


def _transcript(tmp_path: Path, vault: Path, *, usd: float) -> None:
    folder = run_cost.projects_dir() / "".join(c if c.isalnum() else "-" for c in str(vault))
    folder.mkdir(parents=True, exist_ok=True)
    name = f"scout-{MODE}-{SESSION.astimezone():%Y%m%d-%H%M}"
    rows = [{"type": "custom-title", "customTitle": name}, {"type": "cost-state", "totalCostUSD": usd}]
    (folder / "11111111-aaaa.jsonl").write_text("".join(json.dumps(r) + "\n" for r in rows), encoding="utf-8")


def _tracker(vault: Path) -> list[dict]:
    path = vault / ".scout-logs" / "usage-tracker.jsonl"
    return [json.loads(line) for line in path.read_text(encoding="utf-8").splitlines()] if path.exists() else []


def test_the_row_names_the_runs_log_model_and_trigger(vault: Path) -> None:
    _write(vault, "run-events.jsonl", _run_events())
    _lock(vault)
    _log(vault, "=== agent runtime: claude-code ===", "=== model: opus ===", "=== model: made-up-by-the-session ===")
    fired = {"ts": _ts(START), "kind": "slot.fired", "payload": {"slot_key": MODE, "run_id": RUN}}
    _write(vault, f"schedule-events-{START:%Y-%m-%d}.jsonl", [fired])
    _settle(vault)
    row = read_outcomes(vault)[0]
    assert (row.log, row.model, row.agent_runtime) == ("scout-2026-05-28_08-30.log", "opus", "claude-code")
    assert row.trigger == "schedule"


def test_its_spend_counts_for_the_budget_check_without_a_pause(tmp_path: Path, vault: Path) -> None:
    from scout.scripts import budget_check

    _write(vault, "run-events.jsonl", _run_events())
    _lock(vault)
    _transcript(tmp_path, vault, usd=3.25)
    _settle(vault)
    (row,) = _tracker(vault)
    assert (row["budget_spent"], row["run_id"], row["source"]) == (3.25, RUN, "runner")
    config = budget_check.load_config(vault / "scout-config.yaml")
    tracker = vault / ".scout-logs" / "usage-tracker.jsonl"
    assert budget_check.window_cost(tracker, config, now=NOW) == 3.25
    # Not a failure to back off from: the slot is offered again in ten minutes, and the check must let it run.
    assert budget_check.decide(tracker, config, now=NOW + 10 * MIN).exit_code == budget_check.EXIT_PROCEED
    assert run_cost.lost_run_cap(vault, RUN, cap=5.0) == 1.75
    assert run_cost.lost_run_cap(vault, RUN, cap=3.5) == 1.0  # never less than a retry needs


def _runner_script(vault: Path, cap: str = "5.00") -> None:
    (vault / "run-scout.sh").write_text(
        f'claude \\\n    --max-budget-usd {cap} \\\n    -p "$PROMPT"\n', encoding="utf-8"
    )


def test_a_spend_nobody_can_read_counts_as_the_runs_cap(vault: Path) -> None:
    """Three such runs in a row must not each start with a full budget the check never sees."""
    from scout.scripts import budget_check

    _write(vault, "run-events.jsonl", _run_events())
    _lock(vault)
    _runner_script(vault)
    assert _settle(vault) == [RUN]
    (row,) = _tracker(vault)
    assert (row["budget_spent"], row["budget_cap"], row["cost_source"]) == (5.0, 5.0, "cap")
    assert "exit_code" not in row
    config = budget_check.load_config(vault / "scout-config.yaml")
    assert budget_check.window_cost(vault / ".scout-logs" / "usage-tracker.jsonl", config, now=NOW) == 5.0
    assert run_cost.lost_run_cap(vault, RUN, cap=5.0) == run_cost._retry_floor(5.0)


@pytest.mark.parametrize("runner", sorted(lost_runs._RUNNERS))
def test_the_cap_is_read_from_every_runner_as_the_installer_writes_it(vault: Path, runner: str) -> None:
    from scout.scripts.phase_assembly import render_template

    template = Path(__file__).parents[3] / "templates" / f"run-{runner}.sh.tmpl"
    text = render_template(template.read_text(encoding="utf-8"), {"MAX_BUDGET": "5.00"})
    (vault / f"run-{runner}.sh").write_text(text, encoding="utf-8")
    assert lost_runs._cap(vault, runner) == 5.0


@pytest.mark.parametrize("cap", ["5", "5.00", '"5.00"'])
def test_the_cap_may_be_quoted(vault: Path, cap: str) -> None:
    _runner_script(vault, cap)
    assert lost_runs._cap(vault, "scout") == 5.0


def test_a_runtime_that_reports_tokens_counts_them(vault: Path) -> None:
    """The daily token ceiling reads them from the row, under the runtime's own name."""
    from scout.agent_runtimes import registry, run_events

    _write(vault, "run-events.jsonl", _run_events())
    _lock(vault)
    _runner_script(vault)
    _log(vault, "=== agent runtime: antigravity ===")
    name = f"scout-{MODE}-{SESSION.astimezone():%Y%m%d-%H%M}"
    events = (Path(__file__).parents[1] / "fixtures" / "agy" / "stream-json-run.jsonl").read_text(encoding="utf-8")
    (vault / ".scout-logs" / f"{name}.events.jsonl").write_text(events, encoding="utf-8")
    expected = run_events.summarize_run(registry.get("antigravity"), vault, name)
    assert expected is not None and expected.tokens
    assert _settle(vault) == [RUN]
    (row,) = _tracker(vault)
    assert (row["agent_runtime"], row["tokens"], row["budget_spent"]) == ("antigravity", expected.tokens, 0.0)


def test_a_local_models_run_costs_nothing(tmp_path: Path, vault: Path) -> None:
    _write(vault, "run-events.jsonl", _run_events())
    _lock(vault)
    _log(vault, "=== agent runtime: claude-code-local ===")
    _runner_script(vault)
    _transcript(tmp_path, vault, usd=3.25)
    assert _settle(vault) == [RUN] and _tracker(vault) == []


# ----- what the next run continues -------------------------------------------


def _row(run: str, *, at: datetime = NOW, commits: int | None = 1, klass: str = "interrupted", resumed: bool = False):
    return OutcomeRow(
        slot=MODE, mode=MODE, started_at=at - MIN, finished_at=at, exit_code=1, failure_class=klass, outcome="failed",
        log=None, commits_in_window=None, newest_commit=None, run_id=run, lost_commits=commits, resumed=resumed,
    )  # fmt: skip


def test_the_newest_run_that_died_with_commits_is_continued_once() -> None:
    older, newer = _row(RUN, at=NOW - HOUR), _row(NEXT)
    assert lost_runs.resume_target([]) is None
    assert lost_runs.resume_target([_row(RUN, commits=0)]) is None
    assert lost_runs.resume_target([newer, older]) == newer
    # The attempt that was to continue it never got a session: the next one still does.
    assert lost_runs.resume_target([older, _row(NEXT, commits=None, klass="auth_race")]) == older
    assert lost_runs.resume_target([older, _row(NEXT, resumed=True)]) is None


def test_resuming_needs_a_wrapper_that_knows_how_and_the_owners_leave(vault: Path) -> None:
    assert not lost_runs.can_resume(vault, {})
    wrapper = vault / "scripts" / "claude-with-retry.sh"
    wrapper.parent.mkdir()
    wrapper.write_text("#!/bin/bash\n", encoding="utf-8")
    assert not lost_runs.can_resume(vault, {})
    template = Path(__file__).resolve().parents[3] / "templates" / "scripts" / "claude-with-retry.sh.tmpl"
    wrapper.write_text(template.read_text(encoding="utf-8"), encoding="utf-8")
    assert lost_runs.can_resume(vault, {})
    for off in ({"SCOUT_RETRY_RESUME": "0"}, {"SCOUT_RETRY_DISABLE": "1"}, {"SCOUT_RETRY_MAX": "1"}):
        assert not lost_runs.can_resume(vault, off)


def test_an_unknown_or_resumed_run_is_not_continued(vault: Path) -> None:
    assert lost_runs.resume(vault, RUN).decision.reason == "unknown_run"
    _write(vault, "run-events.jsonl", _run_events(_ev(SESSION + SEC, "resume", pid=77, action="resume")))
    _lock(vault)
    _commit(vault, "kb: update", SESSION + 5 * MIN)
    _settle(vault)
    assert lost_runs.resume(vault, RUN).decision.action == "stop"


def test_the_boot_time_is_in_the_past() -> None:
    booted = REAL_BOOT_TIME()
    assert booted is not None and booted < datetime.now(UTC)


# ----- when something can't be read, written or started --------------------------


def _one_run(**kw) -> lost_runs.Run:
    (run,) = lost_runs.unended(_run_events(**kw), since=START - HOUR)
    return run


def test_the_boot_time_on_a_mac(monkeypatch: pytest.MonkeyPatch) -> None:
    """The struct timeval sysctl fills in; the macOS leg reads the real one (the test above)."""
    import ctypes

    result = 0

    def sysctl(name: bytes, value, size, new, newlen: int) -> int:
        assert name == b"kern.boottime" and new is None and newlen == 0
        value[0] = 1_800_000_000
        return result

    monkeypatch.setattr(lost_runs.sys, "platform", "darwin")
    monkeypatch.setattr(ctypes, "CDLL", lambda _name: type("Libc", (), {"sysctlbyname": staticmethod(sysctl)}))
    assert REAL_BOOT_TIME() == datetime.fromtimestamp(1_800_000_000, UTC)
    result = -1
    assert REAL_BOOT_TIME() is None
    monkeypatch.setattr(ctypes, "CDLL", lambda _name: object())
    assert REAL_BOOT_TIME() is None


def test_a_group_that_may_not_be_asked_counts_as_alive(monkeypatch: pytest.MonkeyPatch) -> None:
    def refused(_pid: int, _sig: int) -> None:
        raise PermissionError

    monkeypatch.setattr(lost_runs.os, "killpg", refused)
    assert lost_runs._group_alive(DEAD) is True


def test_the_brokers_record_beats_the_time_window(vault: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """Someone else's commit in that time is not the run's when its broker recorded which were."""
    from types import SimpleNamespace

    from scout.changes import run_commits

    mine = _commit(vault, "kb: the run's", SESSION + MIN)
    theirs = _commit(vault, "typed by hand", SESSION + 2 * MIN)
    monkeypatch.setattr(run_commits, "broker_runs", lambda _v, _s: [SimpleNamespace(run="b1", ts=SESSION + SEC)])
    monkeypatch.setattr(run_commits, "broker_commits", lambda _v, run: (mine,) if run == "b1" else None)
    found = lost_runs.commits_of(vault, SESSION, NOW)
    assert found is not None and (found.shas, found.exact) == ((mine,), True)

    def broken(_v: Path, _s: datetime) -> list:
        raise ValueError("not a ledger")

    monkeypatch.setattr(run_commits, "broker_runs", broken)
    found = lost_runs.commits_of(vault, SESSION, NOW)
    assert found is not None and set(found.shas) == {mine, theirs} and not found.exact


def test_events_that_are_no_runners_are_passed_over() -> None:
    assert lost_runs.unended(_run_events()[1:], since=START - HOUR) == []  # its start was rotated away
    assert lost_runs.unended(_run_events(pid=1), since=START - HOUR) == []


def test_only_a_real_file_is_the_runs_log(vault: Path) -> None:
    logs = vault / ".scout-logs"
    _log(vault)
    (logs / "scout-2026-05-28_08-30.log").rename(vault / "elsewhere.log")
    (logs / "scout-2026-05-28_08-30.log").symlink_to(vault / "elsewhere.log")
    (logs / "scout-2026-05-28_08-31.log").mkdir()
    (logs / "scout-2026-05-28_08-32.log").write_text("=== run id: another ===\n", encoding="utf-8")
    assert lost_runs._run_log(logs, _one_run()) == (None, "")


@pytest.mark.parametrize(
    ("kind", "payload", "said"),
    [
        ("slot.fired", {"manual": True}, "manual"),
        ("trigger.fired", {}, "event"),
        ("queue.fired", {"trigger": "heartbeat"}, "heartbeat"),
        ("queue.fired", {"trigger": "made-up"}, "manual"),
    ],
)
def test_what_started_the_run_is_read_from_its_event(vault: Path, kind: str, payload: dict, said: str) -> None:
    rows = [
        {"ts": _ts(START), "kind": "slot.fired", "payload": {"run_id": NEXT}},
        {"ts": _ts(START), "kind": kind, "payload": {"run_id": RUN, **payload}},
    ]
    _write(vault, f"schedule-events-{START:%Y-%m-%d}.jsonl", rows)
    assert lost_runs._trigger(vault / ".scout-logs", _one_run()) == said


def test_a_full_disk_leaves_the_run_for_the_next_tick(
    vault: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    def full(*_a: object, **_k: object) -> None:
        raise OSError("No space left on device")

    _write(vault, "run-events.jsonl", _run_events())
    _lock(vault)
    with monkeypatch.context() as m:
        m.setattr(lost_runs.jsonl_log, "append", full)
        assert _settle(vault) == []
    assert "ledger row not written: OSError" in capsys.readouterr().err
    with monkeypatch.context() as m:
        m.setattr(lost_runs.safe_write, "atomic_write_text", full)
        assert _settle(vault) == [RUN]  # settled by its row, whatever becomes of the state file
    assert "lost-runs.json not written: OSError" in capsys.readouterr().err
    assert _settle(vault, NOW + 5 * MIN) == [] and len(_raw_rows(vault)) == 1


def test_a_spend_that_fails_does_not_keep_the_run_from_being_settled(
    vault: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    def broken(*_a: object, **_k: object) -> None:
        raise RuntimeError("no")

    _write(vault, "run-events.jsonl", _run_events())
    _lock(vault)
    monkeypatch.setattr(run_cost, "record_lost", broken)
    assert _settle(vault) == [RUN] and "spend not recorded: RuntimeError" in capsys.readouterr().err


def test_a_runner_that_names_no_kind_has_no_known_cap(vault: Path) -> None:
    rows = _run_events()
    rows[0]["runner"] = "made-up"
    _write(vault, "run-events.jsonl", rows)
    _lock(vault)
    assert _settle(vault) == [RUN]
    assert "runner" not in _raw_rows(vault)[0] and _tracker(vault) == []


def test_health_is_told_outside_any_run(
    vault: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    started: list[tuple[list[str], dict]] = []
    monkeypatch.setenv("SCOUT_RUN_ID", NEXT)
    monkeypatch.setenv("SCOUT_MODE", MODE)
    monkeypatch.setattr(lost_runs.subprocess, "Popen", lambda argv, **kw: started.append((list(argv), kw)))
    lost_runs._notify(vault)
    ((argv, kw),) = started
    assert argv[-3:] == ["health", "notify", "--quiet"] and kw["start_new_session"] is True
    assert kw["env"]["SCOUT_DATA_DIR"] == str(vault)
    assert not {"SCOUT_RUN_ID", "SCOUT_MODE"} & set(kw["env"])

    def refused(*_a: object, **_k: object) -> None:
        raise OSError

    monkeypatch.setattr(lost_runs.subprocess, "Popen", refused)
    lost_runs._notify(vault)
    assert "health not notified: OSError" in capsys.readouterr().err


def test_exec_records_the_sessions_group_inside_a_run_only(vault: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    from scout import run_steps
    from scout.agent_runtimes import exec as rt_exec

    record = rt_exec._record_group(vault)
    record(4242)  # exec called by hand, outside a run
    assert list(run_steps.read(vault)) == []
    monkeypatch.setenv("SCOUT_RUN_ID", RUN)
    record(4242)
    marks = [
        (e["run_id"], e["event"], e["pgid"]) for e in run_steps.read(vault) if e["step"] == run_steps.SESSION_GROUP
    ]
    assert marks == [(RUN, "start", 4242), (RUN, "end", 4242)]
