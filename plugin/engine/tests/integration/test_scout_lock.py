"""scripts/scout-lock.sh — the shared session lock: wait, skip rows, redundancy (#218).

Generation 1: a runner that finds the lock busy waits for it (polling, up to
``SCOUT_LOCK_WAIT_SECS``) instead of exiting at once, because the dispatcher has
already stamped the slot as fired. A wait that runs out records ``skipped_lock``.

Generation 2: once it has the lock, a runner looks in the run ledger for a
witness, an ``ok`` run of its own kind that finished in the last
``SCOUT_REDUNDANT_WINDOW_MIN`` minutes. A dreaming or research run that waited,
whose witness finished during that wait, would redo the holder's work, so it
records ``skipped_redundant``. Every other case logs a note and runs: the
negative controls below (a failed holder, another kind, outside the window, a
``scout`` run, the escape hatch, an unwaited serial run) are the runs that must
not be cancelled.

The real runner, ``scout-lock.sh`` and ``run-outcome.sh`` templates are rendered
into a temporary vault; the session body (``claude-with-retry.sh``) is a stub.
"""

from __future__ import annotations

import json
import os
import shlex
import signal
import subprocess
import time
from pathlib import Path

import pytest

REPO_ROOT = Path(__file__).resolve().parents[3]  # …/plugin
TEMPLATES = REPO_ROOT / "templates"
RUNNERS = {"run-scout.sh.tmpl": "scout", "run-dreaming.sh.tmpl": "dreaming", "run-research.sh.tmpl": "research"}
RUN_TIMEOUT_S = 60
SLOT = "dreaming-evening"


def _script(path: Path, body: str) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(body, encoding="utf-8")
    path.chmod(0o755)
    return path


def _render(tmpl: Path, out: Path, scout_dir: Path) -> Path:
    text = tmpl.read_text(encoding="utf-8")
    for placeholder, value in {
        "{{SCOUT_DIR}}": str(scout_dir),
        "{{CLAUDE_BIN}}": "/usr/bin/true",  # never reached — the retry wrapper is stubbed
        "{{SCOUTCTL_BIN}}": str(scout_dir / "bin" / "scoutctl"),
        "{{INSTANCE_NAME_LOWER}}": "scout",
        "{{INSTANCE_NAME}}": "Scout",
        "{{MAX_BUDGET}}": "25",
        "{{USER_NAME}}": "Alex",
        "{{USER_SLACK_ID}}": "U0123456789",
    }.items():
        text = text.replace(placeholder, value)
    assert "{{" not in text
    return _script(out, text)


@pytest.fixture
def vault(tmp_path: Path) -> Path:
    v = tmp_path / "Scout"
    (v / ".scout-logs").mkdir(parents=True)
    # `run-queue add` answers "not queued" (3) unless a test says otherwise: a lost wait then records skipped_lock.
    _script(v / "bin" / "scoutctl", '#!/bin/bash\n[ "${1:-}" = run-queue ] && exit "${FAKE_RUN_QUEUE_RC:-3}"\nexit 0\n')
    _render(TEMPLATES / "scripts" / "run-outcome.sh.tmpl", v / "scripts" / "run-outcome.sh", v)
    _render(TEMPLATES / "scripts" / "scout-lock.sh.tmpl", v / "scripts" / "scout-lock.sh", v)
    _script(v / "scripts" / "claude-with-retry.sh", f'#!/bin/bash\ntouch "{v}/session-ran"\n')
    return v


def _lock(vault: Path) -> Path:
    return vault / ".scout-logs" / ".scout-session.lock"


def _ledger_path(vault: Path) -> Path:
    return vault / ".scout-logs" / "run-outcomes.jsonl"


def _ledger(vault: Path) -> list[dict]:
    path = _ledger_path(vault)
    if not path.exists():
        return []
    return [json.loads(line) for line in path.read_text(encoding="utf-8").splitlines()]


