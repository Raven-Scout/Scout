"""scout.questions.state: snoozes and the stoplist (design D5)."""

from __future__ import annotations

import json
from datetime import date, timedelta
from pathlib import Path

import pytest

from scout.errors import QuestionError
from scout.questions import state
from scout.questions.collect import Found

TODAY = date(2026, 12, 14)


def _found(i: str = "q-aaaaaaaaaaaa") -> Found:
    return Found(
        i,
        "marker",
        "gap",
        "pick-one",
        "Which one, Alex?",
        "knowledge-base/work/a.md",
        3,
        None,
        "p",
        "work",
        None,
        None,
        None,
        None,
    )


def _file(v: Path) -> Path:
    return v / ".scout-state" / "questions.json"


def test_missing_file_is_empty(tmp_path: Path) -> None:
    s = state.load(tmp_path)
    assert s.snoozed_until("q-a", TODAY) is None and not s.stopped("q-a")


def test_snooze_until_tomorrow(tmp_path: Path) -> None:
    tomorrow = TODAY + timedelta(days=1)
    state.snooze(tmp_path, "q-a", tomorrow)
    s = state.load(tmp_path)
    assert s.snoozed_until("q-a", TODAY) == tomorrow
    assert s.snoozed_until("q-a", tomorrow) is None
    state.unsnooze(tmp_path, "q-a")
    assert state.load(tmp_path).snoozed_until("q-a", TODAY) is None
    state.unsnooze(tmp_path, "q-never")


def test_stop_and_unstop(tmp_path: Path) -> None:
    state.stop(tmp_path, _found(), today=TODAY)
    s = state.load(tmp_path)
    assert s.stopped("q-aaaaaaaaaaaa") and not s.stopped("q-b")
    doc = json.loads(_file(tmp_path).read_text(encoding="utf-8"))
    assert doc["schema_version"] == 1
    assert doc["stoplist"] == [
        {
            "id": "q-aaaaaaaaaaaa",
            "file": "knowledge-base/work/a.md",
            "question": "Which one, Alex?",
            "dismissed": "2026-12-14",
        }
    ]
    state.stop(tmp_path, _found(), today=TODAY)
    assert len(json.loads(_file(tmp_path).read_text(encoding="utf-8"))["stoplist"]) == 1
    state.unstop(tmp_path, "q-aaaaaaaaaaaa")
    assert not state.load(tmp_path).stopped("q-aaaaaaaaaaaa")


def test_unreadable_file_raises_and_is_kept(tmp_path: Path) -> None:
    _file(tmp_path).parent.mkdir(parents=True)
    _file(tmp_path).write_text("{not json", encoding="utf-8")
    with pytest.raises(QuestionError, match="questions.json"):
        state.load(tmp_path)
    with pytest.raises(QuestionError):
        state.snooze(tmp_path, "q-a", TODAY)
    assert _file(tmp_path).read_text(encoding="utf-8") == "{not json"


def test_wrong_shape_raises(tmp_path: Path) -> None:
    _file(tmp_path).parent.mkdir(parents=True)
    _file(tmp_path).write_text('{"schema_version": 1, "snoozed": {"q": "soon"}}', encoding="utf-8")
    with pytest.raises(QuestionError):
        state.load(tmp_path)


# --- the lock is this host's: the vault's .gitignore names it (review I1) -------------------------------------------


def test_the_vault_gitignore_ignores_the_questions_lock_and_keeps_the_state(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    import os
    import subprocess

    from scout.scripts.bootstrap import merge_gitignore

    for key in [k for k in os.environ if k.startswith("GIT_")]:
        monkeypatch.delenv(key)
    template = (Path(__file__).resolve().parents[3] / "templates" / ".gitignore.tmpl").read_text(encoding="utf-8")
    subprocess.run(["git", "init", "-q", str(tmp_path)], check=True)

    def ignored(rel: str) -> bool:
        done = subprocess.run(["git", "-C", str(tmp_path), "check-ignore", "--no-index", "-q", rel], check=False)
        return done.returncode == 0

    # An existing vault gets the line on upgrade (the merge is append-only), a new one from the template.
    for text in (template, merge_gitignore(".scout-state/lab.lock\n.DS_Store\n", template)):
        (tmp_path / ".gitignore").write_text(text, encoding="utf-8")
        assert ignored(".scout-state/questions.lock")
        assert not ignored(".scout-state/questions.json")


def test_a_write_prunes_the_snoozes_that_have_ended(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """Review M7: an id does not stay in the file after its date."""
    monkeypatch.setenv("SCOUT_EVAL_TODAY", TODAY.isoformat())
    state.snooze(tmp_path, "q-aaaaaaaaaaaa", TODAY + timedelta(days=1))
    state.snooze(tmp_path, "q-bbbbbbbbbbbb", TODAY + timedelta(days=3))
    monkeypatch.setenv("SCOUT_EVAL_TODAY", (TODAY + timedelta(days=1)).isoformat())
    state.snooze(tmp_path, "q-cccccccccccc", TODAY + timedelta(days=5))
    assert sorted(state.load(tmp_path).snoozed) == ["q-bbbbbbbbbbbb", "q-cccccccccccc"]
