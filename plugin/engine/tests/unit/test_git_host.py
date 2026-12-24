"""A plain git remote as a linked vault's host (scout.git_host): what it may never hold, and what may never come home.

The remote is a local bare repository, so git runs for real and nothing leaves the machine. "Never reaches it" is
checked against every object the repository holds, reachable or not, so an old commit, a rename or a dropped blob
can't hide one. The vault is the anonymised privacy fixture vault, whose private and local-only files each carry a
canary (``privacy_vault_helpers.CANARIES``).
"""

from __future__ import annotations

import json
import os
import random
import subprocess
from collections.abc import Sequence
from pathlib import Path
from typing import Any

import pytest
from typer.testing import CliRunner

from scout import git_host as gh_mod
from scout import repo_lease as rl
from scout import repo_research
from scout import repo_sync as rs
from scout.cli import app
from scout.delegate_mirror import DelegateLink, save_links, save_push_token
from scout.git_host import GitHost, normal_remote
from scout.kb.privacy import FROM_AGENTS

from .privacy_vault_helpers import CANARIES, git, git_env
from .test_repo_sync import _bare_git, _commit, mirror_history_paths, vault  # noqa: F401

PLAIN = "knowledge-base/topics/misc/plain.md"
SAM = "knowledge-base/people/sam.md"  # private in the fixture
NOTE = "knowledge-base/topics/misc/idea.md"
KEPT = [".scout-inbox/agents/", "trading/"]  # the engine's own entry, and the fixture config's
PRIVATE = "---\nvisibility: private\n---\n"


@pytest.fixture
def bare(tmp_path: Path) -> Path:
    path = tmp_path / "remote.git"
    subprocess.run(["git", "init", "-q", "--bare", "-b", "main", str(path)], check=True)
    return path


def _link(vault: Path, bare: Path, **kw: Any) -> rs.Result:  # noqa: F811
    return rs.link(vault, GitHost.for_link(vault, str(bare)), **kw)


def _sync(vault: Path, **kw: Any) -> rs.Result:  # noqa: F811
    state = rs.load_state(vault)
    assert state is not None
    return rs.sync(vault, rs.host_for(vault, state), **kw)


def _everything(bare: Path) -> str:
    """Every object the remote holds, reachable or not: blobs, trees (their names) and commits (their messages)."""
    out = subprocess.run(
        ["git", "-C", str(bare), "cat-file", "--batch-all-objects", "--batch"], check=True, capture_output=True
    ).stdout
    return out.decode("utf-8", "replace")


def _tip(bare: Path) -> set[str]:
    return set(_bare_git(bare, "ls-tree", "-r", "--name-only", "main").splitlines())


def _assert_no_canary(bare: Path) -> None:
    text = _everything(bare)
    assert [rel for rel, canary in CANARIES.items() if canary in text] == []


def _on_remote(tmp_path: Path, bare: Path, edits: dict[str, str | None], *links: tuple[str, str]) -> str:
    """Commit ``edits`` (None: remove) from another clone of the remote, as an agent or another computer would."""
    work = tmp_path / "elsewhere"
    if not work.exists():
        subprocess.run(["git", "clone", "-q", str(bare), str(work)], check=True, env=git_env())
    else:
        git(work, "pull", "-q", "--ff-only")
    for rel, text in edits.items():
        p = work / rel
        if text is None:
            git(work, "rm", "-q", rel)
        else:
            p.parent.mkdir(parents=True, exist_ok=True)
            p.write_text(text, encoding="utf-8")
    for rel, target in links:
        (work / rel).parent.mkdir(parents=True, exist_ok=True)
        (work / rel).symlink_to(target)
    git(work, "add", "-A", "-f")
    git(work, "-c", "commit.gpgsign=false", "commit", "-q", "-m", "from elsewhere")
    git(work, "push", "-q", "origin", "HEAD:main")
    return git(work, "rev-parse", "HEAD").strip()


# ----- what goes up ------------------------------------------------------------------------------------


def test_link_sends_neither_a_private_note_nor_a_local_only_one(vault: Path, bare: Path) -> None:  # noqa: F811
    result = _link(vault, bare)

    _assert_no_canary(bare)
    paths = mirror_history_paths(bare)
    assert PLAIN in paths and "knowledge-base/people/priya.md" in paths
    assert paths.isdisjoint(CANARIES)
    assert "scout-config.yaml" not in paths  # it names the folders that stay home
    assert {p for p in paths if p.startswith(".scout-state/")} == {rs.POLICY_PATH}
    assert "trading" not in _everything(bare) and SAM.rsplit("/", 1)[1] not in _everything(bare)
    assert _bare_git(bare, "log", "--format=%s", "main").strip() == "Scout sync: mirror update"

    state = rs.load_state(vault)
    assert state is not None and state.git is not None and state.kind == rs.PLAIN_GIT
    assert state.git["remote"] == str(bare) and state.git["local_only"] == KEPT
    assert result.stripped >= len(CANARIES)
    assert not rs.host_cache_path(vault).exists() and not rs.token_path(vault).exists()


