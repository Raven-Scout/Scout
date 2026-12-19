from __future__ import annotations

import os
import subprocess
import time
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest

from scout.first_run.model import MineContext
from scout.first_run.sources.git import discover_repos, mine_git

ME = "alex@example.com"
OTHER = "sam@example.com"


def _ctx(vault: Path | None = None) -> MineContext:
    return MineContext(
        home=Path.home(),
        claude_home=Path.home() / ".claude",
        vault=vault or Path.home() / "Scout",
        now=datetime.now(tz=UTC),
        days=14,
        deadline=time.monotonic() + 60,
    )


def _git(repo: Path, *args: str, who: str = ME, days_ago: int = 0) -> str:
    when = (datetime.now(tz=UTC) - timedelta(days=days_ago)).strftime("%Y-%m-%dT%H:%M:%S+00:00")
    env = {
        **os.environ,
        "GIT_AUTHOR_NAME": who.split("@")[0],
        "GIT_AUTHOR_EMAIL": who,
        "GIT_COMMITTER_NAME": who.split("@")[0],
        "GIT_COMMITTER_EMAIL": who,
        "GIT_AUTHOR_DATE": when,
        "GIT_COMMITTER_DATE": when,
    }
    out = subprocess.run(["git", "-C", str(repo), *args], env=env, capture_output=True, text=True, check=True)
    return out.stdout


def _repo(path: Path, *, email: str | None = ME) -> Path:
    path.mkdir(parents=True)
    _git(path, "init", "-q", "-b", "main")
    if email:
        _git(path, "config", "user.email", email)
        _git(path, "config", "user.name", "Alex")
    return path


def _commit(repo: Path, name: str, content: str, *, who: str = ME, days_ago: int = 0, msg: str = "change") -> None:
    (repo / name).write_text(content)
    _git(repo, "add", name, who=who, days_ago=days_ago)
    _git(repo, "commit", "-q", "-m", msg, who=who, days_ago=days_ago)


def test_todo_added_by_user_in_window() -> None:
    repo = _repo(Path.home() / "code" / "app")
    _commit(repo, "cli.py", "# old\n# TODO: ancient thing\nx = 1\n", days_ago=90)
    _commit(repo, "other.py", "a = 1\n# TODO: not mine, someone else\n", who=OTHER, days_ago=2)
    _commit(repo, "cli.py", "# old\n# TODO: ancient thing\n# TODO: drop the legacy flag\nx = 1\n", days_ago=1)
    report = mine_git(_ctx(), discover_repos(_ctx(), []))
    todos = [i for i in report.items if i.kind == "todo"]
    assert [i.text for i in todos] == ["drop the legacy flag"]
    assert todos[0].ref == "~/code/app/cli.py:3"
    assert todos[0].project == "app"
    assert report.name == "git"
    assert report.counts == {"repos": 1, "todos": 1, "branches": 0}


def test_removed_todo_is_not_an_item() -> None:
    repo = _repo(Path.home() / "code" / "app")
    _commit(repo, "cli.py", "# TODO: fix later\n", days_ago=3)
    _commit(repo, "cli.py", "done = True\n", days_ago=1)
    report = mine_git(_ctx(), discover_repos(_ctx(), []))
    assert [i for i in report.items if i.kind == "todo"] == []


def test_todo_text_is_redacted() -> None:
    repo = _repo(Path.home() / "code" / "app")
    _commit(repo, "cli.py", "# TODO: mail bob@example.org the token=abc123def\n", days_ago=1)
    report = mine_git(_ctx(), discover_repos(_ctx(), []))
    text = report.items[0].text
    assert "bob@example.org" not in text and "abc123def" not in text


def test_unmerged_branch() -> None:
    repo = _repo(Path.home() / "code" / "app")
    _commit(repo, "a.py", "a = 1\n", days_ago=5)
    _git(repo, "checkout", "-q", "-b", "feat/x")
    _commit(repo, "b.py", "b = 1\n", days_ago=2, msg="first")
    _commit(repo, "c.py", "c = 1\n", days_ago=1, msg="second")
    _git(repo, "checkout", "-q", "main")
    _git(repo, "branch", "merged-already")
    report = mine_git(_ctx(), discover_repos(_ctx(), []))
    branches = [i for i in report.items if i.kind == "branch"]
    assert len(branches) == 1
    assert "feat/x" in branches[0].text and "2 commits ahead" in branches[0].text
    assert report.counts["branches"] == 1


