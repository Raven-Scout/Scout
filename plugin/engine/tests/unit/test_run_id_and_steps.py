"""The run id (scout/run_id.py) and the engine's run-events writer (scout/run_steps.py, scout/jsonl_log.py), #941.

Whatever starts a runner mints the run's id and hands it over with ``SCOUT_RUN_ID_FRESH=1``; rows the run's
processes write carry it as ``run_id``, and rows without one (older runners, processes outside a run) still read.
"""

from __future__ import annotations

import io
import json
import os
import subprocess
from pathlib import Path
from typing import Any

import pytest

from scout import jsonl_log, run_steps
from scout import run_id as run_ids
from scout.hooks import connector_log, session_tool_log
from scout.schedule import OnMissPolicy, Slot, SlotType
from scout.scripts import schedule_tick
from scout.triggers.actions import run_skill

RUN_ID = "01KCRUNIDFORTHETESTS00000A"


# ----- the id ---------------------------------------------------------------------------------------------


def test_minted_ids_are_valid_and_new() -> None:
    a, b = run_ids.mint(), run_ids.mint()
    assert run_ids.valid(a) and run_ids.valid(b) and a != b


@pytest.mark.parametrize(
    "value", ["", "short", "-starts-with-dash", "has space in it", 'quote"inside', "x" * 65, "ok/slash/no"]
)
def test_a_value_that_isnt_an_id_is_never_current(value: str) -> None:
    assert run_ids.current({run_ids.ENV: value}) is None
    assert run_ids.stamp({}, {run_ids.ENV: value}) == {}


def test_the_runners_own_ids_are_valid() -> None:
    assert run_ids.valid("20261212T080000Z-4242-1234567890")


def test_stamp_adds_the_id_and_keeps_one_already_there() -> None:
    env = {run_ids.ENV: RUN_ID}
    assert run_ids.stamp({"a": 1}, env) == {"a": 1, "run_id": RUN_ID}
    assert run_ids.stamp({"run_id": "01KCOTHERRUNIDFORTHETEST0"}, env) == {"run_id": "01KCOTHERRUNIDFORTHETEST0"}
    assert run_ids.stamp({"a": 1}, {}) == {"a": 1}


def test_for_spawn_always_mints_a_new_one() -> None:
    env = {run_ids.ENV: RUN_ID}  # a copy of a run's own environment
    new = run_ids.for_spawn(env)
    assert new != RUN_ID and env == {run_ids.ENV: new, run_ids.FRESH_ENV: "1"}


# ----- the spawners hand it over ---------------------------------------------------------------------------


class _Popen:
    calls: list[dict[str, Any]] = []

    def __init__(self, argv: list[str], **kw: Any) -> None:
        type(self).calls.append({"argv": argv, **kw})
        self.pid = 4242


def _slot() -> Slot:
    return Slot(
        key="morning-briefing",
        type=SlotType.BRIEFING,
        runner="run-scout.sh",
        fires_at_local="08:00",
        weekdays=("Mon",),
        missed_window_hours=4,
        on_miss=OnMissPolicy.SKIP,
        cooldown_minutes=60,
    )


