"""``repo_research.pull``: research notes an agent commits to the hosted copy come home, and nothing else.

Same harness as ``test_repo_sync``: a fake host over a local bare repository and the anonymised privacy fixture
vault, so git runs for real. The vault's allowlist covers ``knowledge-base/**``, the research folder included.
"""

# ruff: noqa: F811  (every test takes the vault and host fixtures imported below)

from __future__ import annotations

import os
import subprocess
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest

from scout import repo_sync as rs
from scout.kb import agent_git
from scout.repo_research import FOLDER, SUBJECT, pull

from .privacy_vault_helpers import git, git_env
from .test_repo_sync import PERSONAL, _bare_git, _commit, _commit_on_mirror, mirror_history_paths
from .test_repo_sync import host as host  # noqa: F401  (fixture)
from .test_repo_sync import vault as vault  # noqa: F401  (fixture)
from .test_repo_sync_only import _linked


def note(**fm: str) -> str:
    fields = {
        "title": "A sample question",
        "type": "agent-research",
        "source": "delegate:agnes",
        "visibility": "private",
        "agent_name": "Research helper",
        "agnes_run": "https://agnes.example.com/runs/1",
        "note_id": "0123456789abcdef0123456789abcdef",
        "created_at": "2026-12-15T10:00:00Z",
        **fm,
    }
    head = "".join(f"{key}: {value}\n" for key, value in fields.items())
    return f"---\n{head}---\n# A sample question\n\nAn agent wrote this; nobody has checked it.\n"


def NAME(c: str) -> str:
    return f"{FOLDER}2026-12-15-{c * 32}.md"


def _raise(*_a: Any, **_k: Any) -> None:
    raise RuntimeError("stopped here")


@pytest.fixture
def pulling(vault: Path, host: Any, tmp_path: Path) -> SimpleNamespace:
    _linked(vault, host, "knowledge-base/**")
    return SimpleNamespace(vault=vault, host=host, mirror=(tmp_path, host))


def _head(v: Path) -> str:
    return git(v, "rev-parse", "HEAD")


def test_a_research_commit_comes_home_and_nothing_goes_up(pulling: SimpleNamespace) -> None:
    tip = _commit_on_mirror(*pulling.mirror, {NAME("a"): note()}, SUBJECT)
    _commit(pulling.vault, "knowledge-base/topics/mine.md", "Mine.\n", "a local note")
    result = pull(pulling.vault, pulling.host)
    assert (pulling.vault / NAME("a")).read_text() == note() and len(result.pulled) == 1
    assert _bare_git(pulling.host.bare, "rev-parse", "main").strip() == tip
    assert git(pulling.vault, "log", "-1", "--format=%s").strip() == SUBJECT


@pytest.mark.parametrize(
    ("edits", "subject"),
    [
        ({PERSONAL: "changed\n"}, SUBJECT),
        ({PERSONAL: None}, SUBJECT),
        ({"knowledge-base/topics/new.md": "x"}, SUBJECT),
        ({NAME("b"): note(), PERSONAL: "changed\n"}, SUBJECT),
        ({NAME("b"): note(visibility="normal")}, SUBJECT),
        ({NAME("b"): note(source="meeting")}, SUBJECT),
        ({NAME("b"): note(accepted_at="2026-12-15")}, SUBJECT),
        ({NAME("b"): note(promoted_from="delegate:agnes")}, SUBJECT),
        ({NAME("b"): "no frontmatter"}, SUBJECT),
        ({FOLDER + "sub/x.md": note()}, SUBJECT),
        ({NAME("b"): note()}, "Stop sharing in the vault's privacy policy"),
        ({NAME("b"): note() + "x" * 1_000_001}, SUBJECT),
    ],
)
def test_anything_else_stops_the_pull_and_leaves_the_vault_alone(
    pulling: SimpleNamespace, edits: dict[str, str | None], subject: str
) -> None:
    _commit_on_mirror(*pulling.mirror, edits, subject)
    _commit_on_mirror(*pulling.mirror, {NAME("c"): note()}, SUBJECT)
    head = _head(pulling.vault)
    result = pull(pulling.vault, pulling.host)
    assert result.stopped and result.waiting == 2 and result.pulled == []
    assert _head(pulling.vault) == head and not (pulling.vault / NAME("c")).exists()


