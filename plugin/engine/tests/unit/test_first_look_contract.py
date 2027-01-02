"""`scoutctl try --json` is a contract with the Mac app's setup, which shows a first look before any tool is connected.

``tests/fixtures/contract/first-look.json`` is the only copy; the app's tests read it from their bundle (#944). Set
``SCOUT_REGEN_CONTRACT=1`` to rewrite it from the builder below, never by hand, and update what
``apps/macos/ScoutTests/Onboarding/FirstLookTests.swift`` expects in the same commit.

One document per answer the app can get, each the output of the real command over made-up items: ``found`` (the dry
run that fills the list), ``nothing``, ``by_claude`` and ``claude_failed`` (after the yes), ``kept`` (the list put in
the Scout folder), and ``in_the_way`` (a folder that can't take it).
"""

from __future__ import annotations

import io
import json
import os
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

import pytest

from scout.first_run import run as run_mod
from scout.first_run.claude import Briefing, ClaudeUnavailable, Entry
from scout.first_run.mine import MineResult
from scout.first_run.model import Item, SourceReport

# Read at import: tests/conftest.py scrubs SCOUT_* from the environment before each test runs.
REGEN = os.environ.get("SCOUT_REGEN_CONTRACT") == "1"
CANONICAL = Path(__file__).resolve().parents[1] / "fixtures" / "contract" / "first-look.json"
NOW = datetime(2026, 12, 18, 12, 0, tzinfo=UTC)  # midday: the same date in nearly every time zone
APP = "example-org/app"


def _items() -> list[Item]:
    def item(id_: str, project: str, kind: str, text: str, ref: str, hours: float, repeats: int = 1) -> Item:
        return Item(project, kind, text, ref, NOW - timedelta(hours=hours), "~/made-up", repeats, id_)  # type: ignore[arg-type]

    return [
        item("s1", APP, "session_open", "finish the retry loop", 'session "finish the retry loop"', 2, 3),
        item("g1", APP, "todo", "drop the legacy flag", "app/src/cli.py:12", 30),
        item("g2", APP, "branch", 'fix-retry: 2 commits ahead of main, last "wip"', "branch fix-retry", 5),
        item("n1", "notes", "checkbox", "book the **demo** room", "notes/today.md:4", 20),
        item("n2", "notes", "checkbox", "tidy the backlog", "notes/old.md:9", 24 * 12),
    ]


def _reports() -> list[SourceReport]:
    return [
        SourceReport("sessions", [], {"sessions": 3, "projects": 1}),
        SourceReport("git", [], {"repos": 1, "todos": 1, "branches": 1}),
        SourceReport("notes", [], {"folders": 1, "files": 2, "items": 2}, unreadable=["~/Documents/Notes"]),
    ]


def _ask(items: list[Item], _now: datetime, **_k: object) -> Briefing:
    return Briefing(
        focus=[Entry("Finish the retry loop", "You asked about it three times.", ("s1", "g2"))],
        todo=[Entry("Book the demo room", "", ("n1",))],
        watching=[Entry("Tidy the backlog", "Untouched for 12 days.", ("n2",))],
        summaries={APP: "The app's retry loop is half done."},
        by="claude",
    )


def _fail(*_a: object, **_k: object) -> Briefing:
    raise ClaudeUnavailable("Claude took longer than 120 s")


def build(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> dict[str, Any]:
    items: list[Item] = _items()
    monkeypatch.setattr(run_mod, "mine", lambda _ctx: MineResult(items, _reports(), 0.1))

    def run(code: int, vault: str = "Scout", look: dict[str, Any] | None = None, **kw: Any) -> dict[str, Any]:
        if look is not None:
            kw["look"] = tmp_path / "look.json"
            kw["look"].write_text(json.dumps(look["look"]), encoding="utf-8")
        opts = run_mod.TryOptions(
            vault=tmp_path / vault, home=tmp_path, claude_home=tmp_path / ".claude", as_json=True, now=NOW, **kw
        )
        out = io.StringIO()
        assert run_mod.run_try(opts, out) == code
        return json.loads(out.getvalue())

    docs = {"found": run(0, dry_run=True, ask=_fail)}
    docs["by_claude"] = run(0, look=docs["found"], no_write=True, ask=_ask)
    docs["claude_failed"] = run(0, look=docs["found"], no_write=True, ask=_fail)
    docs["kept"] = run(0, look=docs["by_claude"], ask=_fail)
    (tmp_path / "Taken").mkdir()
    (tmp_path / "Taken" / "mine.txt").write_text("mine")
    docs["in_the_way"] = run(1, "Taken", look=docs["found"], local_only=True)
    items = []
    docs["nothing"] = run(0, dry_run=True, ask=_fail)
    return docs


def test_first_look_matches_the_shared_fixture(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    text = json.dumps(build(tmp_path, monkeypatch), indent=2, sort_keys=True, ensure_ascii=False) + "\n"
    assert str(tmp_path) not in text
    if REGEN:
        CANONICAL.write_text(text, encoding="utf-8")
    assert CANONICAL.read_text(encoding="utf-8") == text, "regenerate it with SCOUT_REGEN_CONTRACT=1 (never by hand)"
