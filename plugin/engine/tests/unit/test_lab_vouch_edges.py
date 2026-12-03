"""The owner's comment record (scout.lab.vouch) where it is missing, fails while read, or holds rows that aren't
vouches. Each case vouches for nothing it can't read, and says why when the record is there but unreadable."""

from __future__ import annotations

import json
import os
from pathlib import Path

import pytest

from scout.lab import vouch


def _store() -> Path:
    path = vouch.store_path()
    path.parent.mkdir(parents=True, exist_ok=True)
    return path


def test_the_record_lives_under_the_test_home() -> None:
    assert vouch.store_path().is_relative_to(Path(os.environ["HOME"]))


def test_no_state_folder_at_all_vouches_for_nothing_without_an_error() -> None:
    assert not vouch.store_path().parent.exists()
    got = vouch.load()
    assert got.counts == {} and got.error is None


def test_only_rows_with_a_text_key_count(tmp_path: Path) -> None:
    good = vouch.key("summary-drift", "Q5", "alex", "2026-11-30 09:00", "look at wiki pages first")
    rows = [{"key": good}, {"key": 5}, {"key": None}, {"no-key": good}, {"key": good}]
    store = _store()
    store.write_text("".join(json.dumps(r) + "\n" for r in rows), encoding="utf-8")
    store.chmod(0o600)
    got = vouch.load()
    assert got.error is None and dict(got.counts) == {good: 2}


def test_a_record_that_fails_while_read_vouches_for_nothing_and_says_why(monkeypatch: pytest.MonkeyPatch) -> None:
    store = _store()
    store.write_text(json.dumps({"key": "k"}) + "\n", encoding="utf-8")
    store.chmod(0o600)

    real_fdopen = os.fdopen

    class _Failing:
        """The opened record, whose read fails (a disk error)."""

        def __init__(self, fd: int) -> None:
            self.fh = real_fdopen(fd, "rb")

        def __enter__(self) -> _Failing:
            return self

        def __exit__(self, *exc: object) -> None:
            self.fh.close()

        def fileno(self) -> int:
            return self.fh.fileno()

        def read(self) -> bytes:
            raise OSError(5, "Input/output error")

    monkeypatch.setattr(vouch.os, "fdopen", lambda fd, _mode: _Failing(fd))
    got = vouch.load()
    assert got.counts == {} and got.error == f"{store} can't be read (OSError)"


def test_must_refuses_a_folder_that_wasnt_opened() -> None:
    assert vouch._must(7) == 7
    with pytest.raises(FileNotFoundError, match="the owner's state folder"):
        vouch._must(None)


def test_a_state_folder_without_the_record_vouches_for_nothing_without_an_error() -> None:
    _store()  # the folder is there (another owner store made it); the record isn't yet
    assert not vouch.store_path().exists()
    got = vouch.load()
    assert got.counts == {} and got.error is None
