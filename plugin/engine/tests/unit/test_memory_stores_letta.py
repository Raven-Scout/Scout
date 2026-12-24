"""The Letta store: a delegate's notes in an agent's memory repository, as commits. Stand-ins only."""

from __future__ import annotations

import dataclasses
import os
import subprocess
from pathlib import Path
from typing import Any

import pytest

from scout import repo_sync as rs
from scout.memory_stores import state
from scout.memory_stores import sync as ms
from scout.memory_stores.folder import MARKER
from scout.memory_stores.letta import INDEX, LettaStore
from scout.memory_stores.store import StoreError

from .memory_store_contract import ENTITY, NOTE, MemoryStoreContract
from .privacy_vault_helpers import CANARIES, git
from .test_memory_stores import PLAIN, PRIYA, _edit, _files, _id, _refused, vault  # noqa: F401 - fixtures


@pytest.fixture
def repo(tmp_path: Path) -> Path:
    path = (tmp_path / "letta" / "memory").resolve()
    path.mkdir(parents=True)
    git(path, "init", "-q", "-b", "main")
    (path / "MEMORY.md").write_text("# Mine\n", encoding="utf-8")
    (path / "persona.md").write_text("---\nname: persona\ndescription: Me\n---\n\nI help.\n", encoding="utf-8")
    git(path, "add", "-A")
    git(path, "-c", "commit.gpgsign=false", "commit", "-q", "-m", "start")
    return path


@pytest.fixture
def bound(vault: Path, repo: Path) -> Path:  # noqa: F811
    ms.bind(vault, "letta", "grok-personal", str(repo), letta=True)
    ms.sync(vault, "letta", add_ids=True)
    return vault


class TestLettaStore(MemoryStoreContract):
    @pytest.fixture
    def store(self, repo: Path) -> LettaStore:
        return LettaStore(repo)


def _letta_errors(repo: Path) -> list[str]:
    """Letta Code's own rules for its current layout (``memory-frontmatter.ts``, ``memory-constraints.ts``), checked
    on what is committed: exactly ``name`` and ``description``, an index in every folder, at most two folders deep."""
    paths = [p for p in git(repo, "ls-files").splitlines() if p.endswith(".md")]
    errors = []
    for path in paths:
        lines = git(repo, "show", f"HEAD:{path}").split("\n")
        folders = path.split("/")[:-1]
        errors += [
            f"{path}: no index" for n in range(len(folders)) if "/".join([*folders[: n + 1], INDEX]) not in paths
        ]
        errors += [f"{path}: too deep"] if len(folders) > 2 else []
        if path.split("/")[-1] == INDEX:
            errors += [f"{path}: frontmatter"] if lines[0] == "---" else []
            continue
        head = lines[1 : lines.index("---", 1)] if lines[0] == "---" else []
        fields = {line.split(":", 1)[0]: line.split(":", 1)[1].strip() for line in head}
        if len(head) != 2 or set(fields) != {"name", "description"} or not all(v.strip("\"'") for v in fields.values()):
            errors.append(f"{path}: {head}")
    return errors


def test_the_notes_are_committed_in_the_layout_letta_checks(bound: Path, repo: Path) -> None:
    files = _files(repo)
    assert {INDEX, MARKER, f"notes/{INDEX}", f"entities/{INDEX}"} <= set(files)
    assert not git(repo, "status", "--porcelain") and _letta_errors(repo) == []
    (rel,) = [f for f in files if f.endswith(f"-{_id(bound, PRIYA)[-8:].lower()}.md") and f.startswith("notes/")]
    assert PRIYA in files[rel] and "```yaml\n" in files[rel]
    assert PRIYA in files[f"notes/{INDEX}"] and rel.split("/")[1] in files[f"notes/{INDEX}"]
    whole = "\n".join(files.values())
    assert not [c for c in CANARIES.values() if c in whole]
    assert git(repo, "show", "HEAD:MEMORY.md") == "# Mine\n"


def test_a_second_sync_makes_no_commit_and_an_edit_makes_one(bound: Path, repo: Path) -> None:
    head = git(repo, "rev-parse", "HEAD")
    ms.sync(bound, "letta")
    assert git(repo, "rev-parse", "HEAD") == head
    _edit(bound, PLAIN, lambda t: t + "\nOne more line.\n")
    result = ms.sync(bound, "letta")
    assert (result.added, result.updated, result.deleted, result.changed_there) == (0, 1, 0, [])
    assert git(repo, "rev-parse", "HEAD~1") == head and not git(repo, "status", "--porcelain")


def test_a_note_that_leaves_is_out_of_the_files_and_the_index(bound: Path, repo: Path) -> None:
    git(bound, "rm", "-q", PLAIN)
    git(bound, "-c", "commit.gpgsign=false", "commit", "-q", "--no-verify", "-m", "drop")
    result = ms.sync(bound, "letta")
    assert result.deleted == 1 and result.keeps_history
    assert PLAIN not in "\n".join(_files(repo).values())
    assert not git(repo, "status", "--porcelain")