def test_the_tick_hands_the_runner_its_id_and_records_the_spawn(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _Popen.calls = []
    monkeypatch.setattr(subprocess, "Popen", _Popen)
    monkeypatch.setenv(run_ids.ENV, "01KCTHETICKSOWNPARENTRUN0")  # the tick itself inside some run: not passed on

    pid = schedule_tick._spawn_runner(tmp_path, "morning-briefing", _slot(), run_id=RUN_ID)

    assert pid == 4242
    env = _Popen.calls[0]["env"]
    assert env[run_ids.ENV] == RUN_ID and env[run_ids.FRESH_ENV] == "1"
    (spawn,) = run_steps.pairs(run_steps.read(tmp_path))
    assert (spawn.name, spawn.run, spawn.status) == ("spawn", RUN_ID, "ok")
    assert spawn.start["mode"] == "morning-briefing" and isinstance(spawn.duration_ms, int)


def test_a_spawn_that_raises_ends_error_and_raises_on(tmp_path: Path) -> None:
    """The runner script is missing: Popen raises, the step ends ``error`` with the type, the error goes on."""
    with pytest.raises(FileNotFoundError):
        schedule_tick._spawn_runner(tmp_path, "morning-briefing", _slot(), run_id=RUN_ID)

    (spawn,) = run_steps.pairs(run_steps.read(tmp_path))
    assert spawn.status == "error"
    assert spawn.end is not None and spawn.end["error"] == "FileNotFoundError"


def test_a_spawn_with_no_id_given_mints_one(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    _Popen.calls = []
    monkeypatch.setattr(subprocess, "Popen", _Popen)
    schedule_tick._spawn_runner(tmp_path, "morning-briefing", _slot())
    assert run_ids.valid(_Popen.calls[0]["env"][run_ids.ENV])


def test_a_trigger_hands_its_run_an_id(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    seen: dict[str, str] = {}

    def spawn(cmd: list[str], env: dict[str, str]) -> int:
        seen.update(env)
        return 7

    monkeypatch.setattr(run_skill, "write_event_payload", lambda *a, **k: tmp_path / "payload.json")

    class _Action:
        params = {"skill": "respond", "runner": "run-respond.sh"}

    class _Trigger:
        id = "telegram-inbound"
        action = _Action()

    out = run_skill.run(_Trigger(), object(), vault=tmp_path, spawn=spawn)  # type: ignore[arg-type]

    assert out["run_id"] == seen[run_ids.ENV] and seen[run_ids.FRESH_ENV] == "1"


# ----- rows the run's processes write carry it ------------------------------------------------------------


def _vault(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    vault = tmp_path / "vault"
    (vault / ".scout-logs").mkdir(parents=True)
    monkeypatch.setenv("SCOUT_DATA_DIR", str(vault))
    monkeypatch.setenv("SCOUT_MODE", "morning-briefing")
    return vault


def _connector_rows(vault: Path) -> list[dict[str, Any]]:
    return [json.loads(line) for p in vault.glob(".scout-logs/connector-calls-*.jsonl") for line in p.open()]


@pytest.mark.parametrize("run_id", [RUN_ID, None])
def test_a_connector_call_row_carries_the_run_id(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, run_id: str | None
) -> None:
    vault = _vault(tmp_path, monkeypatch)
    if run_id:
        monkeypatch.setenv(run_ids.ENV, run_id)
    else:
        monkeypatch.delenv(run_ids.ENV, raising=False)
    payload = {"tool_name": "Bash", "tool_input": {"command": "ls"}, "tool_response": {}, "session_id": "s1"}

    connector_log.run(stdin=io.StringIO(json.dumps(payload)))

    (row,) = _connector_rows(vault)
    assert row.get("run_id") == run_id


def test_a_replayed_connector_call_row_carries_the_run_id(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    vault = _vault(tmp_path, monkeypatch)
    monkeypatch.setenv(run_ids.ENV, RUN_ID)
    record = session_tool_log.ToolCallRecord(
        tool_name="Bash", tool_input={"command": "ls"}, tool_response={}, tool_use_id="t1"
    )

    session_tool_log.write_records([record], mode="morning-briefing", session_id="s1", log_dir=vault / ".scout-logs")

    (row,) = _connector_rows(vault)
    assert row["run_id"] == RUN_ID


def test_a_session_tokens_row_carries_the_run_id(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    from scout.hooks import session_tokens as hook

    vault = _vault(tmp_path, monkeypatch)
    monkeypatch.setenv(run_ids.ENV, RUN_ID)
    payload = {"session_id": "s1", "transcript_path": str(tmp_path / "missing.jsonl"), "cwd": str(vault)}

    hook.run(stdin=io.StringIO(json.dumps(payload)))

    rows = [json.loads(line) for line in (vault / ".scout-logs" / "session-tokens.jsonl").open()]
    assert [r["run_id"] for r in rows] == [RUN_ID]


# ----- run-events.jsonl from the engine ---------------------------------------------------------------------


def test_step_pairs_a_start_with_its_end(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv(run_ids.ENV, RUN_ID)
    with run_steps.step(tmp_path, "work", mode="m"):
        pass

    start, end = run_steps.read(tmp_path)
    assert (start["event"], end["event"]) == ("start", "end")
    assert start["run_id"] == end["run_id"] == RUN_ID and start["pid"] == os.getpid()
    assert end["status"] == "ok" and end["duration_ms"] >= 0 and "error" not in end
    assert start["ts"].endswith("Z") and len(start["ts"]) == len("2026-12-12T08:00:00.000Z")


def test_a_step_that_raises_ends_error_and_the_exception_goes_on(tmp_path: Path) -> None:
    with pytest.raises(KeyError), run_steps.step(tmp_path, "work"):
        raise KeyError("x")

    (step,) = run_steps.pairs(run_steps.read(tmp_path))
    assert step.status == "error" and step.end is not None and step.end["error"] == "KeyError"


def test_a_step_whose_event_cant_be_written_still_runs(tmp_path: Path) -> None:
    (tmp_path / ".scout-logs").write_text("not a folder")
    ran = []
    with run_steps.step(tmp_path, "work"):
        ran.append(1)
    assert ran == [1] and list(run_steps.read(tmp_path)) == []


def test_a_folder_at_the_events_name_is_reported_once(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    from scout import error_log

    monkeypatch.setattr(run_steps, "_reported", False)
    (tmp_path / ".scout-logs" / "run-events.jsonl").mkdir(parents=True)
    (tmp_path / ".scout-logs" / "run-events.jsonl" / "kept").write_text("x")
    for name in ("one", "two"):
        with run_steps.step(tmp_path, name):
            pass
    rows = list(jsonl_log.read(error_log.errors_path(tmp_path)))
    assert [r["where"] for r in rows] == ["run_steps:append"]  # once, not once an event


def test_pairs_reads_rows_without_a_run_id_and_starts_without_an_end() -> None:
    rows = [
        {"event": "start", "step": "run", "pid": 1},  # an older runner, or a process outside a run
        {"event": "start", "step": "lock", "pid": 1},
        {"event": "end", "step": "lock", "pid": 1, "status": "ok", "duration_ms": 5},
        {"event": "start", "step": "session", "run_id": RUN_ID, "pid": 2},  # killed: never ended
        "not a row",
        {"event": "start", "step": 7, "pid": 1},  # a step that isn't a name
        {"event": "end", "step": "fetch", "pid": 1, "status": "ok"},  # an end whose start was rotated away
        {"event": "paused", "step": "run", "pid": 1},  # an event this reader doesn't know
    ]
    steps = run_steps.pairs(r for r in rows if isinstance(r, dict))
    assert [(s.run, s.name, s.status, s.duration_ms) for s in steps] == [
        ("pid:1", "run", None, None),
        ("pid:1", "lock", "ok", 5),
        (RUN_ID, "session", None, None),
    ]


# ----- the capped append-only log ------------------------------------------------------------------------


def test_a_row_after_a_torn_one_starts_its_own_line(tmp_path: Path) -> None:
    log = tmp_path / "x.jsonl"
    log.write_text('{"a": 1}\n{"torn": ')
    jsonl_log.append(log, {"b": 2}, max_bytes=1 << 20)
    assert log.read_text().splitlines()[-1] == '{"b":2}'
    assert list(jsonl_log.read(log)) == [{"a": 1}, {"b": 2}]


def test_the_log_rotates_once_at_its_cap(tmp_path: Path) -> None:
    log = tmp_path / "x.jsonl"
    for i in range(3):
        jsonl_log.append(log, {"i": i, "pad": "x" * 40}, max_bytes=100)
    assert [r["i"] for r in jsonl_log.read(log)] == [0, 1, 2]
    assert jsonl_log.rotated(log).name == "x.1.jsonl"
    for i in range(3, 8):
        jsonl_log.append(log, {"i": i, "pad": "x" * 40}, max_bytes=100)
    kept = [r["i"] for r in jsonl_log.read(log)]
    assert kept == sorted(kept) and kept[-1] == 7 and 0 not in kept
    assert log.stat().st_size + jsonl_log.rotated(log).stat().st_size < 400


def test_a_link_at_the_name_is_replaced_never_written_through(tmp_path: Path) -> None:
    target = tmp_path / "protected"
    target.write_text("keep\n")
    log = tmp_path / "x.jsonl"
    log.symlink_to(target)
    jsonl_log.append(log, {"a": 1}, max_bytes=1 << 20)
    assert target.read_text() == "keep\n" and not log.is_symlink()
    assert list(jsonl_log.read(log)) == [{"a": 1}]


def test_a_hard_link_at_the_name_is_replaced_never_written_through(tmp_path: Path) -> None:
    target = tmp_path / "protected"
    target.write_text("keep\n")
    log = tmp_path / "x.jsonl"
    os.link(target, log)
    jsonl_log.append(log, {"a": 1}, max_bytes=1 << 20)
    assert target.read_text() == "keep\n"
    assert list(jsonl_log.read(log)) == [{"a": 1}]


def test_a_fifo_at_the_name_does_not_hang_the_writer(tmp_path: Path) -> None:
    log = tmp_path / "x.jsonl"
    os.mkfifo(log)
    jsonl_log.append(log, {"a": 1}, max_bytes=1 << 20)  # replaced by a file, not opened and waited on
    assert list(jsonl_log.read(log)) == [{"a": 1}]
