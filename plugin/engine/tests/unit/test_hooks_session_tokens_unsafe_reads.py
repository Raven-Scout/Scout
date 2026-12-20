"""What the session-tokens Stop hook reads from a folder a run can write is never waited on or followed.

Any run can write `.scout-logs`, so at the name of the session's saved offset, or of the usage tracker, it can put
a FIFO (a plain read blocks the Stop until the hook's own timeout), a link (to another file, or a device that never
ends), a folder, or a file far too large. Each is read as no saved state, promptly, and what a link points at is
left as it was. The transcript is a path Claude Code gives, so a link to it is followed, but a FIFO found there is
still refused.
"""

from __future__ import annotations

import io
import json
import os
import stat
import threading
import tracemalloc
from collections.abc import Callable, Iterable
from contextlib import suppress
from pathlib import Path
from typing import Any

import pytest

from scout.changes import reliance
from scout.hooks import run_context, session_tokens

MODEL = "claude-opus-5"
WITHIN_S = 3.0


@pytest.fixture(autouse=True)
def tracker(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> Path:
    """A runner-labelled session (so no reliance pass) writing to a tracker under tmp_path."""
    path = tmp_path / "logs" / "session-tokens.jsonl"
    monkeypatch.setenv("SCOUT_MODE", "manual")
    monkeypatch.setenv("SESSION_TOKENS_TRACKER", str(path))
    monkeypatch.setattr(session_tokens, "_POLL_ATTEMPTS", 1)
    monkeypatch.setattr(session_tokens, "_POLL_INTERVAL_S", 0.0)
    return path


def _promptly(call: Callable[[], Any], *, unblock: Iterable[Path] = ()) -> Any:
    """``call()``'s result, failing (not hanging) the test when it is still running after ``WITHIN_S``.

    A read stuck on a FIFO is let go by opening the FIFO for writing and closing it, so a failing test ends.
    """
    result: dict[str, Any] = {}

    def target() -> None:
        try:
            result["value"] = call()
        except BaseException as e:  # noqa: BLE001 - re-raised in the test's thread
            result["error"] = e

    worker = threading.Thread(target=target, daemon=True)
    worker.start()
    worker.join(WITHIN_S)
    if worker.is_alive():
        for fifo in unblock:
            with suppress(OSError):
                os.close(os.open(fifo, os.O_WRONLY | os.O_NONBLOCK))
        worker.join(WITHIN_S)
        pytest.fail(f"still blocked after {WITHIN_S}s")
    if "error" in result:
        raise result["error"]
    return result.get("value")


def _message(n: int) -> str:
    usage = {
        "input_tokens": 10 + n,
        "output_tokens": 100,
        "cache_read_input_tokens": 0,
        "cache_creation_input_tokens": 0,
    }
    row = {"type": "assistant", "message": {"id": f"msg_{n:04d}", "model": MODEL, "role": "assistant", "usage": usage}}
    return json.dumps(row) + "\n"


def _transcript(path: Path, turns: int) -> Path:
    path.write_text("".join(_message(n) for n in range(turns)), encoding="utf-8")
    return path


def _stop(transcript: Path, session_id: str = "sess-a") -> Any:
    body = {"session_id": session_id, "transcript_path": str(transcript), "cwd": "/work"}
    return session_tokens.run(stdin=io.StringIO(json.dumps(body)))


def _state(tracker: Path, session_id: str = "sess-a") -> Path:
    path = session_tokens._state_path(tracker, session_id)
    assert path is not None
    return path


def _saved_doc(tracker: Path, tmp_path: Path) -> bytes:
    """A real saved offset, as a Stop of another session writes it."""
    _stop(_transcript(tmp_path / "other.jsonl", 2), "sess-other")
    data = _state(tracker, "sess-other").read_bytes()
    assert json.loads(data)["v"] == session_tokens._STATE_VERSION
    return data


def _kind(path: Path) -> str:
    mode = os.lstat(path).st_mode
    return "fifo" if stat.S_ISFIFO(mode) else "link" if stat.S_ISLNK(mode) else "dir" if stat.S_ISDIR(mode) else "file"


KINDS = ["fifo", "link-to-a-file", "link-to-a-fifo", "folder", "oversized", "nested-too-deep"]


def _plant(kind: str, at: Path, tmp_path: Path, doc: bytes, monkeypatch: pytest.MonkeyPatch) -> tuple[Path, list[Path]]:
    """Put ``kind`` at ``at``; return what a link there points at (else ``at``) and the FIFOs a hang would block on."""
    outside = tmp_path / "outside"
    outside.mkdir(exist_ok=True)
    at.parent.mkdir(parents=True, exist_ok=True)
    if kind == "fifo":
        os.mkfifo(at)
        return at, [at]
    if kind == "link-to-a-file":
        target = outside / "sess-a.offset.json"
        target.write_bytes(doc)  # a valid saved offset: only the link keeps it from being read
        at.symlink_to(target)
        return target, []
    if kind == "link-to-a-fifo":
        target = outside / "pipe"
        os.mkfifo(target)
        at.symlink_to(target)
        return target, [target]
    if kind == "folder":
        at.mkdir()
        (at / "inside").write_text("kept", encoding="utf-8")
        return at, []
    if kind == "oversized":
        monkeypatch.setattr(session_tokens, "_STATE_MAX_BYTES", len(doc) - 1)
        at.write_bytes(doc)
        return at, []
    assert kind == "nested-too-deep"
    at.write_bytes(b"[" * 100_000 + b"]" * 100_000)
    return at, []


def _snapshot(path: Path) -> tuple[str, bytes | list[str] | None]:
    kind = _kind(path)
    if kind == "file":
        return kind, path.read_bytes()
    if kind == "dir":
        return kind, sorted(p.name for p in path.iterdir())
    return kind, None


# -- the saved offset ------------------------------------------------------------------


@pytest.mark.parametrize("kind", KINDS)
def test_an_offsets_file_that_isnt_a_plain_small_file_is_no_state(
    tracker: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, kind: str
) -> None:
    doc = _saved_doc(tracker, tmp_path)
    state = _state(tracker)
    target, fifos = _plant(kind, state, tmp_path, doc, monkeypatch)
    before = _snapshot(target)

    assert _promptly(lambda: session_tokens._load_state(state), unblock=fifos) is None
    assert _snapshot(target) == before


def test_the_offsets_file_a_link_pointed_at_is_itself_a_valid_state(tracker: Path, tmp_path: Path) -> None:
    """So the refusal above is the link's doing, not the file's."""
    doc = _saved_doc(tracker, tmp_path)
    elsewhere = tmp_path / "elsewhere"
    elsewhere.mkdir()
    (elsewhere / "sess-a.offset.json").write_bytes(doc)
    assert session_tokens._load_state(elsewhere / "sess-a.offset.json") is not None


def _sized(monkeypatch: pytest.MonkeyPatch, size: int) -> None:
    """fstat reports ``size`` for every file: what it said before the file grew."""
    real = os.fstat

    def looked_at_earlier(fd: int) -> os.stat_result:
        fields = list(real(fd)[:10])
        fields[stat.ST_SIZE] = size
        return os.stat_result(fields)

    monkeypatch.setattr(session_tokens.os, "fstat", looked_at_earlier)


def test_an_offsets_file_that_grows_past_the_cap_while_it_is_read_is_no_state(
    tracker: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    doc = _saved_doc(tracker, tmp_path)
    state = _state(tracker)
    state.write_bytes(doc)
    monkeypatch.setattr(session_tokens, "_STATE_MAX_BYTES", len(doc) - 1)
    _sized(monkeypatch, len(doc) - 1)  # at the cap when looked at, past it when read
    assert session_tokens._load_state(state) is None


def test_an_offsets_file_that_grows_while_it_is_read_is_cut_short_and_no_state(
    tracker: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    doc = _saved_doc(tracker, tmp_path)
    state = _state(tracker)
    state.write_bytes(doc)
    _sized(monkeypatch, len(doc) // 2)
    assert session_tokens._load_state(state) is None


def test_loading_a_small_offset_allocates_about_its_size_not_the_cap(tracker: Path, tmp_path: Path) -> None:
    """read(n) allocates n bytes up front, so the read asks for the file's size, not ``_STATE_MAX_BYTES``."""
    doc = _saved_doc(tracker, tmp_path)
    tracemalloc.start()
    try:
        assert session_tokens._load_state(_state(tracker, "sess-other")) is not None
        _, peak = tracemalloc.get_traced_memory()
    finally:
        tracemalloc.stop()
    assert peak < 1024 * 1024 + 20 * len(doc)


def test_an_offsets_folder_that_is_a_fifo_is_no_state(tracker: Path) -> None:
    folder = session_tokens._state_dir(tracker)
    folder.parent.mkdir(parents=True)
    os.mkfifo(folder)
    assert _promptly(lambda: session_tokens._load_state(_state(tracker)), unblock=[folder]) is None
    assert _kind(folder) == "fifo"


@pytest.mark.parametrize("kind", KINDS)
def test_a_stop_finds_no_saved_offset_reads_in_full_and_returns_promptly(
    tracker: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, kind: str
) -> None:
    doc = _saved_doc(tracker, tmp_path)
    target, fifos = _plant(kind, _state(tracker), tmp_path, doc, monkeypatch)
    before = _snapshot(target)

    transcript = _transcript(tmp_path / "t.jsonl", 3)
    event = _promptly(lambda: _stop(transcript), unblock=fifos)

    assert event is not None and event.payload["num_turns"] == 3
    rows = [json.loads(line) for line in tracker.read_text(encoding="utf-8").splitlines()]
    assert {r["session_id"]: r["num_turns"] for r in rows}["sess-a"] == 3
    # What a link points at, and a folder, are as they were. A FIFO or a file at the name itself may be replaced by
    # the offset this Stop saves (a rename over the name, never a write into what was there).
    if kind.startswith("link") or kind == "folder":
        assert _snapshot(target) == before


def test_a_saved_offset_too_large_to_read_back_is_not_saved(
    tracker: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(session_tokens, "_STATE_MAX_BYTES", 64)
    _stop(_transcript(tmp_path / "t.jsonl", 3))
    assert not _state(tracker).exists()


# -- the usage tracker -----------------------------------------------------------------


def _usage_row(session_id: str, spent: float) -> str:
    row = {"source": session_tokens.USAGE_SOURCE, "session_id": session_id, "budget_spent": spent}
    return json.dumps(row) + "\n"


@pytest.mark.parametrize("kind", ["fifo", "link-to-a-file", "link-to-a-fifo", "folder"])
def test_a_usage_tracker_that_isnt_a_plain_file_is_neither_waited_on_nor_followed(tmp_path: Path, kind: str) -> None:
    vault = tmp_path / "vault"
    usage = vault / ".scout-logs" / "usage-tracker.jsonl"
    usage.parent.mkdir(parents=True)
    outside = tmp_path / "outside"
    outside.mkdir()
    fifos: list[Path] = []
    target = usage
    if kind == "fifo":
        os.mkfifo(usage)
        fifos = [usage]
    elif kind == "link-to-a-file":
        target = outside / "usage.jsonl"
        target.write_text(_usage_row("sess-a", 0.5), encoding="utf-8")
        usage.symlink_to(target)
    elif kind == "link-to-a-fifo":
        target = outside / "pipe"
        os.mkfifo(target)
        usage.symlink_to(target)
        fifos = [target]
    else:
        usage.mkdir()
    before = _snapshot(target)

    added = _promptly(
        lambda: session_tokens.record_run_cost(vault, mode="research", session_id="sess-a", cost_usd=1.0, model=MODEL),
        unblock=fifos,
    )

    if kind != "fifo":  # a FIFO at the name itself is replaced (below); one behind a link is never touched
        assert _snapshot(target) == before  # never waited on, read or written through
    if kind == "folder":
        assert added == 0.0  # a folder can't be replaced: nothing written
    else:
        # Read as no earlier rows; the append (scout.jsonl_log, #939) puts a plain file at the name in place of
        # the link or FIFO, so the session's spend still reaches the budget gate.
        assert added == 1.0
        assert usage.is_file() and not usage.is_symlink()
        assert [json.loads(line)["budget_spent"] for line in usage.read_text().splitlines()] == [1.0]


def test_a_usage_line_nested_too_deep_is_skipped_not_raised(tmp_path: Path) -> None:
    vault = tmp_path / "vault"
    usage = vault / ".scout-logs" / "usage-tracker.jsonl"
    usage.parent.mkdir(parents=True)
    usage.write_text("[" * 100_000 + "]" * 100_000 + "\n" + _usage_row("sess-a", 0.25), encoding="utf-8")

    added = session_tokens.record_run_cost(vault, mode="research", session_id="sess-a", cost_usd=1.0, model=MODEL)

    assert added == 0.75


def test_a_bad_byte_in_the_usage_tracker_spoils_only_its_own_line(tmp_path: Path) -> None:
    vault = tmp_path / "vault"
    usage = vault / ".scout-logs" / "usage-tracker.jsonl"
    usage.parent.mkdir(parents=True)
    rows = _usage_row("sess-a", 0.25).encode()
    usage.write_bytes(rows + b'{"source": "\xff"}\n' + rows)

    added = session_tokens.record_run_cost(vault, mode="research", session_id="sess-a", cost_usd=1.0, model=MODEL)

    assert added == 0.5  # both rows counted: the bad byte did not end the sum


# -- the transcript, read by the hook, its run-context and its reliance pass ------------


def test_a_transcript_line_nested_too_deep_does_not_stop_the_mode_being_read(tmp_path: Path) -> None:
    prompt = {"type": "user", "message": {"role": "user", "content": "You are Scout running in RESEARCH mode."}}
    transcript = tmp_path / "t.jsonl"
    transcript.write_text("[" * 200_000 + "]" * 200_000 + "\n" + json.dumps(prompt) + "\n", encoding="utf-8")

    assert run_context.mode_from_prompt(transcript) == "research"


def _readers(path: Path) -> dict[str, Callable[[], object]]:
    return {
        "usage": lambda: session_tokens._read_usage(path, None).entries,
        "run-context": lambda: run_context.mode_from_prompt(path),
        "reliance": lambda: list(reliance._rows(path)),
    }


@pytest.mark.parametrize("reader", ["usage", "run-context", "reliance"])
@pytest.mark.parametrize("linked", [False, True])
def test_a_fifo_at_the_transcript_is_not_waited_on(tmp_path: Path, reader: str, linked: bool) -> None:
    fifo = tmp_path / "pipe"
    os.mkfifo(fifo)
    path = fifo
    if linked:
        path = tmp_path / "t.jsonl"
        path.symlink_to(fifo)

    assert _promptly(_readers(path)[reader], unblock=[fifo]) in ([], None)
    assert _kind(fifo) == "fifo"


def test_a_transcript_behind_a_link_is_still_read(tmp_path: Path) -> None:
    real = _transcript(tmp_path / "real.jsonl", 2)
    linked = tmp_path / "t.jsonl"
    linked.symlink_to(real)
    assert len(session_tokens._read_usage(linked, None).entries) == 2
    assert len(list(reliance._rows(linked))) == 2
