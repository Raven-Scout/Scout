"""One row per session in session-tokens.jsonl, and a transcript read that resumes (#924).

The Stop hook fires after every turn of every Claude Code session. It used to append
the session's running total each time and re-read the whole transcript to get it. These
pin what it does now: the session's row is replaced (under a lock, by an atomic write),
a file full of old duplicates heals on the next Stop, and only the transcript's new
bytes are read, with a full read whenever the saved offset no longer fits the file.
"""

from __future__ import annotations

import errno
import fcntl
import io
import json
import math
import os
import subprocess
import sys
import time
from collections.abc import Callable
from concurrent.futures import ThreadPoolExecutor
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest

from scout import safe_write
from scout.hooks import session_tokens
from scout.scripts import budget_check, schedule_tick

FIXTURES = Path(__file__).resolve().parents[1] / "fixtures"
PINNING = FIXTURES / "usage-pinning"
MODEL = "claude-opus-5"
RESEARCH_PROMPT = "You are Scout running in RESEARCH mode — the knowledge expansion session."
ROW_KEYS = {
    "ts",
    "ts_et",
    "session_id",
    "scout_mode",
    "cwd",
    "primary_model",
    "input_tokens",
    "output_tokens",
    "cache_read_input_tokens",
    "cache_creation_input_tokens",
    "cost_usd",
    "num_turns",
    "duration_ms",
    "error",
}


