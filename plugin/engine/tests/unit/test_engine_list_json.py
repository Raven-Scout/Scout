"""`scoutctl engine list --json` prints the staged branches as a JSON array."""

from __future__ import annotations

import json

from typer.testing import CliRunner

from scout import cli
from scout.sandbox import engine_push

runner = CliRunner()

ROW = {
    "branch": "scout/example",
    "status": "staged",
    "sha": "0123456789abcdef",
    "commits": 2,
    "diffstat": {"files": 3, "insertions": 10, "deletions": 4},
    "at": "2026-12-18T09:00:00Z",
    "where": "example-org/engine",
}


def _list_json(monkeypatch, rows):
    monkeypatch.setattr(cli, "_engine_owner_only", lambda what: {})
    monkeypatch.setattr(engine_push, "reviews", lambda env: rows)
    return runner.invoke(cli.app, ["engine", "list", "--json"])


def test_engine_list_json_is_an_empty_array_when_nothing_is_staged(monkeypatch):
    result = _list_json(monkeypatch, [])
    assert result.exit_code == 0, result.stdout + result.stderr
    assert json.loads(result.stdout) == []


def test_engine_list_json_prints_each_staged_branch(monkeypatch):
    result = _list_json(monkeypatch, [ROW])
    assert result.exit_code == 0, result.stdout + result.stderr
    assert json.loads(result.stdout) == [ROW]
