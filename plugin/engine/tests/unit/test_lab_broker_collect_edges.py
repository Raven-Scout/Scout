"""The run broker's view of a detached run (``experiment-status``, ``lab experiment collect``) where the supervisor
is alive without times, ran past its deadline, finished between two reads, or can't take the run lock; the sweep of
a gone supervisor's temp folder; the client's refusals before it runs anything; and the lab-file size check.

Nothing here signals a real process: the kill is stood in, and the supervisor's liveness and identity are what each
test says they are. No sandbox.
"""

from __future__ import annotations

import os
import signal
import tempfile
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

import pytest

from scout.errors import LabError
from scout.lab import runner, runs, sandbox
from scout.lab.model import ModelRef
from scout.sandbox import broker

SLUG, EID = "summary-drift", "E2"
NOW = datetime(2026, 11, 21, 12, 0, tzinfo=UTC)


@pytest.fixture
def env(tmp_path: Path) -> dict[str, str]:
    home = tmp_path / "home"
    home.mkdir()
    return {"HOME": str(home), "PATH": os.environ.get("PATH", "/usr/bin:/bin")}


@pytest.fixture
def vault(tmp_path: Path) -> Path:
    v = tmp_path / "vault"
    v.mkdir()
    return v


def _record(vault: Path, env: dict[str, str], **kw: Any) -> runs.RunRecord:
    fields: dict[str, Any] = {
        "started": (NOW - timedelta(hours=1)).isoformat(),
        "deadline": (NOW + timedelta(hours=1)).isoformat(),
        "pid": 99999,
    }
    fields.update(kw)
    record = runs.RunRecord(**fields)
    runs.write(runs.record_path(vault, SLUG, EID, env), record)
    return record


def _saved(vault: Path, env: dict[str, str]) -> runs.RunRecord:
    got = runs.read(runs.record_path(vault, SLUG, EID, env))
    assert got is not None
    return got


@pytest.fixture
def kills(monkeypatch: pytest.MonkeyPatch) -> list[tuple[int, int]]:
    """Every signal the broker would send a supervisor, recorded instead of sent."""
    sent: list[tuple[int, int]] = []
    monkeypatch.setattr(runs, "_kill", lambda pid, sig: sent.append((pid, sig)))
    return sent


# --- experiment-status ----------------------------------------------------------------------------------------------


def test_a_live_supervisor_whose_times_cant_be_read_is_running_from_zero(
    vault: Path, env: dict[str, str], monkeypatch: pytest.MonkeyPatch, kills: list[tuple[int, int]]
) -> None:
    _record(vault, env, started="not a time", deadline="not a time either")
    monkeypatch.setattr(runs, "alive", lambda *_a: True)
    reply = broker.experiment_status(vault, SLUG, EID, env, NOW)
    assert (reply.exit, reply.stderr) == (0, "experiment running: 0h00m of 0h00m\n")
    assert kills == [] and _saved(vault, env).outcome is None


def test_a_live_supervisor_within_its_deadline_reports_elapsed_of_total(
    vault: Path, env: dict[str, str], monkeypatch: pytest.MonkeyPatch
) -> None:
    _record(vault, env)
    monkeypatch.setattr(runs, "alive", lambda *_a: True)
    reply = broker.experiment_status(vault, SLUG, EID, env, NOW)
    assert (reply.exit, reply.stderr) == (0, "experiment running: 1h00m of 2h00m\n")


def test_a_proven_supervisor_past_its_deadline_and_grace_is_killed_and_settled(
    vault: Path, env: dict[str, str], monkeypatch: pytest.MonkeyPatch, kills: list[tuple[int, int]]
) -> None:
    _record(vault, env)
    monkeypatch.setattr(runs, "alive", lambda *_a: True)
    monkeypatch.setattr(runs, "is_supervisor", lambda *_a: True)
    late = NOW + timedelta(hours=1) + broker.OVERRUN_GRACE + timedelta(seconds=1)
    reply = broker.experiment_status(vault, SLUG, EID, env, late)
    assert kills == [(99999, signal.SIGKILL)]
    assert reply.exit == broker.EXIT_NOT_RUN and reply.stderr.endswith(f"experiment not run: {broker.OVERRAN}\n")
    outcome = _saved(vault, env).outcome
    assert outcome is not None and outcome["reason"] == broker.OVERRAN and outcome["swept"] == "no script started"


def test_an_overrun_pid_that_cant_be_proven_is_never_signalled(
    vault: Path, env: dict[str, str], monkeypatch: pytest.MonkeyPatch, kills: list[tuple[int, int]]
) -> None:
    _record(vault, env)
    monkeypatch.setattr(runs, "alive", lambda *_a: True)
    monkeypatch.setattr(runs, "is_supervisor", lambda *_a: False)  # a reused pid
    reply = broker.experiment_status(vault, SLUG, EID, env, NOW + timedelta(days=1))
    assert kills == []
    assert reply.stderr.endswith(f"experiment not run: {broker.SUPERVISOR_GONE}\n")
    outcome = _saved(vault, env).outcome
    assert outcome is not None and outcome["reason"] == broker.SUPERVISOR_GONE


