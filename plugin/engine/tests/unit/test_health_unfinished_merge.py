"""Run health says when a merge left unfinished in the vault stops every run's commit."""

from __future__ import annotations

import os
import subprocess
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest

from scout import health

NOW = datetime(2026, 12, 10, 12, 0, tzinfo=UTC)


def _git(vault: Path, *args: str, ok: bool = True) -> subprocess.CompletedProcess[str]:
    who = ["-c", "user.name=Alex", "-c", "user.email=alex@example.org"]
    done = subprocess.run(["git", *who, *args], cwd=vault, capture_output=True, text=True, check=False)
    assert not ok or done.returncode == 0, done.stderr
    return done


@pytest.fixture
def vault(tmp_path: Path) -> Path:
    """Two branches that disagree about one note."""
    v = tmp_path / "Scout"
    v.mkdir()
    _git(v, "init", "-q", "-b", "main")
    for name in ("note.md", "daily.md"):
        (v / name).write_text("one\n", encoding="utf-8")
    _git(v, "add", ".")
    _git(v, "commit", "-q", "-m", "one")
    _git(v, "checkout", "-q", "-b", "other")
    (v / "note.md").write_text("two\n", encoding="utf-8")
    _git(v, "commit", "-q", "-a", "-m", "two")
    _git(v, "checkout", "-q", "main")
    (v / "note.md").write_text("three\n", encoding="utf-8")
    _git(v, "commit", "-q", "-a", "-m", "three")
    return v


def _found(vault: Path) -> health.Finding | None:
    found = {f.id: f for f in health.evaluate(vault, now=NOW, home=vault.parent).findings}
    return found.get("vault.merge_unfinished")


def _began(vault: Path, name: str, ago: timedelta) -> None:
    at = (NOW - ago).timestamp()
    os.utime(vault / ".git" / name, (at, at))


@pytest.mark.parametrize(("what", "name"), [("merge", "MERGE_HEAD"), ("cherry-pick", "CHERRY_PICK_HEAD")])
def test_one_left_for_an_hour_is_red_until_it_is_finished(vault: Path, what: str, name: str) -> None:
    assert _git(vault, what, "other", ok=False).returncode != 0
    (vault / "daily.md").write_text("a run's work\n", encoding="utf-8")
    assert "partial commit" in _git(vault, "commit", "-m", "run", "--", "daily.md", ok=False).stderr

    _began(vault, name, timedelta(minutes=50))
    assert _found(vault) is None  # the owner may be in the middle of it

    _began(vault, name, timedelta(hours=2))
    finding = _found(vault)
    assert finding is not None and finding.severity == "red" and f"A git {what} " in finding.summary
    assert finding.since == NOW - timedelta(hours=2)

    _git(vault, "add", "note.md")
    _git(vault, "commit", "-q", "-m", "finished")
    assert _found(vault) is None


def test_a_vault_that_is_no_git_repository_says_nothing(tmp_path: Path) -> None:
    assert health.unfinished_merge_findings(vault=tmp_path, now=NOW) == []
