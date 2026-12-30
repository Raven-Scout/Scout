"""``scoutctl try`` when something on the machine is broken: one bad source, folder or reply never costs the rest."""

from __future__ import annotations

import os
import subprocess
import time
from collections.abc import Iterator
from contextlib import contextmanager
from datetime import UTC, datetime, timedelta, timezone
from pathlib import Path
from typing import Any

import pytest

from scout.first_run import claude, write
from scout.first_run import mine as mine_module
from scout.first_run.claude import Briefing, ClaudeUnavailable, Entry, parse_reply
from scout.first_run.model import Item, MineContext, SourceReport
from scout.first_run.run import _source_line
from scout.first_run.sources import git as git_source
from scout.first_run.sources import sessions as sessions_source
from scout.first_run.sources.git import discover_repos
from scout.first_run.sources.notes import mine_notes
from scout.first_run.sources.sessions import mine_sessions, session_cwds
from scout.first_run.write import TargetState, target_state, write_vault
from tests.unit.first_run_helpers import own_repo
from tests.unit.sessions_helpers import claude_home, write_transcript

NOW = datetime(2026, 12, 18, 12, 0, tzinfo=UTC)
CWD = "/Users/alex/code/example-repo"
ENC = "-Users-alex-code-example-repo"

needs_permissions = pytest.mark.skipif(os.geteuid() == 0, reason="root ignores file permissions")


def _ctx() -> MineContext:
    return MineContext(
        home=Path.home(),
        claude_home=claude_home(),
        vault=Path.home() / "Scout",
        now=datetime.now(tz=UTC),
        days=14,
        deadline=time.monotonic() + 60,
    )


def _item(id_: str = "g1", project: str = "app") -> Item:
    return Item(project=project, kind="todo", text="fix it", ref="app/x.py:1", at=NOW, path="/x", id=id_)


def _raise(*_a: Any, **_k: Any) -> Any:
    raise RuntimeError("boom")


@contextmanager
def _locked(path: Path) -> Iterator[None]:
    path.chmod(0)
    try:
        yield
    finally:
        path.chmod(0o700)


def _note(path: Path, text: str) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text)
    return path


def _init(repo: Path) -> Path:
    repo.mkdir(parents=True)
    env = {**os.environ, "GIT_AUTHOR_NAME": "Alex", "GIT_COMMITTER_NAME": "Alex"}
    env |= {"GIT_AUTHOR_EMAIL": "alex@example.com", "GIT_COMMITTER_EMAIL": "alex@example.com"}
    for args in (
        ["init", "-q", "-b", "main"],
        ["config", "user.email", "alex@example.com"],
        ["commit", "-q", "--allow-empty", "-m", "start"],
    ):
        subprocess.run(["git", "-C", str(repo), *args], env=env, check=True, capture_output=True)
    return repo


# --- one source fails, the others still report -------------------------------------------------------------------


