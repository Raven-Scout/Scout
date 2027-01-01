"""Who may ask for an undo (scout.changes.actions): an ``approval`` row and nothing else is the owner's ask, and the
switch that keeps automatic rollback off holds by itself."""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from scout.changes import actions, run_commits
from scout.changes.governance import diff_paths, undo_requested
from scout.changes.models import Signal
from scout.changes.settings import Settings, write_settings
from scout.changes.store import append_signal, vault_key
from tests.unit.test_changes_actions import (  # noqa: F401 - home, env and repo are fixtures
    NOW,
    _brain_edit,
    _cid,
    _due,
    _two_hurt_changes,
    _undo,
    env,
    home,
    repo,
)


def test_the_switch_alone_keeps_automatic_rollback_off(
    repo: Path,  # noqa: F811
    env: dict[str, str],  # noqa: F811
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Changes that could be rolled back by themselves (recorded by the broker, both hurt, calibration done, the mode
    set in the owner's file) still aren't, because ``AUTO_ROLLBACK_LIVE`` is off. Turning it on is a release decision:
    this test is meant to fail then."""
    monkeypatch.setattr(actions, "auto_eligible", lambda sha, ledger=None: True)
    _two_hurt_changes(repo)
    for mode in ("targeted", "one-at-a-time"):
        write_settings(Settings(auto_rollback=mode, calibrated_on=NOW.date()), env)
        assert _due(repo, env)["rollbacks"] == [], mode


@pytest.mark.parametrize("kind", ["dm-reply", "reaction", "verdict-wrong"])
def test_only_an_approval_asks_for_an_undo(repo: Path, env: dict[str, str], kind: str) -> None:  # noqa: F811
    """A run writes the replies and reactions it reads: one that carries an undo's reference is still not the owner's
    ask."""
    cid = _cid(_brain_edit(repo))
    append_signal(Signal(ts=NOW, kind=kind, surface="scoutctl", ref=f"undo:{cid}"), vault=repo, env=env)
    assert _due(repo, env)["rollbacks"] == []


def test_an_ask_for_a_change_that_isnt_there_is_passed_over(repo: Path, env: dict[str, str]) -> None:  # noqa: F811
    cid = _cid(_brain_edit(repo))
    _undo(repo, env, "chg-" + "0" * 12)
    _undo(repo, env, cid)
    doc = _due(repo, env)
    assert [r["id"] for r in doc["rollbacks"]] == [cid]
    assert "error" not in doc


def test_only_an_approval_excuses_an_undo_from_the_governance_check() -> None:
    signal = Signal(ts=NOW, kind="dm-reply", surface="slack-dm", ref="undo:chg-0123456789ab")
    assert not undo_requested([signal], "chg-0123456789ab")


@pytest.mark.parametrize(
    "header",
    [
        "diff --git a/SKILL.md b/../outside.md\n",
        "rename from ../outside.md\n",
        "rename to ../outside.md\n",
        "copy from ../outside.md\n",
    ],
)
def test_a_pending_change_naming_a_path_outside_the_vault_on_any_line_is_refused(header: str) -> None:
    body = "--- a/SKILL.md\n+++ b/SKILL.md\n@@ -1 +1 @@\n-old\n+new\n"
    assert diff_paths(body) == ["SKILL.md"]
    assert diff_paths(header + body) is None


def test_a_broker_commit_stopped_midway_is_never_read_as_no_commit(repo: Path) -> None:  # noqa: F811
    """Its exit code alone says "no commit was made"; the record says it can't be sure, so the commit counts as one
    that can't be named, and no undo treats the run's record as complete."""
    row = {"schema": 1, "broker": "end", "id": "b1", "run": "r1", "mode": "dreaming", "exit": 2, "uncertain": True}
    ledger = run_commits.path()
    ledger.parent.mkdir(parents=True, exist_ok=True)
    ledger.write_text(json.dumps({**row, "ts": NOW.isoformat(), "vault_key": vault_key(repo)}) + "\n")
    assert [(g.run, g.mode) for g in run_commits.read().gaps] == [("r1", "dreaming")]