def _witness_row(
    *, runner: str | None, finished_at: int, outcome: str = "ok", code: int = 0, slot: str = "dreaming-manual"
) -> str:
    row = {
        "slot": slot,
        "mode": slot,
        "started_at": finished_at - 600,
        "finished_at": finished_at,
        "exit_code": code,
        "failure_class": "ok" if code == 0 else "unknown",
        "outcome": outcome,
        "log": "dreaming-holder.log",
    }
    if runner is not None:
        row["runner"] = runner
    return json.dumps(row)


def _write_row(vault: Path, row: str) -> None:
    with _ledger_path(vault).open("a", encoding="utf-8") as fh:
        fh.write(row + "\n")


def _holder(vault: Path, *, hold_s: float, row: str | None = None, release: bool = True) -> int:
    """Start a live session holding the lock for ``hold_s``, and return its PID.

    On its way out it appends ``row`` (``"finished_at": 0`` becomes its finish
    time) and, if ``release``, removes the lock; without ``release`` it dies
    holding it, like a crashed session. It runs detached, so its exit is reaped
    at once: an unreaped child would stay a zombie that ``kill -0`` calls alive.
    """
    lines = [f"sleep {hold_s}"]
    if row is not None:
        template = row.replace('"finished_at": 0', '"finished_at": FINISHED')
        lines.append(f"printf '%s\\n' '{template}' | sed \"s/FINISHED/$(date +%s)/\" >> '{_ledger_path(vault)}'")
    if release:
        lines.append(f"rm -f '{_lock(vault)}'")
    body = "\n".join(lines)
    out = subprocess.run(
        ["bash", "-c", f"bash -c {shlex.quote(body)} </dev/null >/dev/null 2>&1 & echo $!"],
        capture_output=True,
        text=True,
        check=True,
        timeout=60,
    )
    pid = int(out.stdout.strip())
    _lock(vault).write_text(f"{pid}\n", encoding="utf-8")
    return pid


def _alive(pid: int) -> bool:
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    return True


def _gone(pid: int) -> None:
    deadline = time.monotonic() + 10
    while _alive(pid):
        assert time.monotonic() < deadline, f"holder {pid} never exited"
        time.sleep(0.05)


def _run(vault: Path, runner: str, **env: str) -> subprocess.CompletedProcess[str]:
    script = _render(TEMPLATES / runner, vault / runner.removesuffix(".tmpl"), vault)
    return subprocess.run(
        [str(script)],
        env={
            **os.environ,
            "SCOUT_FORCE_MODE": SLOT,
            "SCOUT_LOCK_POLL_SECS": "1",
            "SCOUT_LOCK_WAIT_SECS": "30",
            **env,
        },
        capture_output=True,
        text=True,
        timeout=RUN_TIMEOUT_S,
    )


def _run_log(vault: Path) -> str:
    return "\n".join(p.read_text(encoding="utf-8") for p in sorted((vault / ".scout-logs").glob("*.log")))


def _own_rows(vault: Path) -> list[dict]:
    """The rows this runner wrote (the holder's rows name the holder's log)."""
    return [r for r in _ledger(vault) if r.get("log") != "dreaming-holder.log"]


# --- generation 1: wait, don't skip -------------------------------------------


@pytest.mark.parametrize("runner", RUNNERS)
def test_a_busy_lock_is_waited_for_and_then_run(vault: Path, runner: str) -> None:
    holder = _holder(vault, hold_s=4)

    result = _run(vault, runner)

    assert result.returncode == 0, result.stderr
    _gone(holder)
    assert (vault / "session-ran").exists(), "a waiter must run once the holder is gone"
    log = _run_log(vault)
    assert "waiting up to 30s for the lock" in log
    assert "Lock acquired after" in log
    (row,) = _own_rows(vault)
    assert (row["outcome"], row["runner"]) == ("ok", RUNNERS[runner])
    assert not _lock(vault).exists(), "the waiter releases the lock it finally took"