def test_a_crash_after_the_replay_adds_nothing_twice(pulling: SimpleNamespace, monkeypatch: pytest.MonkeyPatch) -> None:
    _commit_on_mirror(*pulling.mirror, {NAME("a"): note()}, SUBJECT)
    with monkeypatch.context() as m, pytest.raises(RuntimeError):
        m.setattr(rs, "save_state", _raise)
        pull(pulling.vault, pulling.host)
    assert (pulling.vault / NAME("a")).exists()
    pull(pulling.vault, pulling.host)
    assert git(pulling.vault, "log", "--format=%s").splitlines().count(SUBJECT) == 1


def test_a_sync_during_the_replay_is_refused_and_the_pull_completes(
    pulling: SimpleNamespace, monkeypatch: pytest.MonkeyPatch
) -> None:
    _commit_on_mirror(*pulling.mirror, {NAME("a"): note()}, SUBJECT)
    real = rs.replay_commits
    refused: list[str | None] = []

    def replay_commits(*a: Any, **k: Any) -> None:
        if not refused:
            refused.append(None)
            try:
                rs.sync(pulling.vault, pulling.host)
            except rs.RepoSyncError as e:
                refused[0] = e.code
        real(*a, **k)

    monkeypatch.setattr(rs, "replay_commits", replay_commits)
    result = pull(pulling.vault, pulling.host)
    assert refused == ["repository_lease_held"] and len(result.pulled) == 1 and result.waiting == 0
    assert pulling.host.lease is None and (pulling.vault / NAME("a")).exists()


def test_a_full_sync_after_a_pull_keeps_the_note_and_uploads_local_work(pulling: SimpleNamespace) -> None:
    _commit_on_mirror(*pulling.mirror, {NAME("a"): note()}, SUBJECT)
    pull(pulling.vault, pulling.host)
    _commit(pulling.vault, "knowledge-base/topics/mine.md", "Mine.\n", "a local note")
    rs.sync(pulling.vault, pulling.host)
    assert NAME("a") in mirror_history_paths(pulling.host.bare)
    assert "knowledge-base/topics/mine.md" in mirror_history_paths(pulling.host.bare)
    assert pull(pulling.vault, pulling.host).pulled == []


def test_a_rejected_note_does_not_come_back(pulling: SimpleNamespace) -> None:
    _commit_on_mirror(*pulling.mirror, {NAME("a"): note()}, SUBJECT)
    pull(pulling.vault, pulling.host)
    git(pulling.vault, "rm", "-q", NAME("a"))
    git(pulling.vault, "-c", "commit.gpgsign=false", "commit", "-q", "--no-verify", "-m", "inbox: x")
    assert pull(pulling.vault, pulling.host).pulled == [] and not (pulling.vault / NAME("a")).exists()


def test_the_pull_stops_at_the_first_commit_that_is_not_research(pulling: SimpleNamespace) -> None:
    _commit_on_mirror(*pulling.mirror, {NAME("a"): note()}, SUBJECT)
    _commit_on_mirror(*pulling.mirror, {PERSONAL: "changed\n"}, SUBJECT)
    result = pull(pulling.vault, pulling.host)
    assert len(result.pulled) == 1 and result.stopped and result.waiting == 1
    assert (pulling.vault / NAME("a")).exists() and (pulling.vault / PERSONAL).read_text() != "changed\n"


