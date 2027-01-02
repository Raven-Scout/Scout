"""The schedule tick starts the optional usage count only when it is on and due, and never fails over it."""

from __future__ import annotations

import datetime as dt

import pytest

from scout import telemetry
from scout.scripts import schedule_tick as st

NOW = dt.datetime(2027, 1, 11, 9, 0, tzinfo=dt.UTC)


@pytest.fixture
def events(monkeypatch):
    seen: list[str] = []
    monkeypatch.setattr(st, "_emit_event", lambda _dir, **kw: seen.append(kw["kind"]))
    monkeypatch.setattr(st, "_in_a_run", lambda: False)
    return seen


def test_off_starts_nothing(tmp_path, monkeypatch, events):
    monkeypatch.setattr(telemetry, "due", lambda now: False)
    st._count_usage(log_dir=tmp_path, now=NOW, spawn=lambda: pytest.fail("started"))
    assert events == []


def test_due_starts_one(tmp_path, monkeypatch, events):
    monkeypatch.setattr(telemetry, "due", lambda now: True)
    started: list[int] = []
    st._count_usage(log_dir=tmp_path, now=NOW, spawn=lambda: started.append(1) or 1)
    assert started == [1] and events == ["telemetry.started"]


def test_never_inside_a_run(tmp_path, monkeypatch, events):
    monkeypatch.setattr(telemetry, "due", lambda now: True)
    monkeypatch.setattr(st, "_in_a_run", lambda: True)
    st._count_usage(log_dir=tmp_path, now=NOW, spawn=lambda: pytest.fail("started"))
    assert events == []


def test_a_failure_never_reaches_the_tick(tmp_path, monkeypatch, events):
    monkeypatch.setattr(telemetry, "due", lambda now: True)

    def broken() -> int:
        raise OSError("no processes left")

    st._count_usage(log_dir=tmp_path, now=NOW, spawn=broken)
    assert events == ["telemetry.spawn_failed"]


def test_the_send_is_a_detached_scoutctl_outside_the_vault(monkeypatch):
    seen: dict = {}

    class Proc:
        pid = 42

        def __init__(self, argv, **kw):
            seen.update(kw, argv=argv)

    monkeypatch.setattr(st.subprocess, "Popen", Proc)
    assert st._spawn_usage_count() == 42
    assert seen["argv"][-3:] == ["scout", "telemetry", "send"] and seen["start_new_session"] is True
    assert seen["cwd"] == str(st.Path.home())