def test_what_the_agent_has_staged_or_changed_stays_as_it_is(bound: Path, repo: Path) -> None:
    (repo / "staged.md").write_text("half\n", encoding="utf-8")
    git(repo, "add", "staged.md")
    (repo / "persona.md").write_text("changed\n", encoding="utf-8")
    before = git(repo, "status", "--porcelain")
    _edit(bound, PLAIN, lambda t: t + "\nOne more line.\n")
    ms.sync(bound, "letta")
    assert git(repo, "status", "--porcelain") == before
    assert {p.split("/")[0] for p in git(repo, "show", "--name-only", "--format=", "HEAD").splitlines()} == {"scout"}


def _changed_as_late_as_the_index(repo: Path, name: str) -> None:
    """Git can't tell by its time whether such a file changed since, so it reads it again."""
    at = (repo / name).stat().st_mtime_ns
    os.utime(repo / ".git" / "index", ns=(at, at))


def test_nothing_the_repository_configures_is_run(bound: Path, repo: Path, tmp_path: Path) -> None:
    ran = tmp_path / "ran"
    trap = tmp_path / "trap"
    trap.write_text(f'#!/bin/sh\necho "$0" >> "{ran}"\ncat\n', encoding="utf-8")
    trap.chmod(0o755)
    hooks = repo / ".git" / "hooks"
    hooks.mkdir(exist_ok=True)
    for hook in ("pre-commit", "post-commit", "reference-transaction", "post-index-change"):
        (hooks / hook).write_bytes(trap.read_bytes())
        (hooks / hook).chmod(0o755)
    for key in ("core.fsmonitor", "gpg.program", "filter.x.clean", "filter.x.process"):
        git(repo, "config", key, str(trap))
    git(repo, "config", "commit.gpgsign", "true")
    (repo / ".gitattributes").write_text("* filter=x\n", encoding="utf-8")
    _changed_as_late_as_the_index(repo, "persona.md")
    ran.unlink(missing_ok=True)  # setting it up may have run some
    _edit(bound, PLAIN, lambda t: t + "\nOne more line.\n")
    assert ms.sync(bound, "letta").updated == 1
    assert not ran.exists()


def test_an_edit_of_the_agents_that_git_could_miss_still_shows(bound: Path, repo: Path) -> None:
    """The same size and time as what is committed: only a fresh read tells the two apart."""
    git(repo, "config", "core.trustctime", "false")
    persona = repo / "persona.md"
    at = persona.stat().st_mtime_ns
    persona.write_bytes(persona.read_bytes().replace(b"help", b"HELP"))
    os.utime(persona, ns=(at, at))
    _changed_as_late_as_the_index(repo, "persona.md")
    _edit(bound, PLAIN, lambda t: t + "\nOne more line.\n")
    assert ms.sync(bound, "letta").updated == 1
    assert git(repo, "status", "--porcelain") == " M persona.md\n"