def test_a_note_that_was_normal_in_an_unsynced_commit_never_goes_up(vault: Path, bare: Path) -> None:  # noqa: F811
    """Agnes gets one mirror commit per vault commit; here that would put the first version in the history."""
    _link(vault, bare)
    _commit(vault, NOTE, "SECRET-MADE-PRIVATE\n", "SUBJECT-NAMES-IT")
    _commit(vault, NOTE, PRIVATE + "SECRET-MADE-PRIVATE\n", "make it private")
    _commit(vault, "knowledge-base/topics/misc/gone.md", "SECRET-DELETED\n", "add")
    git(vault, "rm", "-q", "knowledge-base/topics/misc/gone.md")
    git(vault, "commit", "-q", "--no-verify", "-m", "drop it")
    _commit(vault, "knowledge-base/topics/misc/moved.md", "SECRET-MOVED\n", "add another")
    git(vault, "mv", "knowledge-base/topics/misc/moved.md", "knowledge-base/personal/moved.md")
    git(vault, "commit", "-q", "--no-verify", "-m", "file it under personal")
    _commit(vault, "knowledge-base/topics/misc/trade.md", "SECRET-LOCAL-ONLY\n", "add a third")
    git(vault, "mv", "knowledge-base/topics/misc/trade.md", "trading/trade.md")
    git(vault, "commit", "-q", "--no-verify", "-m", "file it under trading")
    _commit(vault, PLAIN, "Still normal.\n", "a normal edit")

    result = _sync(vault)

    text = _everything(bare)
    assert "SECRET-" not in text and "SUBJECT-NAMES-IT" not in text and "idea.md" not in text
    assert len(result.pushed) == 1 and _bare_git(bare, "show", f"main:{PLAIN}") == "Still normal.\n"
    _assert_no_canary(bare)


def test_a_folder_made_local_only_or_private_takes_its_old_commits_along(vault: Path, bare: Path) -> None:  # noqa: F811
    _link(vault, bare)
    _commit(vault, "clients/one.md", "SECRET-CLIENT\n", "a client")
    _commit(vault, "moods/one.md", "SECRET-MOOD\n", "a mood")
    config = (vault / "scout-config.yaml").read_text() + "    - 'clients/**'\n  visibility_defaults:\n"
    _commit(vault, "scout-config.yaml", config + "    - {glob: 'moods/**', visibility: private}\n", "close both")
    assert "SECRET-" not in _everything(bare)
    _sync(vault)
    text = _everything(bare)
    assert "SECRET-" not in text and "clients" not in text and "moods" not in text


@pytest.mark.parametrize("how", ["marked", "moved", "config"])
def test_an_uncommitted_step_to_private_already_counts(vault: Path, bare: Path, how: str) -> None:  # noqa: F811
    _link(vault, bare)
    _commit(vault, NOTE, "SECRET-UNCOMMITTED\n", "an idea")
    if how == "marked":
        (vault / NOTE).write_text(PRIVATE + "SECRET-UNCOMMITTED\n")
    elif how == "moved":
        (vault / NOTE).rename(vault / "knowledge-base/personal/idea.md")
    else:
        with (vault / "scout-config.yaml").open("a") as fh:
            fh.write("    - 'knowledge-base/topics/misc/**'\n")
    _commit_only(vault, PLAIN if how != "config" else "knowledge-base/people/priya.md", "Edited.\n")
    _sync(vault)
    assert "SECRET-UNCOMMITTED" not in _everything(bare)


def _commit_only(vault: Path, rel: str, text: str) -> None:  # noqa: F811
    (vault / rel).write_text(text)
    git(vault, "commit", "-q", "--no-verify", "-m", "one file", "--", rel)


def test_an_uncommitted_loosening_opens_nothing(vault: Path, bare: Path) -> None:  # noqa: F811
    _link(vault, bare)
    (vault / "scout-config.yaml").write_text("user:\n  name: Alex\nprivacy:\n  local_only_remove: []\n")
    _commit_only(vault, PLAIN, "Edited.\n")
    _sync(vault)
    _assert_no_canary(bare)


def test_a_note_made_private_after_it_went_up_leaves_and_the_owner_is_told(vault: Path, bare: Path) -> None:  # noqa: F811
    _link(vault, bare)
    _commit(vault, PLAIN, PRIVATE + "Now private.\n", "close it")
    result = _sync(vault)
    assert PLAIN not in _tip(bare) and "Now private." not in _everything(bare)
    assert PLAIN in mirror_history_paths(bare)  # what git keeps, and what the note is about
    note = next(n for n in result.notes if "history" in n)
    assert note.startswith("1 file on the git remote") and "new empty repository" in note
    assert PLAIN not in "\n".join(result.notes)


@pytest.mark.parametrize(
    "rel",
    [
        "knowledge-base/people/sam.md.bak",
        "knowledge-base/people/sam.md~",
        "knowledge-base/people/sam.md.proposed-merge",
        "knowledge-base/people/sam.md ",
        "knowledge-base/people/sam.ｍｄ",
        "scout-config.yaml.bak",
        ".scout-state/id-map.json",
        ".scout-state/schedule.yaml",
    ],
)
def test_a_copy_that_hides_what_a_note_is_stays_home(vault: Path, bare: Path, rel: str) -> None:  # noqa: F811
    (vault / ".gitignore").write_text("")
    _commit(vault, rel, PRIVATE + "SECRET-COPY\n", "a copy")
    git(vault, "add", "-f", rel)
    _link(vault, bare)
    assert "SECRET-COPY" not in _everything(bare)


