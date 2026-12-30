"""Edges of a detached run's state record (:mod:`scout.lab.runs`) and its supervisor (:mod:`scout.lab.supervise`).

The happy paths and the kernel runs are in ``test_lab_supervise.py``; here are the refusals, the records that
aren't records, the failures a supervisor must still write down, and its command line. Every owner folder is under
``tmp_path`` (the env's HOME); nothing here signals a process (``os.kill`` is stood in for where a pid is asked).
"""

from __future__ import annotations

import errno
import json
import os
import signal
import subprocess
import sys
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

import pytest

from scout.errors import LabError
from scout.lab import paths, runner, runs, sandbox, supervise, weights
from scout.lab.model import ModelRef
from scout.sandbox import broker
from tests.unit import lab_runner_helpers as h

SLUG, EID = h.SLUG, h.EID
NOW = datetime(2026, 11, 30, 12, 0, tzinfo=UTC)
REV = "1" * 40


@pytest.fixture
def vault(tmp_path: Path) -> Path:
    return h.make_vault(tmp_path, status="running")


@pytest.fixture
def env(tmp_path: Path) -> dict[str, str]:
    return h.make_env(tmp_path)


def _rec(pid: int = 4242, **kw: Any) -> runs.RunRecord:
    return runs.RunRecord(NOW.isoformat(), (NOW + timedelta(hours=1)).isoformat(), pid, **kw)


# -- runs: naming and reading ---------------------------------------------------------------------------------------


@pytest.mark.parametrize(("slug", "eid"), [("Bad Slug", "E1"), (SLUG, "E0"), (SLUG, "X1"), ("../up", "E1")])
def test_a_name_that_isnt_an_experiment_is_refused(vault: Path, env: dict[str, str], slug: str, eid: str) -> None:
    with pytest.raises(LabError, match="not an experiment"):
        runs.record_path(vault, slug, eid, env)
    with pytest.raises(LabError, match="not an experiment"):
        runs.lock_path(vault, slug, eid, env)


@pytest.mark.parametrize(
    "body",
    [
        "[1, 2]",  # JSON, but not an object
        "not json",
        json.dumps({"started": "a", "deadline": "b", "pid": True}),  # a bool isn't a pid
        json.dumps({"started": "a", "deadline": "b", "pid": 0}),
        json.dumps({"started": "a", "deadline": "b", "pid": 3, "marker": 7}),
        json.dumps({"started": "a", "deadline": "b", "pid": 3, "outcome": "ran"}),
    ],
)
def test_a_record_that_isnt_one_reads_as_none(tmp_path: Path, body: str) -> None:
    path = tmp_path / "rec.json"
    path.write_text(body, encoding="utf-8")
    assert runs.read(path) is None


def test_a_failed_write_leaves_no_temp_file_and_raises(tmp_path: Path) -> None:
    folder = tmp_path / "lab-runs"
    target = folder / "rec.json"
    target.mkdir(parents=True)  # a folder where the record goes: the rename fails
    with pytest.raises(OSError):
        runs.write(target, _rec())
    assert sorted(p.name for p in folder.iterdir()) == ["rec.json"]  # the temp file was removed
    assert target.is_dir()


def test_parse_time_needs_an_aware_iso_time() -> None:
    assert runs.parse_time(NOW.isoformat()) == NOW
    assert runs.parse_time("2026-11-30T12:00:00") is None  # no zone: not a time a deadline can be read from
    assert runs.parse_time("not a time") is None
    assert runs.parse_time(None) is None  # type: ignore[arg-type]


# -- runs: is the supervisor alive ------------------------------------------------------------------------------


