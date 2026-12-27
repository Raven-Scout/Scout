"""Rotation of the capped JSONL logs under concurrent writers (#941 review).

``scout/jsonl_log.py`` and the runner's own writer (``_scout_event`` in ``scripts/scout-lock.sh``) share
``run-events.jsonl`` with every other run and hook, so a full file must be moved once, by one writer, and a
writer must never delete or clobber what another one owns.
"""

from __future__ import annotations

import errno
import fcntl
import json
import os
import re
import subprocess
import sys
import time
from pathlib import Path
from typing import Any

import pytest

from scout import jsonl_log

CAP = 4000
LOCK_TMPL = Path(__file__).resolve().parents[3] / "templates" / "scripts" / "scout-lock.sh.tmpl"


WRITER = """
import sys
from pathlib import Path
from typing import Any
from scout import jsonl_log
path, who, n, cap = Path(sys.argv[1]), int(sys.argv[2]), int(sys.argv[3]), int(sys.argv[4])
failed = 0
for i in range(n):
    try:
        jsonl_log.append(path, {"who": who, "i": i, "pad": "x" * 40}, max_bytes=cap)
    except Exception as e:
        failed += 1
        print(f"{who}:{i}:{type(e).__name__}:{e}", file=sys.stderr)
sys.exit(1 if failed else 0)
"""


def _rows(path: Path) -> list[dict[str, object]]:
    out = []
    for p in (jsonl_log.rotated(path), path):
        if p.exists():
            for line in p.read_text().splitlines():
                if line:
                    out.append(json.loads(line))  # every line whole: none torn
    return out


@pytest.mark.parametrize("attempt", range(3))
def test_concurrent_writers_rotate_once_and_never_fail(tmp_path: Path, attempt: int) -> None:
    """The review's reproduction: 8 processes × 400 appends at a 4,000-byte cap."""
    path = tmp_path / "logs" / "run-events.jsonl"
    env = {**os.environ, "PYTHONPATH": str(Path(jsonl_log.__file__).resolve().parents[1])}
    procs = [
        subprocess.Popen(
            [sys.executable, "-c", WRITER, str(path), str(w), "400", str(CAP)],
            env=env,
            stderr=subprocess.PIPE,
            text=True,
        )
        for w in range(8)
    ]
    failures = []
    for p in procs:
        _, err = p.communicate(timeout=120)
        if p.returncode:
            failures.append(err)
    assert failures == []
    assert path.is_file() and path.stat().st_nlink == 1
    copy = jsonl_log.rotated(path)
    # Only a file at the cap is ever moved: a small new file never lands over the full copy.
    assert copy.stat().st_size >= CAP
    assert _rows(path)


