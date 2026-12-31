"""Run health says when the vault's git is damaged, which stops every run's commit."""

from __future__ import annotations

import subprocess
from datetime import UTC, datetime
from pathlib import Path

import pytest

from scout import health

NOW = datetime(2026, 12, 10, 12, 0, tzinfo=UTC)


def _git(vault: Path, *args: str) -> str:
    who = ["-c", "user.name=Alex", "-c", "user.email=alex@example.org"]
    return subprocess.run(["git", *who, *args], cwd=vault, capture_output=True, text=True, check=True).stdout.strip()


@pytest.fixture
def vault(tmp_path: Path) -> Path:
    v = tmp_path / "Scout"
    v.mkdir()
    _git(v, "init", "-q", "-b", "main")
    for text in ("one\n", "two\n"):
        (v / "note.md").write_text(text, encoding="utf-8")
        _git(v, "add", ".")
        _git(v, "commit", "-q", "-m", "note")
    return v


def _found(vault: Path) -> health.Finding | None:
    found = {f.id: f for f in health.evaluate(vault, now=NOW, home=vault.parent).findings}
    return found.get("vault.git_damaged")


def _object(vault: Path, rev: str) -> Path:
    sha = _git(vault, "rev-parse", rev)
    return vault / ".git" / "objects" / sha[:2] / sha[2:]


@pytest.mark.parametrize(
    ("damaged", "what"),
    [
        ("HEAD", "its .git folder"),
        ("refs/heads/main", "its newest commit"),
        ("commit", "its newest commit"),
        ("tree", "its newest commit"),
        ("index", "its index"),
    ],
)
def test_a_file_git_left_empty_is_red(vault: Path, damaged: str, what: str) -> None:
    assert _found(vault) is None
    revs = {"commit": "HEAD", "tree": "HEAD^{tree}"}
    path = _object(vault, revs[damaged]) if damaged in revs else vault / ".git" / damaged
    path.chmod(0o644)
    path.write_bytes(b"")
    finding = _found(vault)
    assert finding is not None and finding.severity == "red" and finding.group == "broken"
    assert f"Git can't read {what} in the vault" in finding.summary


def test_a_vault_with_no_commit_yet_or_no_git_is_not_damaged(tmp_path: Path) -> None:
    assert health.damaged_git_findings(vault=tmp_path) == []
    _git(tmp_path, "init", "-q", "-b", "main")
    assert health.damaged_git_findings(vault=tmp_path) == []


@pytest.mark.parametrize("why", ["dubious ownership", "timeout"])
def test_git_that_refuses_or_hangs_is_not_called_damaged(
    vault: Path, monkeypatch: pytest.MonkeyPatch, why: str
) -> None:
    def run(argv: list[str], **_kw: object) -> subprocess.CompletedProcess[str]:
        if why == "timeout":
            raise subprocess.TimeoutExpired(argv, 10)
        return subprocess.CompletedProcess(argv, 128, "", "fatal: detected dubious ownership in repository\n")

    monkeypatch.setattr(health.subprocess, "run", run)
    assert health.damaged_git_findings(vault=vault) == []