def test_a_lock_that_cant_be_tested_reads_as_not_held(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    lock = tmp_path / "x.lock"
    lock.write_text("", encoding="utf-8")

    def odd(_fd: int, _op: int) -> None:
        raise OSError(errno.EINVAL, "flock unsupported here")

    monkeypatch.setattr(runs.fcntl, "flock", odd)
    assert runs.lock_held(lock) is False
    assert runs.lock_held(tmp_path / "missing.lock") is False  # nothing is created to test it


@pytest.mark.parametrize(
    ("raised", "exists"),
    [(None, True), (ProcessLookupError(), False), (PermissionError(), True), (OSError(errno.EINVAL, "x"), False)],
)
def test_pid_exists_reads_the_signal_0_answer(
    monkeypatch: pytest.MonkeyPatch, raised: BaseException | None, exists: bool
) -> None:
    sent: list[tuple[int, int]] = []

    def fake_kill(pid: int, sig: int) -> None:
        sent.append((pid, sig))
        if raised is not None:
            raise raised

    monkeypatch.setattr(runs, "_kill", fake_kill)
    assert runs._pid_exists(4242) is exists
    assert sent == [(4242, 0)]  # only ever the null signal


def test_is_supervisor_needs_a_readable_start_time(vault: Path, env: dict[str, str]) -> None:
    rec = runs.RunRecord("not a time", NOW.isoformat(), os.getpid())
    assert runs.is_supervisor(vault, SLUG, EID, rec, env) is False


class _Files:
    def __init__(self, answer: bool | None) -> None:
        self.answer = answer

    def __call__(self, max_fds: int) -> _Files:
        return self

    def holds(self, _pid: int, _dev: int, _ino: int) -> bool | None:
        return self.answer


@pytest.mark.parametrize(
    ("holds", "begun_offset", "proven"),
    [
        (False, -60, False),  # the pid has no hold on the lock file: a reused pid
        (None, -60, False),  # its descriptors can't be listed: not proven
        (True, None, False),  # it holds the lock but its start time can't be read
        (True, +60, False),  # it started after the record says the supervisor did: another process
        (True, -60, True),
    ],
)
def test_is_supervisor_needs_the_lock_held_and_an_early_enough_start(
    vault: Path,
    env: dict[str, str],
    monkeypatch: pytest.MonkeyPatch,
    holds: bool | None,
    begun_offset: int | None,
    proven: bool,
) -> None:
    lock = runs.lock_path(vault, SLUG, EID, env)
    lock.parent.mkdir(parents=True)
    lock.write_text("", encoding="utf-8")
    monkeypatch.setattr(sandbox, "OpenFiles", _Files(holds))
    begun = None if begun_offset is None else NOW.timestamp() + begun_offset
    monkeypatch.setattr(sandbox, "process_start", lambda _pid: begun)
    assert runs.is_supervisor(vault, SLUG, EID, _rec(), env) is proven


# -- runs: listing, stopping and pruning --------------------------------------------------------------------------


def test_only_this_vaults_experiment_records_are_listed(vault: Path, env: dict[str, str]) -> None:
    folder = runs.ensure_dir(env)
    good = runs.record_path(vault, SLUG, EID, env)
    runs.write(good, _rec())
    key = runs.vault_key(vault)
    for name in (f"{key}-{SLUG}-Ebad.json", f"{key}-{SLUG}-{EID}.in.json", f"{key}-{SLUG}-{EID}.log", "other.json"):
        (folder / name).write_text("{}", encoding="utf-8")
    assert runs._experiments(vault, env) == [(SLUG, EID, good)]


def test_no_runs_folder_lists_nothing(vault: Path, env: dict[str, str]) -> None:
    assert runs._experiments(vault, env) == [] and runs.live(vault, env) == []


def test_stop_refuses_a_run_that_already_ended(vault: Path, env: dict[str, str]) -> None:
    runs.write(runs.record_path(vault, SLUG, EID, env), _rec(outcome={"status": "ran"}))
    with pytest.raises(LabError, match="has already ended; `lab experiment collect` reads it"):
        runs.request_stop(vault, SLUG, EID, env, "the owner")
    assert not runs.stop_path(runs.record_path(vault, SLUG, EID, env)).exists()


def test_a_note_that_cant_be_read_isnt_running(vault: Path) -> None:
    note = paths.experiment_note(vault, SLUG, EID)
    assert note is not None
    note.write_bytes(b"\xff\xfe not utf-8")
    assert runs._still_running(vault, SLUG, EID) is False


def test_prune_skips_a_record_that_vanished_meanwhile(
    vault: Path, env: dict[str, str], monkeypatch: pytest.MonkeyPatch
) -> None:
    ghost = runs.runs_dir(env) / "gone.json"
    monkeypatch.setattr(runs, "_experiments", lambda _v, _e: [(SLUG, EID, ghost)])
    assert runs.prune(vault, env, now=NOW.timestamp() + 10**9) == []


# -- supervise: what a run that never reaches its script records ----------------------------------------------------


class _Stops:
    """A stand-in for the supervisor's :class:`~scout.lab.supervise.Stopper`: its answers in turn, then None."""

    def __init__(self, *answers: str | None) -> None:
        self.answers = list(answers)
        self.marker: str | None = None

    def __call__(self) -> str | None:
        return self.answers.pop(0) if self.answers else None


def _inputs(vault: Path, env: dict[str, str], **kw: Any) -> supervise.Inputs:
    args: dict[str, Any] = {
        "vault": vault,
        "slug": SLUG,
        "eid": EID,
        "argv": ["./run.sh"],
        "commit": None,
        "cap_usd": 1.0,
        "deadline_s": 3600.0,
        "limits": {k: int(getattr(broker.LabLimits(), k)) for k in supervise.LIMIT_KEYS},
        "env": env,
        "claude_argv": ["claude"],
    }
    args.update(kw)
    return supervise.Inputs(**args)


def _outcome(vault: Path, env: dict[str, str], stops: _Stops | None = None, **kw: Any) -> dict[str, Any]:
    path = runs.record_path(vault, SLUG, EID, env)
    runs.write(path, _rec())
    deadline = kw.pop("deadline", datetime.now(UTC) + timedelta(hours=1))
    return supervise._outcome(_inputs(vault, env, **kw), path, stops or _Stops(), deadline)  # type: ignore[arg-type]


def test_a_weights_cache_that_cant_be_written_is_not_run(
    vault: Path, env: dict[str, str], monkeypatch: pytest.MonkeyPatch
) -> None:
    def full_disk(*_a: Any, **_k: Any) -> list[weights.Fetched]:
        raise OSError(errno.ENOSPC, "No space left on device")

    monkeypatch.setattr(weights, "fetch", full_disk)
    monkeypatch.setattr(weights, "read_token", lambda *_a: None)  # no login file is read
    out = _outcome(vault, env, models=[ModelRef("org/m", REV)])
    assert out["status"] == "not run"
    assert out["reason"].startswith("the weights cache couldn't be written (OSError:")


def test_a_stop_during_the_fetch_is_not_run(vault: Path, env: dict[str, str], monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(runner, "run_experiment", lambda *_a, **_k: pytest.fail("the script ran"))
    out = _outcome(vault, env, _Stops(None, supervise.STOPPED_BY_OWNER))
    assert out == {"status": "not run", "reason": supervise.STOPPED_BY_OWNER}


def test_a_deadline_gone_before_the_script_is_not_run(
    vault: Path, env: dict[str, str], monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(runner, "run_experiment", lambda *_a, **_k: pytest.fail("the script ran"))
    out = _outcome(vault, env, deadline=datetime.now(UTC) - timedelta(seconds=1))
    assert out == {"status": "not run", "reason": f"{supervise.DEADLINE_PASSED} before the script started"}


def test_a_record_gone_when_the_gate_opens_is_not_run(
    vault: Path, env: dict[str, str], monkeypatch: pytest.MonkeyPatch
) -> None:
    def fake_run(*_a: Any, **kw: Any) -> runner.RunOutcome:
        runs.record_path(vault, SLUG, EID, env).unlink()
        kw["on_started"]("/m", "/o")
        raise AssertionError("on_started let the script start")

    monkeypatch.setattr(runner, "run_experiment", fake_run)
    out = _outcome(vault, env)
    assert out == {"status": "not run", "reason": "the run's state record is gone; not run"}


def test_a_record_that_cant_be_updated_when_the_gate_opens_is_not_run(
    vault: Path, env: dict[str, str], monkeypatch: pytest.MonkeyPatch
) -> None:
    def no_write(*_a: Any) -> None:
        raise PermissionError("read-only")

    def fake_run(*_a: Any, **kw: Any) -> runner.RunOutcome:
        monkeypatch.setattr(runs, "write", no_write)
        kw["on_started"]("/m", "/o")
        raise AssertionError("on_started let the script start")

    monkeypatch.setattr(runner, "run_experiment", fake_run)
    out = _outcome(vault, env)
    assert out == {"status": "not run", "reason": "cannot update the run's state record (PermissionError); not run"}


@pytest.mark.parametrize(
    ("raised", "reason"),
    [
        (runner.DiskFloorError(), runner.FLOOR_REASON),
        (RuntimeError("boom\nsecond line"), "the supervisor failed: RuntimeError: boom second line"),
    ],
)
def test_a_runner_failure_is_written_down_never_left_running(
    vault: Path, env: dict[str, str], monkeypatch: pytest.MonkeyPatch, raised: BaseException, reason: str
) -> None:
    def fails(*_a: Any, **_k: Any) -> runner.RunOutcome:
        raise raised

    monkeypatch.setattr(runner, "run_experiment", fails)
    assert _outcome(vault, env) == {"status": "not run", "reason": reason}


# -- supervise: its command line ----------------------------------------------------------------------------------


def test_main_wants_exactly_one_argument(capsys: pytest.CaptureFixture[str]) -> None:
    assert supervise.main([]) == 2
    assert supervise.main(["a", "b"]) == 2
    assert "usage: python -m scout.lab.supervise <inputs.json>" in capsys.readouterr().err


def test_main_reports_unreadable_inputs_and_removes_them(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    bad = tmp_path / "in.json"
    bad.write_text("{not json", encoding="utf-8")
    assert supervise.main([str(bad)]) == 1
    assert capsys.readouterr().err == "supervise: cannot read the inputs (JSONDecodeError)\n"
    assert not bad.exists()
    assert supervise.main([str(tmp_path / "missing.json")]) == 1
    assert "cannot read the inputs (FileNotFoundError)" in capsys.readouterr().err


def test_main_reports_unusable_inputs(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    monkeypatch.setattr(supervise.signal, "signal", lambda *_a: None)  # this process's SIGTERM stays as it is
    path = tmp_path / "in.json"
    path.write_text(json.dumps({"vault": "/v"}), encoding="utf-8")
    assert supervise.main([str(path)]) == 1
    assert capsys.readouterr().err == "supervise: the supervisor's inputs aren't usable (KeyError)\n"
    assert not path.exists()


def test_main_runs_the_supervisor_and_hears_sigterm(
    vault: Path, env: dict[str, str], tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    handlers: dict[int, Any] = {}
    monkeypatch.setattr(supervise.signal, "signal", lambda sig, fn: handlers.__setitem__(sig, fn))
    heard: list[bool] = []

    def fake_supervise(inputs: supervise.Inputs, terminated: Any) -> dict[str, Any]:
        assert (inputs.slug, inputs.eid) == (SLUG, EID)
        heard.append(terminated())
        handlers[signal.SIGTERM](signal.SIGTERM, None)  # a logout's SIGTERM, meanwhile
        heard.append(terminated())
        return {"status": "ran"}

    monkeypatch.setattr(supervise, "supervise", fake_supervise)
    path = tmp_path / "in.json"
    path.write_text(json.dumps(_inputs(vault, env).to_dict()), encoding="utf-8")
    assert supervise.main([str(path)]) == 0
    assert heard == [False, True]
    assert not path.exists()


# -- supervise: starting one --------------------------------------------------------------------------------------


def test_a_pid_that_cant_be_signalled_still_exists(monkeypatch: pytest.MonkeyPatch) -> None:
    def denied(_pid: int, _sig: int) -> None:
        raise PermissionError("another user's process")

    monkeypatch.setattr(supervise.os, "kill", denied)
    assert supervise._pid_exists(4242) is True


def test_last_line_of_a_missing_log_is_empty(tmp_path: Path) -> None:
    assert supervise._last_line(tmp_path / "missing.log") == ""
    log = tmp_path / "s.log"
    log.write_text("", encoding="utf-8")
    assert supervise._last_line(log) == ""
    log.write_text("early\nsupervise: the reason\n", encoding="utf-8")
    assert supervise._last_line(log) == "the reason"


def test_start_takes_a_record_written_as_the_supervisor_exits(
    vault: Path, env: dict[str, str], monkeypatch: pytest.MonkeyPatch
) -> None:
    """The supervisor wrote its record and exited between start's two looks: that is a start, not a failure."""
    path = runs.record_path(vault, SLUG, EID, env)
    exited: list[bool] = []
    real_read = runs.read

    def read(p: Path) -> runs.RunRecord | None:
        if p == path and exited:
            return _rec(outcome={"status": "ran"})
        return real_read(p)

    def launched(*_a: Any, **_k: Any) -> subprocess.CompletedProcess[str]:
        return subprocess.CompletedProcess([], 0, stdout="4242\n", stderr="")

    monkeypatch.setattr(runs, "read", read)
    monkeypatch.setattr(supervise.subprocess, "run", launched)

    def gone(_pid: int) -> bool:
        exited.append(True)
        return False

    monkeypatch.setattr(supervise, "_pid_exists", gone)
    supervise.start(
        vault, SLUG, EID, ["./run.sh"], commit=None, cap_usd=1.0, deadline_s=60.0, limits=broker.LabLimits(),
        env=env, command=[sys.executable, "-c", "pass"],
    )  # fmt: skip
    assert exited == [True]


def test_is_supervisor_needs_the_lock_file(vault: Path, env: dict[str, str]) -> None:
    assert not runs.lock_path(vault, SLUG, EID, env).exists()
    assert runs.is_supervisor(vault, SLUG, EID, _rec(), env) is False


def test_inputs_with_a_model_not_pinned_to_a_commit_are_refused(vault: Path, env: dict[str, str]) -> None:
    data = _inputs(vault, env).to_dict()
    with pytest.raises(LabError, match=r"inputs aren't usable \(ValueError\)"):
        supervise.Inputs.from_dict({**data, "models": [{"repo": "org/m", "revision": "main"}]})


def test_a_detached_start_tells_its_supervisor_the_runs_agent_runtime(
    vault: Path, env: dict[str, str], monkeypatch: pytest.MonkeyPatch
) -> None:
    """The supervisor's runner refuses metered calls by it, as an attached run's does."""
    handed: list[supervise.Inputs] = []

    def launched(argv: list[str], **_k: Any) -> subprocess.CompletedProcess[str]:
        handed.append(supervise.Inputs.from_dict(json.loads(Path(argv[-1]).read_text(encoding="utf-8"))))
        return subprocess.CompletedProcess([], 0, stdout="4242\n", stderr="")

    monkeypatch.setattr(supervise.subprocess, "run", launched)
    monkeypatch.setattr(supervise, "_pid_exists", lambda _pid: False)
    with pytest.raises(supervise.SupervisorNotStarted):
        supervise.start(
            vault, SLUG, EID, ["./run.sh"], commit=None, cap_usd=1.0, deadline_s=60.0, limits=broker.LabLimits(),
            env=env | {"SCOUT_AGENT_RUNTIME": "claude-code-local", "SOMETHING_ELSE": "x"},
            command=[sys.executable, "-c", "pass"],
        )  # fmt: skip
    assert handed[0].env["SCOUT_AGENT_RUNTIME"] == "claude-code-local" and "SOMETHING_ELSE" not in handed[0].env
