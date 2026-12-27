"""``scoutctl try --look``: the app's setup shows what was found, asks, then sends or keeps exactly that."""

from __future__ import annotations

import dataclasses
import io
import json
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

import pytest
from typer.testing import CliRunner

from scout import cli
from scout.first_run import claude as claude_mod
from scout.first_run import look as looks
from scout.first_run import run as run_mod
from scout.first_run.claude import Briefing, ClaudeUnavailable, Entry
from scout.first_run.model import Item

from .test_first_run_cli import _fake_mine, _fixed_items

NOW = datetime(2026, 12, 18, 11, 0, tzinfo=UTC)


def _opts(tmp_path: Path, **kw: Any) -> run_mod.TryOptions:
    base: dict[str, Any] = {
        "vault": tmp_path / "Scout",
        "home": Path.home(),
        "claude_home": Path.home() / ".claude",
        "as_json": True,
        "now": NOW,
    }
    return run_mod.TryOptions(**{**base, **kw})


def _run(opts: run_mod.TryOptions) -> tuple[int, dict[str, Any]]:
    out = io.StringIO()
    code = run_mod.run_try(opts, out)
    return code, json.loads(out.getvalue())


def _never(*_a: object, **_k: object) -> Any:
    raise AssertionError("must not run")


@pytest.fixture
def found(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> tuple[dict[str, Any], Path]:
    """A dry run's document and its look saved to a file; from here on, reading the computer fails the test."""
    _fake_mine(monkeypatch, _fixed_items())
    code, doc = _run(_opts(tmp_path, dry_run=True, ask=_never))
    assert code == 0
    monkeypatch.setattr(run_mod, "mine", _never)
    return doc, _save(tmp_path, doc)


def _save(tmp_path: Path, doc: dict[str, Any]) -> Path:
    path = tmp_path / "look.json"
    path.write_text(json.dumps(doc["look"]), encoding="utf-8")
    return path


def _says(items: list[Item], _now: datetime, **_k: object) -> Briefing:
    entry = Entry("Finish the install path", "It is half done.", (items[0].id,))
    return Briefing([entry], [], [], {items[0].project: "The app."}, "claude")


def test_the_prompt_after_the_yes_is_the_one_that_was_shown(found: tuple[dict[str, Any], Path], tmp_path: Path) -> None:
    doc, look = found
    prompts: list[str] = []

    def ask(items: list[Item], now: datetime, **_k: object) -> Briefing:
        prompts.append(claude_mod.prompt_text(claude_mod.payload(items, now)))
        return _says(items, now)

    # Hours later: every age would read differently if it were counted from now.
    code, after = _run(_opts(tmp_path, look=look, no_write=True, ask=ask, now=NOW + timedelta(hours=30)))
    assert code == 0
    assert prompts == [doc["prompt"]]
    assert after["top"] == doc["top"] and after["sources"] == doc["sources"]
    assert after["briefing_by"] == "claude"
    assert not (tmp_path / "Scout").exists()


def test_keeping_the_list_never_asks_claude_again(found: tuple[dict[str, Any], Path], tmp_path: Path) -> None:
    _, look = found
    _, after = _run(_opts(tmp_path, look=look, no_write=True, ask=_says))
    code, kept = _run(_opts(tmp_path, look=_save(tmp_path, after), ask=_never))
    assert code == 0 and kept["briefing_by"] == "claude"
    daily = (tmp_path / "Scout" / "action-items" / "action-items-2026-12-18.md").read_text()
    assert "**Finish the install path**" in daily
    assert "run scoutctl setup" not in daily and "the ones you picked in setup" in daily
    assert kept["look"] == after["look"]


def test_keeping_a_list_claude_never_saw_writes_the_local_one(
    found: tuple[dict[str, Any], Path], tmp_path: Path
) -> None:
    _, look = found
    code, kept = _run(_opts(tmp_path, look=look, local_only=True, ask=_never))
    assert code == 0 and kept["briefing_by"] == "local" and kept["look"]["briefing"] is None
    assert any(w.startswith("action-items/") for w in kept["written"])


def test_the_file_is_dated_the_day_it_is_written(found: tuple[dict[str, Any], Path], tmp_path: Path) -> None:
    _, look = found
    _, kept = _run(_opts(tmp_path, look=look, local_only=True, now=NOW + timedelta(days=1)))
    assert "action-items/action-items-2026-12-19.md" in kept["written"]


def test_a_failed_claude_step_keeps_the_look_unwritten_by_claude(
    found: tuple[dict[str, Any], Path], tmp_path: Path
) -> None:
    doc, look = found

    def fail(*_a: object, **_k: object) -> Briefing:
        raise ClaudeUnavailable("the claude CLI isn't installed")

    code, after = _run(_opts(tmp_path, look=look, no_write=True, ask=fail))
    assert code == 0 and after["claude_skipped"] == "the claude CLI isn't installed"
    assert after["look"] == doc["look"]


def _broken(doc: dict[str, Any]) -> list[Any]:
    def edit(**kw: object) -> dict[str, Any]:
        return {**doc, **kw}

    first = doc["items"][0]
    said = {"focus": [], "todo": [], "watching": [], "summaries": {}}
    return [
        [],
        {},
        edit(look_version=2),
        edit(now="2026-12-18T11:00:00"),
        edit(now=5),
        edit(items=None),
        edit(items=["x"]),
        edit(items=[{**first, "kind": "email"}]),
        edit(items=[{**first, "text": None}]),
        edit(items=[{**first, "repeats": "3"}]),
        edit(items=[first, first]),
        edit(sources=[{"name": "mail", "counts": {}, "skipped": None, "unreadable": []}]),
        edit(briefing=[]),
        edit(briefing={**said, "focus": [{"title": "x", "body": "", "ids": ["zz9"]}]}),
        edit(briefing={**said, "focus": [{"title": "x", "body": "", "ids": []}]}),
        edit(briefing={**said, "summaries": {"a": 1}}),
    ]


def test_a_damaged_look_sends_and_writes_nothing(
    found: tuple[dict[str, Any], Path], tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    doc, _ = found
    for bad in _broken(doc["look"]):
        path = tmp_path / "bad.json"
        path.write_text(json.dumps(bad), encoding="utf-8")
        assert run_mod.run_try(_opts(tmp_path, look=path, ask=_never), io.StringIO()) == 2, bad
        assert "Nothing was sent or written" in capsys.readouterr().err
    path.write_text("{", encoding="utf-8")
    assert run_mod.run_try(_opts(tmp_path, look=path, ask=_never), io.StringIO()) == 2
    assert run_mod.run_try(_opts(tmp_path, look=tmp_path / "gone", ask=_never), io.StringIO()) == 2
    assert not (tmp_path / "Scout").exists()


def test_a_look_round_trips(tmp_path: Path) -> None:
    look = looks.Look(NOW, _fixed_items(), [])
    look = dataclasses.replace(look, briefing=_says(look.items, NOW))
    path = tmp_path / "l.json"
    path.write_text(json.dumps(looks.to_doc(look)), encoding="utf-8")
    assert looks.load(path) == look


@pytest.mark.parametrize("args", [[], ["--json", "--dry-run"], ["--json", "--from-installer"]])
def test_look_is_only_for_json(args: list[str], tmp_path: Path) -> None:
    result = CliRunner().invoke(cli.app, ["try", "--look", str(tmp_path / "x"), *args])
    assert result.exit_code == 2 and "--look needs --json" in result.stderr


def test_the_claude_the_app_found_is_the_one_asked() -> None:
    seen: list[tuple[str, str]] = []

    def runner(argv: list[str], _stdin: str, *, env: dict[str, str], **_k: object) -> tuple[int, list[Any], list[str]]:
        seen.append((argv[0], env["PATH"]))
        return -15, [], []

    for claude_bin in ("/opt/tools/bin/claude", ""):
        with pytest.raises(ClaudeUnavailable):
            claude_mod.ask(_fixed_items(), NOW, runner=runner, env={"PATH": "/usr/bin"}, claude_bin=claude_bin)
    assert seen == [("/opt/tools/bin/claude", "/usr/bin:/opt/tools/bin"), ("claude", "/usr/bin")]