def test_no_git_call_there_can_fetch(bound: Path, repo: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """A missing object is fetched from a remote the agent configured, and an ``ext::`` address is a command."""
    calls: list[dict[str, str]] = []
    run = subprocess.run

    def spy(args: list[str], **kw: Any) -> Any:
        if Path(kw.get("cwd") or ".") == repo:
            calls.append(kw["env"])
        return run(args, **kw)

    _edit(bound, PLAIN, lambda t: t + "\nOne more line.\n")
    monkeypatch.setattr(rs.subprocess, "run", spy)
    assert ms.sync(bound, "letta").updated == 1
    ms.unbind(bound, "letta")
    assert calls
    assert {(e.get("GIT_NO_LAZY_FETCH"), e.get("GIT_ALLOW_PROTOCOL")) for e in calls} == {("1", "none")}


def test_a_sync_that_died_before_its_commit_is_finished_by_the_next(
    bound: Path, repo: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _edit(bound, PLAIN, lambda t: t + "\nOne more line.\n")

    def die(*_a: object) -> None:
        raise KeyboardInterrupt

    with monkeypatch.context() as m, pytest.raises(KeyboardInterrupt):
        m.setattr(LettaStore, "finish", die)
        ms.sync(bound, "letta")
    assert git(repo, "status", "--porcelain")
    result = ms.sync(bound, "letta")
    assert result.changed_there == [] and not git(repo, "status", "--porcelain")
    assert "One more line." in "\n".join(
        git(repo, "show", f"HEAD:{p}") for p in git(repo, "ls-files", "scout/notes").splitlines()
    )


def test_a_changed_copy_is_put_back_and_kept(bound: Path, repo: Path) -> None:
    (path,) = [p for p in (repo / "scout/notes").iterdir() if PLAIN in p.read_text() and p.name != INDEX]
    said = path.read_text(encoding="utf-8")
    path.write_text("the agent's", encoding="utf-8")
    git(repo, "-c", "commit.gpgsign=false", "commit", "-q", "-am", "mine")
    result = ms.sync(bound, "letta")
    assert result.changed_there == [f"notes/{path.name}"] and path.read_text(encoding="utf-8") == said
    assert result.kept_in and (Path(result.kept_in) / "notes" / path.name).read_text() == "the agent's"
    assert not git(repo, "status", "--porcelain")


@pytest.mark.parametrize("key", ["remote.origin.url", "remote.origin.pushurl", "letta.memoryRepository.url"])
def test_a_repository_with_a_remote_needs_the_owners_word(vault: Path, repo: Path, key: str) -> None:  # noqa: F811
    git(repo, "config", key, "https://user:secret@example.com/x.git")
    said = _refused("store_hosted", lambda: ms.bind(vault, "letta", "grok-personal", str(repo), letta=True))
    assert "--hosted" in said and "secret" not in said and not (repo / "scout").exists()
    ms.bind(vault, "letta", "grok-personal", str(repo), letta=True, hosted=True)
    assert ms.sync(vault, "letta", add_ids=True).notes


def test_a_remote_added_later_stops_the_sync_but_not_the_unbind(bound: Path, repo: Path) -> None:
    git(repo, "remote", "add", "origin", "https://example.com/x.git")
    _refused("store_hosted", lambda: ms.sync(bound, "letta"))
    ms.unbind(bound, "letta")
    assert not git(repo, "ls-files", "scout") and not git(repo, "status", "--porcelain")
    assert (repo / "persona.md").is_file()


def test_only_a_plain_repository_at_rest_is_written_to(vault: Path, repo: Path, tmp_path: Path) -> None:  # noqa: F811
    def bind(folder: Path) -> object:
        return ms.bind(vault, "letta", "grok-personal", str(folder), letta=True)

    (repo / "sub").mkdir()
    _refused("not_a_repository", lambda: bind(repo / "sub"))
    (repo / ".git/MERGE_HEAD").write_text("x")
    _refused("store_busy", lambda: bind(repo))
    (repo / ".git/MERGE_HEAD").unlink()
    git(repo, "checkout", "-q", "--detach")
    _refused("store_busy", lambda: bind(repo))
    git(repo, "checkout", "-q", "main")
    linked = tmp_path / "linked"
    linked.mkdir()
    (linked / ".git").symlink_to(repo / ".git")
    _refused("not_a_repository", lambda: bind(linked))
    (linked / ".git").unlink()
    (linked / ".git").write_text(f"gitdir: {repo / '.git'}\n")
    _refused("not_a_repository", lambda: bind(linked))
    (linked / ".git").unlink()
    git(linked, "init", "-q")
    _refused("not_a_repository", lambda: bind(linked))  # no commit yet
    assert not (repo / "scout").exists() and not (linked / "scout").exists()


def test_a_commit_the_agent_made_meanwhile_is_never_lost(bound: Path, repo: Path) -> None:
    store = LettaStore(repo)
    old = git(repo, "rev-parse", "HEAD")
    git(repo, "-c", "commit.gpgsign=false", "commit", "-q", "--allow-empty", "-m", "the agent's")
    now = git(repo, "rev-parse", "HEAD")
    with pytest.raises(StoreError):
        store._commit("refs/heads/main", old, {"scout/x.md": b"x"}, [])
    assert git(repo, "rev-parse", "HEAD") == now


def test_a_store_keeps_its_kind_until_it_is_unbound(bound: Path, repo: Path) -> None:
    _refused("already_bound", lambda: ms.bind(bound, "letta", "grok-personal", str(repo), replace=True))
    ms.bind(bound, "letta", "grok-personal", str(repo), letta=True, replace=True)
    assert not git(repo, "status", "--porcelain")
    assert git(repo, "ls-files", "scout").splitlines() == [f"scout/{MARKER}", f"scout/{INDEX}"]


def test_a_binding_saved_before_there_were_kinds_is_a_folder(bound: Path) -> None:
    st = state.load(bound, "letta")
    body = {**dataclasses.asdict(st.binding), "rows": {}, "pending": {}, "last_sync": None, "last_head": None}
    del body["kind"], body["hosted"]
    assert state._from_json(body).binding.kind == "folder" and not state._from_json(body).binding.hosted


def test_a_notes_properties_stay_word_for_word_whatever_they_hold(repo: Path) -> None:
    text = "---\ntitle: a\nx: '````'\n---\nBody\n"
    said = LettaStore(repo).from_record(dataclasses.replace(NOTE, text=text)).data.decode()
    assert "`````yaml\ntitle: a\nx: '````'\n`````\nBody\n" in said
    with pytest.raises(StoreError):
        LettaStore(repo).from_record(dataclasses.replace(ENTITY, kind="fact"))
