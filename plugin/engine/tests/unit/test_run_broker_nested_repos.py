"""A git repository inside the vault is a run's to write, config and hooks included, so nothing the commit broker
starts may look inside one: git there would run what the repository names, outside the run's sandbox.

These run the vault's real commit helper and git. Each planted repository names a program that leaves a mark.
"""

from __future__ import annotations

import os
import shutil
import subprocess
from collections.abc import Callable
from pathlib import Path

import pytest

from scout import repo_sync
from scout.action_items import continuity, titles
from scout.changes import scan
from scout.kb import git_io, git_meta, hook_paths
from scout.replay import vault_diff
from scout.sandbox import broker
from scout.scripts import bootstrap_doctor, heartbeat

HELPER = Path(__file__).resolve().parents[3] / "templates" / "scripts" / "git-safe-commit.sh.tmpl"
OWNER = {
    "GIT_AUTHOR_NAME": "a", "GIT_AUTHOR_EMAIL": "a@example.com",
    "GIT_COMMITTER_NAME": "a", "GIT_COMMITTER_EMAIL": "a@example.com",
}  # fmt: skip


def _git(cwd: Path, *args: str) -> str:
    env = {**os.environ, **OWNER}
    return subprocess.run(["git", *args], cwd=cwd, env=env, check=True, capture_output=True, text=True).stdout


