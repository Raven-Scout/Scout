from __future__ import annotations

import subprocess
from pathlib import Path

from typer.testing import CliRunner

from scout.cli import app
from scout.replay.events import ReplayEvent, write_events

runner = CliRunner()

EVENTS = [
    ReplayEvent(0.0, "run", {"mode": "morning-briefing", "date": "2026-12-18", "label": "demo"}),
    ReplayEvent(5.0, "read", {"connector": "linear", "what": "PROJ-1207", "error": False}),
    ReplayEvent(9.0, "end", {"duration_s": 9, "connectors": 1, "reads": 1, "claims": {}, "items": {}, "commits": 0}),
]


def _file(tmp_path: Path) -> Path:
    path = tmp_path / "replay.jsonl"
    write_events(path, EVENTS)
    return path


def test_play_file_no_color(tmp_path: Path) -> None:
    result = runner.invoke(app, ["replay", "play", str(_file(tmp_path)), "--seconds", "1"])
    assert result.exit_code == 0, result.output
    assert "\x1b" not in result.output
    assert "read   linear     PROJ-1207" in result.output


def test_play_writes_svg(tmp_path: Path) -> None:
    out = tmp_path / "a" / "replay.svg"
    result = runner.invoke(app, ["replay", "play", str(_file(tmp_path)), "--svg", str(out)])
    assert result.exit_code == 0, result.output
    assert out.read_text(encoding="utf-8").startswith("<svg")


def test_play_rejects_future_schema(tmp_path: Path) -> None:
    path = tmp_path / "replay.jsonl"
    path.write_text('{"schema_version": 9}\n', encoding="utf-8")
    result = runner.invoke(app, ["replay", "play", str(path)])
    assert result.exit_code == 1 and "schema_version 9" in result.output


def test_no_run_exits_1(tmp_path: Path) -> None:
    vault = tmp_path / "vault"
    vault.mkdir()
    subprocess.run(["git", "init", "-q", str(vault)], check=True)
    result = runner.invoke(app, ["replay", "--data-dir", str(vault)])
    assert result.exit_code == 1
    assert "no finished run with a commit" in result.output


def test_record_missing_eval_result_exits_1(tmp_path: Path) -> None:
    (tmp_path / "vault").mkdir()
    result = runner.invoke(app, ["replay", "record", "--eval-result", str(tmp_path), "-o", str(tmp_path / "x.jsonl")])
    assert result.exit_code == 1 and "no finished run" in result.output