def test_an_agents_note_and_a_shared_one_stay_home(vault: Path, bare: Path) -> None:  # noqa: F811
    _commit(vault, f"{FROM_AGENTS}agnes/x.md", "---\nsource: delegate:agnes\n---\nSECRET-AGENT\n", "agent")
    _commit(vault, NOTE, "---\nsource: shared:alex:notes/x.md\nvisibility: normal\n---\nSECRET-SHARED\n", "shared")
    _link(vault, bare)
    assert "SECRET-" not in _everything(bare)


def test_a_symlink_never_goes_up(vault: Path, bare: Path) -> None:  # noqa: F811
    (vault / "knowledge-base/topics/misc/link.md").symlink_to("../../people/sam.md")
    git(vault, "add", "-A")
    git(vault, "commit", "-q", "--no-verify", "-m", "link")
    _link(vault, bare)
    assert not {"knowledge_base", "knowledge-base/topics/misc/link.md"} & mirror_history_paths(bare)
    assert "sam.md" not in _everything(bare)


def test_a_private_only_commit_pushes_nothing(vault: Path, bare: Path) -> None:  # noqa: F811
    _link(vault, bare)
    git(vault, "add", "-A")
    git(vault, "commit", "-qm", "what link changed", "--no-verify")
    _sync(vault)
    before = _bare_git(bare, "rev-parse", "main")
    _commit(vault, SAM, PRIVATE + "More.\n", "private work")
    result = _sync(vault)
    assert result.pushed == [] and _bare_git(bare, "rev-parse", "main") == before


def test_the_allowlist_narrows_a_git_remote_too(vault: Path, bare: Path) -> None:  # noqa: F811
    with (vault / "scout-config.yaml").open("a") as fh:
        fh.write("  sync_only: ['knowledge-base/people/**']\n")
    git(vault, "commit", "-qam", "allowlist", "--no-verify")
    _link(vault, bare)
    assert mirror_history_paths(bare) == {"knowledge-base/people/priya.md", rs.POLICY_PATH}
    _assert_no_canary(bare)