@pytest.fixture(autouse=True)
def _hook_env(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> Path:
    """A runner-labelled session (so no reliance pass) writing to a tracker under tmp_path."""
    tracker = tmp_path / "logs" / "session-tokens.jsonl"
    monkeypatch.setenv("SCOUT_MODE", "manual")
    monkeypatch.setenv("SESSION_TOKENS_TRACKER", str(tracker))
    monkeypatch.setattr(session_tokens, "_POLL_ATTEMPTS", 1)
    monkeypatch.setattr(session_tokens, "_POLL_INTERVAL_S", 0.0)
    return tracker


@pytest.fixture
def tracker(_hook_env: Path) -> Path:
    return _hook_env


def _usage(n: int, *, output: int | None = None) -> dict:
    return {
        "input_tokens": 10 + n,
        "output_tokens": 100 * (n + 1) if output is None else output,
        "cache_read_input_tokens": 1000 + n,
        "cache_creation_input_tokens": 50,
    }


def _message(n: int, *, blocks: tuple[str, ...] = ("thinking", "text", "tool_use"), output: int | None = None) -> str:
    """The rows Claude Code writes for API message ``n``: one per content block, each repeating its usage."""
    rows = [
        json.dumps(
            {
                "type": "assistant",
                "message": {
                    "id": f"msg_{n:04d}",
                    "role": "assistant",
                    "model": MODEL,
                    "content": [{"type": block}],
                    "usage": _usage(n, output=output),
                },
            }
        )
        for block in blocks
    ]
    rows.append(json.dumps({"type": "user", "message": {"role": "user", "content": [{"type": "tool_result"}]}}))
    return "".join(row + "\n" for row in rows)


def _write(transcript: Path, messages: range) -> Path:
    transcript.write_text("".join(_message(n) for n in messages), encoding="utf-8")
    return transcript


def _append(transcript: Path, text: str) -> None:
    with transcript.open("a", encoding="utf-8") as f:
        f.write(text)


def _stop(transcript: Path | str, session_id: str = "sess-a", cwd: str = "/work"):
    body = {"session_id": session_id, "transcript_path": str(transcript), "cwd": cwd}
    return session_tokens.run(stdin=io.StringIO(json.dumps(body)))


def _rows(path: Path) -> list[dict]:
    return [json.loads(line) for line in path.read_text(encoding="utf-8").splitlines() if line.strip()]


def _totals(row: dict) -> dict:
    """A row without its clock fields."""
    return {k: v for k, v in row.items() if k not in ("ts", "ts_et")}


def _full_read(transcript: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> dict:
    """What one Stop writes for ``transcript`` when it has nothing saved: the whole file is read."""
    fresh = tmp_path / "full-read" / f"{time.monotonic_ns()}" / "session-tokens.jsonl"
    with monkeypatch.context() as m:
        m.setenv("SESSION_TOKENS_TRACKER", str(fresh))
        _stop(transcript)
    [row] = _rows(fresh)
    return _totals(row)


def _old_row(
    session_id: str,
    minute: int,
    *,
    mode: str = "manual",
    turns: int = 1,
    cost: float = 0.5,
    error: str | None = None,
) -> str:
    """A row as every engine so far has written it."""
    ts = datetime(2026, 11, 2, 9, 0, tzinfo=UTC) + timedelta(minutes=minute)
    row = {
        "ts": ts.isoformat(timespec="seconds").replace("+00:00", "Z"),
        "ts_et": ts.strftime("%Y-%m-%d %H:%M UTC"),
        "session_id": session_id,
        "scout_mode": mode,
        "cwd": "/work",
        "primary_model": MODEL,
        "input_tokens": 10 * turns,
        "output_tokens": 100 * turns,
        "cache_read_input_tokens": 0,
        "cache_creation_input_tokens": 0,
        "cost_usd": cost,
        "num_turns": turns,
        "duration_ms": 0,
        "error": error,
    }
    return json.dumps(row, separators=(",", ":")) + "\n"


def _old_zero_row(session_id: str, minute: int, *, mode: str = "manual", error: str = "transcript_not_found") -> str:
    """The row a Stop writes when it found nothing to count."""
    return _old_row(session_id, minute, mode=mode, turns=0, cost=0.0, error=error)


# -- the claim, on the file itself ---------------------------------------------


def test_every_stop_of_a_session_leaves_one_row(tracker: Path, tmp_path: Path) -> None:
    transcript = _write(tmp_path / "t.jsonl", range(2))
    _stop(transcript)
    for n in range(2, 6):
        _append(transcript, _message(n))
        _stop(transcript)

    [row] = _rows(tracker)
    assert set(row) == ROW_KEYS  # the shape the app's SessionTokenEntry decodes
    assert row["session_id"] == "sess-a"
    assert row["num_turns"] == 6
    assert row["output_tokens"] == sum(100 * (n + 1) for n in range(6))
    assert tracker.read_text(encoding="utf-8").endswith("}\n")  # compact rows, one per line


def test_the_event_carries_the_row_that_was_written(tracker: Path, tmp_path: Path) -> None:
    transcript = _write(tmp_path / "t.jsonl", range(1))
    _stop(transcript)
    _append(transcript, _message(1))
    event = _stop(transcript)
    assert event is not None and event.payload == _rows(tracker)[0]


def test_each_session_keeps_its_own_row(tracker: Path, tmp_path: Path) -> None:
    a = _write(tmp_path / "a.jsonl", range(2))
    b = _write(tmp_path / "b.jsonl", range(5))
    for _ in range(3):
        _stop(a, "sess-a")
        _stop(b, "sess-b")

    rows = {r["session_id"]: r for r in _rows(tracker)}
    assert len(_rows(tracker)) == 2
    assert rows["sess-a"]["num_turns"] == 2 and rows["sess-b"]["num_turns"] == 5


def test_a_session_under_two_modes_keeps_a_row_for_each(
    tracker: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The schedule reads the newest ``ts`` per mode from this file, so a mode's last row is never dropped."""
    transcript = _write(tmp_path / "t.jsonl", range(2))
    monkeypatch.setenv("SCOUT_MODE", "morning-briefing")
    _stop(transcript)
    monkeypatch.setenv("SCOUT_MODE", "manual")
    _stop(transcript)
    _stop(transcript)
    assert sorted(r["scout_mode"] for r in _rows(tracker)) == ["manual", "morning-briefing"]


def test_rows_without_a_session_id_are_all_kept(tracker: Path, tmp_path: Path) -> None:
    transcript = _write(tmp_path / "t.jsonl", range(1))
    _stop(transcript, session_id="")
    _stop(transcript, session_id="")
    assert len(_rows(tracker)) == 2


def test_a_stop_that_finds_no_usage_does_not_erase_the_sessions_row(tracker: Path, tmp_path: Path) -> None:
    transcript = _write(tmp_path / "t.jsonl", range(3))
    _stop(transcript)
    before = _rows(tracker)[0]

    _stop(tmp_path / "gone.jsonl")  # transcript_not_found: a row of zeros

    [after] = _rows(tracker)
    assert _totals(after) == _totals(before)
    assert after["num_turns"] == 3 and after["error"] is None


def test_a_session_with_no_usage_yet_still_gets_its_zero_row(tracker: Path, tmp_path: Path) -> None:
    _stop(tmp_path / "gone.jsonl")
    _stop(tmp_path / "gone.jsonl")
    [row] = _rows(tracker)
    assert row["error"] == "transcript_not_found" and row["num_turns"] == 0


# -- a file full of old rows heals ----------------------------------------------


def _bloated(sessions: int = 40, stops: int = 25) -> str:
    """``sessions`` sessions that each stopped ``stops`` times under the old hook, interleaved."""
    lines = []
    for stop in range(stops):
        for s in range(sessions):
            mode = "morning-briefing" if s % 7 == 0 else "research" if s % 7 == 1 else "manual"
            minute = stop * sessions + s
            lines.append(_old_row(f"old-{s:03d}", minute, mode=mode, turns=stop + 1, cost=0.1 * (stop + 1)))
    return "".join(lines)


def test_a_bloated_file_heals_on_the_next_stop(tracker: Path, tmp_path: Path) -> None:
    tracker.parent.mkdir(parents=True)
    tracker.write_text(_bloated(), encoding="utf-8")
    assert len(_rows(tracker)) == 1000

    _stop(_write(tmp_path / "t.jsonl", range(2)))

    rows = _rows(tracker)
    assert len(rows) == 41  # 40 old sessions and this one
    old = [r for r in rows if r["session_id"].startswith("old-")]
    assert {r["session_id"] for r in old} == {f"old-{s:03d}" for s in range(40)}
    assert all(r["num_turns"] == 25 for r in old)  # each session's last row won
    assert all(r["cost_usd"] == pytest.approx(2.5) for r in old)


def test_healing_keeps_what_it_cannot_judge(tracker: Path, tmp_path: Path) -> None:
    """A line that is not a row, or a row with no session, is left as it is."""
    tracker.parent.mkdir(parents=True)
    no_session = json.dumps({"ts": "2026-11-02T09:00:00Z", "scout_mode": "manual", "cost_usd": 1})
    not_rows = '[1, 2]\n"a string"\n[1, 2]\n'
    tracker.write_text(
        _old_row("old-1", 0)
        + "{torn line\n"
        + no_session
        + "\n"
        + not_rows
        + no_session
        + "\n"
        + _old_row("old-1", 5, turns=4),
        encoding="utf-8",
    )
    _stop(_write(tmp_path / "t.jsonl", range(1)))

    lines = tracker.read_text(encoding="utf-8").splitlines()
    assert lines.count("{torn line") == 1
    assert lines.count(no_session) == 2
    assert lines.count("[1, 2]") == 2 and lines.count('"a string"') == 1
    assert [r["num_turns"] for r in _rows_tolerant(lines) if r.get("session_id") == "old-1"] == [4]


def _rows_tolerant(lines: list[str]) -> list[dict]:
    out = []
    for line in lines:
        try:
            row = json.loads(line)
        except json.JSONDecodeError:
            continue
        if isinstance(row, dict):
            out.append(row)
    return out


def test_a_last_line_without_a_newline_is_not_glued_to_the_next_row(tracker: Path, tmp_path: Path) -> None:
    tracker.parent.mkdir(parents=True)
    tracker.write_text(_old_row("old-1", 0).rstrip("\n"), encoding="utf-8")
    _stop(_write(tmp_path / "t.jsonl", range(1)))
    assert [r["session_id"] for r in _rows(tracker)] == ["old-1", "sess-a"]


def test_a_summing_reader_no_longer_counts_a_session_once_per_stop(tracker: Path, tmp_path: Path) -> None:
    """The app's TokenTotals adds up every row in a range. After healing that is each session's total, once."""
    tracker.parent.mkdir(parents=True)
    tracker.write_text(_bloated(sessions=4, stops=10), encoding="utf-8")
    naive_before = sum(r["cost_usd"] for r in _rows(tracker))
    assert naive_before == pytest.approx(4 * sum(0.1 * (s + 1) for s in range(10)))  # 22.0: ten times over

    _stop(tmp_path / "gone.jsonl")

    assert sum(r["cost_usd"] for r in _rows(tracker)) == pytest.approx(4 * 1.0)


# -- the schedule's last-fire index (scout.scripts.schedule_tick) ----------------


def test_the_schedules_last_fire_index_reads_the_same_before_and_after(
    tracker: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """schedule_tick takes the newest ``ts`` per ``scout_mode`` from this file. Healing must not move one."""
    logs = tracker.parent
    logs.mkdir(parents=True)
    usage_tracker = logs / "usage-tracker.jsonl"
    usage_tracker.write_text(
        json.dumps({"ts": "2026-11-02T08:00:00Z", "type": "morning-briefing", "scout_mode": "morning-briefing"}) + "\n",
        encoding="utf-8",
    )
    monkeypatch.setenv("SCOUT_MODE", "research")
    monkeypatch.setattr(session_tokens, "_utc_ts", lambda: "2026-11-05T12:00:00Z")
    transcript = _write(tmp_path / "t.jsonl", range(2))

    # What the old hook left: the bloated file plus one more appended row for this Stop.
    tracker.write_text(_bloated(), encoding="utf-8")
    session_tokens._append_row({**json.loads(_old_row("sess-a", 0, mode="research")), "ts": "2026-11-05T12:00:00Z"})
    appended = schedule_tick._read_last_fire_index(usage_tracker)
    assert len(_rows(tracker)) == 1001

    tracker.write_text(_bloated(), encoding="utf-8")
    before = schedule_tick._read_last_fire_index(usage_tracker)
    _stop(transcript)
    healed = schedule_tick._read_last_fire_index(usage_tracker)

    assert len(_rows(tracker)) == 41
    assert healed == appended
    assert set(healed) == {"morning-briefing", "research", "manual"}
    assert {k: v for k, v in healed.items() if k != "research"} == {k: v for k, v in before.items() if k != "research"}
    assert healed["research"] == datetime(2026, 11, 5, 12, 0, tzinfo=UTC)


def test_a_stop_with_nothing_to_report_still_moves_the_modes_last_fire(
    tracker: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The kept row takes the zero row's clock, so the newest ``ts`` per mode is what an append gave."""
    transcript = _write(tmp_path / "t.jsonl", range(2))
    monkeypatch.setattr(session_tokens, "_utc_ts", lambda: "2026-11-05T12:00:00Z")
    _stop(transcript)
    monkeypatch.setattr(session_tokens, "_utc_ts", lambda: "2026-11-05T13:30:00Z")
    _stop(tmp_path / "gone.jsonl")

    [row] = _rows(tracker)
    assert row["ts"] == "2026-11-05T13:30:00Z" and row["num_turns"] == 2
    index = schedule_tick._read_last_fire_index(tracker.parent / "usage-tracker.jsonl")
    assert index == {"manual": datetime(2026, 11, 5, 13, 30, tzinfo=UTC)}


# -- many sessions stopping at once ---------------------------------------------


def test_sessions_stopping_at_the_same_moment_each_keep_one_row(tracker: Path, tmp_path: Path) -> None:
    """Each thread opens the lock file itself, so they contend for the flock as separate processes do."""
    sessions = 12
    transcripts = [_write(tmp_path / f"t{i}.jsonl", range(i + 1)) for i in range(sessions)]

    def stops(i: int) -> None:
        for extra in range(4):
            _stop(transcripts[i], f"sess-{i:02d}")
            _append(transcripts[i], _message(100 + extra))
        _stop(transcripts[i], f"sess-{i:02d}")

    with ThreadPoolExecutor(max_workers=sessions) as pool:
        list(pool.map(stops, range(sessions)))

    rows = _rows(tracker)
    assert sorted(r["session_id"] for r in rows) == [f"sess-{i:02d}" for i in range(sessions)]
    assert {r["session_id"]: r["num_turns"] for r in rows} == {f"sess-{i:02d}": i + 5 for i in range(sessions)}
    assert not [p.name for p in tracker.parent.iterdir() if p.name.endswith(".tmp")]


def test_hook_processes_stopping_at_the_same_moment_each_keep_one_row(tracker: Path, tmp_path: Path) -> None:
    transcripts = [_write(tmp_path / f"t{i}.jsonl", range(i + 1)) for i in range(5)]
    tracker.parent.mkdir(parents=True)
    tracker.write_text(_bloated(sessions=10, stops=20), encoding="utf-8")
    procs = []
    for _round in range(2):
        for i, transcript in enumerate(transcripts):
            body = json.dumps({"session_id": f"sess-{i}", "transcript_path": str(transcript), "cwd": "/work"})
            p = subprocess.Popen(
                [sys.executable, "-m", "scout.cli", "hook", "session-tokens"],
                stdin=subprocess.PIPE,
                stdout=subprocess.DEVNULL,
                stderr=subprocess.PIPE,
                text=True,
                env={**os.environ, "SCOUT_MODE": "manual", "SESSION_TOKENS_TRACKER": str(tracker)},
            )
            assert p.stdin is not None
            p.stdin.write(body)
            p.stdin.close()
            procs.append(p)
    for p in procs:
        assert p.wait(timeout=60) == 0, p.stderr.read() if p.stderr else ""

    rows = _rows(tracker)
    mine = {r["session_id"]: r["num_turns"] for r in rows if r["session_id"].startswith("sess-")}
    assert mine == {f"sess-{i}": i + 1 for i in range(5)}
    assert len(rows) == 15  # ten healed sessions and these five, one row each


def test_a_writer_that_takes_no_lock_is_not_overwritten(
    tracker: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """An older engine appends without the lock. A row it adds while this Stop rewrites is kept."""
    tracker.parent.mkdir(parents=True)
    tracker.write_text(_old_row("old-1", 0) + _old_row("old-1", 1, turns=2), encoding="utf-8")
    real = session_tokens._merged_rows
    calls = []

    def racing(data: bytes, record: dict, cap: int | None = None) -> tuple[bytes, dict]:
        if not calls:
            with tracker.open("a", encoding="utf-8") as f:  # lands after the snapshot, before the rename
                f.write(_old_row("old-2", 3, turns=9))
        calls.append(len(data))
        return real(data, record, cap)

    monkeypatch.setattr(session_tokens, "_merged_rows", racing)
    _stop(_write(tmp_path / "t.jsonl", range(1)))

    assert len(calls) == 2  # the first build was thrown away
    assert {r["session_id"]: r["num_turns"] for r in _rows(tracker)} == {"old-1": 2, "old-2": 9, "sess-a": 1}


def test_a_file_cut_short_while_it_is_read_is_read_again(
    tracker: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Something else empties the file between the size check and the read: that half-read is never written."""
    tracker.parent.mkdir(parents=True)
    tracker.write_text(_old_row("old-1", 0) + _old_row("old-2", 1), encoding="utf-8")
    real = session_tokens.os.pread
    reads = []

    def cut_short(fd: int, length: int, offset: int) -> bytes:
        if not reads:
            tracker.write_text(_old_row("new-1", 2), encoding="utf-8")  # in place, and shorter
            reads.append(length)
            return b""
        reads.append(length)
        return real(fd, length, offset)

    monkeypatch.setattr(session_tokens.os, "pread", cut_short)
    _stop(_write(tmp_path / "t.jsonl", range(1)))

    assert len(reads) == 2
    assert [r["session_id"] for r in _rows(tracker)] == ["new-1", "sess-a"]


def test_a_file_that_never_stops_growing_gets_an_append(
    tracker: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    tracker.parent.mkdir(parents=True)
    tracker.write_text(_old_row("old-1", 0) + _old_row("old-1", 1, turns=2), encoding="utf-8")
    real = session_tokens._merged_rows
    count = iter(range(100))

    def always_racing(data: bytes, record: dict, cap: int | None = None) -> tuple[bytes, dict]:
        with tracker.open("a", encoding="utf-8") as f:
            f.write(_old_row(f"busy-{next(count)}", 3))
        return real(data, record, cap)

    monkeypatch.setattr(session_tokens, "_merged_rows", always_racing)
    _stop(_write(tmp_path / "t.jsonl", range(1)))

    rows = _rows(tracker)
    assert [r["session_id"] for r in rows][:2] == ["old-1", "old-1"]  # nothing was rewritten
    assert rows[-1]["session_id"] == "sess-a"
    assert len(rows) == 2 + session_tokens._REWRITE_TRIES + 1


@pytest.mark.parametrize("error", ["transcript_not_found", "no_usage_turns"])
def test_a_zero_row_already_in_the_file_does_not_erase_the_sessions_totals(
    tracker: Path, tmp_path: Path, error: str
) -> None:
    """An older engine, or a Stop that could not get the lock, appends a zero row after the real one."""
    tracker.parent.mkdir(parents=True)
    tracker.write_text(
        _old_row("old-1", 0, turns=3, cost=1.5)
        + _old_row("old-1", 1, turns=5, cost=2.5)
        + _old_zero_row("old-1", 7, error=error)
        + _old_row("old-2", 2, turns=4)
        + _old_zero_row("old-2", 3)
        + _old_row("old-2", 4, turns=6)  # usage after a zero row: the later row wins, as always
        + _old_zero_row("old-3", 5)
        + _old_zero_row("old-3", 6, error="no_usage_turns"),  # nothing to keep: the last zero row stays
        encoding="utf-8",
    )
    _stop(_write(tmp_path / "t.jsonl", range(1)))

    rows = {r["session_id"]: r for r in _rows(tracker)}
    assert len(_rows(tracker)) == 4
    kept = rows["old-1"]
    assert (kept["num_turns"], kept["cost_usd"], kept["output_tokens"], kept["error"]) == (5, 2.5, 500, None)
    assert kept["ts"] == json.loads(_old_zero_row("old-1", 7))["ts"]  # the clock of the last Stop, as an append gave
    assert kept["ts_et"] == json.loads(_old_zero_row("old-1", 7))["ts_et"]
    assert rows["old-2"]["num_turns"] == 6
    assert (rows["old-3"]["num_turns"], rows["old-3"]["error"]) == (0, "no_usage_turns")


def test_a_zero_row_appended_while_the_lock_was_held_does_not_erase_the_sessions_totals(
    tracker: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    transcript = _write(tmp_path / "t.jsonl", range(5))
    _stop(transcript)
    monkeypatch.setattr(session_tokens, "_LOCK_WAIT_S", 0.05)
    with safe_write.open_lock(session_tokens._lock_path(tracker)) as held:
        fcntl.flock(held.fileno(), fcntl.LOCK_EX)
        _stop(tmp_path / "gone.jsonl")  # the same session, its transcript missing: a zero row, appended
        assert [(r["num_turns"], r["error"]) for r in _rows(tracker)] == [(5, None), (0, "transcript_not_found")]

    _stop(_write(tmp_path / "other.jsonl", range(1)), "sess-b")  # another session's Stop tidies
    rows = {r["session_id"]: r for r in _rows(tracker)}
    assert len(_rows(tracker)) == 2
    assert (rows["sess-a"]["num_turns"], rows["sess-a"]["error"]) == (5, None)
    assert rows["sess-a"]["output_tokens"] == sum(100 * (n + 1) for n in range(5))


@pytest.mark.parametrize(
    "line",
    ["[" * 100_000, '{"a":' * 100_000, '{"session_id": ' + "[" * 100_000],
    ids=["arrays", "objects", "inside-a-row"],
)
def test_a_line_too_deep_to_parse_does_not_stop_rows_being_written(tracker: Path, tmp_path: Path, line: str) -> None:
    """``json.loads`` raises RecursionError on it, which is not a ValueError. Any run can write this folder."""
    tracker.parent.mkdir(parents=True)
    tracker.write_text(_old_row("old-1", 0) + line + "\n" + _old_row("old-1", 1, turns=2), encoding="utf-8")
    transcript = _write(tmp_path / "t.jsonl", range(1))
    _stop(transcript)
    _append(transcript, _message(1))
    _stop(transcript)

    lines = tracker.read_text(encoding="utf-8").splitlines()
    assert lines.count(line) == 1  # kept as it is, like any line that is not a row
    assert {r["session_id"]: r["num_turns"] for r in _rows_tolerant([ln for ln in lines if ln != line])} == {
        "old-1": 2,
        "sess-a": 2,
    }
    assert len(lines) == 3


@pytest.mark.parametrize("failure", [RuntimeError("boom"), RecursionError("deep"), MemoryError(), KeyError("k")])
def test_a_rewrite_that_fails_in_any_way_still_appends_the_row(
    tracker: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, failure: Exception
) -> None:
    tracker.parent.mkdir(parents=True)
    tracker.write_text(_old_row("old-1", 0) + _old_row("old-1", 1, turns=2), encoding="utf-8")

    def broken(data: bytes, record: dict) -> tuple[bytes, dict]:
        raise failure

    monkeypatch.setattr(session_tokens, "_merged_rows", broken)
    event = _stop(_write(tmp_path / "t.jsonl", range(1)))

    assert event is not None
    assert [r["session_id"] for r in _rows(tracker)] == ["old-1", "old-1", "sess-a"]


def _after_the_last_check(kwargs: dict, action: Callable[[], object]) -> dict:
    """``kwargs`` for ``atomic_write_bytes`` with ``action`` run once the rewrite's last size check has passed."""
    check = kwargs["before_rename"]

    def checked_then_act() -> bool:
        ok = check()
        if ok:
            action()
        return ok

    return {**kwargs, "before_rename": checked_then_act}


def test_a_row_appended_between_the_size_check_and_the_rename_is_carried_over(
    tracker: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A writer with no lock appends to the old file in the last window before it is replaced."""
    tracker.parent.mkdir(parents=True)
    tracker.write_text(_old_row("old-1", 0) + _old_row("old-1", 1, turns=2), encoding="utf-8")
    real = safe_write.atomic_write_bytes
    late = [_old_row("late-1", 3, turns=9), _old_row("late-2", 4, turns=7).rstrip("\n")]  # the last has no newline

    def append_late() -> None:
        with tracker.open("a", encoding="utf-8") as f:  # after the size was checked for the last time
            f.write("".join(late))
        late.clear()

    def racing(path, data, **kwargs):  # noqa: ANN001, ANN003, ANN202
        if Path(path) == tracker and late:
            kwargs = _after_the_last_check(kwargs, append_late)
        return real(path, data, **kwargs)

    monkeypatch.setattr(safe_write, "atomic_write_bytes", racing)
    _stop(_write(tmp_path / "t.jsonl", range(1)))

    assert not late
    assert {r["session_id"]: r["num_turns"] for r in _rows(tracker)} == {
        "old-1": 2,
        "sess-a": 1,
        "late-1": 9,
        "late-2": 7,
    }
    assert tracker.read_bytes().endswith(b"}\n")  # so the next append starts its own line
    _stop(tmp_path / "t.jsonl")
    assert len(_rows(tracker)) == 4


def test_a_half_row_in_the_file_is_waited_for_and_finished_in_place(
    tracker: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A writer with no lock has put down half a row when the Stop reads: it finishes the row in the live file."""
    tracker.parent.mkdir(parents=True)
    tracker.write_text(_old_row("old-1", 0), encoding="utf-8")
    row = _old_row("late-1", 3, turns=9).encode("utf-8")
    writer = os.open(tracker, os.O_WRONLY | os.O_APPEND)
    os.write(writer, row[:60])
    real_sleep = time.sleep
    rest = [row[60:]]

    def finishing(seconds: float) -> None:
        if rest:
            os.write(writer, rest.pop())  # the writer finishes its row while the Stop waits for it
        real_sleep(seconds)

    monkeypatch.setattr(session_tokens.time, "sleep", finishing)
    try:
        _stop(_write(tmp_path / "t.jsonl", range(1)))
        if rest:
            os.write(writer, rest.pop())  # a Stop that did not wait: the rest goes to the file it replaced
    finally:
        os.close(writer)

    lines = tracker.read_text(encoding="utf-8").splitlines()
    assert {r["session_id"]: r["num_turns"] for r in _rows_tolerant(lines)} == {"old-1": 1, "late-1": 9, "sess-a": 1}
    assert len(lines) == 3  # and no half row beside them


def test_a_half_row_nobody_finishes_is_kept_as_it_is_after_a_short_wait(
    tracker: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    tracker.parent.mkdir(parents=True)
    half = _old_row("late-1", 3, turns=9)[:60]
    tracker.write_text(_old_row("old-1", 0) + half, encoding="utf-8")
    monkeypatch.setattr(session_tokens, "_LATE_WAIT_S", 0.05)
    # The wait for the writer is short and has an end. Counted, not timed: every sleep, whatever it is for, is
    # recorded with what it asked for. Each lasts at least that long, so a wait that keeps to _LATE_WAIT_S sleeps at
    # most 0.05 / 0.01 + 1 times and asks for no more than about 0.05 s in all, on any machine (a busy one sleeps
    # fewer times, never more).
    polls: list[float] = []
    real_sleep = time.sleep

    def sleep(s: float) -> None:
        polls.append(s)
        real_sleep(s)

    monkeypatch.setattr(session_tokens.time, "sleep", sleep)
    _stop(_write(tmp_path / "t.jsonl", range(1)))
    monkeypatch.setattr(session_tokens.time, "sleep", real_sleep)

    assert len(polls) <= math.ceil(0.05 / session_tokens._LOCK_POLL_S) + 1, polls
    assert sum(polls) <= 0.05 + 2 * session_tokens._LOCK_POLL_S, polls
    lines = tracker.read_text(encoding="utf-8").splitlines()
    assert lines.count(half) == 1 and tracker.read_bytes().endswith(b"\n")
    assert [r["session_id"] for r in _rows_tolerant(lines)] == ["old-1", "sess-a"]


def test_a_row_started_in_the_new_file_is_never_glued_to_a_late_half_row(
    tracker: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A writer that writes each row in two parts, with no lock, around the moment the file is replaced.

    Row A starts in the old file just after the rename, and its writer finishes it there. Its next row, B, is
    opened by path, so it goes to the new file, also in two parts. Nothing the Stop carries over may land in
    the middle of B.
    """
    tracker.parent.mkdir(parents=True)
    tracker.write_text(_old_row("old-1", 0), encoding="utf-8")
    row_a, row_b = _old_row("row-a", 3, turns=7).encode(), _old_row("row-b", 4, turns=8).encode()
    old = os.open(tracker, os.O_WRONLY | os.O_APPEND)
    real_write, real_sleep = safe_write.atomic_write_bytes, time.sleep
    new: list[int] = []
    steps: list[list[tuple[str, bytes]]] = []

    def writer_step() -> None:
        for where, data in steps.pop(0):
            if where == "open-new":
                new.append(os.open(tracker, os.O_WRONLY | os.O_APPEND))
            else:
                os.write(old if where == "old" else new[0], data)

    def racing(path, data, **kwargs):  # noqa: ANN001, ANN003, ANN202
        first = Path(path) == tracker and not new and not steps
        real_write(path, data, **kwargs)
        if first:
            os.write(old, row_a[:50])  # A's first part, in the file just replaced
            steps.extend(
                [
                    [("old", row_a[50:]), ("open-new", b""), ("new", row_b[:50])],
                    [("new", row_b[50:])],
                ]
            )

    def sleeping(seconds: float) -> None:  # the writer moves on while the Stop waits
        if steps:
            writer_step()
        real_sleep(seconds)

    monkeypatch.setattr(safe_write, "atomic_write_bytes", racing)
    monkeypatch.setattr(session_tokens.time, "sleep", sleeping)
    try:
        _stop(_write(tmp_path / "t.jsonl", range(1)))
        while steps:  # and goes on after the Stop is done
            writer_step()
    finally:
        os.close(old)
        for fd in new:
            os.close(fd)

    lines = tracker.read_bytes().decode("utf-8").splitlines()
    assert all(line.count('"session_id"') <= 1 for line in lines), f"rows glued together: {lines}"
    rows = _rows_tolerant(lines)
    assert {r["session_id"]: r["num_turns"] for r in rows if r["session_id"] != "row-a"} == {
        "old-1": 1,
        "sess-a": 1,
        "row-b": 8,
    }
    # A, cut off by the rename, is lost unless the Stop waited for it: kept whole or as its first part alone
    assert [ln for ln in lines if not _rows_tolerant([ln])] in ([], [row_a[:50].decode()])
    assert tracker.read_bytes().endswith(b"}\n")


def test_late_rows_carried_over_are_not_glued_to_a_row_started_in_the_new_file(
    tracker: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """In the moment between the rename and the carry-over, another writer opens the new file and is halfway
    through a row: the late rows go after it on lines of their own."""
    tracker.parent.mkdir(parents=True)
    tracker.write_text(_old_row("old-1", 0), encoding="utf-8")
    late, row_b = _old_row("late-1", 3, turns=9).encode(), _old_row("row-b", 4, turns=8).encode()
    old = os.open(tracker, os.O_WRONLY | os.O_APPEND)
    real = safe_write.atomic_write_bytes
    new: list[int] = []

    def racing(path, data, **kwargs):  # noqa: ANN001, ANN003, ANN202
        real(path, data, **kwargs)
        if Path(path) == tracker and not new:
            os.write(old, late)  # a whole row, in the file just replaced
            new.append(os.open(tracker, os.O_WRONLY | os.O_APPEND))
            os.write(new[0], row_b[:50])  # and another writer's half row, in the new one

    monkeypatch.setattr(safe_write, "atomic_write_bytes", racing)
    try:
        _stop(_write(tmp_path / "t.jsonl", range(1)))
        os.write(new[0], row_b[50:])
    finally:
        os.close(old)
        for fd in new:
            os.close(fd)

    lines = tracker.read_text(encoding="utf-8").splitlines()
    assert all(line.count('"session_id"') <= 1 for line in lines), f"rows glued together: {lines}"
    assert {r["session_id"]: r["num_turns"] for r in _rows_tolerant(lines)} == {"old-1": 1, "sess-a": 1, "late-1": 9}


def test_the_append_after_a_file_that_keeps_growing_starts_its_own_line(
    tracker: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    tracker.parent.mkdir(parents=True)
    tracker.write_text(_old_row("old-1", 0), encoding="utf-8")
    real = session_tokens._merged_rows
    count = iter(range(100))

    def always_racing(data: bytes, record: dict) -> tuple[bytes, dict]:
        with tracker.open("a", encoding="utf-8") as f:
            f.write(_old_row(f"busy-{next(count)}", 3)[:40])  # and never finishes it
        return real(data, record)

    monkeypatch.setattr(session_tokens, "_merged_rows", always_racing)
    monkeypatch.setattr(session_tokens, "_LATE_WAIT_S", 0.02)
    _stop(_write(tmp_path / "t.jsonl", range(1)))

    last = tracker.read_text(encoding="utf-8").splitlines()[-1]
    assert json.loads(last)["session_id"] == "sess-a"


@pytest.mark.parametrize("failing", ["fstat", "pread"])
def test_a_failure_after_the_rename_does_not_write_the_row_twice(
    tracker: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, failing: str
) -> None:
    """The row is in place once the file is replaced: looking for late rows must not send it to the append."""
    tracker.parent.mkdir(parents=True)
    tracker.write_text(_old_row("old-1", 0) + _old_row("old-1", 1, turns=2), encoding="utf-8")
    old_inode = tracker.stat().st_ino
    real_write, real_fstat, real_pread = safe_write.atomic_write_bytes, os.fstat, os.pread
    renamed: list[bool | None] = []

    def append_late() -> None:
        with tracker.open("a", encoding="utf-8") as f:  # a late row, so there is something to read
            f.write(_old_row("late-1", 3, turns=9))

    def racing(path, data, **kwargs):  # noqa: ANN001, ANN003, ANN202
        if Path(path) == tracker and not renamed:
            done = real_write(path, data, **_after_the_last_check(kwargs, append_late))
            renamed.append(done)
            return done
        return real_write(path, data, **kwargs)

    def fstat(fd: int) -> os.stat_result:
        found = real_fstat(fd)
        if renamed and failing == "fstat" and found.st_ino == old_inode:
            raise OSError(errno.EIO, "Input/output error")
        return found

    def pread(fd: int, length: int, offset: int) -> bytes:
        if renamed and failing == "pread" and real_fstat(fd).st_ino == old_inode:
            raise OSError(errno.EIO, "Input/output error")
        return real_pread(fd, length, offset)

    monkeypatch.setattr(safe_write, "atomic_write_bytes", racing)
    monkeypatch.setattr(session_tokens.os, "fstat", fstat)
    monkeypatch.setattr(session_tokens.os, "pread", pread)
    event = _stop(_write(tmp_path / "t.jsonl", range(1)))
    monkeypatch.undo()

    assert event is not None and renamed == [True]
    assert [r["session_id"] for r in _rows(tracker)] == ["old-1", "sess-a"]  # once; the late row could not be read


def test_a_linked_offsets_folder_is_neither_swept_nor_written(tracker: Path, tmp_path: Path, parsed: list[int]) -> None:
    """Any run can write `.scout-logs`, so it can plant a link where the offsets folder goes."""
    elsewhere = tmp_path / "elsewhere"
    elsewhere.mkdir()
    theirs = [elsewhere / "someone.offset.json", elsewhere / ".notes.md.0123456789ab.tmp"]
    long_ago = time.time() - session_tokens._STATE_KEEP_S - 60
    for path in theirs:
        path.write_text("not this hook's", encoding="utf-8")
        os.utime(path, (long_ago, long_ago))
    tracker.parent.mkdir(parents=True)
    session_tokens._state_dir(tracker).symlink_to(elsewhere, target_is_directory=True)

    transcript = _write(tmp_path / "t.jsonl", range(3))
    _stop(transcript)
    _append(transcript, _message(3))
    _stop(transcript)

    assert sorted(p.name for p in elsewhere.iterdir()) == sorted(p.name for p in theirs)  # nothing removed or added
    assert parsed == [12, 16]  # a full read each time
    assert _rows(tracker)[0]["num_turns"] == 4


def test_the_sweep_does_not_follow_a_link_swapped_in_for_the_offsets_folder(tracker: Path, tmp_path: Path) -> None:
    """The check before a Stop and the sweep are two steps: the sweep itself must refuse the link."""
    _stop(_write(tmp_path / "t.jsonl", range(1)))
    state_dir = session_tokens._state_dir(tracker)
    elsewhere = tmp_path / "elsewhere"
    elsewhere.mkdir()
    theirs = elsewhere / "someone.offset.json"
    theirs.write_text("not this hook's", encoding="utf-8")
    long_ago = time.time() - session_tokens._STATE_KEEP_S - 60
    os.utime(theirs, (long_ago, long_ago))
    os.utime(state_dir / session_tokens._SWEEP_STAMP, (long_ago, long_ago))  # a sweep is due
    state_dir.rename(tmp_path / "moved-away")
    state_dir.symlink_to(elsewhere, target_is_directory=True)

    session_tokens._sweep(tracker)

    assert theirs.exists()
    assert [p.name for p in elsewhere.iterdir()] == [theirs.name]


def test_an_offsets_folder_that_cannot_be_examined_is_not_used(
    tracker: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, parsed: list[int]
) -> None:
    state_dir = session_tokens._state_dir(tracker)
    real = os.lstat

    def lstat(path, *args, **kwargs):  # noqa: ANN001, ANN002, ANN003, ANN202
        if Path(path) == state_dir:
            raise PermissionError(errno.EACCES, "Permission denied")
        return real(path, *args, **kwargs)

    monkeypatch.setattr(session_tokens.os, "lstat", lstat)
    transcript = _write(tmp_path / "t.jsonl", range(3))
    _stop(transcript)
    _append(transcript, _message(3))
    _stop(transcript)
    monkeypatch.undo()

    assert parsed == [12, 16]  # a full read each time
    assert not state_dir.exists() and _rows(tracker)[0]["num_turns"] == 4


def test_a_sweep_stamp_that_cannot_be_read_means_no_sweep(
    tracker: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _stop(_write(tmp_path / "t.jsonl", range(1)))
    state_dir = session_tokens._state_dir(tracker)
    stamp = state_dir / session_tokens._SWEEP_STAMP
    old = state_dir / "sess-old.offset.json"
    old.write_text("{}", encoding="utf-8")
    long_ago = time.time() - session_tokens._STATE_KEEP_S - 60
    for path in (old, stamp):
        os.utime(path, (long_ago, long_ago))
    real = os.stat

    def stat(path, *args, **kwargs):  # noqa: ANN001, ANN002, ANN003, ANN202
        if not isinstance(path, int) and Path(path).name == stamp.name:
            raise PermissionError(errno.EACCES, "Permission denied")
        return real(path, *args, **kwargs)

    monkeypatch.setattr(session_tokens.os, "stat", stat)
    session_tokens._sweep(tracker)
    monkeypatch.undo()

    assert old.exists()
    session_tokens._sweep(tracker)  # and once the stamp can be read, the sweep that was due runs
    assert not old.exists()


def test_the_sweep_still_cleans_beside_a_tracker_whose_folder_is_a_link(tmp_path: Path) -> None:
    """Every write of the tracker follows its folder, so its temp files are found there too."""
    real = tmp_path / "real-logs"
    real.mkdir()
    (tmp_path / "vault").mkdir()
    (tmp_path / "vault" / ".scout-logs").symlink_to(real, target_is_directory=True)
    tracker = tmp_path / "vault" / ".scout-logs" / "session-tokens.jsonl"
    (real / "session-tokens.offsets").mkdir()
    dead = real / f".{tracker.name}.0123456789ab.tmp"
    dead.write_text("half", encoding="utf-8")
    os.utime(dead, (1_000_000, 1_000_000))

    session_tokens._sweep(tracker)

    assert not dead.exists()


def test_a_sweep_with_no_offsets_folder_makes_nothing(tracker: Path) -> None:
    tracker.parent.mkdir(parents=True)

    session_tokens._sweep(tracker)

    assert list(tracker.parent.iterdir()) == []


def test_no_offset_file_is_written_through_a_link_swapped_in_after_the_check(
    tracker: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, parsed: list[int]
) -> None:
    """The Stop checks the offsets folder, then polls the transcript for up to seconds: a link can arrive between."""
    elsewhere = tmp_path / "elsewhere"
    elsewhere.mkdir()
    tracker.parent.mkdir(parents=True)
    session_tokens._state_dir(tracker).symlink_to(elsewhere, target_is_directory=True)
    monkeypatch.setattr(session_tokens, "_is_own_folder", lambda path: True)  # it was a folder when checked

    transcript = _write(tmp_path / "t.jsonl", range(3))
    _stop(transcript)
    _append(transcript, _message(3))
    _stop(transcript)

    assert list(elsewhere.iterdir()) == []
    assert parsed == [12, 16]  # nothing saved, so a full read each time
    assert _rows(tracker)[0]["num_turns"] == 4


def test_the_sweep_writes_nothing_through_a_link_swapped_in_after_its_check(
    tracker: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    elsewhere = tmp_path / "elsewhere"
    elsewhere.mkdir()
    tracker.parent.mkdir(parents=True)
    session_tokens._state_dir(tracker).symlink_to(elsewhere, target_is_directory=True)
    monkeypatch.setattr(session_tokens, "_is_own_folder", lambda path: True)

    session_tokens._sweep(tracker)

    assert list(elsewhere.iterdir()) == []


def test_temp_files_a_crashed_write_left_behind_are_removed(
    tracker: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    transcript = _write(tmp_path / "t.jsonl", range(1))
    _stop(transcript)
    state_dir = session_tokens._state_dir(tracker)
    stale = [
        tracker.with_name(f".{tracker.name}.0123456789ab.tmp"),
        state_dir / f".{session_tokens._SWEEP_STAMP}.0123456789ab.tmp",
        state_dir / ".sess-x.offset.json.0123456789ab.tmp",
    ]
    fresh = tracker.with_name(f".{tracker.name}.ba9876543210.tmp")  # a write going on right now
    not_ours = [
        tracker.with_name(".usage-tracker.jsonl.0123456789ab.tmp"),
        tracker.with_name(f".{tracker.name}.not-a-suffix.tmp"),
        tracker.with_name(f"{tracker.name}.0123456789ab.tmp"),
    ]
    long_ago = time.time() - session_tokens._TMP_KEEP_S - 60
    for path in (*stale, fresh, *not_ours):
        path.write_text("{}", encoding="utf-8")
        if path != fresh:
            os.utime(path, (long_ago, long_ago))
    stamp = state_dir / session_tokens._SWEEP_STAMP
    week_ago = time.time() - session_tokens._STATE_KEEP_S
    os.utime(stamp, (week_ago, week_ago))

    _stop(transcript)

    assert [p.name for p in stale if p.exists()] == []
    assert fresh.exists() and all(p.exists() for p in not_ours)
    assert len(_rows(tracker)) == 1


def test_a_lock_held_too_long_falls_back_to_an_append(
    tracker: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    tracker.parent.mkdir(parents=True)
    tracker.write_text(_old_row("old-1", 0) + _old_row("old-1", 1, turns=2), encoding="utf-8")
    monkeypatch.setattr(session_tokens, "_LOCK_WAIT_S", 0.05)
    with safe_write.open_lock(session_tokens._lock_path(tracker)) as held:
        fcntl.flock(held.fileno(), fcntl.LOCK_EX)
        _stop(_write(tmp_path / "t.jsonl", range(1)))
        assert [r["session_id"] for r in _rows(tracker)] == ["old-1", "old-1", "sess-a"]

    _stop(tmp_path / "t.jsonl")  # the next Stop that gets the lock tidies up
    assert [r["session_id"] for r in _rows(tracker)] == ["old-1", "sess-a"]


def test_the_append_when_the_lock_is_busy_starts_its_own_line(
    tracker: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A writer with no lock is halfway through a row: the Stop that can't get the lock appends on a new line."""
    tracker.parent.mkdir(parents=True)
    tracker.write_text(_old_row("old-1", 0) + _old_row("half-1", 1)[:40], encoding="utf-8")
    monkeypatch.setattr(session_tokens, "_LOCK_WAIT_S", 0.05)
    with safe_write.open_lock(session_tokens._lock_path(tracker)) as held:
        fcntl.flock(held.fileno(), fcntl.LOCK_EX)
        _stop(_write(tmp_path / "t.jsonl", range(1)))

    lines = tracker.read_text(encoding="utf-8").splitlines()
    assert all(line.count('"session_id"') <= 1 for line in lines), f"rows glued together: {lines}"
    assert json.loads(lines[-1])["session_id"] == "sess-a"


def test_the_plain_append_starts_its_own_line(tracker: Path) -> None:
    tracker.parent.mkdir(parents=True)
    tracker.write_text(_old_row("old-1", 0) + _old_row("half-1", 1)[:40], encoding="utf-8")
    session_tokens._append_row({"session_id": "sess-c", "num_turns": 1})

    lines = tracker.read_text(encoding="utf-8").splitlines()
    assert lines[-1] == '{"session_id":"sess-c","num_turns":1}'
    assert lines[-2] == _old_row("half-1", 1)[:40]


def test_the_carry_over_never_waits(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """A late half row goes over at once, ended with a newline: waiting would let a row start in the new file."""
    old, new = tmp_path / "old.jsonl", tmp_path / "new.jsonl"
    head, half = _old_row("old-1", 0).encode(), _old_row("late-1", 1).encode()[:40]
    old.write_bytes(head + half)
    new.write_bytes(b"x\n")

    def no_sleeping(_s: float) -> None:
        raise AssertionError("the carry-over waited")

    monkeypatch.setattr(session_tokens.time, "sleep", no_sleeping)
    old_fd = os.open(old, os.O_RDONLY)
    dir_fd = os.open(tmp_path, os.O_RDONLY)
    try:
        session_tokens._carry_over(old_fd, len(head), dir_fd, new.name)
    finally:
        os.close(old_fd)
        os.close(dir_fd)

    assert new.read_bytes() == b"x\n" + half + b"\n"


def test_a_rewrite_that_fails_leaves_every_row_in_place(
    tracker: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A crash or a full disk before the rename: the file is as it was, and the row is appended if it can be."""
    tracker.parent.mkdir(parents=True)
    old = _old_row("old-1", 0) + _old_row("old-1", 1, turns=2)
    tracker.write_text(old, encoding="utf-8")

    def no_rename(*_a: object, **_k: object) -> None:
        raise OSError(28, "No space left on device")

    monkeypatch.setattr(safe_write.os, "replace", no_rename)
    _stop(_write(tmp_path / "t.jsonl", range(1)))

    text = tracker.read_text(encoding="utf-8")
    assert text.startswith(old)
    assert [r["session_id"] for r in _rows(tracker)] == ["old-1", "old-1", "sess-a"]
    assert not [p.name for p in tracker.parent.iterdir() if p.name.endswith(".tmp")]


def test_a_planted_link_at_the_tracker_is_neither_read_nor_written(tracker: Path, tmp_path: Path) -> None:
    """A run may write in .scout-logs. A link it leaves there must not pull another file's lines into the log."""
    victim = tmp_path / "victim.jsonl"
    victim.write_text(_old_row("someone-elses", 0), encoding="utf-8")
    tracker.parent.mkdir(parents=True)
    tracker.symlink_to(victim)

    _stop(_write(tmp_path / "t.jsonl", range(1)))

    assert tracker.is_symlink()
    assert victim.read_text(encoding="utf-8") == _old_row("someone-elses", 0)


# -- the transcript is read from where the last Stop left off ---------------------


@pytest.fixture
def parsed(monkeypatch: pytest.MonkeyPatch) -> list[int]:
    """How many transcript lines each Stop handed to the JSON parser."""
    counts: list[int] = []
    real = session_tokens._Usage.add_line

    def counting(self: session_tokens._Usage, raw: bytes) -> None:
        counts[-1] += 1
        real(self, raw)

    monkeypatch.setattr(session_tokens._Usage, "add_line", counting)
    real_stop = session_tokens._record_tokens

    def stop(payload, transcript_path, ctx):  # noqa: ANN001, ANN202
        counts.append(0)
        return real_stop(payload, transcript_path, ctx)

    monkeypatch.setattr(session_tokens, "_record_tokens", stop)
    return counts


def test_later_stops_read_only_the_new_rows(tracker: Path, tmp_path: Path, parsed: list[int]) -> None:
    transcript = _write(tmp_path / "t.jsonl", range(50))
    _stop(transcript)
    _append(transcript, _message(50))
    _stop(transcript)
    _stop(transcript)  # nothing new

    assert parsed == [200, 4, 0]
    assert _rows(tracker)[0]["num_turns"] == 51


@pytest.mark.parametrize("name", ["opus-5-research", "sonnet-5-research", "haiku-4-5-research"])
def test_resuming_at_any_line_gives_the_full_reads_row(
    tracker: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, name: str
) -> None:
    """Real runs, cut between every pair of rows: the two Stops add up to what one full read gives."""
    whole = (PINNING / f"{name}.jsonl").read_bytes()
    lines = whole.splitlines(keepends=True)
    expected = _full_read(PINNING / f"{name}.jsonl", tmp_path, monkeypatch)
    assert expected["num_turns"] > 0

    for cut in range(1, len(lines)):
        transcript = tmp_path / f"{name}-{cut}.jsonl"
        transcript.write_bytes(b"".join(lines[:cut]))
        _stop(transcript, f"sess-{cut}")
        with transcript.open("ab") as f:
            f.write(b"".join(lines[cut:]))
        _stop(transcript, f"sess-{cut}")

    rows = _rows(tracker)
    assert len(rows) == len(lines) - 1
    for row in rows:
        assert _totals({**row, "session_id": "sess-a"}) == expected, row["session_id"]


def test_resuming_in_the_middle_of_a_line_gives_the_full_reads_row(
    tracker: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Stop can fire while a row is half on disk: the bytes after the last newline are read again next time."""
    whole = (PINNING / "sonnet-5-research.jsonl").read_bytes()
    expected = _full_read(PINNING / "sonnet-5-research.jsonl", tmp_path, monkeypatch)
    for i, cut in enumerate(range(1, len(whole), 257)):
        transcript = tmp_path / f"t-{i}.jsonl"
        transcript.write_bytes(whole[:cut])
        _stop(transcript, f"sess-{i}")
        with transcript.open("ab") as f:
            f.write(whole[cut:])
        _stop(transcript, f"sess-{i}")
        row = next(r for r in _rows(tracker) if r["session_id"] == f"sess-{i}")
        assert _totals({**row, "session_id": "sess-a"}) == expected, cut


def test_a_message_whose_rows_straddle_two_stops_counts_once_with_its_last_usage(
    tracker: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    transcript = tmp_path / "t.jsonl"
    transcript.write_text(_message(0) + _message(1, blocks=("thinking",), output=7), encoding="utf-8")
    _stop(transcript)
    assert _rows(tracker)[0]["output_tokens"] == 100 + 7

    _append(transcript, _message(1, blocks=("text", "tool_use"), output=900) + _message(2))
    _stop(transcript)

    [row] = _rows(tracker)
    assert row["num_turns"] == 3
    assert row["output_tokens"] == 100 + 900 + 300
    assert _totals(row) == _full_read(transcript, tmp_path, monkeypatch)


def test_a_final_row_with_no_newline_counts_now_and_once_later(tracker: Path, tmp_path: Path) -> None:
    transcript = tmp_path / "t.jsonl"
    transcript.write_text((_message(0) + _message(1, blocks=("text",))).rstrip("\n"), encoding="utf-8")
    _stop(transcript)
    assert _rows(tracker)[0]["num_turns"] == 2  # the unterminated row counted, as a full read counts it

    _append(transcript, "\n" + _message(2))
    _stop(transcript)
    assert _rows(tracker)[0]["num_turns"] == 3


def test_rows_with_no_message_id_are_each_a_turn_across_stops(tracker: Path, tmp_path: Path) -> None:
    def bare(n: int) -> str:
        message = {"role": "assistant", "model": MODEL, "usage": _usage(n)}
        return json.dumps({"type": "assistant", "message": message}) + "\n"

    transcript = tmp_path / "t.jsonl"
    transcript.write_text(bare(0) + bare(0), encoding="utf-8")
    _stop(transcript)
    _append(transcript, bare(0) + bare(1))
    _stop(transcript)
    assert _rows(tracker)[0]["num_turns"] == 4


# -- when the saved offset no longer fits the file: read it all again -------------


def _after_two_stops(tmp_path: Path, messages: int = 6) -> Path:
    transcript = _write(tmp_path / "t.jsonl", range(messages))
    _stop(transcript)
    _append(transcript, _message(messages))
    _stop(transcript)
    return transcript


def test_a_truncated_transcript_is_read_again_from_the_start(
    tracker: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, parsed: list[int]
) -> None:
    transcript = _after_two_stops(tmp_path)
    _write(transcript, range(2))  # shorter than the saved offset
    _stop(transcript)

    assert parsed[-1] == 8  # every line of the new file
    assert _rows(tracker)[0]["num_turns"] == 2
    assert _totals(_rows(tracker)[0]) == _full_read(transcript, tmp_path, monkeypatch)


def test_a_transcript_rewritten_in_place_is_read_again_from_the_start(
    tracker: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, parsed: list[int]
) -> None:
    """Same file, same first 4096 bytes, longer than before, but not the bytes that were counted."""
    transcript = _after_two_stops(tmp_path, messages=12)
    before = transcript.read_bytes()
    inode = transcript.stat().st_ino
    with transcript.open("r+", encoding="utf-8") as f:  # in place: the inode stays
        f.write("".join(_message(n) for n in range(10)) + "".join(_message(n, output=5) for n in range(10, 16)))
        f.truncate()
    after = transcript.read_bytes()
    assert transcript.stat().st_ino == inode and len(after) >= len(before)
    assert after[: session_tokens._HEAD_CHECK_BYTES] == before[: session_tokens._HEAD_CHECK_BYTES]
    _stop(transcript)

    assert parsed[-1] == 64
    [row] = _rows(tracker)
    assert row["num_turns"] == 16 and row["output_tokens"] == sum(100 * (n + 1) for n in range(10)) + 6 * 5
    assert _totals(row) == _full_read(transcript, tmp_path, monkeypatch)


def test_a_transcript_edited_near_its_start_is_read_again_from_the_start(
    tracker: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, parsed: list[int]
) -> None:
    """Same file, same length, same bytes before the saved offset: only the beginning differs."""
    transcript = _after_two_stops(tmp_path, messages=12)
    before = transcript.read_bytes()
    edited = before.replace(b'"output_tokens": 100,', b'"output_tokens": 999,')
    assert edited != before and len(edited) == len(before)
    assert edited[-session_tokens._TAIL_CHECK_BYTES :] == before[-session_tokens._TAIL_CHECK_BYTES :]
    with transcript.open("r+b") as f:
        f.write(edited)
    _stop(transcript)

    assert parsed[-1] == 52
    [row] = _rows(tracker)
    assert row["output_tokens"] == 999 + sum(100 * (n + 1) for n in range(1, 13))
    assert _totals(row) == _full_read(transcript, tmp_path, monkeypatch)


def test_a_transcript_with_a_new_beginning_is_read_again_from_the_start(
    tracker: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    transcript = _after_two_stops(tmp_path)
    transcript.write_text(
        "".join(_message(n, output=3) for n in range(20, 40)) + transcript.read_text(encoding="utf-8"),
        encoding="utf-8",
    )
    _stop(transcript)
    [row] = _rows(tracker)
    assert row["num_turns"] == 27
    assert _totals(row) == _full_read(transcript, tmp_path, monkeypatch)


def test_a_replaced_transcript_is_read_again_from_the_start(
    tracker: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, parsed: list[int]
) -> None:
    """A new file under the old name (another inode), even one that starts with the same bytes."""
    transcript = _after_two_stops(tmp_path)
    other = tmp_path / "other.jsonl"
    other.write_text(transcript.read_text(encoding="utf-8") + _message(40), encoding="utf-8")
    os.replace(other, transcript)
    _stop(transcript)

    assert parsed[-1] == 32
    assert _rows(tracker)[0]["num_turns"] == 8
    assert _totals(_rows(tracker)[0]) == _full_read(transcript, tmp_path, monkeypatch)


def test_a_session_that_moves_to_another_transcript_is_read_from_its_start(
    tracker: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _after_two_stops(tmp_path)
    moved = _write(tmp_path / "resumed.jsonl", range(3))
    _stop(moved)
    assert _rows(tracker)[0]["num_turns"] == 3
    assert _totals(_rows(tracker)[0]) == _full_read(moved, tmp_path, monkeypatch)


@pytest.mark.parametrize(
    "damage",
    [
        lambda doc: "{not json",
        lambda doc: json.dumps([1, 2, 3]),
        lambda doc: json.dumps({**doc, "v": 99}),
        lambda doc: json.dumps({**doc, "offset": "12"}),
        lambda doc: json.dumps({**doc, "offset": -5}),
        lambda doc: json.dumps({**doc, "turns": "none"}),
        lambda doc: json.dumps({**doc, "turns": [["msg_0000", MODEL, 1, 2]]}),
        lambda doc: json.dumps({**doc, "turns": [[7, MODEL, 1, 2, 3, 4, 5]]}),
        lambda doc: json.dumps({**doc, "turns": [["msg_0000", MODEL, "1", 2, 3, 4, 5]]}),
        lambda doc: json.dumps({**doc, "turns": [["msg_0000", MODEL, True, 2, 3, 4, 5]]}),
        lambda doc: json.dumps({**doc, "turns": [["msg_0000", MODEL, 1, 2, 3, 4, None]]}),
        lambda doc: json.dumps({**doc, "turns": [doc["turns"][0], "msg_0001"]}),
        lambda doc: json.dumps({**doc, "dev": None}),
        lambda doc: json.dumps({**doc, "ino": doc["ino"] + 1}),
        lambda doc: json.dumps({**doc, "head": "0" * 40}),
        lambda doc: json.dumps({**doc, "head": 7}),
        lambda doc: json.dumps({**doc, "tail": "0" * 40}),
        lambda doc: json.dumps({**doc, "tail": None}),
    ],
)
def test_a_damaged_offset_file_means_a_full_read(
    tracker: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, parsed: list[int], damage
) -> None:
    transcript = _after_two_stops(tmp_path)
    state = session_tokens._state_path(tracker, "sess-a")
    assert state is not None
    doc = json.loads(state.read_text(encoding="utf-8"))
    assert doc["v"] == session_tokens._STATE_VERSION and doc["offset"] == transcript.stat().st_size
    state.write_text(damage(doc), encoding="utf-8")

    _append(transcript, _message(9))
    _stop(transcript)

    assert parsed[-1] == 32  # all eight messages, not the one that is new
    assert _rows(tracker)[0]["num_turns"] == 8
    assert _totals(_rows(tracker)[0]) == _full_read(transcript, tmp_path, monkeypatch)
    assert json.loads(state.read_text(encoding="utf-8"))["offset"] == transcript.stat().st_size  # and is saved again


def test_an_offset_file_that_cannot_be_written_costs_nothing_but_time(
    tracker: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, parsed: list[int]
) -> None:
    transcript = _write(tmp_path / "t.jsonl", range(3))
    state_dir = session_tokens._state_dir(tracker)
    state_dir.parent.mkdir(parents=True)
    state_dir.write_text("a file where the folder should be", encoding="utf-8")

    _stop(transcript)
    _append(transcript, _message(3))
    _stop(transcript)

    assert parsed == [12, 16]  # a full read each time
    assert _rows(tracker)[0]["num_turns"] == 4


@pytest.mark.parametrize("session_id", ["../../etc/x", "a/b", ".hidden", "x" * 200, "has space", ""])
def test_a_session_id_that_cannot_name_a_file_gets_no_offset_file(
    tracker: Path, tmp_path: Path, session_id: str
) -> None:
    assert session_tokens._state_path(tracker, session_id) is None
    transcript = _write(tmp_path / "t.jsonl", range(2))
    _stop(transcript, session_id)
    _append(transcript, _message(2))
    _stop(transcript, session_id)

    assert _rows(tracker)[-1]["num_turns"] == 3
    state_dir = session_tokens._state_dir(tracker)
    assert not state_dir.exists() or not any(p.name.endswith(".json") for p in state_dir.iterdir())
    assert sorted(p.name for p in tmp_path.iterdir()) == ["logs", "t.jsonl"]


def test_offset_files_have_names_that_mean_nothing_elsewhere(tracker: Path) -> None:
    """safe_write's rule for a folder a run may replace: never a name like settings.json or hooks.json."""
    for session_id in ("settings", "hooks", "config", "11111111-1111-4111-8111-111111111111"):
        path = session_tokens._state_path(tracker, session_id)
        assert path is not None and path.name == f"{session_id}.offset.json"
        assert path.parent == tracker.parent / "session-tokens.offsets"


def test_offset_files_of_sessions_gone_quiet_are_removed(
    tracker: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    transcript = _write(tmp_path / "t.jsonl", range(2))
    _stop(transcript, "sess-old")
    state_dir = session_tokens._state_dir(tracker)
    old = state_dir / "sess-old.offset.json"
    stale_tmp = state_dir / ".sess-x.offset.json.0123456789ab.tmp"
    stale_tmp.write_text("{}", encoding="utf-8")
    keep = state_dir / "not-ours.txt"
    keep.write_text("left alone", encoding="utf-8")
    long_ago = time.time() - session_tokens._STATE_KEEP_S - 60
    for path in (old, stale_tmp, keep):
        os.utime(path, (long_ago, long_ago))

    _stop(transcript, "sess-new")  # swept today already: nothing is removed
    assert old.exists()

    os.utime(state_dir / session_tokens._SWEEP_STAMP, (long_ago, long_ago))
    _stop(transcript, "sess-new")

    assert not old.exists() and not stale_tmp.exists()
    assert keep.exists() and (state_dir / "sess-new.offset.json").exists()
    _stop(transcript, "sess-old")  # and the quiet session, back again, is simply read in full
    assert {r["session_id"]: r["num_turns"] for r in _rows(tracker)} == {"sess-old": 2, "sess-new": 2}


# -- the readers of usage-tracker.jsonl see what they saw --------------------------


def test_a_prompt_named_runs_budget_rows_still_add_up_to_its_cost(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """budget_check sums this hook's usage-tracker rows as deltas of the session's total. They still are."""
    for var in ("SCOUT_MODE", "SESSION_TOKENS_TRACKER"):
        monkeypatch.delenv(var, raising=False)
    vault = tmp_path / "vault"
    (vault / ".scout-logs").mkdir(parents=True)
    (vault / "scout-config.yaml").write_text("user:\n  name: Alex\n", encoding="utf-8")
    monkeypatch.chdir(tmp_path)
    transcript = tmp_path / "t.jsonl"
    prompt = json.dumps({"type": "user", "message": {"role": "user", "content": RESEARCH_PROMPT}}) + "\n"
    transcript.write_text(prompt + _message(0), encoding="utf-8")

    costs = []
    for n in range(1, 5):
        _stop(transcript, "run-1", cwd=str(vault))
        [row] = _rows(vault / ".scout-logs" / "session-tokens.jsonl")
        costs.append(row["cost_usd"])
        _append(transcript, _message(n))
    assert row["scout_mode"] == "research" and row["num_turns"] == 4

    usage_tracker = vault / ".scout-logs" / "usage-tracker.jsonl"
    deltas = [r["budget_spent"] for r in _rows(usage_tracker)]
    assert len(deltas) == 4 and all(r["source"] == "session-tokens" for r in _rows(usage_tracker))
    assert sum(deltas) == pytest.approx(costs[-1], abs=1e-6)
    assert budget_check.window_cost(usage_tracker, budget_check.BudgetConfig()) == pytest.approx(costs[-1], abs=1e-6)
    assert costs == sorted(costs) and costs[0] > 0