def test_a_crashing_sessions_source_leaves_the_others(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(mine_module, "mine_sessions", _raise)
    monkeypatch.setattr(mine_module, "discover_repos", lambda ctx, roots: [])
    monkeypatch.setattr(mine_module, "mine_git", lambda ctx, repos, roots: SourceReport("git", [_item()], {"repos": 1}))
    monkeypatch.setattr(mine_module, "mine_notes", lambda ctx, repos: SourceReport("notes", [], {}))
    result = mine_module.mine(_ctx())
    assert [(r.name, r.skipped) for r in result.reports] == [
        ("sessions", "error: RuntimeError"),
        ("git", None),
        ("notes", None),
    ]
    assert [i.text for i in result.items] == ["fix it"]


def test_failing_repo_discovery_keeps_the_sessions(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(mine_module, "mine_sessions", lambda ctx: SourceReport("sessions", [_item("s1")], {}))
    monkeypatch.setattr(mine_module, "discover_repos", _raise)
    result = mine_module.mine(_ctx())
    assert [r.skipped for r in result.reports] == [None, "error: RuntimeError", "error: RuntimeError"]
    assert len(result.items) == 1


# --- git ---------------------------------------------------------------------------------------------------------


def test_no_repos_without_git_or_when_git_cannot_start(monkeypatch: pytest.MonkeyPatch) -> None:
    repo = _init(Path.home() / "code" / "app")
    assert discover_repos(_ctx(), [repo]) == [repo.resolve()]
    with monkeypatch.context() as m:
        m.setattr(git_source.shutil, "which", lambda name: None)
        assert discover_repos(_ctx(), [repo]) == []

    def no_exec(*_a: Any, **_k: Any) -> Any:
        raise FileNotFoundError("git")

    with monkeypatch.context() as m:
        m.setattr(git_source.subprocess, "run", no_exec)
        assert discover_repos(_ctx(), [repo]) == []


@needs_permissions
def test_scan_skips_vendored_and_unreadable_folders() -> None:
    code = Path.home() / "code"
    repo = _init(code / "app")
    _init(code / "node_modules" / "dep")
    locked = code / "locked"
    locked.mkdir()
    with _locked(locked):
        found = discover_repos(_ctx(), [Path.home() / "gone"])
    assert found == [repo.resolve()]


@needs_permissions
@pytest.mark.parametrize("group", ["", "org"], ids=["level-1", "level-2"])
def test_one_locked_neighbour_never_hides_the_other_repos(tmp_path: Path, group: str) -> None:
    """A link that leads into a locked folder, and a locked folder itself, beside a repo at either scan level."""
    base = Path.home() / "code" / group
    repo = _init(base / "app")
    outside = tmp_path / "outside"
    (outside / "inner").mkdir(parents=True)
    (base / "a-link").symlink_to(outside / "inner")
    locked = base / "b-locked"
    locked.mkdir()
    with _locked(outside), _locked(locked):
        assert discover_repos(_ctx(), []) == [repo.resolve()]


@needs_permissions
def test_unreadable_sessions_do_not_cost_git_and_notes() -> None:
    _init(Path.home() / "code" / "app")
    _note(Path.home() / "notes" / "a.md", "- [ ] call Priya\n")
    root = claude_home()
    root.mkdir(parents=True, exist_ok=True)
    with _locked(root):
        result = mine_module.mine(_ctx())
    sessions, git_report, notes = result.reports
    assert sessions.unreadable == ["~/.claude/projects"] and sessions.items == []
    assert git_report.counts["repos"] == 1 and git_report.skipped is None
    assert [i.text for i in notes.items] == ["call Priya"]


def test_failing_session_folders_do_not_cost_git_and_notes(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(mine_module, "session_cwds", _raise)
    _note(Path.home() / "notes" / "a.md", "- [ ] call Priya\n")
    assert [r.skipped for r in mine_module.mine(_ctx()).reports] == [None, None, None]


@needs_permissions
def test_a_folder_that_cannot_be_listed_is_named_not_counted_as_empty() -> None:
    code, notes = Path.home() / "code", Path.home() / "notes"
    code.mkdir()
    notes.mkdir()
    with _locked(code), _locked(notes):
        reports = {r.name: r for r in mine_module.mine(_ctx()).reports}
    assert reports["git"].unreadable == ["~/code"]
    assert reports["notes"].unreadable == ["~/notes"]  # once, though ~/Notes is the same folder here
    assert _source_line(reports["notes"], 14) == ("Notes", "couldn't read ~/notes")
    partial = SourceReport("git", [_item()], {"repos": 1, "todos": 1}, unreadable=["~/work"])
    assert _source_line(partial, 14)[1].endswith("0 open branches · couldn't read ~/work")


# --- notes -------------------------------------------------------------------------------------------------------


def test_notes_outside_home_with_dangling_and_twin_files(tmp_path_factory: pytest.TempPathFactory) -> None:
    repo = own_repo(tmp_path_factory.mktemp("elsewhere") / "work")
    todo = _note(repo / "TODO.md", "- [ ] book the venue\n")
    os.link(todo, repo / "ROADMAP.md")  # the same file under a second name counts once
    vault = Path.home() / "notes"
    _note(vault / "a.md", "- [ ] call Priya\n")
    (vault / "dangling.md").symlink_to(vault / "missing.md")
    report = mine_notes(_ctx(), [repo])
    assert sorted(i.text for i in report.items) == ["book the venue", "call Priya"]


@needs_permissions
def test_a_locked_repo_or_session_folder_is_named_once() -> None:
    home = Path.home()
    locked = [home / "code" / "app", home / "code" / "example-org" / "api", home / "elsewhere"]
    for repo in locked:
        _init(repo)
    _init(home / "code" / "open")
    sessions = home / ".claude" / "projects" / "-tmp-app"
    sessions.mkdir(parents=True)
    with _locked(locked[0]), _locked(locked[1] / ".git"), _locked(locked[2]), _locked(sessions):
        git = git_source.mine_git(_ctx(), [], [locked[2], locked[0]])
        assert git.unreadable == ["~/code/app", "~/code/example-org/api/.git", "~/elsewhere"]
        assert sessions_source.mine_sessions(_ctx()).unreadable == ["~/.claude/projects/-tmp-app"]
    assert git_source.mine_git(_ctx(), [], [locked[2]]).unreadable == []


def test_an_unreadable_folder_does_not_cost_the_other_notes() -> None:
    vault = Path.home() / "notes"
    _note(vault / "a.md", "- [ ] call Priya\n")
    locked = vault / "locked"
    locked.mkdir()
    with _locked(locked):
        report = mine_notes(_ctx(), [])
    assert [i.text for i in report.items] == ["call Priya"]


# --- sessions ----------------------------------------------------------------------------------------------------


def _user(text: str) -> dict[str, Any]:
    stamp = "2026-12-18T10:00:00Z"
    return {"type": "user", "cwd": CWD, "timestamp": stamp, "message": {"role": "user", "content": text}}


@needs_permissions
def test_an_unreadable_transcript_is_skipped() -> None:
    write_transcript(claude_home(), ENC, "11111111-1111-4111-8111-111111111111", [_user("finish the install path")])
    bad = write_transcript(
        claude_home(), ENC, "22222222-2222-4222-8222-222222222222", [_user("you can't read this one")]
    )
    with _locked(bad):
        report = mine_sessions(_ctx())
    assert [i.text for i in report.items] == ["finish the install path"]


@needs_permissions
def test_a_session_folder_that_cannot_be_checked_is_left_out(tmp_path: Path) -> None:
    ok, parent = tmp_path / "ok", tmp_path / "locked"
    ok.mkdir()
    (parent / "work").mkdir(parents=True)
    for n, cwd in enumerate((ok, parent / "work"), 1):
        row = {**_user("finish the install path"), "cwd": str(cwd)}
        write_transcript(claude_home(), f"-x-{n}", f"{n}1111111-1111-4111-8111-111111111111", [row])
    with _locked(parent):
        assert session_cwds(_ctx()) == [ok]
        report = mine_sessions(_ctx())
    assert report.counts["sessions"] == 1  # only the one that could be checked
    assert report.unreadable == [sessions_source._display_folder(parent, _ctx())]  # left out, but named


@needs_permissions
def test_a_session_folder_that_is_locked_itself_is_named(tmp_path: Path) -> None:
    folder = tmp_path / "locked"
    folder.mkdir()
    write_transcript(
        claude_home(), "-x", "11111111-1111-4111-8111-111111111111", [{**_user("x" * 20), "cwd": str(folder)}]
    )
    with _locked(folder):
        assert mine_sessions(_ctx()).unreadable == [sessions_source._display_folder(folder, _ctx())]


@needs_permissions
def test_a_repo_above_a_session_folder_with_a_locked_git_is_named() -> None:
    repo = _init(Path.home() / "clients" / "two")
    (repo / "sub").mkdir()
    with _locked(repo / ".git"):
        report = git_source.mine_git(_ctx(), [], [repo / "sub"])
    assert report.unreadable == ["~/clients/two/.git"]


def test_mine_hands_the_session_folders_to_the_git_source(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    seen: list[object] = []
    monkeypatch.setattr(mine_module, "session_cwds", lambda _ctx: [tmp_path])
    monkeypatch.setattr(mine_module, "discover_repos", lambda _ctx, _cwds: [])

    def mine_git(_ctx: MineContext, _repos: list[Path], roots: list[Path]) -> SourceReport:
        seen.append(roots)
        return SourceReport("git", [], {})

    monkeypatch.setattr(mine_module, "mine_git", mine_git)
    mine_module.mine(_ctx())
    assert seen == [[tmp_path]]


def test_a_session_whose_tail_cannot_be_read_counts_as_an_ask(monkeypatch: pytest.MonkeyPatch) -> None:
    write_transcript(claude_home(), ENC, "11111111-1111-4111-8111-111111111111", [_user("finish the install path")])

    def unreadable(*_a: Any) -> bool:
        raise OSError("gone")

    monkeypatch.setattr(sessions_source, "_ends_on_question", unreadable)
    assert [i.kind for i in mine_sessions(_ctx()).items] == ["session_ask"]


# --- Claude's reply ----------------------------------------------------------------------------------------------


def test_junk_entries_are_dropped_one_by_one() -> None:
    reply = """{"focus": "not a list",
      "todo": ["not an entry", {"title": " ", "ids": ["g1"]}, {"title": "no ids"}, {"title": "**", "ids": ["g1"]},
               {"title": "Fix it", "body": 7, "ids": ["g1", 3, "zz"]}]}"""
    briefing = parse_reply(reply, {"g1"})
    assert briefing.focus == []
    assert briefing.todo == [Entry("Fix it", "", ("g1",))]


@pytest.mark.parametrize("reply", ["no json at all", "} backwards {", '{"other": []}'])
def test_a_reply_without_a_briefing_is_refused(reply: str) -> None:
    with pytest.raises(ValueError):
        parse_reply(reply, {"g1"})


def test_nothing_to_summarise_never_starts_claude() -> None:
    with pytest.raises(ClaudeUnavailable, match="nothing to summarise"):
        claude.ask([], NOW, runner=_raise)


# --- the folder --------------------------------------------------------------------------------------------------


@needs_permissions
def test_an_unreadable_folder_is_never_a_target(tmp_path: Path) -> None:
    vault = tmp_path / "vault"
    vault.mkdir()
    with _locked(vault):
        assert target_state(vault) is TargetState.FOREIGN


def test_a_page_the_user_deleted_is_forgotten_on_the_next_run(tmp_path: Path) -> None:
    vault = tmp_path / "vault"
    zone = timezone(timedelta(hours=1), "CET")

    def run(items: list[Item]) -> None:
        briefing = Briefing([], [Entry("Fix it", "", (items[0].id,))], [], {}, "local")
        write_vault(vault, briefing, items, [SourceReport("git", items, {})], now=NOW, tz=zone, engine_version="9.9.9")

    run([_item("g1", "app"), _item("g2", "old")])
    page = next(p for p in vault.rglob("old.md"))
    page.unlink()
    run([_item("g1", "app")])
    assert not page.exists()
    assert "old.md" not in (vault / write.MARKER).read_text()