def test_a_failed_reopen_after_rotation_closes_nothing_twice(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    path = tmp_path / "run-events.jsonl"
    path.write_text("x" * CAP + "\n")
    real_open, real_close = jsonl_log._open, os.close
    opened: list[int] = []
    closed: list[int] = []

    def fake_open(p: Path) -> int:
        if opened:
            raise OSError("second open fails")
        fd = real_open(p)
        opened.append(fd)
        return fd

    def spy_close(fd: int) -> None:
        closed.append(fd)
        real_close(fd)

    monkeypatch.setattr(jsonl_log, "_open", fake_open)
    monkeypatch.setattr(jsonl_log.os, "close", spy_close)
    with pytest.raises(OSError, match="second open fails"):
        jsonl_log.append(path, {"a": 1}, max_bytes=CAP)
    assert closed == opened  # once, and only ours


@pytest.mark.parametrize("filled", [False, True])
def test_a_folder_at_the_copys_name_never_stops_the_log(tmp_path: Path, filled: bool) -> None:
    path = tmp_path / "engine-errors.jsonl"
    copy = jsonl_log.rotated(path)
    copy.mkdir()
    if filled:
        (copy / "kept").write_text("not ours to delete")
    path.write_text("x" * CAP + "\n")
    for i in range(3):
        jsonl_log.append(path, {"i": i}, max_bytes=CAP)
    lines = path.read_text().splitlines()
    if filled:
        # The folder stays (it holds something); the rows go on the full file.
        assert (copy / "kept").read_text() == "not ours to delete"
        assert [json.loads(x)["i"] for x in lines[1:]] == [0, 1, 2]
    else:
        assert copy.is_file() and copy.read_text().startswith("x")
        assert [json.loads(x)["i"] for x in lines] == [0, 1, 2]


def test_a_link_at_the_copys_name_is_replaced_not_followed(tmp_path: Path) -> None:
    outside = tmp_path / "outside.txt"
    outside.write_text("keep")
    path = tmp_path / "run-events.jsonl"
    jsonl_log.rotated(path).symlink_to(outside)
    path.write_text("x" * CAP + "\n")
    jsonl_log.append(path, {"a": 1}, max_bytes=CAP)
    assert outside.read_text() == "keep"
    assert not jsonl_log.rotated(path).is_symlink()


def _held(path: Path) -> int:
    """Another open of ``path`` holding the rotation lock, as a run that flocks the log would."""
    fd = os.open(path, os.O_RDONLY)
    fcntl.flock(fd, fcntl.LOCK_EX)
    return fd


def test_a_held_rotation_lock_never_hangs_an_append(tmp_path: Path) -> None:
    path = tmp_path / "engine-errors.jsonl"
    path.write_text("x" * CAP + "\n")
    holder = _held(path)
    try:
        started = time.monotonic()
        jsonl_log.append(path, {"a": 1}, max_bytes=CAP)
        assert time.monotonic() - started < 30  # bounded (~0.5 s), never a blocking LOCK_EX
    finally:
        os.close(holder)
    assert not jsonl_log.rotated(path).exists()  # skipped this time
    assert json.loads(path.read_text().splitlines()[-1]) == {"a": 1}  # the row went on the full file
    jsonl_log.append(path, {"a": 2}, max_bytes=CAP)  # lock free again: it rotates
    assert jsonl_log.rotated(path).exists()
    assert [json.loads(x) for x in path.read_text().splitlines()] == [{"a": 2}]


def test_with_no_flock_a_full_file_still_rotates(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    def no_flock(fd: int, op: int) -> None:
        raise OSError(errno.ENOTSUP, "no locks here")

    monkeypatch.setattr(fcntl, "flock", no_flock)
    path = tmp_path / "run-events.jsonl"
    path.write_text("x" * CAP + "\n")
    jsonl_log.append(path, {"a": 1}, max_bytes=CAP)
    assert jsonl_log.rotated(path).read_text().startswith("x")
    assert [json.loads(x) for x in path.read_text().splitlines()] == [{"a": 1}]


def test_a_lone_surrogate_is_written_as_its_escape(tmp_path: Path) -> None:
    path = tmp_path / "engine-errors.jsonl"
    jsonl_log.append(path, {"f": "/x/\udc80.py"}, max_bytes=CAP)
    assert list(jsonl_log.read(path)) == [{"f": "/x/\udc80.py"}]


# ----- the name changing under a writer, and the reader's limits ---------------------------------------------


def _open_then(monkeypatch: pytest.MonkeyPatch, path: Path, after: Any, times: int) -> list[int]:
    """Make ``jsonl_log``'s open of ``path`` run ``after()`` right after each of its first ``times`` opens:
    another writer moving or replacing the name between our open and fstat."""
    real_open = os.open
    calls: list[int] = []

    def opener(p: Any, flags: int, mode: int = 0o777) -> int:
        fd = real_open(p, flags, mode)
        if Path(p) == path and len(calls) < times:
            calls.append(fd)
            after()
        return fd

    monkeypatch.setattr(jsonl_log.os, "open", opener)
    return calls


def test_a_file_deleted_after_the_open_is_opened_again(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    path = tmp_path / "run-events.jsonl"
    path.write_text('{"old": 1}\n')
    calls = _open_then(monkeypatch, path, lambda: path.unlink(), times=1)
    jsonl_log.append(path, {"a": 1}, max_bytes=CAP)
    assert len(calls) == 1
    assert list(jsonl_log.read(path)) == [{"a": 1}]  # written to the file made again, not the deleted one


def test_a_name_that_never_holds_a_file_fails_after_its_tries(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    path = tmp_path / "run-events.jsonl"
    calls = _open_then(monkeypatch, path, lambda: path.unlink(), times=1000)
    with pytest.raises(OSError, match="no plain file after"):
        jsonl_log.append(path, {"a": 1}, max_bytes=CAP)
    assert len(calls) == jsonl_log._TRIES


def test_a_non_file_replaced_by_another_writer_is_left_alone(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    path = tmp_path / "run-events.jsonl"
    os.mkfifo(path)

    def another_writer_makes_the_file() -> None:
        path.unlink()
        path.write_text('{"theirs": 1}\n')

    _open_then(monkeypatch, path, another_writer_makes_the_file, times=1)
    jsonl_log.append(path, {"a": 1}, max_bytes=CAP)
    assert list(jsonl_log.read(path)) == [{"theirs": 1}, {"a": 1}]  # their file is written to, not removed


def test_rotation_leaves_a_name_that_no_longer_holds_the_full_file(tmp_path: Path) -> None:
    path = tmp_path / "run-events.jsonl"
    path.write_text("x" * CAP + "\n")
    fd = os.open(path, os.O_RDWR)
    try:
        os.replace(path, tmp_path / "elsewhere.jsonl")  # another writer moved it: the name is gone
        jsonl_log._rotate(path, fd, CAP)
        assert not path.exists() and not jsonl_log.rotated(path).exists()
        path.write_text("y" * CAP + "\n")  # and now a different file holds the name
        jsonl_log._rotate(path, fd, CAP)
        assert path.read_text().startswith("y") and not jsonl_log.rotated(path).exists()
    finally:
        os.close(fd)


def test_rotation_leaves_a_file_another_writer_already_emptied(tmp_path: Path) -> None:
    path = tmp_path / "run-events.jsonl"
    path.write_text('{"a": 1}\n')
    fd = os.open(path, os.O_RDWR)
    try:
        jsonl_log._rotate(path, fd, CAP)  # under the cap once the lock is held: nothing to move
    finally:
        os.close(fd)
    assert path.read_text() == '{"a": 1}\n' and not jsonl_log.rotated(path).exists()


@pytest.mark.parametrize("at_copy", ["file", "fifo"])
def test_a_failed_move_is_tried_once_more(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, at_copy: str) -> None:
    path = tmp_path / "run-events.jsonl"
    path.write_text("x" * CAP + "\n")
    copy = jsonl_log.rotated(path)
    if at_copy == "file":
        copy.write_text("old copy\n")
    else:
        os.mkfifo(copy)
    real_replace = os.replace
    failures: list[str] = []

    def flaky_replace(src: Any, dst: Any) -> None:
        if not failures:
            failures.append(str(dst))
            raise OSError(errno.EBUSY, "busy")
        real_replace(src, dst)

    monkeypatch.setattr(jsonl_log.os, "replace", flaky_replace)
    jsonl_log.append(path, {"a": 1}, max_bytes=CAP)
    assert failures == [str(copy)]
    assert copy.read_text().startswith("x")  # moved on the second try
    assert list(jsonl_log.read(path)) == [{"a": 1}]


def test_the_reader_skips_a_non_file_and_rows_that_are_not_objects(tmp_path: Path) -> None:
    path = tmp_path / "run-events.jsonl"
    os.mkfifo(jsonl_log.rotated(path))
    path.write_text('[1, 2]\n"text"\n{"a": 1}\n')
    assert list(jsonl_log.read(path)) == [{"a": 1}]


def test_the_reader_stops_at_its_budget(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    path = tmp_path / "run-events.jsonl"
    path.write_text("".join(json.dumps({"i": i}) + "\n" for i in range(10)))
    monkeypatch.setattr(jsonl_log, "MAX_READ_BYTES", 30)
    assert [r["i"] for r in jsonl_log.read(path)] == [0, 1, 2]


# ----- the runner's writer: the same rules -------------------------------------------------------------------


def _event_program() -> str:
    m = re.search(r"<<'PY' \|\| true\n(.*?)\nPY\n", LOCK_TMPL.read_text(), re.S)
    assert m
    return m.group(1)


def _shell_event(path: Path, step: str) -> None:
    subprocess.run(
        [sys.executable, "-I", "-S", "-", str(path), "end", step, "ok", "1", "0", "", "scout", "m", "1"],
        input=_event_program(),
        text=True,
        check=True,
        timeout=60,
    )


SHELL_CAP = 2 * 1024 * 1024


@pytest.mark.parametrize("filled", [False, True])
def test_the_runners_writer_survives_a_folder_at_the_copys_name(tmp_path: Path, filled: bool) -> None:
    path = tmp_path / "run-events.jsonl"
    copy = jsonl_log.rotated(path)
    copy.mkdir()
    if filled:
        (copy / "kept").write_text("x")
    with path.open("wb") as f:
        f.truncate(SHELL_CAP)
    _shell_event(path, "one")
    _shell_event(path, "two")
    steps = [json.loads(x)["step"] for x in path.read_bytes().split(b"\n") if x.startswith(b"{")]
    assert steps == ["one", "two"]
    if filled:
        assert (copy / "kept").exists()
    else:
        assert copy.is_file() and copy.stat().st_size == SHELL_CAP


def test_the_runners_writer_rotates_once_under_concurrent_runs(tmp_path: Path) -> None:
    path = tmp_path / "run-events.jsonl"
    with path.open("wb") as f:
        f.truncate(SHELL_CAP)
    program = _event_program()
    procs = [
        subprocess.Popen(
            [sys.executable, "-I", "-S", "-", str(path), "end", f"s{i}", "ok", "1", "0", "", "scout", "m", "1"],
            stdin=subprocess.PIPE,
            text=True,
        )
        for i in range(8)
    ]
    for p in procs:
        p.communicate(program, timeout=60)
    copy = jsonl_log.rotated(path)
    assert copy.stat().st_size >= SHELL_CAP  # the full file, never a small one moved over it
    steps = sorted(json.loads(x)["step"] for x in path.read_text().splitlines() if x)
    assert steps == sorted(f"s{i}" for i in range(8))


def test_the_runners_writer_never_hangs_on_a_held_lock(tmp_path: Path) -> None:
    path = tmp_path / "run-events.jsonl"
    with path.open("wb") as f:
        f.truncate(SHELL_CAP)
    holder = _held(path)
    try:
        started = time.monotonic()
        _shell_event(path, "held")  # its own timeout is 60 s; a blocking LOCK_EX would hit it
        assert time.monotonic() - started < 30  # about 0.7 s on a dev Mac
    finally:
        os.close(holder)
    assert not jsonl_log.rotated(path).exists()
    assert json.loads(path.read_bytes().split(b"\n")[-2])["step"] == "held"


def test_the_runners_writer_says_once_a_run_when_the_log_cant_be_written(tmp_path: Path) -> None:
    path = tmp_path / "run-events.jsonl"
    path.mkdir()
    (path / "kept").write_text("x")  # a folder that isn't ours to remove
    said = tmp_path / "said"

    def event(*args: str) -> None:
        with said.open("ab") as out:
            fd = out.fileno()
            os.set_inheritable(fd, True)
            subprocess.run(
                [
                    "/bin/bash",  # as the runner does; dash takes no fd number over 9
                    "-c",
                    f'exec "$@" 3>&{fd}',
                    "bash",
                    sys.executable,
                    "-I",
                    "-S",
                    "-",
                    str(path),
                    *args,
                    "",
                    "scout",
                    "m",
                    "1",
                ],
                input=_event_program(),
                text=True,
                check=True,
                timeout=60,
                pass_fds=(fd,),
                stdout=subprocess.DEVNULL,
            )

    event("start", "run", "", "", "")
    event("start", "fetch", "", "", "")
    event("end", "fetch", "ok", "1", "0")
    lines = said.read_text().splitlines()
    assert len(lines) == 1 and "run-events.jsonl can't be written" in lines[0]


# ----- a writer with its own row format ----------------------------------------


def test_rotate_if_full_moves_only_a_full_plain_file(tmp_path: Path) -> None:
    path = tmp_path / "kb-reads.jsonl"
    jsonl_log.rotate_if_full(path, max_bytes=10)  # none there: nothing made
    assert list(tmp_path.iterdir()) == []
    path.write_text('{"a": 1}\n')
    jsonl_log.rotate_if_full(path, max_bytes=100)
    assert path.exists() and not jsonl_log.rotated(path).exists()
    jsonl_log.rotate_if_full(path, max_bytes=5)
    assert not path.exists() and jsonl_log.rotated(path).read_text() == '{"a": 1}\n'
    elsewhere = tmp_path / "elsewhere"
    elsewhere.write_text("x" * 100)
    path.symlink_to(elsewhere)
    jsonl_log.rotate_if_full(path, max_bytes=5)
    assert path.is_symlink() and jsonl_log.rotated(path).read_text() == '{"a": 1}\n'


def test_the_kb_read_log_is_capped(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    from scout.kb import read_log

    monkeypatch.setattr(read_log, "MAX_BYTES", CAP)
    log = tmp_path / ".scout-logs" / read_log.LOG_NAME
    for i in range(60):
        read_log.log_event(
            tmp_path,
            reader="autonomous",
            command="kb read",
            surface=None,
            args=[str(i)],
            returned=1,
            denied=0,
            private_paths=0,
            blocked=False,
        )
    row = len(log.read_text().splitlines()[0]) + 1
    assert log.stat().st_size < CAP + row and CAP <= jsonl_log.rotated(log).stat().st_size < CAP + row
    newest = _rows(log)[-1]
    assert newest["args_hash"] == read_log.args_hash(["59"])


def test_the_kb_logs_move_aside_before_the_doctor_calls_them_uncapped() -> None:
    from scout.kb import lint, read_log
    from scout.log_retention import WARN_BYTES

    assert lint.MAX_LOG_BYTES < WARN_BYTES and read_log.MAX_BYTES < WARN_BYTES