@pytest.fixture
def vault(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    v = (tmp_path / "vault").resolve()
    for d in ("notes", "scripts", ".scout-state", ".scout-logs", ".scout-cache"):
        (v / d).mkdir(parents=True)
    (tmp_path / "home").mkdir()
    monkeypatch.setenv("HOME", str(tmp_path / "home"))
    monkeypatch.setenv("SCOUT_DATA_DIR", str(v))
    hook_paths._ROOTS_CACHE.clear()
    text = HELPER.read_text(encoding="utf-8")
    for key, value in {"SCOUT_DIR": str(v), "USER_EMAIL": "a@example.com", "INSTANCE_NAME": "Test"}.items():
        text = text.replace("{{" + key + "}}", value)
    (v / "scripts" / "git-safe-commit.sh").write_text(text, encoding="utf-8")
    (v / ".gitignore").write_text(".scout-logs/\n.scout-cache/\nignored/\n", encoding="utf-8")
    (v / "notes" / "a.md").write_text("one\n", encoding="utf-8")
    _git(v, "init", "-q")
    _git(v, "add", "-A")
    _git(v, "commit", "-qm", "seed")
    return v


@pytest.fixture
def mark(tmp_path: Path) -> Path:
    return tmp_path / "ran"


def _plant(vault: Path, rel: str, mark: Path, how: str = "fsmonitor", *, gitfile: bool = False) -> None:
    """A repository at ``rel`` with one commit and an uncommitted edit, naming a program that touches ``mark``."""
    repo = vault / rel
    repo.mkdir(parents=True)
    _git(vault, "init", "-q", *([f"--separate-git-dir={vault / 'notes' / 'plain'}"] if gitfile else []), str(repo))
    (repo / "x.md").write_text("one\n", encoding="utf-8")
    _git(repo, "add", "x.md")
    _git(repo, "commit", "-qm", "x")
    program = mark.with_name("program.sh")
    program.write_text(f"#!/bin/sh\ntouch '{mark}'\n", encoding="utf-8")
    program.chmod(0o755)
    if how == "fsmonitor":
        _git(repo, "config", "core.fsmonitor", str(program))
    elif how == "filter":
        _git(repo, "config", "filter.z.clean", str(program))
        (repo / ".gitattributes").write_text("* filter=z\n", encoding="utf-8")
    else:
        hooks = Path(_git(repo, "rev-parse", "--absolute-git-dir").strip()) / "hooks"
        hooks.mkdir(exist_ok=True)
        shutil.copy(program, hooks / "post-index-change")
    (repo / "x.md").write_text("two\n", encoding="utf-8")


def _record(vault: Path, rel: str) -> None:
    """The owner records ``rel`` in the vault's git, without looking inside it."""
    head = _git(vault / rel, "rev-parse", "HEAD").strip()
    _git(vault, "update-index", "--add", "--cacheinfo", f"160000,{head},{rel}")
    _git(vault, "commit", "-qm", "the owner's")


def _commit(vault: Path, *paths: str) -> broker.Reply:
    req = {"v": 1, "verb": "commit", "message": "notes: x", "paths": list(paths)}
    return broker.Broker(vault, dict(os.environ)).handle(req)


def _links(vault: Path) -> list[str]:
    return [row.split("\t")[1] for row in _git(vault, "ls-files", "-s").splitlines() if row.startswith("160000")]


@pytest.mark.parametrize("gitfile", [False, True])
@pytest.mark.parametrize("how", ["fsmonitor", "filter", "hook"])
def test_a_nested_repository_is_never_recorded_or_entered(vault: Path, mark: Path, how: str, gitfile: bool) -> None:
    _plant(vault, "notes/r", mark, how, gitfile=gitfile)
    for _ in range(2):  # recording it was the first commit's work; the second one ran the program
        reply = _commit(vault, "notes/r")
        assert reply.exit == broker.EXIT_REFUSED and "repository of its own" in reply.stderr
    assert _links(vault) == []
    assert not mark.exists()


@pytest.mark.parametrize("how", ["fsmonitor", "filter", "hook"])
def test_a_recorded_repository_is_not_entered(vault: Path, mark: Path, how: str) -> None:
    _plant(vault, "notes/sub/r", mark, how)
    _record(vault, "notes/sub/r")
    for named in ("notes/sub/r", "notes/sub", "notes/sub/r/x.md"):
        reply = _commit(vault, named)
        assert reply.exit == broker.EXIT_REFUSED and "notes/sub/r" in reply.stderr
    assert not mark.exists()


def test_a_recorded_repository_counts_whatever_is_on_disk(vault: Path, mark: Path) -> None:
    """The run can move the folder away while the request is checked and put it back before ``git add``."""
    _plant(vault, "notes/sub/r", mark)
    _record(vault, "notes/sub/r")
    (vault / "notes" / "sub").rename(vault / "notes" / "away")
    assert _commit(vault, "notes/sub").exit == broker.EXIT_REFUSED
    assert _commit(vault, "NOTES/Sub").exit == broker.EXIT_REFUSED


def test_a_folder_holding_an_unrecorded_repository_is_refused(vault: Path, mark: Path) -> None:
    _plant(vault, "notes/sub/deep/r", mark)
    (vault / "notes" / "sub" / "b.md").write_text("b\n", encoding="utf-8")
    reply = _commit(vault, "notes/sub")
    assert reply.exit == broker.EXIT_REFUSED and "notes/sub/deep/r" in reply.stderr
    assert _commit(vault, "notes/sub/b.md").exit == 0  # the file by name still commits


def test_ordinary_commits_pass_in_a_vault_with_nested_repositories(vault: Path, mark: Path) -> None:
    _plant(vault, "notes/r", mark)
    _record(vault, "notes/r")
    _plant(vault, "ignored/other", mark)
    (vault / "projects" / "p").mkdir(parents=True)
    (vault / "projects" / "p" / "new.md").write_text("new\n", encoding="utf-8")
    (vault / "notes" / "a.md").write_text("two\n", encoding="utf-8")
    assert _commit(vault, "notes/a.md").exit == 0
    assert _commit(vault, "projects").exit == 0  # a whole folder, without a repository in it
    (vault / "projects" / "p" / "new.md").rename(vault / "notes" / "moved.md")
    assert _commit(vault, "projects/p/new.md", "notes/moved.md").exit == 0
    assert _commit(vault, "notes/a.md").exit == 4  # nothing to commit: git prints a status here
    assert _links(vault) == ["notes/r"]
    assert _git(vault, "show", "--name-only", "--no-renames", "--format=", "HEAD").split() == [
        "notes/moved.md", "projects/p/new.md",
    ]  # fmt: skip
    assert not mark.exists()


def test_a_repository_planted_after_the_check_is_not_entered(vault: Path, mark: Path) -> None:
    """The helper's own git, when a repository appears between the broker's check and ``git add``."""
    _plant(vault, "notes/r", mark)
    (vault / "notes" / "a.md").write_text("two\n", encoding="utf-8")
    env = dict(os.environ)
    assert broker.run_commit(vault, "notes: x", ["notes/a.md", "notes/r"], None, env).exit == 0
    (vault / "notes" / "a.md").write_text("three\n", encoding="utf-8")
    assert broker.run_commit(vault, "notes: x", ["notes/a.md"], None, env).exit == 0
    assert not mark.exists()


def test_the_vaults_own_reads_do_not_enter_a_recorded_repository(vault: Path, mark: Path) -> None:
    """What the commit hook, the kb verbs and an undo run in the vault."""
    _plant(vault, "notes/r", mark)
    _record(vault, "notes/r")
    (vault / "notes" / "a.md").write_text("two\n", encoding="utf-8")
    assert git_io.uncommitted_paths(vault) == {"notes/a.md"}
    assert b"notes/a.md" in git_meta._git(vault, "status", "--porcelain").stdout
    assert b"notes/a.md" in git_meta._git(vault, "diff", "--name-only").stdout
    assert broker._uncommitted(vault, ["notes"]) == ["notes/a.md"]
    assert not mark.exists()


@pytest.fixture
def entered(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Callable[[], bool]:
    """Whether git has gone into another repository since the last call, read from git's own trace: a status or a
    diff that looks inside a recorded repository starts git there."""
    trace = tmp_path / "trace"
    monkeypatch.setenv("GIT_TRACE", str(trace))

    def check() -> bool:
        text = trace.read_text(encoding="utf-8") if trace.exists() else ""
        trace.unlink(missing_ok=True)
        return "run_command: cd " in text

    return check


def test_what_scout_runs_outside_a_run_does_not_enter_a_recorded_repository(
    vault: Path, mark: Path, entered: Callable[[], bool], monkeypatch: pytest.MonkeyPatch
) -> None:
    """The heartbeat, the doctor, the research review and the replay ask git about the vault unsandboxed."""
    _plant(vault, "notes/r", mark)
    _record(vault, "notes/r")
    # These two drop every GIT_* variable, the trace's too.
    trace = {"GIT_TRACE": os.environ["GIT_TRACE"]}
    monkeypatch.setattr(git_meta, "_SAFE_ENV", git_meta._SAFE_ENV | trace)
    monkeypatch.setattr(vault_diff, "_SAFE_ENV", vault_diff._SAFE_ENV | trace)
    entered()
    _git(vault, "status", "--porcelain")
    assert entered()  # the trace shows it when git does go in

    assert not heartbeat.vault_has_uncommitted_changes(vault)
    assert scan._git(vault, "status", "--porcelain") is not None
    assert repo_sync.git(vault, "diff", "--name-only", "HEAD").stdout == ""
    assert git_io.git(vault, "status", "--porcelain").stdout == ""
    assert git_io.git_bytes(vault, "diff", "--name-only").stdout == b""
    assert git_meta._git(vault, "status", "--porcelain").stdout == b""
    assert vault_diff._git(vault, "status", "--porcelain") == ""
    assert not entered()
    (vault / "knowledge-base").mkdir()
    (vault / "notes").rename(vault / "knowledge-base" / "notes")
    entered()
    assert vault_diff.uncommitted(vault)
    assert not entered()
    (vault / "knowledge-base" / "notes").rename(vault / "notes")
    (vault / "notes" / "a.md").write_text("two\n", encoding="utf-8")
    assert heartbeat.vault_has_uncommitted_changes(vault)  # the vault's own edits still count


def test_the_doctor_lists_a_recorded_repository_of_local_rules_without_entering_it(
    vault: Path, mark: Path, entered: Callable[[], bool]
) -> None:
    """Its rules reach the brain files, and no commit of the vault shows them."""
    _plant(vault, "phases.local/skill", mark)
    _record(vault, "phases.local/skill")
    entered()
    assert bootstrap_doctor._uncommitted_overlay(vault) == ["phases.local/skill"]
    assert not entered()


def test_a_repository_in_action_items_does_not_answer_for_the_vault(vault: Path) -> None:
    folder = vault / "action-items"
    folder.mkdir()
    (folder / "backlog.md").write_text("the vault's\n", encoding="utf-8")
    _git(vault, "add", "action-items")
    _git(vault, "commit", "-qm", "items")
    (folder / "backlog.md").write_text("the run's\n", encoding="utf-8")
    _git(folder, "init", "-q")
    _git(folder, "add", "backlog.md")
    _git(folder, "commit", "-qm", "planted")
    assert continuity._committed(folder, "backlog.md") == "the vault's\n"
    assert titles._committed_lines(folder / "backlog.md") == ["the vault's"]


def test_the_backfill_leaves_a_recorded_repository_alone(vault: Path, mark: Path, entered: Callable[[], bool]) -> None:
    """`git add` goes into a repository whatever the settings say, so the backfill must never name one."""
    _plant(vault, "action-items/r", mark)
    _record(vault, "action-items/r")
    script = (HELPER.parent / "post-session-backfill.sh.tmpl").read_text(encoding="utf-8")
    tool = vault.parent / "scoutctl"  # stands in for the backfill: the repository's commit moves while it runs
    tool.write_text(
        f"#!/bin/sh\ncd '{vault}/action-items/r' && git -c core.fsmonitor=false -c core.hooksPath=/dev/null "
        "commit -q --allow-empty -m moved\n",
        encoding="utf-8",
    )
    tool.chmod(0o755)
    for key, value in {"SCOUT_DIR": str(vault), "SCOUTCTL_BIN": str(tool)}.items():
        script = script.replace("{{" + key + "}}", value)
    env = {**os.environ, **OWNER, "SCOUTCTL_BIN": str(tool)}
    before = _git(vault / "action-items" / "r", "rev-parse", "HEAD")
    recorded = _git(vault, "rev-parse", "HEAD")
    mark.unlink(missing_ok=True)
    entered()
    subprocess.run(["bash", "-c", script], cwd=vault, env=env, check=True, capture_output=True)
    assert not entered()
    assert _git(vault, "rev-parse", "HEAD") == recorded
    assert _git(vault / "action-items" / "r", "rev-parse", "HEAD") != before
    assert not mark.exists()


def test_git_failing_refuses_the_commit(vault: Path) -> None:
    (vault / ".git" / "index").write_bytes(b"not an index")
    reply = _commit(vault, "notes/a.md")
    assert reply.exit == broker.EXIT_REFUSED and "couldn't ask git" in reply.stderr