def test_a_wait_that_runs_out_records_skipped_lock(vault: Path) -> None:
    holder = _holder(vault, hold_s=60)
    try:
        started = time.monotonic()

        result = _run(vault, "run-dreaming.sh.tmpl", SCOUT_LOCK_WAIT_SECS="3")

        assert result.returncode == 0, result.stderr
        # The wait counts whole seconds (`date +%s`), so it can end up to 1 s short.
        assert time.monotonic() - started >= 2, "the runner gave up before its wait ran out"
        assert not (vault / "session-ran").exists()
        (row,) = _ledger(vault)
        assert (row["outcome"], row["slot"]) == ("skipped_lock", SLOT)
        assert f"Another Scout session running (PID {holder}) — skipping after a" in _run_log(vault)
        assert _lock(vault).read_text(encoding="utf-8").strip() == str(holder)
    finally:
        os.kill(holder, signal.SIGKILL)


def test_a_holder_that_crashes_during_the_wait_is_recovered(vault: Path) -> None:
    """Every poll is a full try, so a lock left by a holder that died mid-wait
    is recovered as stale rather than waited on until the timeout."""
    holder = _holder(vault, hold_s=1, release=False)

    result = _run(vault, "run-dreaming.sh.tmpl", SCOUT_LOCK_WAIT_SECS="20")

    assert result.returncode == 0, result.stderr
    _gone(holder)
    assert (vault / "session-ran").exists()
    assert not _lock(vault).exists()


@pytest.mark.parametrize(("age_s", "runs"), [(3600, True), (0, False)])
def test_a_lock_with_no_pid_in_it_is_recovered_once_it_is_old(vault: Path, age_s: int, runs: bool) -> None:
    """A run that lost power as it took the lock leaves it empty; a fresh one is a run about to write its PID."""
    _lock(vault).write_text("", encoding="utf-8")
    written = time.time() - age_s
    os.utime(_lock(vault), (written, written))

    result = _run(vault, "run-dreaming.sh.tmpl", SCOUT_LOCK_WAIT_SECS="2")

    assert result.returncode == 0, result.stderr
    assert (vault / "session-ran").exists() is runs
    assert _lock(vault).exists() is not runs
    if runs:
        assert "no PID in it" in (vault / ".scout-logs" / "failures.log").read_text(encoding="utf-8")


def test_a_row_after_one_cut_short_is_not_lost_with_it(vault: Path) -> None:
    """A power cut can end the ledger mid-row. The next run's row starts on a line of its own, or the scheduler would
    take that run for one that was killed and start it again."""
    _ledger_path(vault).write_text('{"slot": "dreaming-nightly", "started_at": 17', encoding="utf-8")

    result = _run(vault, "run-dreaming.sh.tmpl")

    assert result.returncode == 0, result.stderr
    lines = _ledger_path(vault).read_text(encoding="utf-8").splitlines()
    assert len(lines) == 2
    assert json.loads(lines[1])["outcome"] == "ok"


@pytest.mark.parametrize("bogus", ["", "soon", "-5"])
def test_an_unreadable_wait_falls_back_to_the_default(vault: Path, bogus: str) -> None:
    holder = _holder(vault, hold_s=4)

    result = _run(vault, "run-dreaming.sh.tmpl", SCOUT_LOCK_WAIT_SECS=bogus)

    assert result.returncode == 0, result.stderr
    _gone(holder)
    assert "waiting up to 1800s for the lock" in _run_log(vault)


# --- generation 2: the redundant waiter ----------------------------------------


@pytest.mark.parametrize("runner", ["run-dreaming.sh.tmpl", "run-research.sh.tmpl"])
def test_a_waiter_behind_a_same_kind_run_that_finished_ok_is_skipped(vault: Path, runner: str) -> None:
    """The #218 shape: the holder did this run's work while it waited."""
    kind = RUNNERS[runner]
    holder = _holder(vault, hold_s=4, row=_witness_row(runner=kind, finished_at=0))

    result = _run(vault, runner)

    assert result.returncode == 0, result.stderr
    _gone(holder)
    assert not (vault / "session-ran").exists(), "the waiter re-ran the holder's session"
    (row,) = _own_rows(vault)
    assert (row["outcome"], row["slot"], row["exit_code"]) == ("skipped_redundant", SLOT, 0)
    assert f"Redundant run: a {kind} run (slot dreaming-manual, log dreaming-holder.log)" in _run_log(vault)
    assert not _lock(vault).exists(), "the skip releases the lock it took"