def test_an_outcome_written_between_the_two_reads_is_the_answer(
    vault: Path, env: dict[str, str], monkeypatch: pytest.MonkeyPatch
) -> None:
    record = _record(vault, env)
    finished = {"status": "ran", "exit": 0, "stdout_tail": "done\n", "finished": NOW.isoformat()}

    def finishes_now(*_a: Any) -> bool:  # the supervisor records its outcome, then lets the lock go
        runs.write(runs.record_path(vault, SLUG, EID, env), runs.RunRecord(**{**record.__dict__, "outcome": finished}))
        return False

    monkeypatch.setattr(runs, "alive", finishes_now)
    reply = broker.experiment_status(vault, SLUG, EID, env, NOW)
    assert (reply.exit, reply.stdout, reply.ran) == (0, "done\n", True)
    assert _saved(vault, env).outcome == finished  # not overwritten with "not run"


def test_a_run_lock_that_cant_be_opened_records_nothing(
    vault: Path, env: dict[str, str], monkeypatch: pytest.MonkeyPatch
) -> None:
    _record(vault, env)
    monkeypatch.setattr(runs, "alive", lambda *_a: False)

    def no_lock(*_a: Any) -> Any:
        raise LabError("cannot open the experiment's run lock /x (PermissionError); not run")

    monkeypatch.setattr(runner, "_run_lock", no_lock)
    reply = broker.experiment_status(vault, SLUG, EID, env, NOW)
    assert reply.exit == broker.EXIT_NOT_RUN
    assert reply.stderr == "experiment not run: cannot open the experiment's run lock /x (PermissionError); not run\n"
    assert _saved(vault, env).outcome is None  # the next collect tries again


def test_the_sweep_removes_the_supervisors_private_temp_folder(monkeypatch: pytest.MonkeyPatch) -> None:
    folder = tempfile.mkdtemp(prefix="scout-lab-", dir="/tmp")
    try:
        marker = os.path.join(folder, "probe")
        for path in (marker, runner._decoy(marker)):
            Path(path).write_text("", encoding="utf-8")
        swept: list[tuple[str, str]] = []
        monkeypatch.setattr(sandbox, "SandboxProbe", lambda: object())

        def sweep(_probe: object, m: str, o: str) -> bool:
            swept.append((m, o))
            return True

        monkeypatch.setattr(runner, "_sweep", sweep)
        record = runs.RunRecord("s", "d", 1, marker=marker, outside="/nonexistent-outside")
        assert broker._sweep_record(record) == "clean"
        assert swept == [(marker, "/nonexistent-outside")] and not os.path.exists(folder)
    finally:
        if os.path.exists(folder):
            for name in os.listdir(folder):
                os.unlink(os.path.join(folder, name))
            os.rmdir(folder)


