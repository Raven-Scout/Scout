"""The shared JSONL reader in ``scout/jsonl_log.py`` (#939): from the end, back to a time, across the rotated copy."""

from __future__ import annotations

import json
import os
import threading
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

import pytest

from scout import jsonl_log

NOW = datetime(2026, 12, 1, 12, 0, tzinfo=UTC)


def _ts(hours_ago: float) -> str:
    return (NOW - timedelta(hours=hours_ago)).strftime("%Y-%m-%dT%H:%M:%SZ")


def _line(i: int, hours_ago: float, **extra: object) -> str:
    return json.dumps({"i": i, "ts": _ts(hours_ago), **extra}) + "\n"


def _write(path: Path, *lines: str) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text("".join(lines), encoding="utf-8")
    return path


def _ids(rows: list[dict]) -> list[Any]:
    return [r.get("i") for r in rows]


# ----- parse_ts ---------------------------------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("value", "want"),
    [
        ("2026-12-01T12:00:00Z", NOW),
        ("2026-12-01T13:00:00+01:00", NOW),
        ("2026-12-01T12:00:00", NOW),  # no offset: UTC
        ("not a time", None),
        ("", None),
        (None, None),
        (12, None),
    ],
)
def test_parse_ts(value: object, want: datetime | None) -> None:
    assert jsonl_log.parse_ts(value) == want


# ----- newest_first -----------------------------------------------------------------------------------------------


def test_newest_first_reads_the_file_from_its_end_then_the_copy(tmp_path: Path) -> None:
    log = tmp_path / "usage-tracker.jsonl"
    _write(jsonl_log.rotated(log), _line(1, 5), _line(2, 4))
    _write(log, _line(3, 3), _line(4, 2))
    assert _ids(list(jsonl_log.newest_first(log))) == [4, 3, 2, 1]


def test_newest_first_with_only_the_copy_reads_the_copy(tmp_path: Path) -> None:
    log = tmp_path / "usage-tracker.jsonl"
    _write(jsonl_log.rotated(log), _line(1, 5))
    assert _ids(list(jsonl_log.newest_first(log))) == [1]


def test_nothing_from_a_missing_log(tmp_path: Path) -> None:
    assert list(jsonl_log.newest_first(tmp_path / "none.jsonl")) == []


def test_lines_across_block_boundaries_are_read_whole(tmp_path: Path) -> None:
    log = tmp_path / "big.jsonl"
    pad = "x" * 997  # rows that never line up with the 64 KiB blocks
    _write(log, *(_line(i, 1000 - i, pad=pad) for i in range(300)))
    rows = list(jsonl_log.newest_first(log))
    assert _ids(rows) == list(range(299, -1, -1))
    assert all(r["pad"] == pad for r in rows)


def test_a_torn_last_line_is_skipped_and_a_whole_one_without_newline_is_read(tmp_path: Path) -> None:
    log = tmp_path / "t.jsonl"
    _write(log, _line(1, 2), '{"i": 2, "ts": "2026-')  # a writer killed mid-row
    assert _ids(list(jsonl_log.newest_first(log))) == [1]
    _write(log, _line(1, 2), _line(2, 1).rstrip("\n"))  # the last row, its newline not yet written
    assert _ids(list(jsonl_log.newest_first(log))) == [2, 1]


def test_a_byte_that_isnt_utf8_spoils_only_its_own_row(tmp_path: Path) -> None:
    log = tmp_path / "t.jsonl"
    log.write_bytes(
        _line(1, 3).encode() + b'{"i": 2, "note": "caf\xe9"}\n' + b"\xff\xfe garbage\n" + _line(3, 1).encode()
    )
    rows = list(jsonl_log.newest_first(log))
    assert _ids(rows) == [3, 2, 1]
    assert rows[1]["note"] == "caf�"


def test_lines_that_arent_objects_are_skipped(tmp_path: Path) -> None:
    log = tmp_path / "t.jsonl"
    _write(log, "[1, 2]\n", "\n", "   \n", '"text"\n', "[" * 100_000 + "]" * 100_000 + "\n", _line(1, 1))
    assert _ids(list(jsonl_log.newest_first(log))) == [1]


