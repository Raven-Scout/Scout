"""The run broker's queue helpers and profile build where the file system or the profile fails: a folder that
can't be listed lists nothing, a half-written entry leaves no temp file, an entry with nowhere to be kept is
removed and counted failed, a lost event never fails the drain, and a broker that never answers or whose rules
can't be built gives no profile. No sandbox; nothing here starts a broker."""

from __future__ import annotations

import os
import sys
from pathlib import Path
from typing import Any

import pytest

from scout.sandbox import broker
from scout.sandbox import profile as sbx


def _dir_fd(path: Path) -> int:
    path.mkdir(parents=True, exist_ok=True)
    return os.open(path, os.O_RDONLY)


def test_names_of_no_folder_or_one_that_cant_be_listed_are_none(tmp_path: Path) -> None:
    assert broker._names(None) == []
    plain = tmp_path / "plain"
    plain.write_text("", encoding="utf-8")
    fd = os.open(plain, os.O_RDONLY)  # a file, not a folder: listing it fails
    try:
        assert broker._names(fd) == []
    finally:
        os.close(fd)


def test_an_entry_that_cant_be_written_leaves_no_temp_file(tmp_path: Path) -> None:
    folder = tmp_path / "q"
    fd = _dir_fd(folder)
    try:
        with pytest.raises(TypeError):
            broker._write_entry(fd, "e1.json", {"bad": object()})  # not JSON: fails halfway through the write
        assert os.listdir(folder) == []
        broker._write_entry(fd, "e2.json", {"ok": 1})
        assert os.listdir(folder) == ["e2.json"]
    finally:
        os.close(fd)


def test_a_failed_entry_with_no_failed_folder_is_removed_and_counted(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    events: list[tuple[str, dict[str, Any]]] = []
    monkeypatch.setattr(broker, "_event", lambda _vault, kind, payload: events.append((kind, payload)))
    folder = tmp_path / "commit"
    (folder).mkdir()
    (folder / "e1.json").write_text("{}", encoding="utf-8")
    fd = os.open(folder, os.O_RDONLY)
    try:
        result = broker.DrainResult()
        broker._fail(tmp_path, "commit", "e1.json", {"commit": fd, broker.FAILED_DIR: None}, "refused (exit 2)", result)
    finally:
        os.close(fd)
    assert os.listdir(folder) == []  # nowhere to keep it: removed, not retried for ever
    assert (result.failed, result.reasons) == (1, ["commit: refused (exit 2)"])
    assert events == [("broker.queue_failed", {"verb": "commit", "reason": "refused (exit 2)"})]


def test_a_drain_event_that_cant_be_written_is_dropped(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    from scout import paths

    def no_logs(_vault: Path) -> Path:
        raise OSError("read-only volume")

    monkeypatch.setattr(paths, "logs_dir", no_logs)
    broker._event(tmp_path, "broker.queue_failed", {"verb": "commit"})  # no exception: the drain's result stands


def test_a_broker_that_never_answers_is_not_waited_for_past_the_deadline(tmp_path: Path) -> None:
    assert broker.wait_for(tmp_path / "no.sock", timeout=0) is False


def test_rules_that_cant_be_built_give_no_profile(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    def bad_rules(*_a: Any, **_k: Any) -> Any:
        raise sbx.ProfileError("a path the profile can't carry")

    monkeypatch.setattr(broker, "helper_has_client", lambda _vault: True)
    monkeypatch.setattr(broker, "wait_for", lambda *_a, **_k: True)
    monkeypatch.setattr(sbx, "broker_rules", bad_rules)
    with pytest.raises(broker.BrokerError, match="a path the profile can't carry"):
        broker.build_profile(tmp_path, tmp_path / "b", "(version 1)\n", env={"HOME": str(tmp_path)})


class _Lib:
    def __init__(self, answer: int) -> None:
        self.calls: list[tuple[Any, ...]] = []
        self.answer = answer

        def sandbox_check(*args: Any) -> int:
            self.calls.append(args)
            return self.answer

        self.sandbox_check = sandbox_check


@pytest.mark.parametrize(("answer", "sandboxed"), [(1, True), (0, False)])
def test_sandboxed_asks_libsystem_about_this_process(
    monkeypatch: pytest.MonkeyPatch, answer: int, sandboxed: bool
) -> None:
    import ctypes

    lib = _Lib(answer)
    monkeypatch.setattr(sys, "platform", "darwin")
    monkeypatch.setattr(ctypes, "CDLL", lambda _name: lib)
    assert broker._sandboxed() is sandboxed
    assert lib.calls == [(os.getpid(), None, 0)]


def test_not_sandboxed_where_there_is_no_sandbox(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(sys, "platform", "linux")
    assert broker._sandboxed() is False