def test_the_last_check_refuses_a_private_note_a_builder_let_through(
    vault: Path,  # noqa: F811
    bare: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _link(vault, bare)
    before = _everything(bare)
    _commit(vault, PLAIN, "Edited.\n", "edit")
    monkeypatch.setattr(rs.MirrorBuilder, "tree", lambda self, rev, policy: (_naive_tree(vault, rev), 0))
    with pytest.raises(rs.RepoSyncError) as e:
        _sync(vault)
    assert e.value.code == "private_note_in_push" and _everything(bare) == before


def _naive_tree(vault: Path, rev: str) -> str:  # noqa: F811
    """HEAD less what the path rules refuse, as if private notes were nothing special."""
    rules = rs.LocalOnlyRules.build([rs.load_policy(vault)], ["trading/"], kind=rs.PLAIN_GIT)
    keep = [e for e in rs.ls_tree(vault, rev) if not rules.refused(e.path) and e.mode != rs.SYMLINK_MODE]
    return rs._write_tree(vault, [f"{e.mode} {e.sha}\t{e.path}" for e in keep])


@pytest.mark.parametrize("seed", [1, 2, 3])
def test_any_history_sends_only_what_was_open_at_a_sync(vault: Path, bare: Path, seed: int) -> None:  # noqa: F811
    """Notes are made, opened, closed, moved, edited and deleted at random. Each version of each note has its own
    word, and the remote may hold only the words that were in a normal note at HEAD when a sync ran."""
    rng = random.Random(seed)
    _link(vault, bare)
    folders = {"knowledge-base/topics/misc": True, "knowledge-base/personal": False, "trading": False, "drafts": True}
    notes: dict[str, tuple[bool, str]] = {}  # path → (marked private, word)
    allowed: set[str] = set()
    used: set[str] = set()

    def open_words() -> set[str]:
        return {w for p, (closed, w) in notes.items() if not closed and folders[p.rsplit("/", 1)[0]]}

    for step in range(40):
        act = rng.choice(["add", "add", "edit", "toggle", "toggle", "move", "delete", "sync"])
        path = rng.choice(sorted(notes)) if notes else None
        if act == "add" or path is None:
            path = f"{rng.choice(sorted(folders))}/n{step}.md"
            notes[path] = (rng.random() < 0.3, f"WORD{seed}x{step}x")
        elif act == "edit":
            notes[path] = (notes[path][0], f"WORD{seed}x{step}x")
        elif act == "toggle":
            notes[path] = (not notes[path][0], notes[path][1])
        elif act == "move":
            new = f"{rng.choice(sorted(folders))}/m{step}.md"
            git(vault, "mv", path, new)
            notes[new] = notes.pop(path)
            path = new
        elif act == "delete":
            git(vault, "rm", "-q", "-f", path)
            del notes[path]
        else:
            _sync(vault)
            allowed |= open_words()
            continue
        used |= {w for _, w in notes.values()}
        if path in notes:
            closed, word = notes[path]
            (vault / path).parent.mkdir(parents=True, exist_ok=True)
            (vault / path).write_text((PRIVATE if closed else "") + word + "\n")
        git(vault, "add", "-A")
        git(vault, "commit", "-q", "--no-verify", "--allow-empty", "-m", f"step {step}")
    _sync(vault)
    allowed |= open_words()
    text = _everything(bare)
    sent = {w for w in used if w in text}
    assert sent <= allowed and open_words() <= sent and used - allowed
    tip = _tip(bare)
    assert {p for p in notes if p in tip} == {p for p, (_, w) in notes.items() if w in open_words()}
    _assert_no_canary(bare)


# ----- what comes home -----------------------------------------------------------------------------------


def test_an_edit_made_on_the_remote_comes_home(vault: Path, bare: Path, tmp_path: Path) -> None:  # noqa: F811
    _link(vault, bare)
    _commit(vault, "knowledge-base/people/priya.md", "Edited here.\n", "here")
    _on_remote(tmp_path, bare, {PLAIN: "Edited elsewhere.\n", "drafts/new.md": "New.\n", "Raw/scan.txt": None})
    result = _sync(vault)
    assert (vault / PLAIN).read_text() == "Edited elsewhere.\n" and (vault / "drafts/new.md").read_text() == "New.\n"
    assert not (vault / "Raw/scan.txt").exists()
    assert len(result.replayed) == 1 and result.replay_skipped == []
    assert _bare_git(bare, "show", "main:knowledge-base/people/priya.md") == "Edited here.\n"
    assert git(vault, "status", "--porcelain").strip() in ("", "M .gitignore", "?? .claude/")
    again = _sync(vault)
    assert again.replayed == again.pushed == []


def test_what_may_not_come_home_is_reported_and_taken_off(vault: Path, bare: Path, tmp_path: Path) -> None:  # noqa: F811
    _link(vault, bare)
    before = {rel: (vault / rel).read_bytes() for rel in (SAM, "scout-config.yaml", "trading/positions.md")}
    writes: dict[str, str | None] = {
        "scout-config.yaml": "user:\n  name: Alex\n",
        ".claude/settings.json": '{"hooks": {}}\n',
        ".scout-state/schedule.yaml": "x: 1\n",
        "trading/positions.md": "theirs\n",
        SAM: "theirs\n",
        "Knowledge-Base/People/SAM.md": "theirs\n",
        "drafts/ok.md": "fine\n",
    }
    sha = _on_remote(tmp_path, bare, writes, ("drafts/out.md", "/etc/hosts"), ("drafts/in.md", "../trading/x"))
    result = _sync(vault)

    away = set(writes) - {"drafts/ok.md"} | {"drafts/out.md", "drafts/in.md"}
    assert {s["path"] for s in result.replay_skipped} == away
    assert {s["mirror_commit"] for s in result.replay_skipped} == {sha}
    assert any("written on the git remote can't come home" in n for n in result.notes)
    assert {rel: (vault / rel).read_bytes() for rel in before} == before
    assert (vault / "drafts/ok.md").read_text() == "fine\n"
    assert not any(os.path.lexists(vault / rel) for rel in ("drafts/out.md", "drafts/in.md"))
    assert not _tip(bare) & away
    _assert_no_canary(bare)


def test_the_remote_cant_open_a_folder(vault: Path, bare: Path, tmp_path: Path) -> None:  # noqa: F811
    """A config that keeps nothing home, pushed by whoever can write there, must not change the next sync."""
    _link(vault, bare)
    _on_remote(tmp_path, bare, {"scout-config.yaml": "user:\n  name: Alex\nprivacy:\n  local_only_add: []\n"})
    for n in range(3):
        _commit(vault, PLAIN, f"Edit {n}.\n", "edit")
        _sync(vault)
    _assert_no_canary(bare)
    assert "trading/**" in (vault / "scout-config.yaml").read_text()


@pytest.mark.parametrize("theirs", [None, "Theirs, whole.\n", "---\nvisibility: normal\n---\nTheirs.\n"])
def test_nothing_there_removes_or_opens_a_note_private_here(
    vault: Path,  # noqa: F811
    bare: Path,
    tmp_path: Path,
    theirs: str | None,
) -> None:
    """The note went up while it was normal. The owner closed it; before the next sync somebody there touched it."""
    _link(vault, bare)
    mine = PRIVATE + "Mine, and SECRET-NOW.\n"
    _commit(vault, PLAIN, mine, "close it")
    _on_remote(tmp_path, bare, {PLAIN: theirs})
    _sync(vault)
    assert (vault / PLAIN).read_text() == mine
    assert PLAIN not in _tip(bare) and "SECRET-NOW" not in _everything(bare)


def test_a_folder_closed_in_the_config_keeps_its_notes_whatever_happens_there(
    vault: Path,  # noqa: F811
    bare: Path,
    tmp_path: Path,
) -> None:
    _commit(vault, "moods/a.md", "Mood a.\n", "a")
    _commit(vault, "moods/b.md", "Mood b.\n", "b")
    _link(vault, bare)
    config = (vault / "scout-config.yaml").read_text()
    config += "  visibility_defaults:\n    - {glob: 'moods/**', visibility: private}\n"
    _commit(vault, "scout-config.yaml", config, "close moods")
    _on_remote(tmp_path, bare, {"moods/a.md": None, "moods/b.md": "---\nvisibility: normal\n---\nOpened.\n"})
    _sync(vault)
    assert (vault / "moods/a.md").read_text() == "Mood a.\n" and (vault / "moods/b.md").read_text() == "Mood b.\n"
    assert not any(p.startswith("moods/") for p in _tip(bare))


def test_a_conflict_writes_nothing_and_its_leftovers_stay_home(vault: Path, bare: Path, tmp_path: Path) -> None:  # noqa: F811
    base = "one\ntwo\nthree\n"
    _commit(vault, NOTE, base, "an idea")
    _link(vault, bare)
    _on_remote(tmp_path, bare, {NOTE: base.replace("two", "two there")})
    _commit(vault, NOTE, base.replace("two", "SECRET-HERE two"), "here")
    head, tip = git(vault, "rev-parse", "HEAD"), _bare_git(bare, "rev-parse", "main")
    with pytest.raises(rs.RepoSyncError) as e:
        _sync(vault)
    assert e.value.code == "replay_conflict" and "the git remote" in e.value.message and "Agnes" not in e.value.message
    assert git(vault, "rev-parse", "HEAD") == head and _bare_git(bare, "rev-parse", "main") == tip
    # The owner settles it by closing the note, and commits the conflict's leftovers with it.
    assert (vault / f"{NOTE}.proposed-merge").exists()
    _commit(vault, NOTE, PRIVATE + "SECRET-HERE two\n", "settle it")
    assert "proposed-merge" in git(vault, "show", "--stat", "--format=", "HEAD")
    assert [s["path"] for s in _sync(vault).replay_skipped] == [NOTE]
    assert "SECRET-HERE" not in _everything(bare) and NOTE not in _tip(bare)
    assert "SECRET-HERE" in (vault / NOTE).read_text()


def test_a_sync_that_died_after_its_push_doesnt_delete_the_note_it_took_down(
    vault: Path,  # noqa: F811
    bare: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The next sync finds its own commit there, which removes a note that is private now. Even with the note of
    that push gone, replaying it must not remove the note here."""
    _link(vault, bare)
    _commit(vault, PLAIN, PRIVATE + "Mine.\n", "close it")
    real = rs.push

    def push_then_die(*args: Any, **kw: Any) -> None:
        real(*args, **kw)
        raise KeyboardInterrupt

    with monkeypatch.context() as m, pytest.raises(KeyboardInterrupt):
        m.setattr(rs, "push", push_then_die)
        _sync(vault)
    assert PLAIN not in _tip(bare)
    rs.pending_path(vault).unlink()
    _sync(vault)
    assert (vault / PLAIN).read_text() == PRIVATE + "Mine.\n"


def test_a_push_that_lost_a_race_overwrites_nothing(
    vault: Path,  # noqa: F811
    bare: Path,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _link(vault, bare)
    _commit(vault, PLAIN, "Here.\n", "here")
    real = rs.push

    def slower(*args: Any, **kw: Any) -> None:
        _on_remote(tmp_path, bare, {"drafts/first.md": "First.\n"})
        real(*args, **kw)

    with monkeypatch.context() as m, pytest.raises(rs.RepoSyncError) as e:
        m.setattr(rs, "push", slower)
        _sync(vault)
    assert e.value.code == "remote_moved"
    assert "drafts/first.md" in _tip(bare)
    _sync(vault)
    assert (vault / "drafts/first.md").read_text() == "First.\n" and _bare_git(
        bare, "show", f"main:{PLAIN}"
    ) == "Here.\n"


def test_a_rewritten_remote_is_refused(vault: Path, bare: Path, tmp_path: Path) -> None:  # noqa: F811
    _link(vault, bare)
    orphan = _bare_git(bare, "commit-tree", "-m", "x", "main^{tree}").strip()
    _bare_git(bare, "update-ref", "refs/heads/main", orphan)
    with pytest.raises(rs.RepoSyncError) as e:
        _sync(vault)
    assert e.value.code == "mirror_diverged"


# ----- the local-only list ---------------------------------------------------------------------------------


def test_a_path_leaves_the_local_only_list_only_when_the_owner_says_so(
    vault: Path,  # noqa: F811
    bare: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _link(vault, bare)
    _commit(vault, "scout-config.yaml", "user:\n  name: Alex\nprivacy:\n  local_only_add: []\n", "open trading")
    result = _sync(vault, confirm_sync=["trading/**"])
    assert CANARIES["trading/positions.md"] not in _everything(bare)
    assert any("repo local-only --accept" in n for n in result.notes)

    with pytest.raises(rs.RepoSyncError) as e:
        rs.accept_local_only(vault, env={"SCOUT_HOOK_RUN_MODE": "briefing", "SCOUT_RUN_ID": "r"} | _headless())
    assert e.value.code == "headless_refused"
    rs.accept_local_only(vault)
    _sync(vault, confirm_sync=["trading/**"])
    assert CANARIES["trading/positions.md"] in _everything(bare)


def _headless() -> dict[str, str]:
    from scout.scripts import privacy_migrate

    for key, value in (("SCOUT_READER", "autonomous"), ("CLAUDE_CODE_ENTRYPOINT", "sdk-cli")):
        if privacy_migrate.headless_reason({key: value}):
            return {key: value}
    raise AssertionError("no headless marker known")


def test_a_move_out_of_a_path_the_link_keeps_is_refused_until_confirmed(vault: Path, bare: Path) -> None:  # noqa: F811
    _link(vault, bare)
    _commit(vault, "scout-config.yaml", "user:\n  name: Alex\nprivacy:\n  local_only_add: []\n", "open trading")
    git(vault, "mv", "trading/positions.md", "drafts/positions.md")
    git(vault, "commit", "-q", "--no-verify", "-m", "move it")
    with pytest.raises(rs.RepoSyncError) as e:
        _sync(vault)
    assert e.value.code == "local_only_move" and "this link keeps" in e.value.message
    assert CANARIES["trading/positions.md"] not in _everything(bare)


# ----- which repository ----------------------------------------------------------------------------------------


def _gh_says(answer: str, people: str = "alex\n") -> Any:
    def run(args: Sequence[str]) -> subprocess.CompletedProcess[str]:
        out = people if "collaborators" in args[-3] else answer
        return subprocess.CompletedProcess(list(args), 0, out, "")

    return run


@pytest.mark.parametrize(
    ("answer", "people", "code"),
    [
        ("public\tUser\talex\tfalse", "alex\n", "remote_public"),
        ("private\tOrganization\tacme\tfalse", "alex\n", "remote_org_owned"),
        ("private\tUser\talex\ttrue", "alex\n", "remote_fork"),
        ("private\tUser\talex\tfalse", "alex\nsam\n", "remote_shared"),
    ],
)
def test_a_github_repository_others_can_read_is_refused(vault: Path, answer: str, people: str, code: str) -> None:  # noqa: F811
    host = GitHost.for_link(vault, "https://github.com/alex/vault.git", gh=_gh_says(answer, people))
    with pytest.raises(rs.RepoSyncError) as e:
        host.check(vault)
    assert e.value.code == code
    # --confirm-private-remote is for servers Scout can't ask. It never overrules GitHub's answer.
    host = GitHost.for_link(vault, host.link.remote, confirmed_private=True, gh=_gh_says(answer, people))
    with pytest.raises(rs.RepoSyncError):
        host.check(vault)


def test_a_private_personal_github_repository_is_taken(vault: Path) -> None:  # noqa: F811
    GitHost.for_link(vault, "git@github.com:alex/vault.git", gh=_gh_says("private\tUser\talex\tfalse")).check(vault)


@pytest.mark.parametrize(
    ("remote", "code"),
    [
        ("ext::sh -c touch% /tmp/x", "remote_unsupported"),
        ("--upload-pack=touch x", "remote_unsupported"),
        ("http://git.example.com/alex/vault.git", "remote_unsupported"),
        ("git://git.example.com/alex/vault.git", "remote_unsupported"),
        ("../vault.git", "remote_unsupported"),
        ("", "remote_unsupported"),
        ("https://alex:token@git.example.com/alex/vault.git", "remote_holds_password"),
        ("https://git.example.com/alex/vault.git", "remote_unconfirmed"),
        ("ssh://git@git.example.com:2222/alex/vault.git", "remote_unconfirmed"),
        ("git@git.example.com:alex/vault.git", "remote_unconfirmed"),
        ("git@github-work:alex/vault.git", "remote_unverified"),
        ("https://www.github.com/alex/vault.git", "remote_unverified"),
    ],
)
def test_addresses_refused_before_anything_is_sent(vault: Path, remote: str, code: str) -> None:  # noqa: F811
    with pytest.raises(rs.RepoSyncError) as e:
        GitHost.for_link(vault, remote).check(vault)
    assert e.value.code == code
    assert "token@" not in e.value.message


def test_another_server_needs_the_owners_word_and_a_sign_in(
    vault: Path,  # noqa: F811
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    remote = "https://git.example.com/alex/vault.git"
    host = GitHost.for_link(vault, remote, confirmed_private=True)
    monkeypatch.setattr(gh_mod, "_answers_anyone", lambda url: False)
    host.check(vault)
    monkeypatch.setattr(gh_mod, "_answers_anyone", lambda url: True)
    with pytest.raises(rs.RepoSyncError) as e:
        host.check(vault)
    assert e.value.code == "remote_public"


def test_the_sign_in_free_question_uses_no_credentials(bare: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    assert gh_mod._answers_anyone(str(bare)) is True
    assert gh_mod._answers_anyone(str(bare) + "-missing") is False
    seen: dict[str, str] = {}

    def run(cmd: Sequence[str], **kw: Any) -> Any:
        seen.update(kw["env"])
        raise subprocess.TimeoutExpired(cmd, 1)

    monkeypatch.setenv("GIT_CONFIG_COUNT", "1")
    monkeypatch.setenv("SSH_AUTH_SOCK", "/tmp/agent")
    home = os.environ["HOME"]
    monkeypatch.setattr(gh_mod.subprocess, "run", run)
    assert gh_mod._answers_anyone("https://git.example.com/x") is False
    assert "GIT_CONFIG_COUNT" not in seen and "SSH_AUTH_SOCK" not in seen and seen["HOME"] != home


def test_a_repository_in_the_vault_or_a_delegates_mirror_is_refused(vault: Path, bare: Path) -> None:  # noqa: F811
    with pytest.raises(rs.RepoSyncError) as e:
        GitHost.for_link(vault, str(vault / "sub.git")).check(vault)
    assert e.value.code == "remote_in_vault"
    save_links(
        vault,
        {"duet": DelegateLink(id="duet", remote=str(bare), linked_at="2026-12-01T00:00:00Z", account_unshared=True)},
    )
    with pytest.raises(rs.RepoSyncError) as e:
        _link(vault, bare)
    assert e.value.code == "remote_taken"


def test_a_rewritten_address_is_refused(vault: Path, bare: Path) -> None:  # noqa: F811
    git(vault, "config", "url.https://elsewhere.example.com/.insteadOf", str(bare))
    with pytest.raises(rs.RepoSyncError) as e:
        _link(vault, bare)
    assert e.value.code == "remote_rewritten"


def test_a_remote_with_history_needs_the_owners_word(vault: Path, bare: Path, tmp_path: Path) -> None:  # noqa: F811
    seed = tmp_path / "seed"
    subprocess.run(["git", "init", "-q", "-b", "main", str(seed)], check=True)
    (seed / "x.txt").write_text("x\n")
    git(seed, "add", "-A")
    git(seed, "commit", "-q", "-m", "x")
    git(seed, "push", "-q", str(bare), "main")
    with pytest.raises(rs.RepoSyncError) as e:
        _link(vault, bare)
    assert e.value.code == "remote_not_empty"
    result = _link(vault, bare, replace_remote=True)
    assert "x.txt" not in _tip(bare) and "x.txt" in mirror_history_paths(bare)  # on top of it, never over it
    assert any("before stays in its history" in n for n in result.notes)
    _assert_no_canary(bare)


def test_git_gets_no_agnes_header_and_no_delegate_token(vault: Path, monkeypatch: pytest.MonkeyPatch) -> None:  # noqa: F811
    save_push_token(vault, "delegates-token")
    monkeypatch.setenv("GIT_SSL_NO_VERIFY", "1")
    monkeypatch.setenv("GIT_CONFIG_PARAMETERS", "'http.sslverify'='false'")
    host = GitHost.for_link(vault, "https://github.com/alex/vault.git")
    env = rs._git_env(host.git_env())
    assert "GIT_SSL_NO_VERIFY" not in env and "GIT_CONFIG_PARAMETERS" not in env
    values = [v for k, v in env.items() if k.startswith("GIT_CONFIG_")]
    assert "http.sslVerify" in values and not any(
        "extraheader" in v.lower() or "authorization" in v.lower() for v in values
    )

    sent: list[dict[str, str]] = []

    def fake(v: Path, *args: str, env: Any = None, **kw: Any) -> subprocess.CompletedProcess[str]:
        sent.append(rs._git_env(env))
        return subprocess.CompletedProcess(list(args), 0, "", "")

    monkeypatch.setattr(rs, "git", fake)
    rs.push(vault, host, host.link.remote, "0" * 40, ("lease-token", 3))
    assert not any("lease" in value.lower() for env in sent for k, value in env.items() if k.startswith("GIT_CONFIG_"))


# ----- the lease, and an unlinked vault -------------------------------------------------------------------------


def test_a_run_takes_its_turn_without_a_network(vault: Path, bare: Path) -> None:  # noqa: F811
    _link(vault, bare)
    _commit(vault, PLAIN, "Edited.\n", "edit")
    state = rs.load_state(vault)
    assert state is not None
    host = rs.host_for(vault, state)
    hidden = bare.rename(bare.with_name("unplugged.git"))
    lease, notes = rl.acquire_for_run(vault, host, run_id="r1", what="run", pid=os.getpid(), wait_s=0)
    assert notes == [] and lease.owner == "run"
    rl.renew(vault, host, "r1")
    with pytest.raises(rs.RepoSyncError) as e:  # a step between runs waits its turn, as with Agnes
        rl.acquire_for_run(vault, host, run_id="step", what="s", pid=os.getpid(), wait_s=0, owner=rl.STEP_OWNER)
    assert e.value.code == rl.HELD_CODE
    hidden.rename(bare)
    _sync(vault)  # a sync during a run goes under the run's lease, and leaves it
    assert rl.load(vault) is not None
    assert rl.release(vault, host, "r1") is True and rl.load(vault) is None


def test_two_processes_never_both_get_the_turn(vault: Path, bare: Path) -> None:  # noqa: F811
    _link(vault, bare)
    script = (
        "import sys, os, time\nfrom pathlib import Path\nfrom scout import repo_lease as rl, repo_sync as rs\n"
        "v = Path(sys.argv[1]); h = rs.host_for(v, rs.load_state(v)); real = rl.save\n"
        "def slow(*a):\n    time.sleep(0.3); real(*a)\n"
        "rl.save = slow\n"
        "try:\n    rl.acquire_for_run(v, h, run_id=sys.argv[2], what='r', pid=os.getppid(), wait_s=0); print('got')\n"
        "except rs.RepoSyncError as e:\n    print(e.code)\n"
    )
    procs = [
        subprocess.Popen([os.sys.executable, "-c", script, str(vault), f"r{n}"], stdout=subprocess.PIPE, text=True)
        for n in range(3)
    ]
    said = sorted(p.communicate(timeout=60)[0].strip() for p in procs)
    assert said == ["got", rl.HELD_CODE, rl.HELD_CODE]


def test_an_unlinked_vault_touches_no_remote(vault: Path, monkeypatch: pytest.MonkeyPatch) -> None:  # noqa: F811
    started: list[list[str]] = []
    real = subprocess.Popen.__init__

    def watch(self: Any, args: Any, *rest: Any, **kw: Any) -> None:
        started.append([str(a) for a in args] if not isinstance(args, str) else [args])
        real(self, args, *rest, **kw)

    monkeypatch.setattr(subprocess.Popen, "__init__", watch)
    monkeypatch.setattr("requests.request", lambda *a, **k: pytest.fail("a request went out"))
    runner = CliRunner()
    assert runner.invoke(app, ["repo", "sync"]).exit_code == 2
    assert runner.invoke(app, ["repo", "local-only"]).exit_code == 2
    assert runner.invoke(app, ["repo", "preview", "--git-remote"]).exit_code == 0
    assert runner.invoke(app, ["repo", "lease", "acquire", "--run-id", "r1"]).exit_code == 5
    network = {"push", "fetch", "ls-remote", "pull", "clone"}
    assert started and not [cmd for cmd in started if network & set(cmd) or cmd[0] == "gh"]
    assert not rs.state_path(vault).exists()


# ----- state and commands ------------------------------------------------------------------------------------------


def test_an_older_engine_refuses_the_link(vault: Path, bare: Path) -> None:  # noqa: F811
    """It would push private notes there: the key it doesn't know must stop it, and an Agnes link must not have it."""
    from .test_repo_sync import V0_18_10_STATE_KEYS

    _link(vault, bare)
    assert set(json.loads(rs.state_path(vault).read_text())) - V0_18_10_STATE_KEYS == {"git"}


def test_agnes_and_a_git_remote_are_not_mixed_up(vault: Path, bare: Path) -> None:  # noqa: F811
    _link(vault, bare)
    with pytest.raises(rs.RepoSyncError) as e:
        rs.sync(vault, rs.AgnesHost("https://agnes.example.com", "t"))
    assert e.value.code == "wrong_host"
    with pytest.raises(rs.RepoSyncError) as e:
        repo_research.enable(vault, env={})
    assert e.value.code == "wrong_host"
    state = rs.load_state(vault)
    assert state is not None and state.git is not None
    state.git["remote"] = "/somewhere/else.git"
    rs.save_state(vault, state)
    with pytest.raises(rs.RepoSyncError) as e:
        _sync(vault)
    assert e.value.code == "state_unreadable"


def test_an_address_is_kept_absolute(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("HOME", str(tmp_path))
    assert normal_remote("~/x.git") == str((tmp_path / "x.git").resolve())
    assert normal_remote(" git@github.com:alex/vault.git ") == "git@github.com:alex/vault.git"


def test_the_commands(vault: Path, bare: Path) -> None:  # noqa: F811
    runner = CliRunner()

    def run(*args: str, code: int = 0) -> str:
        result = runner.invoke(app, ["repo", *args])
        assert result.exit_code == code, result.output
        return result.output

    assert "either --agnes-url or --git-remote" in run("link", code=2)
    assert "either" in run("link", "--agnes-url", "https://a.example.com", "--git-remote", str(bare), code=2)
    assert "--token-file is for Agnes" in run("link", "--git-remote", str(bare), "--token-file", "x", code=2)

    shown = run("preview", "--git-remote", "--paths")
    assert "nothing on a git remote keeps a note" in shown and SAM not in shown and "Agnes" not in shown
    listed = json.loads(run("preview", "--git-remote", "--paths", "--json"))
    linked = run("link", "--git-remote", str(bare))
    assert "private or local-only files kept on this computer" in linked and "Agnes" not in linked
    assert set(listed["paths"]) == mirror_history_paths(bare)
    assert json.loads(run("preview", "--json"))["withheld"] == listed["withheld"] > 0

    assert run("local-only") == f"Kept home by this link: {', '.join(KEPT)}\n"
    assert json.loads(run("local-only", "--json")) == {"ok": True, "local_only": KEPT}
    assert "nothing to do" in run("local-only", "--accept")
    assert "pushed 0 commits" in run("sync")
    assert "this computer only" in run("lease", "acquire", "--run-id", "r1", "--pid", str(os.getpid()))
    status = run("lease", "status")
    assert "grants no lease" in status and "run r1" in status
    run("lease", "release", "--run-id", "r1")

    assert "Scout doesn't delete a git repository" in run("unlink", "--delete-remote", code=2)
    assert rs.load_state(vault) is not None
    assert "the git remote is kept" in run("unlink")
    assert rs.load_state(vault) is None and _tip(bare)