def test_no_email_skips_todos_but_keeps_branches(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("GIT_CONFIG_NOSYSTEM", "1")
    repo = _repo(Path.home() / "code" / "app", email=None)
    _commit(repo, "a.py", "a = 1\n", days_ago=5)
    _git(repo, "checkout", "-q", "-b", "feat/y")
    _commit(repo, "b.py", "# TODO: hidden\n", days_ago=1)
    report = mine_git(_ctx(), discover_repos(_ctx(), [repo]))
    kinds = {i.kind for i in report.items}
    assert kinds == {"branch"}


def test_repo_discovery(tmp_path: Path) -> None:
    home = Path.home()
    a = _repo(home / "code" / "a")
    _commit(a, "x.py", "x = 1\n", days_ago=1)
    b = _repo(home / "elsewhere" / "b")
    _commit(b, "x.py", "x = 1\n", days_ago=1)
    (b / "sub" / "deep").mkdir(parents=True)
    stale = _repo(home / "code" / "stale")
    _commit(stale, "x.py", "x = 1\n", days_ago=60)
    theirs = _repo(home / "code" / "theirs")
    _commit(theirs, "x.py", "x = 1\n", who=OTHER, days_ago=1)
    (home / "code" / "not-a-repo").mkdir()

    repos = discover_repos(_ctx(), [b / "sub" / "deep", a, b])
    assert sorted(r.name for r in repos) == ["a", "b"]
    assert len(repos) == 2


def test_repo_discovery_vault_excluded_and_linked_worktree() -> None:
    home = Path.home()
    vault = _repo(home / "Scout")
    _commit(vault, "x.md", "x\n", days_ago=1)
    (vault / "scout-config.yaml").write_text("a: 1\n")
    code_vault = _repo(home / "code" / "has-config")
    _commit(code_vault, "scout-config.yaml", "a: 1\n", days_ago=1)
    app = _repo(home / "code" / "app")
    _commit(app, "x.py", "x = 1\n", days_ago=1)
    wt = home / "wt" / "app-wt"
    _git(app, "worktree", "add", "-q", "-b", "wt-branch", str(wt))
    _commit(wt, "y.py", "y = 1\n", days_ago=0)
    repos = discover_repos(_ctx(vault=vault), [vault, wt])
    assert sorted(r.name for r in repos) == ["app", "app-wt"]


def test_repo_discovery_caps_at_25_most_recent_first() -> None:
    home = Path.home()
    for i in range(26):
        r = _repo(home / "code" / f"r{i:02d}")
        _commit(r, "x.py", "x = 1\n", days_ago=i + 1)
    repos = discover_repos(_ctx(), [])
    assert len(repos) == 25
    assert repos[0].name == "r00"
    assert "r25" not in {r.name for r in repos}


def test_git_skips_odd_repos(monkeypatch: pytest.MonkeyPatch) -> None:
    home = Path.home()
    detached = _repo(home / "code" / "detached")
    _commit(detached, "a.py", "a = 1\n", days_ago=3)
    _commit(detached, "a.py", "a = 2\n", days_ago=2)
    _git(detached, "checkout", "-q", "--detach", "HEAD~1")
    odd = _repo(home / "code" / "trunk-less")
    _git(odd, "checkout", "-q", "-b", "develop")
    _commit(odd, "a.py", "a = 1\n", days_ago=3)
    _git(odd, "checkout", "-q", "-b", "feat/z")
    _commit(odd, "b.py", "# TODO: still found\n", days_ago=1)
    ctx = _ctx()
    repos = discover_repos(ctx, [])
    report = mine_git(ctx, repos)
    assert report.skipped is None
    assert [i.text for i in report.items if i.kind == "todo"] == ["still found"]
    assert [i for i in report.items if i.kind == "branch"] == []

    monkeypatch.setenv("PATH", str(home / "nowhere"))
    assert discover_repos(ctx, []) == []
    missing = mine_git(ctx, repos)
    assert missing.skipped and "git" in missing.skipped
    assert missing.items == []