def test_a_fifo_is_never_waited_on(tmp_path: Path) -> None:
    log = tmp_path / "t.jsonl"
    os.mkfifo(log)
    _write(jsonl_log.rotated(log), _line(1, 1))
    got: list[list[dict]] = []
    t = threading.Thread(target=lambda: got.append(list(jsonl_log.newest_first(log))), daemon=True)
    t.start()
    t.join(5)
    assert not t.is_alive(), "the reader hung on a FIFO"
    assert _ids(got[0]) == [1]  # the copy is still read


def test_a_link_is_never_followed(tmp_path: Path) -> None:
    outside = _write(tmp_path / "outside.jsonl", _line(9, 1))
    log = tmp_path / "logs" / "t.jsonl"
    log.parent.mkdir()
    log.symlink_to(outside)
    jsonl_log.rotated(log).symlink_to(outside)
    assert list(jsonl_log.newest_first(log)) == []


def test_a_folder_at_the_name_reads_as_nothing(tmp_path: Path) -> None:
    log = tmp_path / "t.jsonl"
    log.mkdir()
    assert list(jsonl_log.newest_first(log)) == []


def test_a_copy_that_is_the_file_itself_is_read_once(tmp_path: Path) -> None:
    """A rotation between the two opens: the name of the copy now holds the file the reader opened first."""
    log = _write(tmp_path / "t.jsonl", _line(1, 2), _line(2, 1))
    os.link(log, jsonl_log.rotated(log))
    assert _ids(list(jsonl_log.newest_first(log))) == [2, 1]


def test_the_budget_keeps_the_newest_bytes(tmp_path: Path) -> None:
    log = tmp_path / "t.jsonl"
    _write(jsonl_log.rotated(log), _line(1, 4), _line(2, 3))
    lines = [_line(3, 2), _line(4, 1)]
    _write(log, *lines)
    # The whole file and part of the copy's last row: that cut row is not read, and nothing before it.
    budget = len("".join(lines)) + 10
    assert _ids(list(jsonl_log.newest_first(log, budget=budget))) == [4, 3]
    # Within the file: the cut first line goes too.
    assert _ids(list(jsonl_log.newest_first(log, budget=len(lines[1]) + 5))) == [4]
    assert _ids(list(jsonl_log.newest_first(log, budget=len("".join(lines))))) == [4, 3]


