from __future__ import annotations

import json
import os
import subprocess
import time
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest

from scout.first_run.mine import mine
from scout.first_run.model import MineContext
from scout.first_run.sources import git as git_source
from scout.first_run.sources.git import discover_repos, mine_git
from scout.sessions.cli_home import encode_dirname

ME = "alex@example.com"
OTHER = "sam@example.com"
BOT = "agent-bot@example.com"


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


def test_todo_text_is_redacted_and_one_with_a_secret_is_dropped() -> None:
    repo = _repo(Path.home() / "code" / "app")
    _commit(repo, "cli.py", "# TODO: mail bob@example.org\n# TODO: use token=abc123def\n", days_ago=1)
    _git(repo, "checkout", "-q", "-b", "feat/x")
    _commit(repo, "b.py", "b = 1\n", days_ago=1, msg="set password=hunter2fake")
    report = mine_git(_ctx(), discover_repos(_ctx(), []))
    assert [i.text for i in report.items] == ["mail [email]"]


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
    # one repository, represented by its most recently committed checkout
    assert [r.name for r in repos] == ["app-wt"]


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


def test_odd_file_names_and_plusplus_lines() -> None:
    repo = _repo(Path.home() / "code" / "app")
    _commit(repo, "name with space.py", "# TODO: spaced path\n", days_ago=1)
    _commit(repo, "café.py", "# TODO: unicode path\n", days_ago=1)
    # an added line that begins with "++ " must not be read as a file header
    _commit(repo, "inc.py", "x = 1\n++ TODO: after plusplus\n", days_ago=1)
    report = mine_git(_ctx(), discover_repos(_ctx(), []))
    refs = {i.text: i.ref for i in report.items if i.kind == "todo"}
    assert refs["spaced path"] == "~/code/app/name with space.py:1"
    assert refs["unicode path"] == "~/code/app/café.py:1"
    assert refs["after plusplus"] == "~/code/app/inc.py:2"


def test_author_match_is_exact() -> None:
    repo = _repo(Path.home() / "code" / "app", email="alex@example.com")
    _commit(repo, "a.py", "# TODO: not alex\n", who="malex@example.com", days_ago=1)
    assert mine_git(_ctx(), discover_repos(_ctx(), [])).items == []
    _commit(repo, "b.py", "# TODO: alex plus\n", who="alex@example.com", days_ago=1)
    texts = [i.text for i in mine_git(_ctx(), discover_repos(_ctx(), [])).items]
    assert texts == ["alex plus"]


def test_branches_capped_at_10_newest_first() -> None:
    repo = _repo(Path.home() / "code" / "app")
    _commit(repo, "a.py", "a = 1\n", days_ago=20)
    for i in range(12):
        _git(repo, "checkout", "-q", "-b", f"feat/b{i:02d}", "main")
        _commit(repo, f"f{i}.py", "x = 1\n", days_ago=15 - i)
    _git(repo, "checkout", "-q", "main")
    branches = [i for i in mine_git(_ctx(), discover_repos(_ctx(), [])).items if i.kind == "branch"]
    assert len(branches) == 10
    assert "feat/b11" in branches[0].text and not any("feat/b00" in b.text for b in branches)


def test_expired_deadline_runs_no_git(monkeypatch: pytest.MonkeyPatch) -> None:
    repo = _repo(Path.home() / "code" / "app")
    _commit(repo, "a.py", "# TODO: x\n", days_ago=1)
    live = _ctx()
    repos = discover_repos(live, [])
    expired = MineContext(**{**live.__dict__, "deadline": time.monotonic() - 1})
    calls: list[object] = []
    monkeypatch.setattr(git_source.subprocess, "run", lambda *a, **k: calls.append(a))
    report = mine_git(expired, repos)
    assert report.items == [] and report.skipped is None
    assert git_source._branch_items(repo, expired, "app") == []
    assert git_source._todo_items(repo, expired, "app") == []
    assert discover_repos(expired, [repo]) == []
    assert calls == []


def _session(cwd: Path, prompt: str) -> None:
    proj = Path.home() / ".claude" / "projects" / encode_dirname(str(cwd))
    proj.mkdir(parents=True, exist_ok=True)
    stamp = datetime.now(tz=UTC).strftime("%Y-%m-%dT%H:%M:%SZ")
    row = {"type": "user", "cwd": str(cwd), "timestamp": stamp, "message": {"role": "user", "content": prompt}}
    (proj / "22222222-2222-2222-2222-222222222222.jsonl").write_text(json.dumps(row) + "\n")


def test_a_worktree_is_one_project_named_after_its_main_repo() -> None:
    home = Path.home()
    app = _repo(home / "code" / "app")
    _commit(app, "x.py", "x = 1\n", days_ago=3)
    wt = home / "wt" / "app-feature"
    _git(app, "worktree", "add", "-q", "-b", "feature", str(wt))
    _commit(wt, "cli.py", "# TODO: wire the flag\n", days_ago=0)
    (wt / "TODO.md").write_text("- [ ] write the docs\n")
    _session(wt, "finish the feature branch work")

    result = mine(_ctx())

    kinds = {i.kind for i in result.items}
    assert {"session_ask", "todo", "branch", "checkbox"} <= kinds
    assert {i.project for i in result.items} == {"app"}


def test_repo_name_of_a_bare_common_dir_drops_the_suffix() -> None:
    bare = Path.home() / "srv" / "tool.git"
    bare.mkdir(parents=True)
    _git(bare, "init", "-q", "--bare")
    assert git_source.repo_name(bare) == "tool"
    plain = _repo(Path.home() / "code" / "plain")
    assert git_source.repo_name(plain) == "plain"
    assert git_source.repo_name(Path.home() / "not-a-repo") == "not-a-repo"


def test_a_session_repo_qualifies_on_anyones_commit_across_branches() -> None:
    home = Path.home()
    agent = _repo(home / "elsewhere" / "agent-made")
    _commit(agent, "a.py", "a = 1\n", who=BOT, days_ago=5)
    _git(agent, "checkout", "-q", "-b", "feat/bot")
    _commit(agent, "b.py", "b = 1\n", who=BOT, days_ago=1, msg="bot work")
    _git(agent, "checkout", "-q", "main")
    theirs = _repo(home / "code" / "theirs")
    _commit(theirs, "x.py", "x = 1\n", who=OTHER, days_ago=1)

    repos = discover_repos(_ctx(), [agent])

    assert [r.name for r in repos] == ["agent-made"]  # the code-dir repo with only others' commits stays out
    branches = [i for i in mine_git(_ctx(), repos).items if i.kind == "branch"]
    assert len(branches) == 1 and "feat/bot" in branches[0].text


def test_a_code_dir_repo_counts_the_users_commit_on_any_branch() -> None:
    side = _repo(Path.home() / "code" / "side")
    _commit(side, "a.py", "a = 1\n", days_ago=60)
    _git(side, "checkout", "-q", "-b", "feat/side")
    _commit(side, "b.py", "b = 1\n", days_ago=2)
    _git(side, "checkout", "-q", "main")
    assert [r.name for r in discover_repos(_ctx(), [])] == ["side"]