@pytest.mark.parametrize(
    ("case", "row"),
    [
        ("failed holder", _witness_row(runner="dreaming", finished_at=0, outcome="failed", code=1)),
        ("other kind", _witness_row(runner="research", finished_at=0)),
        ("row without a runner", _witness_row(runner=None, finished_at=0)),
        # A one-off (`scoutctl schedule run-once dreaming`) belongs to no schedule: the scheduled run behind it runs.
        ("one-off holder", _witness_row(runner="dreaming", finished_at=0, slot="dreaming-oneoff")),
    ],
)
def test_a_waiter_behind_a_run_that_did_not_do_its_work_runs(vault: Path, case: str, row: str) -> None:
    """A waiter behind a failed holder is the recovery the wait exists for."""
    holder = _holder(vault, hold_s=4, row=row)

    result = _run(vault, "run-dreaming.sh.tmpl")

    assert result.returncode == 0, result.stderr
    _gone(holder)
    assert (vault / "session-ran").exists(), case
    assert _own_rows(vault)[-1]["outcome"] == "ok"
    assert "Redundant run" not in _run_log(vault)


def test_a_witness_outside_the_window_is_ignored(vault: Path) -> None:
    _write_row(vault, _witness_row(runner="dreaming", finished_at=int(time.time()) - 2 * 3600))
    holder = _holder(vault, hold_s=4)

    result = _run(vault, "run-dreaming.sh.tmpl")

    assert result.returncode == 0, result.stderr
    _gone(holder)
    assert (vault / "session-ran").exists()
    assert "finished ok" not in _run_log(vault)


def test_a_witness_that_finished_before_the_wait_does_not_skip(vault: Path) -> None:
    """Waited, but behind some other holder: the witness is a serial run, so note and run."""
    _write_row(vault, _witness_row(runner="dreaming", finished_at=int(time.time()) - 300))
    holder = _holder(vault, hold_s=4)

    result = _run(vault, "run-dreaming.sh.tmpl")

    assert result.returncode == 0, result.stderr
    _gone(holder)
    assert (vault / "session-ran").exists()
    assert "Note: a dreaming run (slot dreaming-manual, log dreaming-holder.log) finished ok" in _run_log(vault)


def test_a_scout_waiter_behind_a_scout_run_only_warns(vault: Path) -> None:
    """run-scout.sh carries briefing and consolidation, which are different work."""
    holder = _holder(vault, hold_s=4, row=_witness_row(runner="scout", finished_at=0))

    result = _run(vault, "run-scout.sh.tmpl")

    assert result.returncode == 0, result.stderr
    _gone(holder)
    assert (vault / "session-ran").exists()
    assert "Note: a scout run" in _run_log(vault)


def test_an_unwaited_serial_run_is_noted_and_runs(vault: Path) -> None:
    """A back-to-back run never touches the lock and is sometimes the only reader
    of the last run's blind spot (#218, second comment): never skipped."""
    _write_row(vault, _witness_row(runner="dreaming", finished_at=int(time.time()) - 60))

    result = _run(vault, "run-dreaming.sh.tmpl")

    assert result.returncode == 0, result.stderr
    assert (vault / "session-ran").exists()
    log = _run_log(vault)
    assert "Note: a dreaming run" in log and "running anyway" in log
    assert "waiting up to" not in log


@pytest.mark.parametrize(("policy", "noted"), [("warn", True), ("off", False)])
def test_the_escape_hatch_keeps_a_redundant_waiter_running(vault: Path, policy: str, noted: bool) -> None:
    holder = _holder(vault, hold_s=4, row=_witness_row(runner="dreaming", finished_at=0))

    result = _run(vault, "run-dreaming.sh.tmpl", SCOUT_REDUNDANT_WAIT=policy)

    assert result.returncode == 0, result.stderr
    _gone(holder)
    assert (vault / "session-ran").exists()
    assert ("Note: a dreaming run" in _run_log(vault)) is noted