def test_a_file_cut_short_under_the_reader_stops_at_what_was_whole(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    log = _write(tmp_path / "t.jsonl", _line(1, 2), _line(2, 1))
    monkeypatch.setattr(jsonl_log.os, "pread", lambda fd, n, at: b"")
    assert list(jsonl_log.newest_first(log)) == []


def test_closing_the_reader_early_closes_its_files(tmp_path: Path) -> None:
    log = tmp_path / "t.jsonl"
    _write(jsonl_log.rotated(log), _line(1, 2))
    _write(log, _line(2, 1))
    before = len(os.listdir("/dev/fd"))
    it = jsonl_log.newest_first(log)
    assert next(it)["i"] == 2
    it.close()
    assert len(os.listdir("/dev/fd")) == before


# ----- since ------------------------------------------------------------------------------------------------------


def test_since_stops_reading_back_and_keeps_the_order_written(tmp_path: Path) -> None:
    log = tmp_path / "t.jsonl"
    old = [_line(i, 500 - i) for i in range(200)]  # 300 to 500 hours ago
    recent = [_line(1000 + i, 10 - i) for i in range(5)]
    _write(log, *old, *recent)
    rows = jsonl_log.since(log, NOW - timedelta(hours=24))
    ids = _ids(rows)
    assert ids[-5:] == [1000, 1001, 1002, 1003, 1004]
    # It went RUN_OF_OLDER rows past the cutoff, then stopped: the rest of the file was never read.
    assert len(rows) == 5 + jsonl_log.RUN_OF_OLDER
    assert ids == sorted(ids)


def test_since_reads_across_the_rotation(tmp_path: Path) -> None:
    log = tmp_path / "t.jsonl"
    _write(jsonl_log.rotated(log), _line(1, 30), _line(2, 20))
    _write(log, _line(3, 1))
    assert _ids(jsonl_log.since(log, NOW - timedelta(hours=24))) == [1, 2, 3]


def test_one_stray_old_row_never_hides_the_rows_above_it(tmp_path: Path) -> None:
    log = tmp_path / "t.jsonl"
    _write(log, _line(1, 3), _line(2, 2), _line(99, 10_000), _line(3, 1))
    assert _ids(jsonl_log.since(log, NOW - timedelta(hours=24))) == [1, 2, 99, 3]


def test_rows_out_of_order_within_the_slack_are_read(tmp_path: Path) -> None:
    log = tmp_path / "t.jsonl"
    inside = _line(1, 23)  # inside the window, but written before a run of rows a little older than it
    behind = [_line(10 + i, 28) for i in range(jsonl_log.RUN_OF_OLDER + 10)]
    _write(log, inside, *behind, _line(2, 1))
    cutoff = NOW - timedelta(hours=24)
    assert 1 in _ids(jsonl_log.since(log, cutoff, slack=timedelta(hours=6)))
    assert 1 not in _ids(jsonl_log.since(log, cutoff, slack=timedelta(0)))  # what the slack is for


def test_rows_with_no_time_never_stop_since(tmp_path: Path) -> None:
    log = tmp_path / "t.jsonl"
    _write(log, _line(1, 1), *(json.dumps({"i": 100 + n}) + "\n" for n in range(100)), _line(2, 0.5))
    assert _ids(jsonl_log.since(log, NOW - timedelta(hours=24)))[0] == 1


def test_since_with_another_key_and_a_naive_cutoff(tmp_path: Path) -> None:
    log = tmp_path / "t.jsonl"
    rows = [json.dumps({"i": i, "at": _ts(500 - i)}) + "\n" for i in range(100)]
    _write(log, *rows, json.dumps({"i": 1000, "at": _ts(1)}) + "\n")
    got = jsonl_log.since(log, (NOW - timedelta(hours=24)).replace(tzinfo=None), ts_key="at")
    assert len(got) == 1 + jsonl_log.RUN_OF_OLDER


def test_since_none_reads_every_row(tmp_path: Path) -> None:
    log = tmp_path / "t.jsonl"
    _write(jsonl_log.rotated(log), *(_line(i, 1000 - i) for i in range(100)))
    _write(log, _line(100, 0))
    assert _ids(jsonl_log.since(log, None)) == list(range(101))


def test_what_the_writer_rotates_the_reader_reads(tmp_path: Path) -> None:
    log = tmp_path / "t.jsonl"
    for i in range(60):
        jsonl_log.append(log, {"i": i, "ts": _ts(60 - i), "pad": "x" * 50}, max_bytes=1000)
    assert jsonl_log.rotated(log).exists()
    rows = jsonl_log.since(log, None)
    ids = _ids(rows)
    assert ids == sorted(ids) and ids[-1] == 59
    assert len(ids) >= 1000 // 100  # at least a cap's worth of rows survives the move


def test_a_line_over_the_callers_limit_is_skipped_undecoded(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    log = _write(tmp_path / "x.jsonl", _line(1, 3), _line(2, 2, pad="x" * 500), _line(3, 1))
    decoded: list[int] = []
    real = jsonl_log._row
    monkeypatch.setattr(jsonl_log, "_row", lambda raw: decoded.append(len(raw)) or real(raw))
    assert _ids(jsonl_log.since(log, None, max_row_bytes=200)) == [1, 3] and max(decoded) <= 200
    assert _ids(list(jsonl_log.newest_first(log, max_row_bytes=200))) == [3, 1]
    assert _ids(jsonl_log.since(log, None)) == [1, 2, 3]
