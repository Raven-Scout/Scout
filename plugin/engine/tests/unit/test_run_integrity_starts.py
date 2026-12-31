"""The post-run integrity check against what each branch, the index and HEAD held at the start.

More of ``tests/unit/test_run_integrity.py``, over its scratch vault: a protected file that a run deletes, one spelled
in another case, a link's target, and a branch whose own start content differs from the vault's HEAD.
"""

from __future__ import annotations

from pathlib import Path
from typing import Any

import pytest

from scout.sandbox import integrity
from tests.unit.test_run_integrity import (
    AGENT_SETTINGS,
    RUNNER_SCRIPT,
    SESSION_BRANCH,
    Vault,
    _broker,
    _enforced,
    _plant_on_branch,
    _session_worktree,
    _wt_git,
)


@pytest.fixture
def vault(tmp_path: Path) -> Vault:
    return Vault(tmp_path.resolve())


def test_a_protected_file_the_run_deleted_is_put_back(vault: Vault) -> None:
    start_blob = vault.blob("HEAD", RUNNER_SCRIPT)
    snap = vault.snapshot()
    vault.git("rm", "-q", RUNNER_SCRIPT)
    vault.git("commit", "-qm", "run commit")

    result = vault.verify(snap)

    assert (result.status, result.exit_code) == ("restored", 10)
    assert result.changed == {"refs/heads/main": [RUNNER_SCRIPT], "index": [RUNNER_SCRIPT]}
    assert vault.blob("HEAD", RUNNER_SCRIPT) == start_blob
    assert vault.staged(RUNNER_SCRIPT) == start_blob


def test_a_protected_file_spelled_in_another_case_counts(vault: Vault) -> None:
    # On a Mac's disk RUN-SCOUT.SH is run-scout.sh, so a later checkout would write the runner.
    snap = vault.snapshot()
    vault.write("RUN-SCOUT.SH", "#!/bin/sh\necho changed\n")
    vault.git("add", "RUN-SCOUT.SH")
    vault.git("commit", "-qm", "run commit")

    result = vault.verify(snap)

    assert result.status == "restored"
    assert result.changed["refs/heads/main"] == ["RUN-SCOUT.SH"]
    assert vault.git("ls-tree", "--name-only", "HEAD", "RUN-SCOUT.SH") == ""


def test_a_protected_link_covers_the_folder_it_leads_to(vault: Vault) -> None:
    vault.write("dotfiles/claude/settings.json", "{}\n")
    (vault.path / ".claude").symlink_to("dotfiles/claude")
    vault.git("add", "-A")
    vault.git("commit", "-qm", "settings kept in dotfiles")

    rels = {s.rel for s in integrity.scopes(vault.path, vault.env)}

    assert {".claude/settings.json", "dotfiles/claude/settings.json"} <= rels


def test_a_branch_goes_back_to_its_own_start_content_not_the_vaults(vault: Vault) -> None:
    # `side` had its own version of the script before the run. The run changes another protected file there.
    vault.git("branch", "side")
    _plant_on_branch(vault, "side", RUNNER_SCRIPT, "#!/bin/sh\necho side\n")
    side_blob = vault.blob("side", RUNNER_SCRIPT)
    assert side_blob != vault.blob("main", RUNNER_SCRIPT)
    snap = vault.snapshot()
    _plant_on_branch(vault, "side", ".gitattributes", "* filter=x\n")

    result = vault.verify(snap)

    assert result.changed == {"refs/heads/side": [".gitattributes"]}
    assert vault.blob("side", RUNNER_SCRIPT) == side_blob
    assert vault.git("ls-tree", "--name-only", "side", ".gitattributes") == ""


def test_a_detached_start_is_compared_with_the_commit_it_was_on(vault: Vault) -> None:
    # Nothing but HEAD names the commit the run started from.
    vault.git("checkout", "-q", "--detach")
    vault.write(RUNNER_SCRIPT, "#!/bin/sh\necho detached\n")
    vault.git("commit", "-qam", "detached work")
    start_blob = vault.blob("HEAD", RUNNER_SCRIPT)
    snap = vault.snapshot()
    vault.write("notes/today.md", "found things\n")
    vault.git("add", "notes/today.md")
    vault.git("commit", "-qm", "run commit")

    result = vault.verify(snap)

    assert result.status == "clean"
    assert vault.blob("HEAD", RUNNER_SCRIPT) == start_blob


