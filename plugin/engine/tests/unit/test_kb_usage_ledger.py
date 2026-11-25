"""KB usage ledger: append-only rows, dedupe, retention compaction and the checkpoint state."""

from __future__ import annotations

import fcntl
import io
import json
import stat
import threading
from collections.abc import Iterator
from contextlib import contextmanager
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import pytest

from scout.kb.usage import ledger as ledger_mod
from scout.kb.usage.extract import FileMark, Read
from scout.kb.usage.ledger import (
    LEDGER_NAME,
    STATE_NAME,
    Ledger,
    SessionRow,
    UsageState,
    Work,
    append_rows,
    compact,
    load_state,
    read_ledger,
    save_state,
)

NOW = datetime(2026, 11, 24, 12, 0, tzinfo=UTC)
OLD = "2025-01-01T10:00:00.000Z"
NEW = "2026-11-20T10:00:00.000Z"
PAGE = "knowledge-base/projects/atlas/atlas.md"
PAGE2 = "knowledge-base/projects/beacon/beacon.md"
BAD_AT_READ = {
    "row": "read",
    "v": 1,
    "session": "s",
    "tool_use_id": "t",
    "page": "p",
    "at": "nope",
    "subagent": False,
    "reason": None,
}


def _read(tid: str = "t1", page: str = PAGE, at: str = NEW, session: str = "s1") -> Read:
    return Read(session, tid, page, at, False, "why")


def _work(session: str = "s1", project: str = "atlas", how: str = "wrote", at: str = NEW) -> Work:
    return Work(session, project, how, [PAGE], at)  # type: ignore[arg-type]


def _lines(tmp_path: Path) -> list[str]:
    return (tmp_path / LEDGER_NAME).read_text().splitlines()


def _raw(tmp_path: Path, *rows: Any) -> None:
    with (tmp_path / LEDGER_NAME).open("a") as f:
        for r in rows:
            f.write((r if isinstance(r, str) else json.dumps(r)) + "\n")


def _unlocked(tmp_path: Path, row: Read) -> None:
    """Append ``row`` the way a writer that takes no lock (an older engine) would."""
    _raw(tmp_path, ledger_mod._encode("read", row).decode().strip())


@contextmanager
def _held(tmp_path: Path) -> Iterator[None]:
    """Hold the ledger lock from another open file, as another process would."""
    with (tmp_path / "kb-usage.jsonl.lock").open("a+b") as fh:
        fcntl.flock(fh.fileno(), fcntl.LOCK_EX)
        yield


def test_round_trip(tmp_path: Path) -> None:
    r1, w1, s1 = _read(), _work(), SessionRow("s1", "run:briefing")
    append_rows(tmp_path, [r1], [w1], [s1])
    assert read_ledger(tmp_path) == Ledger([r1], [w1], {"s1": "run:briefing"}, 0)


def test_missing_ledger_is_empty(tmp_path: Path) -> None:
    assert read_ledger(tmp_path) == Ledger([], [], {}, 0)
    assert compact(tmp_path, now=NOW) == 0
    assert compact(tmp_path / "no-such-dir", now=NOW) == 0  # the lock can't even be made


def test_empty_append_creates_nothing(tmp_path: Path) -> None:
    append_rows(tmp_path, [], [], [])
    assert not (tmp_path / LEDGER_NAME).exists()


def test_append_adds_to_existing_file(tmp_path: Path) -> None:
    append_rows(tmp_path / "cache", [_read("a")], [], [])
    append_rows(tmp_path / "cache", [_read("b")], [], [])
    assert [r.tool_use_id for r in read_ledger(tmp_path / "cache").reads] == ["a", "b"]


def test_duplicate_rows_count_once_first_wins(tmp_path: Path) -> None:
    first = _read()
    again = Read("s1", "t1", PAGE, NEW, True, "other")
    append_rows(tmp_path, [first], [_work()], [SessionRow("s1", "run:a")])
    append_rows(tmp_path, [again], [Work("s1", "atlas", "wrote", ["x"], NEW)], [SessionRow("s1", "owner:r")])
    led = read_ledger(tmp_path)
    assert led.reads == [first]
    assert led.works == [_work()]
    assert led.kinds == {"s1": "run:a"}


