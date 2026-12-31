"""scripts/check.py: the one command a contributor runs before pushing.

The tools it starts are stand-ins that write down how they were called, so these tests cover what it runs,
that one failure doesn't stop the rest, and what it tells the contributor to do.
"""

from __future__ import annotations

import shutil
import subprocess
import sys
from pathlib import Path

import pytest

SCRIPTS = Path(__file__).resolve().parents[4] / "scripts"

TOOL = """#!/bin/sh
echo "$(basename "$0") $*" >> "$CHECK_LOG"
case "$(basename "$0") $*" in
  *"$CHECK_FAIL"*) exit 1 ;;
esac
"""


def _git(repo: Path, *args: str) -> None:
    subprocess.run(["git", "-C", str(repo), *args], check=True, capture_output=True)


def _write(repo: Path, rel: str, text: str) -> None:
    (repo / rel).parent.mkdir(parents=True, exist_ok=True)
    (repo / rel).write_text(text, encoding="utf-8")


@pytest.fixture
def repo(tmp_path: Path) -> Path:
    r = tmp_path / "clone"
    _write(r, ".gitignore", ".venv/\n")
    _write(r, "plugin/engine/scout/__init__.py", "")
    _write(r, "plugin/engine/scout/leaf.py", "VALUE = 1\n")
    _write(r, "plugin/engine/tests/unit/test_leaf.py", "from scout import leaf\n")
    (r / "scripts").mkdir()
    shutil.copy(SCRIPTS / "affected-tests.py", r / "scripts")
    bin_dir = r / "plugin/engine/.venv/bin"
    bin_dir.mkdir(parents=True)
    for tool in ("python", "ruff", "mypy"):
        (bin_dir / tool).write_text(TOOL, encoding="utf-8")
        (bin_dir / tool).chmod(0o755)
    _git(r, "init", "-q", "-b", "main")
    _git(r, "config", "user.email", "t@example.com")
    _git(r, "config", "user.name", "t")
    _git(r, "add", "-A")
    _git(r, "commit", "-q", "-m", "base")
    return r


def _check(repo: Path, *args: str, fail: str = "nothing fails") -> tuple[int, str, list[str]]:
    log = repo.parent / "calls"
    log.write_text("", encoding="utf-8")
    proc = subprocess.run(
        [sys.executable, str(SCRIPTS / "check.py"), "--repo", str(repo), *args],
        capture_output=True,
        text=True,
        timeout=60,
        env={"PATH": "/usr/bin:/bin", "HOME": str(repo.parent), "CHECK_LOG": str(log), "CHECK_FAIL": fail},
    )
    return proc.returncode, proc.stdout + proc.stderr, log.read_text(encoding="utf-8").splitlines()


def test_a_change_gets_the_linters_and_its_closest_tests(repo: Path) -> None:
    _write(repo, "plugin/engine/scout/leaf.py", "VALUE = 2\n")
    code, out, calls = _check(repo)
    assert code == 0, out
    assert "ruff check scout tests" in calls
    assert "ruff format --check scout tests" in calls
    assert "mypy scout" in calls
    assert "python -m scout.scripts.changelog check" in calls
    assert "python -m pytest tests/unit/test_leaf.py -q -m not perf" in calls
    assert "All good" in out
    assert "No changelog fragment" in out


def test_a_failure_does_not_stop_the_other_checks_and_says_how_to_fix_it(repo: Path) -> None:
    _write(repo, "plugin/engine/scout/leaf.py", "VALUE = 2\n")
    code, out, calls = _check(repo, fail="ruff format --check")
    assert code == 1
    assert "FAILED  ruff format: scripts/check.py --fix" in out
    assert "All good" not in out
    assert any("pytest" in c for c in calls)


def test_a_failing_test_fails_the_check(repo: Path) -> None:
    _write(repo, "plugin/engine/scout/leaf.py", "VALUE = 2\n")
    code, out, _ = _check(repo, fail="pytest")
    assert code == 1
    assert "FAILED  tests:" in out


def test_fix_runs_ruff_before_checking(repo: Path) -> None:
    _, _, calls = _check(repo, "--fix")
    assert calls.index("ruff format --quiet scout tests") < calls.index("ruff check scout tests")


def test_a_docs_change_skips_mypy_and_a_changelog_note(repo: Path) -> None:
    _write(repo, "docs/guide.md", "hello\n")
    code, out, calls = _check(repo)
    assert code == 0
    assert "mypy scout" not in calls
    assert not any("pytest" in c for c in calls)
    assert "No changelog fragment" not in out


def test_a_conftest_change_does_not_start_the_whole_suite(repo: Path) -> None:
    _write(repo, "plugin/engine/tests/conftest.py", "X = 1\n")
    code, out, calls = _check(repo)
    assert code == 0
    assert not any("pytest" in c for c in calls)
    assert "A conftest.py changed" in out


def test_a_fork_is_compared_with_upstream(repo: Path) -> None:
    _git(repo, "update-ref", "refs/remotes/origin/main", "HEAD")
    assert "against origin/main" in _check(repo)[1]
    _git(repo, "update-ref", "refs/remotes/upstream/main", "HEAD")
    assert "against upstream/main" in _check(repo)[1]


def test_without_an_environment_it_says_how_to_make_one(repo: Path) -> None:
    shutil.rmtree(repo / "plugin/engine/.venv")
    code, out, _ = _check(repo)
    assert code == 2
    assert "uv venv" in out


def test_an_unknown_base_is_reported(repo: Path) -> None:
    code, out, _ = _check(repo, "--base", "no-such-branch")
    assert code == 2
    assert "no-such-branch" in out