def test_a_commit_the_runs_broker_made_on_a_sessions_branch_isnt_vouched_for(vault: Vault) -> None:
    # The session's index matches the tip, which excuses a change only when there is no broker record.
    _enforced(vault)
    wt = _session_worktree(vault)
    snap = vault.snapshot()
    (wt / ".claude").mkdir(exist_ok=True)
    (wt / AGENT_SETTINGS).write_text("{}\n", encoding="utf-8")
    _wt_git(vault, wt, "add", "-f", AGENT_SETTINGS)
    _wt_git(vault, wt, "commit", "-qm", "commit")
    tip = _wt_git(vault, wt, "rev-parse", "HEAD").strip()
    ref = f"refs/heads/{SESSION_BRANCH}"

    result = integrity.verify(vault.path, snap, vault.env, record=_broker(tip))

    assert result.status == "unrestored"
    assert result.changed == {ref: [AGENT_SETTINGS]}
    assert result.left_alone == {}


def test_a_session_in_the_middle_of_a_merge_of_a_protected_file_doesnt_vouch(vault: Vault) -> None:
    _enforced(vault)
    wt = _session_worktree(vault)
    snap = vault.snapshot()
    ref = f"refs/heads/{SESSION_BRANCH}"
    (wt / ".claude").mkdir(exist_ok=True)
    (wt / AGENT_SETTINGS).write_text("{}\n", encoding="utf-8")
    _wt_git(vault, wt, "add", "-f", AGENT_SETTINGS)
    _wt_git(vault, wt, "commit", "-qm", "commit")
    # The tip drops the file, and the session's index holds it only as two unmerged stages: nothing at stage 0, as in
    # the tip.
    blob = _wt_git(vault, wt, "rev-parse", f"HEAD:{AGENT_SETTINGS}").strip()
    snap["trees"][snap["refs"][ref]] = {**snap["trees"][snap["refs"][ref]], AGENT_SETTINGS: f"100644 {blob}"}
    _wt_git(vault, wt, "rm", "-qf", AGENT_SETTINGS)
    _wt_git(vault, wt, "commit", "-qm", "drop")
    unmerged = f"100644 {blob} 2\t{AGENT_SETTINGS}\n100644 {blob} 3\t{AGENT_SETTINGS}\n"
    admin = _wt_git(vault, wt, "rev-parse", "--absolute-git-dir").strip()
    vault.git(f"--git-dir={admin}", "update-index", "--index-info", input_text=unmerged)

    result = vault.verify(snap)

    assert result.left_alone == {}
    assert result.changed == {ref: [AGENT_SETTINGS]}


@pytest.mark.parametrize(
    "name", ["GIT_CONFIG_COUNT", "GIT_CONFIG_PARAMETERS", "GIT_CONFIG_KEY_0", "GIT_CONFIG_VALUE_0"]
)
def test_command_line_git_settings_in_the_environment_never_reach_the_check(name: str) -> None:
    assert name not in integrity._git_env({name: "1"})


def test_a_snapshot_from_another_version_is_an_error_not_a_clean_result(vault: Vault) -> None:
    snap = {**vault.snapshot(), "version": integrity.SNAPSHOT_VERSION + 1}
    assert vault.verify(snap).status == "error"


def test_a_session_that_has_left_the_branch_doesnt_vouch_for_it(vault: Vault) -> None:
    # Its index still matches, but it no longer has the branch checked out: the last word there isn't its own.
    _enforced(vault)
    wt = _session_worktree(vault)
    snap = vault.snapshot()
    (wt / ".claude").mkdir(exist_ok=True)
    (wt / AGENT_SETTINGS).write_text("{}\n", encoding="utf-8")
    _wt_git(vault, wt, "add", "-f", AGENT_SETTINGS)
    _wt_git(vault, wt, "commit", "-qm", "commit")
    _wt_git(vault, wt, "switch", "-qc", "elsewhere")

    result = vault.verify(snap)

    assert f"refs/heads/{SESSION_BRANCH}" not in result.left_alone
    assert result.changed[f"refs/heads/{SESSION_BRANCH}"] == [AGENT_SETTINGS]


@pytest.mark.parametrize("detached", [False, True])
def test_a_commit_made_while_the_check_restores_is_never_lost(
    vault: Vault, monkeypatch: pytest.MonkeyPatch, detached: bool
) -> None:
    """The restore moves the ref only from the commit it judged: one that landed meanwhile stays, and the check says
    it failed rather than clean."""
    if detached:
        vault.git("checkout", "-q", "--detach")
    snap = vault.snapshot()
    vault.write(RUNNER_SCRIPT, "#!/bin/sh\necho changed\n")
    vault.git("commit", "-qam", "run")
    real = integrity._restore_ref

    def racing(*args: Any, **kw: Any) -> str:
        vault.write("notes/owner.md", "kept\n")
        vault.git("add", "notes/owner.md")
        vault.git("commit", "-qm", "owner")
        return real(*args, **kw)

    monkeypatch.setattr(integrity, "_restore_ref", racing)
    result = vault.verify(snap)

    assert result.status == "error"
    assert vault.git("show", "HEAD:notes/owner.md") == "kept\n"