def test_enforce_skips_a_redundant_scout_waiter_too(vault: Path) -> None:
    holder = _holder(vault, hold_s=4, row=_witness_row(runner="scout", finished_at=0))

    result = _run(vault, "run-scout.sh.tmpl", SCOUT_REDUNDANT_WAIT="enforce")

    assert result.returncode == 0, result.stderr
    _gone(holder)
    assert not (vault / "session-ran").exists()
    assert _own_rows(vault)[-1]["outcome"] == "skipped_redundant"


def test_a_narrower_window_excludes_an_older_witness(vault: Path) -> None:
    _write_row(vault, _witness_row(runner="dreaming", finished_at=int(time.time()) - 300))

    result = _run(vault, "run-dreaming.sh.tmpl", SCOUT_REDUNDANT_WINDOW_MIN="1")

    assert result.returncode == 0, result.stderr
    assert "finished ok" not in _run_log(vault)


def test_a_malformed_ledger_never_blocks_a_run(vault: Path) -> None:
    _ledger_path(vault).write_text('not json\n[1, 2]\n{"finished_at": "soon", "runner": "dreaming"}\n')

    result = _run(vault, "run-dreaming.sh.tmpl")

    assert result.returncode == 0, result.stderr
    assert (vault / "session-ran").exists()


# --- the shared file -----------------------------------------------------------


@pytest.mark.parametrize("runner", RUNNERS)
def test_a_runner_without_scout_lock_fails_loudly_and_runs_nothing(vault: Path, runner: str) -> None:
    (vault / "scripts" / "scout-lock.sh").unlink()

    result = _run(vault, runner)

    assert result.returncode == 1
    assert not (vault / "session-ran").exists()
    assert "scout-lock.sh missing" in (vault / ".scout-logs" / "failures.log").read_text(encoding="utf-8")
    (row,) = _ledger(vault)
    assert row["outcome"] == "failed"


def _lock_block(runner: str) -> str:
    text = (TEMPLATES / runner).read_text(encoding="utf-8")
    start = text.index("# Concurrency guard")
    end = text.index("scout_record_skip skipped_redundant", start)
    return text[start:end]


def test_all_runners_source_one_lock_and_carry_no_copy_of_it() -> None:
    blocks = {runner: _lock_block(runner) for runner in RUNNERS}
    assert len(set(blocks.values())) == 1, "the runners' lock blocks have drifted apart"
    for runner in RUNNERS:
        text = (TEMPLATES / runner).read_text(encoding="utf-8")
        assert f"RUNNER_KIND={RUNNERS[runner]}\n" in text
        # The one noclobber a runner may hold is its own log's claim (a unique log per run).
        claim = '( set -C; : >"$LOG_FILE" )'
        assert text.count(claim) == 1, f"{runner} must claim its log exactly once"
        assert "set -C" not in text.replace(claim, ""), f"{runner} carries its own copy of the lock protocol"


# --- the run queue (#936): a wait that runs out queues the run --------------------------------------------------


ENGINE_ROOT = REPO_ROOT / "engine"


def _real_scoutctl(vault: Path) -> None:
    """The engine's own CLI for `scoutctl run-queue`, so `run-queue add` really writes the queue. Every other
    subcommand (the gate probe among them) stays the fixture's no-op, as in the rest of this file."""
    import sys

    _script(
        vault / "bin" / "scoutctl",
        '#!/bin/bash\n[ "${1:-}" = run-queue ] || exit 0\n'
        f'PYTHONPATH={shlex.quote(str(ENGINE_ROOT))} exec {shlex.quote(sys.executable)} -m scout "$@"\n',
    )


def _queue(vault: Path) -> dict:
    path = vault / ".scout-state" / "run-queue.json"
    return json.loads(path.read_text(encoding="utf-8"))["entries"] if path.exists() else {}