def test_the_sweep_leaves_a_folder_that_isnt_its_own(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    folder = tmp_path / "scout-lab-not-in-tmp"
    folder.mkdir()
    marker = folder / "probe"
    marker.write_text("", encoding="utf-8")
    Path(runner._decoy(str(marker))).write_text("", encoding="utf-8")
    monkeypatch.setattr(sandbox, "SandboxProbe", lambda: object())
    monkeypatch.setattr(runner, "_sweep", lambda *_a: True)
    assert broker._sweep_record(runs.RunRecord("s", "d", 1, marker=str(marker), outside="/x")) == "clean"
    assert marker.exists()


# --- the client, before anything runs -------------------------------------------------------------------------------


def test_collect_refuses_a_bad_slug_or_id(env: dict[str, str], capsys: pytest.CaptureFixture[str]) -> None:
    assert broker.client_collect("Not A Slug", EID, env=env) == broker.EXIT_REFUSED
    assert capsys.readouterr().err.strip() == "experiment refused: bad thread slug or experiment ID"
    assert broker._experiment_named(SLUG, EID) is True
    assert broker._experiment_named(None, EID) is False
    assert broker._experiment_named(SLUG, 2) is False


def _validated(models: tuple[ModelRef, ...], argv: list[str]) -> Any:
    plan = broker.ExperimentPlan(timeout_hours=None, models=models, disk_budget_bytes=1 << 20)
    return lambda *_a, **_k: (SLUG, EID, argv, 1.0, "a" * 40, plan)


def test_a_plan_with_models_must_run_detached(
    vault: Path, env: dict[str, str], monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    monkeypatch.setattr(broker, "validate_experiment", _validated((ModelRef("org/m", "c" * 40),), ["./run.sh"]))
    ran: list[object] = []
    monkeypatch.setattr(runner, "run_experiment", lambda *a, **k: ran.append(a))
    code = broker.client_experiment(SLUG, EID, ["./run.sh"], env={**env, "SCOUT_DATA_DIR": str(vault)})
    assert code == broker.EXIT_REFUSED and ran == []
    assert capsys.readouterr().err.strip() == f"experiment refused: {broker.MODELS_DETACHED}"


def test_a_missing_owner_python_runs_nothing_and_keeps_the_allowance(
    vault: Path, env: dict[str, str], monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    gone = str(Path(env["HOME"]) / "venv" / "bin" / "python3")
    limits = broker.LabLimits(python=None, python_set=gone)
    monkeypatch.setattr(broker, "load_lab_limits", lambda _env: limits)
    monkeypatch.setattr(broker, "validate_experiment", _validated((), ["python3", "run.py"]))
    ran: list[object] = []
    monkeypatch.setattr(runner, "run_experiment", lambda *a, **k: ran.append(a))
    code = broker.client_experiment(SLUG, EID, ["python3", "run.py"], env={**env, "SCOUT_DATA_DIR": str(vault)})
    assert code == broker.EXIT_NOT_RUN and ran == []
    assert capsys.readouterr().err.strip().splitlines()[-1] == f"experiment not run: {broker.PYTHON_MISSING}"


def test_an_uncollected_detached_run_blocks_a_new_run_in_the_owners_session(
    vault: Path, env: dict[str, str], monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    _record(vault, env)  # an earlier detached run, no outcome recorded, its supervisor gone
    monkeypatch.setattr(runs, "alive", lambda *_a: False)
    monkeypatch.setattr(broker, "validate_experiment", _validated((), ["./run.sh"]))
    ran: list[object] = []
    monkeypatch.setattr(runner, "run_experiment", lambda *a, **k: ran.append(a))
    code = broker.client_experiment(SLUG, EID, ["./run.sh"], env={**env, "SCOUT_DATA_DIR": str(vault)})
    assert code == broker.EXIT_NOT_RUN and ran == []
    assert capsys.readouterr().err.strip().splitlines()[-1] == (
        f"experiment not run: an earlier detached run of {EID} hasn't been collected; collect it first"
    )


def test_a_detached_run_in_the_owners_session_goes_to_a_supervisor(
    vault: Path, env: dict[str, str], monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    monkeypatch.setattr(broker, "validate_experiment", _validated((ModelRef("org/m", "c" * 40),), ["./run.sh"]))
    handed: list[tuple[Any, ...]] = []

    def start(vault_: Path, env_: Any, limits: Any, checked: tuple[Any, ...], timeout_s: Any) -> broker.Reply:
        handed.append((vault_, checked[:3], timeout_s))
        return broker.Reply(0, "experiment started: detached\n")

    monkeypatch.setattr(broker, "start_detached", start)
    ran: list[object] = []
    monkeypatch.setattr(runner, "run_experiment", lambda *a, **k: ran.append(a))
    code = broker.client_experiment(
        SLUG, EID, ["./run.sh"], env={**env, "SCOUT_DATA_DIR": str(vault)}, detach=True, timeout_s=600
    )
    assert code == 0 and ran == []  # a plan with models may run, detached
    assert handed == [(vault, (SLUG, EID, ["./run.sh"]), 600)]
    assert capsys.readouterr().err.strip().splitlines()[-1] == "experiment started: detached"


# --- the lab-file size check ----------------------------------------------------------------------------------------


def test_the_size_check_skips_files_outside_the_lab_and_files_gone_since(
    vault: Path, env: dict[str, str], monkeypatch: pytest.MonkeyPatch
) -> None:
    lab = vault / "knowledge-base" / "lab" / SLUG
    lab.mkdir(parents=True)
    big_elsewhere = vault / "knowledge-base" / "people" / "big.bin"
    big_elsewhere.parent.mkdir(parents=True)
    with big_elsewhere.open("wb") as fh:
        fh.truncate(broker.LAB_COMMIT_MAX_FILE_BYTES + 1)
    staged = ["knowledge-base/people/big.bin", f"knowledge-base/lab/{SLUG}/gone.bin"]
    monkeypatch.setattr(broker, "_staged_paths", lambda *_a: staged)
    broker._refuse_large_lab_files(vault, ["knowledge-base"], env)  # nothing over the limit in the lab: no refusal
    with (lab / "big.bin").open("wb") as fh:
        fh.truncate(broker.LAB_COMMIT_MAX_FILE_BYTES + 1)
    staged.append(f"knowledge-base/lab/{SLUG}/big.bin")
    with pytest.raises(broker.Refused, match="over the 10 MiB a lab file may be in a commit"):
        broker._refuse_large_lab_files(vault, ["knowledge-base"], env)