class _RecordingRaw(io.RawIOBase):
    """A raw file that remembers every write(2) it is asked to make."""

    def __init__(self, real: Any) -> None:
        super().__init__()
        self._real = real  # keeps the real handle (and its fd) alive
        self._raw = real.raw
        self.calls: list[bytes] = []

    def writable(self) -> bool:
        return True

    def write(self, b: Any) -> int:
        self.calls.append(bytes(b))
        return int(self._raw.write(b))

    def close(self) -> None:
        self._real.close()
        super().close()


def test_every_line_is_one_write_call(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    recorders: list[_RecordingRaw] = []
    real_open = ledger_mod.safe_write.open_append

    def recording(path: Path, **kw: Any) -> Any:
        rec = _RecordingRaw(real_open(path, **kw))
        recorders.append(rec)
        return io.BufferedWriter(rec)

    monkeypatch.setattr(ledger_mod.safe_write, "open_append", recording)
    # far more than one 8 KiB buffer of rows: without a flush per line they would be merged or split
    reads = [Read("s1", f"t{i}", PAGE, NEW, False, "x" * 300) for i in range(100)]
    append_rows(tmp_path, reads, [_work()], [SessionRow("s1", "run:a")])
    calls = recorders[0].calls
    assert len(calls) == 102
    assert all(c.endswith(b"\n") and c.count(b"\n") == 1 for c in calls)
    assert len(read_ledger(tmp_path).reads) == 100


def test_same_call_different_pages_both_survive(tmp_path: Path) -> None:
    a, b = _read("t1", PAGE), _read("t1", PAGE2)
    append_rows(tmp_path, [a, b], [], [])
    assert read_ledger(tmp_path).reads == [a, b]
    assert compact(tmp_path, now=NOW) == 0
    assert read_ledger(tmp_path).reads == [a, b]


def test_since_filters(tmp_path: Path) -> None:
    append_rows(tmp_path, [_read("old", at=OLD), _read("new")], [_work(at=OLD), _work(project="b")], [])
    led = read_ledger(tmp_path, since=datetime(2026, 1, 1, tzinfo=UTC))
    assert [r.tool_use_id for r in led.reads] == ["new"]
    assert [w.project for w in led.works] == ["b"]
    assert led.skipped == 0


def test_bad_lines_counted_not_raised(tmp_path: Path) -> None:
    append_rows(tmp_path, [_read()], [], [])
    wrong_types = {"row": "read", "v": 1, **{k: 1 for k in ("session", "tool_use_id", "page", "at")}}
    work = {"row": "work", "v": 1, "session": "s", "project": "p", "how": "wrote", "detail": [], "at": NEW}
    _raw(
        tmp_path,
        "not json",
        "[1]",
        {"row": "read", "v": 1, "session": "s"},  # missing fields
        wrong_types,
        BAD_AT_READ,
        {**BAD_AT_READ, "at": NEW, "tool_use_id": 5},
        {**BAD_AT_READ, "at": NEW, "reason": 5},
        {**work, "detail": "x"},
        {**work, "how": "bogus"},
        {**work, "at": "nope"},
        {"row": "session", "v": 1, "session": "s"},
        {"row": "read", "v": 2, "session": "s"},
        {"row": "mystery", "v": 1},
        {"v": 1},
    )
    led = read_ledger(tmp_path)
    assert led.skipped == 14
    assert len(led.reads) == 1


def test_bad_at_counted_when_since_given(tmp_path: Path) -> None:
    _raw(tmp_path, BAD_AT_READ)
    assert read_ledger(tmp_path, since=NOW).skipped == 1


def test_compact_drops_older_than_a_year_and_duplicates(tmp_path: Path) -> None:
    append_rows(
        tmp_path,
        [_read("old", at=OLD), _read("new"), _read("new")],
        [_work(at=OLD), _work(project="b")],
        [SessionRow("s1", "run:a"), SessionRow("s1", "run:a"), SessionRow("gone", "run:a")],
    )
    # dropped: old read, duplicate read, old work, duplicate session, unreferenced session
    assert compact(tmp_path, now=NOW) == 5
    led = read_ledger(tmp_path)
    assert [r.tool_use_id for r in led.reads] == ["new"]
    assert [w.project for w in led.works] == ["b"]
    assert led.kinds == {"s1": "run:a"}
    assert compact(tmp_path, now=NOW) == 0


def test_compact_drops_unparseable_keeps_unknown_version(tmp_path: Path) -> None:
    append_rows(tmp_path, [_read()], [], [])
    future = {"row": "read", "v": 2, "session": "s", "whatever": 1}
    _raw(tmp_path, "garbage", future, {"row": "mystery", "v": 1}, BAD_AT_READ, "", "[1]")
    assert compact(tmp_path, now=NOW) == 3  # garbage, the bad-at row, [1]
    kept = _lines(tmp_path)
    assert json.loads(kept[1]) == future
    assert len(kept) == 3


def test_compact_retries_when_ledger_grows(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    append_rows(tmp_path, [_read("a")], [], [])
    real = ledger_mod._snapshot
    calls = {"n": 0}

    def grow(path: Path) -> tuple[bytes, int]:
        data, size = real(path)
        calls["n"] += 1
        if calls["n"] == 1:
            _unlocked(tmp_path, _read("late"))
        return data, size

    monkeypatch.setattr(ledger_mod, "_snapshot", grow)
    compact(tmp_path, now=NOW)
    assert calls["n"] == 2
    assert [r.tool_use_id for r in read_ledger(tmp_path).reads] == ["a", "late"]


def test_compact_gives_up_when_ledger_keeps_growing(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    append_rows(tmp_path, [_read("old", at=OLD)], [], [])
    real = ledger_mod._snapshot
    n = {"i": 0}

    def always_grow(path: Path) -> tuple[bytes, int]:
        data, size = real(path)
        n["i"] += 1
        _unlocked(tmp_path, _read(f"x{n['i']}"))
        return data, size

    monkeypatch.setattr(ledger_mod, "_snapshot", always_grow)
    assert compact(tmp_path, now=NOW) == 0
    tries = n["i"]
    assert tries == ledger_mod._COMPACT_TRIES
    monkeypatch.setattr(ledger_mod, "_snapshot", real)
    assert len(read_ledger(tmp_path).reads) == 1 + tries  # nothing lost, nothing rewritten


def test_compact_skips_while_another_process_holds_the_lock(tmp_path: Path) -> None:
    append_rows(tmp_path, [_read("old", at=OLD), _read("new")], [], [])
    before = (tmp_path / LEDGER_NAME).read_bytes()
    with _held(tmp_path):
        assert compact(tmp_path, now=NOW) is None
    assert (tmp_path / LEDGER_NAME).read_bytes() == before
    assert compact(tmp_path, now=NOW) == 1  # the next try, with the lock free


def test_an_append_during_compaction_is_not_lost(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    append_rows(tmp_path, [_read("old", at=OLD), _read("a")], [], [])
    real = ledger_mod.atomic_write_text
    late: list[threading.Thread] = []

    def slow_rewrite(path: Path, text: str, **kw: Any) -> None:
        # Between the snapshot and the rename another builder appends; without the lock its line
        # would land now and the rename would drop it.
        th = threading.Thread(target=append_rows, args=(tmp_path, [_read("late")], [], []))
        th.start()
        late.append(th)
        th.join(timeout=0.5)
        real(path, text, **kw)

    monkeypatch.setattr(ledger_mod, "atomic_write_text", slow_rewrite)
    assert compact(tmp_path, now=NOW) == 1
    late[0].join(timeout=10)
    assert not late[0].is_alive()
    assert [r.tool_use_id for r in read_ledger(tmp_path).reads] == ["a", "late"]


def test_compact_stat_failure_returns_zero(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    append_rows(tmp_path, [_read("old", at=OLD)], [], [])

    def vanish(path: Path) -> tuple[bytes, int]:
        path.unlink()
        return b"x", 1

    monkeypatch.setattr(ledger_mod, "_snapshot", vanish)
    assert compact(tmp_path, now=NOW) == 0


def test_compact_unreadable_ledger_returns_zero(tmp_path: Path) -> None:
    (tmp_path / LEDGER_NAME).mkdir()
    assert compact(tmp_path, now=NOW) == 0
    assert read_ledger(tmp_path) == Ledger([], [], {}, 0)


def test_compact_write_failure_returns_zero(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    append_rows(tmp_path, [_read("old", at=OLD)], [], [])

    def boom(*a: object, **k: object) -> None:
        raise OSError("disk full")

    monkeypatch.setattr(ledger_mod, "atomic_write_text", boom)
    assert compact(tmp_path, now=NOW) == 0
    assert len(read_ledger(tmp_path).reads) == 1


def test_ledger_mode_is_0600(tmp_path: Path) -> None:
    append_rows(tmp_path, [_read("old", at=OLD), _read()], [], [])
    assert stat.S_IMODE((tmp_path / LEDGER_NAME).stat().st_mode) == 0o600
    assert compact(tmp_path, now=NOW) == 1
    assert stat.S_IMODE((tmp_path / LEDGER_NAME).stat().st_mode) == 0o600
    assert stat.S_IMODE((tmp_path / "kb-usage.jsonl.lock").stat().st_mode) == 0o600


def test_state_round_trip_and_corrupt_is_empty(tmp_path: Path) -> None:
    assert load_state(tmp_path) == UsageState({}, {}, None)
    state = UsageState(
        {"/a/b.jsonl": FileMark(1, 2, 3, 4, 5, "abc", "text"), "/c.jsonl": FileMark(1, 2, 3, 4, 5, "d", None)},
        {"s1": NEW},
        "2026-11-24T00:00:00Z",
        1234,
        {"/x/excluded.jsonl"},
    )
    assert save_state(tmp_path, state) is True
    assert load_state(tmp_path) == state
    assert stat.S_IMODE((tmp_path / STATE_NAME).stat().st_mode) == 0o600
    for junk in ("{", "[]", '{"marks": 3, "sessions": []}'):
        (tmp_path / STATE_NAME).write_text(junk)
        assert load_state(tmp_path) == UsageState({}, {}, None)


def test_state_drops_malformed_entries_keeps_rest(tmp_path: Path) -> None:
    good = {"dev": 1, "ino": 2, "size": 3, "mtime_ns": 4, "offset": 5, "head_sha1": "h", "last_text": None}
    doc = {
        "marks": {
            "/ok": good,
            "/short": {"dev": 1},
            "/str": "x",
            "/badtype": {**good, "dev": "1"},
            "/badtext": {**good, "last_text": 5},
        },
        "sessions": {"s1": NEW, "s2": 5},
        "compacted_at": 7,
        "compacted_size": "big",
        "excluded": ["/ok.jsonl", 5],
    }
    (tmp_path / STATE_NAME).write_text(json.dumps(doc))
    st = load_state(tmp_path)
    assert list(st.marks) == ["/ok"]
    assert st.sessions == {"s1": NEW}
    assert st.compacted_at is None and st.compacted_size is None
    assert st.excluded == {"/ok.jsonl"}
    (tmp_path / STATE_NAME).write_text(json.dumps({**doc, "excluded": "nope"}))
    assert load_state(tmp_path).excluded == set()


def test_a_state_file_from_before_the_size_and_exclusions_loads(tmp_path: Path) -> None:
    (tmp_path / STATE_NAME).write_text(json.dumps({"marks": {}, "sessions": {"s1": NEW}, "compacted_at": NEW}))
    st = load_state(tmp_path)
    assert (st.sessions, st.compacted_at, st.compacted_size, st.excluded) == ({"s1": NEW}, NEW, None, set())


def test_save_state_failure_returns_false(tmp_path: Path) -> None:
    blocker = tmp_path / "file"
    blocker.write_text("x")
    assert save_state(blocker / "sub", UsageState({}, {}, None)) is False
