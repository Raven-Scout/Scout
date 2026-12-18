from __future__ import annotations

from pathlib import Path

import pytest

from scout.replay.events import SCHEMA_VERSION, ReplayEvent, read_events, write_events


def test_roundtrip(tmp_path: Path) -> None:
    events = [
        ReplayEvent(0.0, "run", {"mode": "morning-consolidation", "date": "2026-12-18", "label": "demo"}),
        ReplayEvent(4.04, "read", {"connector": "linear", "what": "PROJ-1240", "error": False}),
        ReplayEvent(90.0, "end", {"duration_s": 90}),
    ]
    path = tmp_path / "replay.jsonl"
    write_events(path, events)
    assert path.read_text(encoding="utf-8").splitlines()[0] == f'{{"schema_version": {SCHEMA_VERSION}}}'
    back = read_events(path)
    assert [e.kind for e in back] == ["run", "read", "end"]
    assert back[1].t == 4.0
    assert back[1].data == {"connector": "linear", "what": "PROJ-1240", "error": False}


def test_skips_malformed_lines(tmp_path: Path) -> None:
    path = tmp_path / "replay.jsonl"
    path.write_text(
        '{"schema_version": 1}\nnot json\n[1, 2]\n{"t": 1, "kind": "nope"}\n{"t": "x", "kind": "read"}\n'
        '{"t": 2, "kind": "read", "connector": "slack"}\n\n',
        encoding="utf-8",
    )
    assert [(e.t, e.kind) for e in read_events(path)] == [(2.0, "read")]


def test_rejects_future_schema(tmp_path: Path) -> None:
    path = tmp_path / "replay.jsonl"
    path.write_text('{"schema_version": 2}\n', encoding="utf-8")
    with pytest.raises(ValueError, match="schema_version 2"):
        read_events(path)
