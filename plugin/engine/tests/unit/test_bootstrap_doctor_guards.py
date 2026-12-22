"""The doctor's informational checks never break the doctor: a reader that fails, or a ledger line that isn't JSON,
gives no line rather than an exception (each is ``a bug here must not break the doctor``)."""

from __future__ import annotations

from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import pytest

from scout.scripts import bootstrap_doctor as doctor

NOW = datetime(2026, 11, 21, 12, 0, tzinfo=UTC)


def _boom(*_a: Any, **_k: Any) -> Any:
    raise RuntimeError("reader bug")


def test_broker_notes_are_silent_when_the_status_cant_be_read(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    from scout.sandbox import broker

    monkeypatch.setattr(broker, "read_status", _boom)
    assert doctor._run_broker_notes(tmp_path) == []


def test_kb_interactive_is_silent_when_the_structure_cant_be_read(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from scout.kb import structure

    monkeypatch.setattr(structure, "load_structure_config", _boom)
    assert doctor._check_kb_interactive(vault=tmp_path) == []


def test_fact_check_skips_are_silent_when_the_log_cant_be_read(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    from scout.kb import fact_check

    monkeypatch.setattr(fact_check, "recent_skips", _boom)
    assert doctor._check_fact_check_skips(vault=tmp_path, now=NOW) == []


def test_repo_sync_cache_check_is_silent_when_sync_refuses_its_state(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from scout import repo_sync

    def refused(_vault: Path) -> Any:
        raise repo_sync.RepoSyncError("state_version", "state is from a newer Scout")

    monkeypatch.setattr(repo_sync, "load_state", refused)
    assert doctor._check_repo_sync_host_cache(vault=tmp_path, now=NOW) == []


def test_run_timeouts_skip_a_ledger_line_that_isnt_json(tmp_path: Path) -> None:
    logs = tmp_path / ".scout-logs"
    logs.mkdir()
    (logs / "run-outcomes.jsonl").write_text('{"truncated": \nnot json at all\n[1, 2]\n', encoding="utf-8")
    assert doctor._check_run_timeouts(vault=tmp_path, now=NOW) == ([], [])