@pytest.mark.parametrize(("rc", "outcome"), [("0", "queued"), ("4", "skipped_redundant"), ("3", "skipped_lock")])
def test_a_lost_wait_records_what_the_run_queue_said(vault: Path, rc: str, outcome: str) -> None:
    holder = _holder(vault, hold_s=60)
    try:
        result = _run(vault, "run-dreaming.sh.tmpl", SCOUT_LOCK_WAIT_SECS="0", FAKE_RUN_QUEUE_RC=rc)

        assert result.returncode == 0, result.stderr
        assert not (vault / "session-ran").exists()
        (row,) = _ledger(vault)
        assert (row["outcome"], row["slot"], row["exit_code"]) == (outcome, SLOT, 0)
    finally:
        os.kill(holder, signal.SIGKILL)


def test_a_lost_wait_is_queued_in_the_engine(vault: Path) -> None:
    """Lose the wait, get queued: the real `scoutctl run-queue add` keeps one entry naming the same run."""
    _real_scoutctl(vault)
    holder = _holder(vault, hold_s=60)
    try:
        before = int(time.time())
        result = _run(vault, "run-dreaming.sh.tmpl", SCOUT_LOCK_WAIT_SECS="0", SCOUT_TRIGGER="schedule")

        assert result.returncode == 0, result.stderr
        (row,) = _ledger(vault)
        assert row["outcome"] == "queued"
        entry = _queue(vault)["dreaming"]
        assert (entry["runner"], entry["mode"], entry["slot"], entry["trigger"]) == ("dreaming", SLOT, SLOT, "schedule")
        assert before <= entry["requested_at"] <= entry["queued_at"] < entry["expires_at"]
        assert entry["expires_at"] - entry["requested_at"] <= 2 * 3600
        assert "=== Run queue: queued:" in _run_log(vault)

        # A second run of the same kind that loses its wait is redundant: still one entry.
        again = _run(vault, "run-dreaming.sh.tmpl", SCOUT_LOCK_WAIT_SECS="0")
        assert again.returncode == 0, again.stderr
        assert [r["outcome"] for r in _ledger(vault)] == ["queued", "skipped_redundant"]
        assert list(_queue(vault)) == ["dreaming"]
    finally:
        os.kill(holder, signal.SIGKILL)


def test_a_lock_freed_mid_wait_runs_and_queues_nothing(vault: Path) -> None:
    _real_scoutctl(vault)
    holder = _holder(vault, hold_s=2)

    result = _run(vault, "run-dreaming.sh.tmpl", SCOUT_LOCK_WAIT_SECS="20")

    assert result.returncode == 0, result.stderr
    _gone(holder)
    assert (vault / "session-ran").exists(), _run_log(vault)
    assert _queue(vault) == {}
    assert all(r["outcome"] != "queued" for r in _own_rows(vault))


def test_a_run_the_queue_started_counts_its_queue_time_as_its_wait(vault: Path) -> None:
    """SCOUT_QUEUED_SINCE: a dreaming run queued before a same-kind run finished ok is redundant (#218), even
    though the lock was free when the queue started it."""
    queued_since = int(time.time()) - 600
    _write_row(vault, _witness_row(runner="dreaming", finished_at=int(time.time()) - 60))

    result = _run(vault, "run-dreaming.sh.tmpl", SCOUT_QUEUED_SINCE=str(queued_since))

    assert result.returncode == 0, result.stderr
    assert not (vault / "session-ran").exists()
    (row,) = _own_rows(vault)
    assert row["outcome"] == "skipped_redundant"
    assert row["queued_since"] == queued_since


def test_the_next_run_keeps_a_dead_runs_lock_as_evidence(vault: Path) -> None:
    """scout.lost_runs reads who held it, and since when, to tell a run that died from one that lost its row."""
    holder = _holder(vault, hold_s=1, release=False)
    _gone(holder)
    taken = _lock(vault).stat().st_mtime

    result = _run(vault, "run-dreaming.sh.tmpl", SCOUT_LOCK_WAIT_SECS="20")

    assert result.returncode == 0, result.stderr
    kept = _lock(vault).with_name(_lock(vault).name + ".died")
    assert kept.read_text(encoding="utf-8").strip() == str(holder) and kept.stat().st_mtime == taken
    assert not _lock(vault).exists()