def test_a_live_run_makes_the_pull_wait(pulling: SimpleNamespace) -> None:
    from scout.action_items import retitle

    _commit_on_mirror(*pulling.mirror, {NAME("a"): note()}, SUBJECT)
    with retitle.session_lock(pulling.vault):
        result = pull(pulling.vault, pulling.host)
    assert result.skipped == "busy" and result.pulled == [] and result.waiting == 1
    assert pulling.host.lease is None and not (pulling.vault / NAME("a")).exists()


def test_a_held_lease_makes_the_pull_wait(pulling: SimpleNamespace) -> None:
    _commit_on_mirror(*pulling.mirror, {NAME("a"): note()}, SUBJECT)
    pulling.host.lease = {"holder_ref": "agnes:run", "label": "a run in Agnes", "token": "theirs"}
    result = pull(pulling.vault, pulling.host)
    assert result.skipped == "lease_held" and result.pulled == [] and not (pulling.vault / NAME("a")).exists()


def test_an_allowlist_without_the_folder_stops_the_pull(vault: Path, host: Any, tmp_path: Path) -> None:
    _linked(vault, host, "knowledge-base/projects/**")
    _commit_on_mirror(tmp_path, host, {NAME("a"): note()}, SUBJECT)
    result = pull(vault, host)
    assert result.stopped == "folder_not_synced" and not (vault / NAME("a")).exists()


def test_an_uncommitted_edit_to_another_file_survives(pulling: SimpleNamespace) -> None:
    _commit_on_mirror(*pulling.mirror, {NAME("a"): note()}, SUBJECT)
    (pulling.vault / PERSONAL).write_text("a draft\n", encoding="utf-8")
    assert len(pull(pulling.vault, pulling.host).pulled) == 1
    assert (pulling.vault / PERSONAL).read_text() == "a draft\n" and (pulling.vault / NAME("a")).exists()


def test_a_git_that_cannot_be_hidden_stops_the_pull(pulling: SimpleNamespace, tmp_path: Path) -> None:
    _commit_on_mirror(*pulling.mirror, {NAME("a"): note()}, SUBJECT)
    attributes = pulling.vault / ".git/info/attributes"
    attributes.unlink(missing_ok=True)
    attributes.symlink_to(tmp_path / "elsewhere")
    result = pull(pulling.vault, pulling.host)
    assert result.stopped == "git_not_hidden" and not (pulling.vault / NAME("a")).exists()


def test_a_git_still_printing_notes_stops_the_pull(pulling: SimpleNamespace, monkeypatch: pytest.MonkeyPatch) -> None:
    _commit_on_mirror(*pulling.mirror, {NAME("a"): note()}, SUBJECT)
    (pulling.vault / ".git/info/attributes").unlink(missing_ok=True)
    monkeypatch.setattr(agent_git, "ensure_hidden", lambda v: None)
    result = pull(pulling.vault, pulling.host)
    assert result.stopped == "git_not_hidden" and not (pulling.vault / NAME("a")).exists()


@pytest.mark.parametrize("kind", ["symlink", "executable"])
def test_a_symlink_or_executable_stops_the_pull(pulling: SimpleNamespace, kind: str) -> None:
    tmp, host = pulling.mirror
    work = tmp / "agnes-side"
    subprocess.run(["git", "clone", "-q", str(host.bare), str(work)], check=True, env=git_env())
    p = work / NAME("b")
    p.parent.mkdir(parents=True, exist_ok=True)
    if kind == "symlink":
        p.symlink_to("../../topics/elsewhere.md")
    else:
        p.write_text(note(), encoding="utf-8")
        p.chmod(0o755)
    git(work, "add", "-A")
    git(work, "-c", "commit.gpgsign=false", "commit", "-q", "-m", SUBJECT)
    git(work, "push", "-q", "origin", "HEAD:main")
    result = pull(pulling.vault, pulling.host)
    assert result.stopped and result.pulled == [] and not os.path.lexists(pulling.vault / NAME("b"))
