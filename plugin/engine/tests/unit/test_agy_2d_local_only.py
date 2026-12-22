"""PR 2D tests: local-only withholding for non-Anthropic runs (unit suite for Tasks 2D.1-2D.4)."""

from __future__ import annotations

import json
import subprocess
from pathlib import Path
from typing import Any

import pytest
from typer.testing import CliRunner

from scout.agent_runtimes import consent
from scout.agent_runtimes.base import TIER_F_REQUIRES, Capability
from scout.hooks import kb_read_gate, pre_tool
from scout.kb import read as kb_read
from scout.kb.backend import FilesBackend
from scout.sandbox import launch
from scout.sandbox import profile as sbx
from tests._agent_runtimes import DummyRuntime, registered


@pytest.fixture
def vault_with_local_only(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    home = tmp_path / "home"
    home.mkdir()
    monkeypatch.setenv("HOME", str(home))
    v = tmp_path / "vault"
    (v / ".scout-state").mkdir(parents=True)
    (v / ".scout-logs").mkdir()
    (v / "knowledge-base" / "topics").mkdir(parents=True)
    (v / "knowledge-base" / "trading").mkdir(parents=True)
    (v / "trading").mkdir(parents=True)
    (v / "notes").mkdir(parents=True)
    (v / "scripts").mkdir(parents=True)

    (v / "scout-config.yaml").write_text(
        'privacy:\n  local_only_add:\n    - "trading/**"\n    - "knowledge-base/trading/**"\n    - "notes/secret.md"\n',
        encoding="utf-8",
    )
    (v / "trading" / "positions.md").write_text("# Positions\nsecret ticker AAPL\n", encoding="utf-8")
    (v / "knowledge-base" / "trading" / "alpha.md").write_text(
        "---\ntype: topic\nname: Trading Alpha\n---\nsecret alpha strategy\n",
        encoding="utf-8",
    )
    (v / "knowledge-base" / "topics" / "public.md").write_text(
        "---\ntype: topic\nname: Public Topic\n---\npublic roadmap notes\n",
        encoding="utf-8",
    )
    (v / "notes" / "secret.md").write_text("# Personal Secret\nvault pin 9988\n", encoding="utf-8")
    (v / "notes" / "open.md").write_text("# Open Note\nregular meeting summary\n", encoding="utf-8")
    (v / "scripts" / "tool.py").write_text("print('ok')\n", encoding="utf-8")
    return v


def _gate(
    vault: Path, tool_name: str, tool_input: dict[str, Any], *, env: dict[str, str], session_id: str = "s1"
) -> str | None:
    payload = {"tool_name": tool_name, "tool_input": tool_input, "cwd": str(vault), "session_id": session_id}
    return kb_read_gate.decide(payload, reader="autonomous", mode="research", env=env)


def _agy_read_payload(vault: Path, path: str) -> bytes:
    return json.dumps(
        {
            "hookEventName": "PreToolUse",
            "conversationId": "conv-1",
            "toolCall": {"id": "t1", "name": "read_file", "args": {"Path": path}},
            "cwd": str(vault),
        }
    ).encode()


# -- Task 2D.1 ------------------------------------------------------------------------------------------------


def test_local_only_is_denied_to_a_google_run(vault_with_local_only: Path) -> None:
    v = vault_with_local_only
    agy_env = {"SCOUT_AGENT_RUNTIME": "antigravity", "SCOUT_MODE": "research", "SCOUT_READER": "autonomous"}

    # Read of a local-only path outside and inside the KB is denied with local-only reason.
    r1 = _gate(v, "Read", {"file_path": str(v / "trading" / "positions.md")}, env=agy_env)
    r2 = _gate(v, "Read", {"file_path": str(v / "notes" / "secret.md")}, env=agy_env)
    r3 = _gate(v, "Read", {"file_path": str(v / "knowledge-base" / "trading" / "alpha.md")}, env=agy_env)
    for r in (r1, r2, r3):
        assert r is not None and "local-only" in r.lower()

    # Normal non-KB note stays readable.
    assert _gate(v, "Read", {"file_path": str(v / "notes" / "open.md")}, env=agy_env) is None

    # Grep / Glob inside local-only folders or reaching a local-only file are denied; disjoint filter allowed.
    assert _gate(v, "Grep", {"path": str(v / "trading"), "pattern": "AAPL"}, env=agy_env) is not None
    assert _gate(v, "Glob", {"path": str(v / "trading"), "pattern": "*.md"}, env=agy_env) is not None
    assert _gate(v, "Grep", {"path": str(v / "notes"), "pattern": "pin"}, env=agy_env) is not None
    assert _gate(v, "Glob", {"path": str(v / "notes"), "pattern": "secret*"}, env=agy_env) is not None
    assert _gate(v, "Grep", {"path": str(v / "notes"), "glob": "open.md", "pattern": "meeting"}, env=agy_env) is None

    # Bash cat, ls of local-only folder, and recursive search are denied; bare `ls` and safe folder `rg` stay allowed.
    assert _gate(v, "Bash", {"command": "cat trading/positions.md"}, env=agy_env) is not None
    assert _gate(v, "Bash", {"command": "ls trading/"}, env=agy_env) is not None
    assert _gate(v, "Bash", {"command": "ls"}, env=agy_env) is None
    assert _gate(v, "Bash", {"command": "rg ok scripts/"}, env=agy_env) is None

    # End-to-end pre_tool hook for Antigravity also blocks local-only Reads.
    decided = pre_tool.decide(
        "antigravity",
        pre_tool.import_module(pre_tool.RUNTIMES["antigravity"]),
        _agy_read_payload(v, str(v / "trading" / "positions.md")),
        {
            "HOME": str(v.parent / "home"),
            "SCOUT_DATA_DIR": str(v),
            "SCOUT_MODE": "research",
            "SCOUT_READER": "autonomous",
        },
    )
    assert decided is not None and "local-only" in decided.lower()


def test_local_only_stays_readable_to_claude_runs(vault_with_local_only: Path) -> None:
    v = vault_with_local_only
    for env in ({}, {"SCOUT_AGENT_RUNTIME": "claude-code"}):
        assert _gate(v, "Read", {"file_path": str(v / "trading" / "positions.md")}, env=env) is None
        assert _gate(v, "Read", {"file_path": str(v / "notes" / "secret.md")}, env=env) is None
        assert _gate(v, "Read", {"file_path": str(v / "knowledge-base" / "trading" / "alpha.md")}, env=env) is None
        assert _gate(v, "Read", {"file_path": str(v / "knowledge-base" / "topics" / "public.md")}, env=env) is None
        assert _gate(v, "Grep", {"path": str(v / "trading"), "pattern": "AAPL"}, env=env) is None
        assert _gate(v, "Glob", {"path": str(v / "trading"), "pattern": "*.md"}, env=env) is None
        assert _gate(v, "Bash", {"command": "cat trading/positions.md"}, env=env) is None
        assert _gate(v, "Bash", {"command": "ls trading/"}, env=env) is None


def test_tier_l_denies_raw_kb_reads(vault_with_local_only: Path) -> None:
    v = vault_with_local_only
    note = str(v / "knowledge-base" / "topics" / "public.md")
    # Antigravity lacks POST_TOOL_CONTEXT -> raw Read of KB note denied in favour of scoutctl kb read.
    deny_agy = _gate(v, "Read", {"file_path": note}, env={"SCOUT_AGENT_RUNTIME": "antigravity"})
    assert deny_agy is not None and "scoutctl kb read" in deny_agy

    # Verified capabilities decide, not runtime id: a custom runtime WITH POST_TOOL_CONTEXT allows raw Read.
    tier_f = DummyRuntime("custom-tier-f", provider="openai", caps=TIER_F_REQUIRES, binary=Path("/bin/true"))
    tier_l = DummyRuntime(
        "custom-tier-l",
        provider="openai",
        caps=TIER_F_REQUIRES - {Capability.POST_TOOL_CONTEXT},
        binary=Path("/bin/true"),
    )
    with registered(tier_f), registered(tier_l):
        assert _gate(v, "Read", {"file_path": note}, env={"SCOUT_AGENT_RUNTIME": "custom-tier-f"}) is None
        deny_l = _gate(v, "Read", {"file_path": note}, env={"SCOUT_AGENT_RUNTIME": "custom-tier-l"})
        assert deny_l is not None and "scoutctl kb read" in deny_l


def test_an_unknown_runtime_counts_as_non_anthropic(
    vault_with_local_only: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    v = vault_with_local_only
    unknown_env = {"SCOUT_AGENT_RUNTIME": "mystery-cli", "SCOUT_MODE": "research", "SCOUT_READER": "autonomous"}
    assert _gate(v, "Read", {"file_path": str(v / "trading" / "positions.md")}, env=unknown_env) is not None
    deny_kb = _gate(v, "Read", {"file_path": str(v / "knowledge-base" / "topics" / "public.md")}, env=unknown_env)
    assert deny_kb is not None and "scoutctl kb read" in deny_kb
    monkeypatch.setenv("SCOUT_AGENT_RUNTIME", "mystery-cli")
    file_rows = kb_read.cmd_files(v, "autonomous", []).data
    assert all(row["path"] != "knowledge-base/trading/alpha.md" for row in file_rows)
    rules = sbx.local_only_read_rules(v, {"HOME": str(v.parent / "home")}, "mystery-cli")
    assert any("trading" in r.path for r in rules)


def test_a_run_cant_read_or_write_another_agy_conversation(
    vault_with_local_only: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from scout.kb import hook_paths

    v = vault_with_local_only
    account = v.parent / "home"
    home = account / hook_paths.AGENT_HOMES_DIR / "antigravity" / "runs" / "r1"
    monkeypatch.setattr(hook_paths, "account_home", lambda: account)
    convs = home / ".gemini" / "antigravity-cli" / "conversations"
    brain = home / ".gemini" / "antigravity-cli" / "brain"
    (convs / "other-conv.pb").parent.mkdir(parents=True)
    (convs / "other-conv.pb").write_text("owner prompt secret\n", encoding="utf-8")
    (convs / "own-conv.pb").write_text("my prompt\n", encoding="utf-8")
    (brain / "other-conv").mkdir(parents=True)
    (brain / "other-conv" / "task.md").write_text("owner artifact\n", encoding="utf-8")

    env = {
        "HOME": str(home),
        "SCOUT_AGENT_RUNTIME": "antigravity",
        "SCOUT_MODE": "research",
        "SCOUT_READER": "autonomous",
    }
    # Reading or listing other conversations/brain is denied across Read, Grep, Glob, and Bash.
    assert _gate(v, "Read", {"file_path": str(convs / "other-conv.pb")}, env=env, session_id="own-conv") is not None
    other_task = str(brain / "other-conv" / "task.md")
    assert _gate(v, "Read", {"file_path": other_task}, env=env, session_id="own-conv") is not None
    assert _gate(v, "Grep", {"path": str(convs), "pattern": "secret"}, env=env, session_id="own-conv") is not None
    assert _gate(v, "Glob", {"path": str(brain), "pattern": "**/*.md"}, env=env, session_id="own-conv") is not None
    assert _gate(v, "Bash", {"command": f"cat {convs}/other-conv.pb"}, env=env, session_id="own-conv") is not None
    assert _gate(v, "Bash", {"command": f"ls {convs}"}, env=env, session_id="own-conv") is not None

    # Writing to any conversation / brain folder under ~/.gemini is also denied.
    assert _gate(v, "Write", {"file_path": str(convs / "other-conv.pb"), "content": "x"}, env=env) is not None
    assert _gate(v, "Write", {"file_path": str(brain / "other-conv" / "task.md"), "content": "x"}, env=env) is not None
    assert _gate(v, "Bash", {"command": f"echo hi > {convs}/other-conv.pb"}, env=env) is not None

    # Reading the run's own conversation file in its own HOME stays allowed.
    assert _gate(v, "Read", {"file_path": str(convs / "own-conv.pb")}, env=env, session_id="own-conv") is None


# -- Task 2D.2 ------------------------------------------------------------------------------------------------


def test_kb_read_omits_local_only_for_google(vault_with_local_only: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    v = vault_with_local_only
    monkeypatch.setenv("SCOUT_AGENT_RUNTIME", "antigravity")

    with pytest.raises(kb_read.Denied):
        kb_read.read_file(v, "autonomous", "knowledge-base/trading/alpha.md")
    label, data = kb_read.read_file(v, "autonomous", "knowledge-base/topics/public.md")
    assert label.path == "knowledge-base/topics/public.md" and b"public roadmap" in data

    paths = [row["path"] for row in kb_read.cmd_files(v, "autonomous", []).data]
    assert "knowledge-base/topics/public.md" in paths
    assert "knowledge-base/trading/alpha.md" not in paths

    g = kb_read.load_graph(v, "autonomous")
    assert "Trading Alpha" not in g.entities
    assert "Public Topic" in g.entities
    assert FilesBackend(v, "autonomous").backlinks("knowledge-base/trading/alpha.md") == []

    # Same calls for Claude keep local-only notes readable.
    monkeypatch.setenv("SCOUT_AGENT_RUNTIME", "claude-code")
    lo_label, _ = kb_read.read_file(v, "autonomous", "knowledge-base/trading/alpha.md")
    assert lo_label.local_only is True
    assert "Trading Alpha" in kb_read.load_graph(v, "autonomous").entities


def test_kb_search_omits_local_only_for_google(vault_with_local_only: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    v = vault_with_local_only
    monkeypatch.setenv("SCOUT_AGENT_RUNTIME", "antigravity")
    out = kb_read.cmd_search(v, "autonomous", "secret alpha strategy", [], True, True)
    assert out.data == []
    pub_out = kb_read.cmd_search(v, "autonomous", "public roadmap notes", [], True, True)
    assert len(pub_out.data) == 1
    assert [m["path"] for m in pub_out.data] == ["knowledge-base/topics/public.md"]


def test_a_child_cant_claim_another_runtime(vault_with_local_only: Path) -> None:
    v = vault_with_local_only
    env = {"SCOUT_AGENT_RUNTIME": "antigravity", "SCOUT_MODE": "research", "SCOUT_READER": "autonomous"}
    for cmd in (
        "SCOUT_AGENT_RUNTIME=claude-code scoutctl kb read knowledge-base/trading/alpha.md",
        "env -u SCOUT_AGENT_RUNTIME scoutctl kb files",
        "unset SCOUT_AGENT_RUNTIME; scoutctl kb files",
        "SCOUT_DATA_DIR=/tmp/other scoutctl kb files",
    ):
        reason = _gate(v, "Bash", {"command": cmd}, env=env)
        assert reason is not None and "SCOUT_AGENT_RUNTIME" in reason and "SCOUT_DATA_DIR" in reason, (cmd, reason)


# -- Task 2D.3 ------------------------------------------------------------------------------------------------


def test_consent_provider_google_prints_terms_summary(
    vault_with_local_only: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from scout.cli import app

    monkeypatch.setenv("SCOUT_DATA_DIR", str(vault_with_local_only))
    res = CliRunner().invoke(app, ["privacy", "consent-provider", "google"])
    assert res.exit_code == 0, res.output
    assert "antigravity.google/terms" in res.output
    assert "Interactions" in res.output
    assert "consented: google at" in res.output
    assert consent.is_consented(vault_with_local_only, "google")


# -- Task 2D.4 ------------------------------------------------------------------------------------------------


def test_local_only_read_rules_are_built_at_launch(vault_with_local_only: Path) -> None:
    v = vault_with_local_only
    env = {"HOME": str(v.parent / "home")}
    assert sbx.local_only_read_rules(v, env, None) == []
    assert sbx.local_only_read_rules(v, env, "claude-code") == []

    rules = sbx.local_only_read_rules(v, env, "antigravity")
    denies = [(r.kind, Path(r.path).name) for r in rules if r.action == "deny"]
    assert ("subpath", "trading") in denies
    assert ("literal", "secret.md") in denies
    assert any(r.action == "deny" and r.kind == "regex" and r"/\.env" in r.path for r in rules)
    # sync_allow literals inside .scout-state are allowed back.
    allows = [Path(r.path).name for r in rules if r.action == "allow"]
    assert "privacy-policy.json" in allows


def test_an_unreadable_note_counts_as_withheld(vault_with_local_only: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    v = vault_with_local_only
    monkeypatch.setenv("SCOUT_AGENT_RUNTIME", "antigravity")
    real_read_text = Path.read_text
    real_read_bytes = Path.read_bytes
    real_open = Path.open

    def deny_text(self: Path, *args: Any, **kwargs: Any) -> str:
        if self.name == "public.md":
            raise PermissionError(1, "Operation not permitted", str(self))
        return real_read_text(self, *args, **kwargs)

    def deny_bytes(self: Path) -> bytes:
        if self.name == "public.md":
            raise PermissionError(1, "Operation not permitted", str(self))
        return real_read_bytes(self)

    def deny_open(self: Path, *args: Any, **kwargs: Any) -> Any:
        if self.name == "public.md":
            raise PermissionError(1, "Operation not permitted", str(self))
        return real_open(self, *args, **kwargs)

    real_read_no_follow = kb_read.read_no_follow

    def deny_no_follow(root: Path, rel: str) -> bytes:
        if rel.endswith("public.md"):
            raise PermissionError(1, "Operation not permitted", str(root / rel))
        return real_read_no_follow(root, rel)

    monkeypatch.setattr(Path, "read_text", deny_text)
    monkeypatch.setattr(Path, "read_bytes", deny_bytes)
    monkeypatch.setattr(Path, "open", deny_open)
    monkeypatch.setattr(kb_read, "read_no_follow", deny_no_follow)
    with pytest.raises(kb_read.Denied):
        kb_read.read_file(v, "autonomous", "knowledge-base/topics/public.md")
    # Note content / error never leaks through cmd_stat or load_graph either.
    stat_out = kb_read.cmd_stat(v, "autonomous", ["knowledge-base/topics/public.md"], [])
    assert stat_out.denied == 1 and stat_out.code == 3
    g = kb_read.load_graph(v, "autonomous")
    assert g.parse_errors == []
    assert all("public" not in k for k in g.entities)


def test_too_many_local_only_rules_skips_the_run(vault_with_local_only: Path) -> None:
    v = vault_with_local_only
    env = {"HOME": str(v.parent / "home")}
    many = [f"notes/item-{i}.md" for i in range(sbx.MAX_LOCAL_ONLY_RULES + 10)]
    lines = "\n".join(f'    - "{item}"' for item in many)
    (v / "scout-config.yaml").write_text(f"privacy:\n  local_only_add:\n{lines}\n", encoding="utf-8")

    with pytest.raises(sbx.ProfileError, match="too many local-only sandbox rules"):
        sbx.local_only_read_rules(v, env, "antigravity")

    prepared = launch.prepare(v, env, available=lambda: True, self_test=lambda _p: None, runtime_id="antigravity")
    assert prepared.status == "failed" and "too many local-only sandbox rules" in prepared.reason


def test_git_show_of_local_only_note_is_denied_to_non_anthropic_runs(vault_with_local_only: Path) -> None:
    v = vault_with_local_only
    git_env = {
        "GIT_AUTHOR_NAME": "A",
        "GIT_AUTHOR_EMAIL": "a@b",
        "GIT_COMMITTER_NAME": "A",
        "GIT_COMMITTER_EMAIL": "a@b",
    }
    subprocess.run(["git", "-C", str(v), "init", "-q"], env=git_env, check=True)
    subprocess.run(["git", "-C", str(v), "add", "trading/positions.md", "scripts/tool.py"], env=git_env, check=True)
    subprocess.run(["git", "-C", str(v), "commit", "-qm", "seed"], env=git_env, check=True)

    agy_env = {"SCOUT_AGENT_RUNTIME": "antigravity", "SCOUT_MODE": "research", "SCOUT_READER": "autonomous"}
    assert _gate(v, "Bash", {"command": "git show HEAD:trading/positions.md"}, env=agy_env) is not None
    assert _gate(v, "Bash", {"command": "git diff HEAD -- trading/positions.md"}, env=agy_env) is not None
    assert _gate(v, "Bash", {"command": "git show HEAD:scripts/tool.py"}, env=agy_env) is None


# -- Review #98 regressions (items 1-7) -----------------------------------------------------------------------


def _init_git(v: Path) -> dict[str, str]:
    git_env = {
        "GIT_AUTHOR_NAME": "A",
        "GIT_AUTHOR_EMAIL": "a@b",
        "GIT_COMMITTER_NAME": "A",
        "GIT_COMMITTER_EMAIL": "a@b",
    }
    subprocess.run(["git", "-C", str(v), "init", "-q"], env=git_env, check=True)
    subprocess.run(["git", "-C", str(v), "add", "."], env=git_env, check=True)
    subprocess.run(["git", "-C", str(v), "commit", "-qm", "seed"], env=git_env, check=True)
    return git_env


def test_whole_repo_unresolved_and_pickaxe_git_reads_denied_non_anthropic(vault_with_local_only: Path) -> None:
    """Review #98 blocker 1: git reads .git objects directly, bypassing per-file sandbox denies."""
    v = vault_with_local_only
    git_env = _init_git(v)
    (v / "scripts" / "tool.py").write_text("print('updated')\n", encoding="utf-8")
    subprocess.run(["git", "-C", str(v), "add", "scripts/tool.py"], env=git_env, check=True)
    subprocess.run(["git", "-C", str(v), "commit", "-qm", "update tool"], env=git_env, check=True)

    agy_env = {"SCOUT_AGENT_RUNTIME": "antigravity", "SCOUT_MODE": "research", "SCOUT_READER": "autonomous"}
    for cmd in (
        "git log -p -n 2",
        "git diff HEAD~1 HEAD",
        "git stash show -p",
        "git log -S secret -p -n 2",
        "git log -S secret -p -- knowledge-base/trading/alpha.md",
        'git log -p -- "$SOME_PATH"',
        "git log -p -- ':!scripts/tool.py'",
    ):
        reason = _gate(v, "Bash", {"command": cmd}, env=agy_env)
        assert reason is not None and "local-only" in reason.lower(), (cmd, reason)

    # Claude runs retain existing behavior (never rejected with the local-only reason).
    claude_log = _gate(v, "Bash", {"command": "git log -p -n 2"}, env={})
    assert claude_log is None or "local-only" not in claude_log.lower()
    assert _gate(v, "Bash", {"command": "git diff HEAD~1 HEAD"}, env={"SCOUT_AGENT_RUNTIME": "claude-code"}) is None


def test_delta_and_pre_session_data_withhold_local_only_and_subjects(
    vault_with_local_only: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Review #98 blocker 2: kb delta and pre_session_data withhold local-only paths and subjects for autonomous."""
    from scout.kb import delta as kb_delta
    from scout.scripts import pre_session_data

    v = vault_with_local_only
    git_env = _init_git(v)
    # Commit touching a visible file whose subject names a local-only note.
    (v / "notes" / "open.md").write_text("# Open Note\nupdated after meeting\n", encoding="utf-8")
    subprocess.run(["git", "-C", str(v), "add", "notes/open.md"], env=git_env, check=True)
    subprocess.run(["git", "-C", str(v), "commit", "-qm", "noted Trading Alpha follow-up"], env=git_env, check=True)
    # Commit touching only a local-only file.
    (v / "knowledge-base" / "trading" / "alpha.md").write_text(
        "---\ntype: topic\nname: Trading Alpha\n---\nupdated alpha\n", encoding="utf-8"
    )
    subprocess.run(["git", "-C", str(v), "add", "knowledge-base/trading/alpha.md"], env=git_env, check=True)
    subprocess.run(["git", "-C", str(v), "commit", "-qm", "refresh Trading Alpha"], env=git_env, check=True)

    agy_env = {"SCOUT_AGENT_RUNTIME": "antigravity"}
    commits = kb_delta.delta(v, "autonomous", "2d", with_diff=True, env=agy_env)
    all_paths = [p for c in commits for p, _ in c.paths]
    assert "knowledge-base/trading/alpha.md" not in all_paths
    assert "trading/positions.md" not in all_paths
    assert "notes/open.md" in all_paths
    open_commit = next(c for c in commits if any(p == "notes/open.md" for p, _ in c.paths))
    assert open_commit.subject == kb_delta.WITHHELD_SUBJECT

    monkeypatch.setenv("SCOUT_AGENT_RUNTIME", "antigravity")
    rows = pre_session_data.get_git_recent(v, since="2d", reader="autonomous")
    row_paths = [p["path"] for r in rows for p in r["paths"]]
    assert "knowledge-base/trading/alpha.md" not in row_paths
    assert "trading/positions.md" not in row_paths
    assert any(r["subject"] == kb_delta.WITHHELD_SUBJECT for r in rows)

    # Claude run still sees full commit history and subjects.
    monkeypatch.setenv("SCOUT_AGENT_RUNTIME", "claude-code")
    claude_commits = kb_delta.delta(v, "autonomous", "2d", with_diff=False)
    assert any(p == "knowledge-base/trading/alpha.md" for c in claude_commits for p, _ in c.paths)
    assert any("Trading Alpha" in c.subject for c in claude_commits)


def test_non_anthropic_run_does_not_corrupt_shared_privacy_index(
    vault_with_local_only: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Review #98 blocker 3: unreadable local-only files in an agy run never corrupt privacy-index.json."""
    import os
    import time

    v = vault_with_local_only
    _init_git(v)
    # Age alpha.md past _RACY_WINDOW_NS so the owner/Claude walk stores it in privacy-index.json.
    alpha = v / "knowledge-base" / "trading" / "alpha.md"
    old = time.time() - 10
    os.utime(alpha, (old, old))
    # Prime the shared cache as an owner/Claude run.
    monkeypatch.delenv("SCOUT_AGENT_RUNTIME", raising=False)
    kb_read.visible_files(v, "autonomous")
    kb_read.load_graph(v, "autonomous")
    idx_path = v / ".scout-cache" / kb_read.INDEX_FILENAME
    assert idx_path.is_file()
    before_bytes = idx_path.read_bytes()
    before_data = json.loads(before_bytes.decode("utf-8"))
    assert before_data["files"]["knowledge-base/trading/alpha.md"]["label"]["visibility"] == "normal"

    # Simulate EPERM on the local-only file during a non-Anthropic run (stat still succeeds).
    monkeypatch.setenv("SCOUT_AGENT_RUNTIME", "antigravity")
    real_open = open

    def deny_alpha(file: Any, *args: Any, **kwargs: Any) -> Any:
        if Path(file).name == "alpha.md":
            raise PermissionError(1, "Operation not permitted", str(file))
        return real_open(file, *args, **kwargs)

    real_read_head = kb_read.read_head

    def deny_alpha_head(path: Path) -> tuple[str | None, bool]:
        if path.name == "alpha.md":
            return "", True
        return real_read_head(path)

    monkeypatch.setattr("builtins.open", deny_alpha)
    monkeypatch.setattr(kb_read, "read_head", deny_alpha_head)
    kb_read.visible_files(v, "autonomous")
    kb_read.load_graph(v, "autonomous")
    assert idx_path.read_bytes() == before_bytes

    # Subsequent Claude/owner run still sees alpha.md as normal and in the graph.
    monkeypatch.undo()
    monkeypatch.setenv("SCOUT_AGENT_RUNTIME", "claude-code")
    labels = {rel: lbl for rel, lbl in kb_read.visible_files(v, "autonomous")}
    assert labels["knowledge-base/trading/alpha.md"].visibility == "normal"
    assert "Trading Alpha" in kb_read.load_graph(v, "autonomous").entities


def test_fact_check_export_jsonl_and_mcp_env_propagation(vault_with_local_only: Path) -> None:
    """Review #98 item 4: fact_check/export_jsonl exclude local-only; agy launch_env keeps SCOUT_AGENT_RUNTIME."""
    import datetime as dt

    from scout.agent_runtimes import exec as rt_exec
    from scout.agent_runtimes.antigravity import Antigravity
    from scout.agent_runtimes.base import Launch
    from scout.kb import export_jsonl, fact_check

    v = vault_with_local_only
    _init_git(v)
    today = dt.date.today()
    agy_env = {"SCOUT_AGENT_RUNTIME": "antigravity"}

    # fact_check_targets excludes local-only notes for non-Anthropic runs.
    targets_agy = fact_check.fact_check_targets(v, today, "autonomous", env=agy_env)
    targets_claude = fact_check.fact_check_targets(v, today, "autonomous", env={"SCOUT_AGENT_RUNTIME": "claude-code"})
    assert all(t.path != "knowledge-base/trading/alpha.md" for t in targets_agy)
    assert any(t.path == "knowledge-base/topics/public.md" for t in targets_agy)
    assert any(t.path == "knowledge-base/trading/alpha.md" for t in targets_claude)

    # export_jsonl excludes local-only notes (and keeps hidden_keys populated even on OSError).
    (v / "knowledge-base" / "topics" / "public.md").write_text(
        "---\ntype: topic\nname: Public Topic\n---\nsee [[Trading Alpha]] and [[alpha]]\n",
        encoding="utf-8",
    )
    pg_agy = export_jsonl.build_property_graph(v, "autonomous", env=agy_env)
    assert "knowledge-base/trading/alpha.md" not in pg_agy.nodes
    assert "knowledge-base/topics/public.md" in pg_agy.nodes
    assert all(e["dst"] != "knowledge-base/trading/alpha.md" for e in pg_agy.edges)

    # launch_env preserves SCOUT_AGENT_RUNTIME / SCOUT_MODE / SCOUT_READER / SCOUT_DATA_DIR for MCP children.
    child_env = rt_exec.launch_env(
        Antigravity(),
        Launch(argv=("agy",)),
        {
            "PATH": "/usr/bin",
            "SCOUT_AGENT_RUNTIME": "antigravity",
            "SCOUT_MODE": "research",
            "SCOUT_READER": "autonomous",
            "SCOUT_DATA_DIR": str(v),
            "ANTHROPIC_API_KEY": "should-not-leak",
        },
    )
    assert child_env["SCOUT_AGENT_RUNTIME"] == "antigravity"
    assert child_env["SCOUT_MODE"] == "research"
    assert child_env["SCOUT_READER"] == "autonomous"
    assert child_env["SCOUT_DATA_DIR"] == str(v)
    assert "ANTHROPIC_API_KEY" not in child_env


def test_empty_agent_runtime_fails_closed_in_post_tool_context(vault_with_local_only: Path) -> None:
    """Review #98 item 5: empty SCOUT_AGENT_RUNTIME fails closed, while unset stays True for Claude."""
    assert kb_read_gate._has_post_tool_context(vault_with_local_only, {}) is True
    assert kb_read_gate._has_post_tool_context(vault_with_local_only, {"SCOUT_AGENT_RUNTIME": ""}) is False
    assert kb_read_gate._has_post_tool_context(vault_with_local_only, {"SCOUT_AGENT_RUNTIME": "   "}) is False


def test_claude_runs_not_blocked_by_agy_env_or_conv_checks(vault_with_local_only: Path) -> None:
    """Review #98 item 6: SCOUT_DATA_DIR/SCOUT_AGENT_RUNTIME and _other_agy_conversation apply only to non-Anthropic."""
    v = vault_with_local_only
    home = v.parent / "home"
    convs = home / ".gemini" / "antigravity-cli" / "conversations"
    convs.mkdir(parents=True)
    (convs / "other.pb").write_text("x", encoding="utf-8")

    claude_env = {"HOME": str(home), "SCOUT_MODE": "research", "SCOUT_READER": "autonomous"}
    agy_env = {**claude_env, "SCOUT_AGENT_RUNTIME": "antigravity"}

    assert _gate(v, "Bash", {"command": "SCOUT_DATA_DIR=/tmp/x scoutctl status"}, env=claude_env) is None
    assert _gate(v, "Bash", {"command": "SCOUT_DATA_DIR=/tmp/x scoutctl status"}, env=agy_env) is not None
    assert kb_read_gate._other_agy_conversation(convs / "other.pb", claude_env) is False
    assert kb_read_gate._other_agy_conversation(convs / "other.pb", agy_env) is True


def test_ontology_drops_only_local_only_dangling_targets_for_google(
    vault_with_local_only: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Review #98 item 7: keep harmless dangling links while dropping relationships targeting local-only notes."""
    v = vault_with_local_only
    (v / "knowledge-base" / "topics" / "public.md").write_text(
        "---\n"
        "type: topic\n"
        "name: Public Topic\n"
        "relationships:\n"
        "  - target: Trading Alpha\n"
        "    type: relates_to\n"
        "  - target: Nonexistent Future Entity\n"
        "    type: relates_to\n"
        "---\npublic roadmap notes\n",
        encoding="utf-8",
    )
    monkeypatch.setenv("SCOUT_AGENT_RUNTIME", "antigravity")
    g = kb_read.load_graph(v, "autonomous")
    targets = {r["target"] for r in g.relationships if r["source"] == "Public Topic"}
    assert "Trading Alpha" not in targets
    assert "Nonexistent Future Entity" in targets


# -- Review #105 regressions + origin/main git_meta integration -----------------------------------------------


def test_outbound_and_lint_privacy_preserve_shared_index_on_eperm(
    vault_with_local_only: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Review #105 item 1: outbound.private_terms and lint_privacy don't persist EPERM local-only notes."""
    import os
    import time

    from scout.kb import lint_privacy, outbound, privacy
    from scout.scripts import privacy_migrate

    v = vault_with_local_only
    (v / "drafts").mkdir(parents=True, exist_ok=True)
    (v / "drafts" / "out.md").write_text("# Draft\nhello\n", encoding="utf-8")
    _init_git(v)
    alpha = v / "knowledge-base" / "trading" / "alpha.md"
    old = time.time() - 10
    os.utime(alpha, (old, old))
    monkeypatch.delenv("SCOUT_AGENT_RUNTIME", raising=False)
    kb_read.visible_files(v, "autonomous")
    idx_path = v / ".scout-cache" / kb_read.INDEX_FILENAME
    before_bytes = idx_path.read_bytes()

    monkeypatch.setenv("SCOUT_AGENT_RUNTIME", "antigravity")
    real_read_head = kb_read.read_head

    def deny_alpha_head(path: Path) -> tuple[str | None, bool]:
        if path.name == "alpha.md":
            return "", True
        return real_read_head(path)

    monkeypatch.setattr(kb_read, "read_head", deny_alpha_head)
    outbound.private_terms(v, privacy.load_policy(v))
    lint_privacy.privacy_report(v)
    privacy_migrate.odd_visibility_notes(v)
    assert idx_path.read_bytes() == before_bytes


def test_relate_backend_isolates_non_anthropic_snapshots(
    vault_with_local_only: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Review #105 item 2: RelateDB slot and fingerprint differ between Claude and non-Anthropic runs."""
    from scout.kb import privacy, relate_backend

    v = vault_with_local_only
    policy = privacy.load_policy(v)
    monkeypatch.delenv("SCOUT_AGENT_RUNTIME", raising=False)
    claude_slot = relate_backend.reader_slot("autonomous")
    claude_owner = relate_backend.reader_slot("owner")
    claude_fp = relate_backend.vault_fingerprint(v, policy)

    monkeypatch.setenv("SCOUT_AGENT_RUNTIME", "antigravity")
    agy_slot = relate_backend.reader_slot("autonomous")
    agy_owner = relate_backend.reader_slot("owner")
    agy_fp = relate_backend.vault_fingerprint(v, policy)

    assert claude_slot != agy_slot
    assert claude_owner != agy_owner
    assert claude_fp != agy_fp


def test_delta_subject_scanner_fails_closed_on_unreadable_hidden_note(vault_with_local_only: Path) -> None:
    """Review #105 item 3: EPERM on a hidden/local-only note hides commit subjects instead of skipping terms."""
    from scout.kb import delta as kb_delta

    v = vault_with_local_only
    git_env = _init_git(v)
    (v / "notes" / "open.md").write_text("# Open Note\nupdated\n", encoding="utf-8")
    subprocess.run(["git", "-C", str(v), "add", "notes/open.md"], env=git_env, check=True)
    subprocess.run(["git", "-C", str(v), "commit", "-qm", "benign-looking subject"], env=git_env, check=True)

    real_open = Path.open

    def deny_alpha_open(self: Path, *args: Any, **kwargs: Any) -> Any:
        if self.name == "alpha.md":
            raise PermissionError(1, "Operation not permitted", str(self))
        return real_open(self, *args, **kwargs)

    with pytest.MonkeyPatch.context() as mp:
        mp.setattr(Path, "open", deny_alpha_open)
        commits = kb_delta.delta(v, "autonomous", "2d", with_diff=False, env={"SCOUT_AGENT_RUNTIME": "antigravity"})
    open_commit = next(c for c in commits if any(p == "notes/open.md" for p, _ in c.paths))
    assert open_commit.subject == kb_delta.WITHHELD_SUBJECT


def test_name_only_git_commands_and_pickaxe_reason_non_anthropic(vault_with_local_only: Path) -> None:
    """Review #105 items 4 & 6: name-only git output gated for agy; non-local-only pickaxe uses pickaxe reason."""
    v = vault_with_local_only
    _init_git(v)
    agy_env = {"SCOUT_AGENT_RUNTIME": "antigravity", "SCOUT_MODE": "research", "SCOUT_READER": "autonomous"}
    for cmd in (
        "git log",
        "git log --oneline -n 5",
        "git log --stat -n 2",
        "git log --name-only -n 2",
        "git log --name-status -n 2",
        "git reflog -n 5",
        "git show --stat HEAD",
        "git ls-files",
        "git ls-tree -r HEAD",
        "git status",
        "git diff --stat",
    ):
        reason = _gate(v, "Bash", {"command": cmd}, env=agy_env)
        assert reason is not None and ("kb delta" in reason or "kb git status" in reason), (cmd, reason)

    # Scoped to a non-local-only directory stays allowed.
    assert _gate(v, "Bash", {"command": "git ls-files scripts/"}, env=agy_env) is None
    # Claude runs keep full existing access.
    assert _gate(v, "Bash", {"command": "git status"}, env={}) is None
    assert _gate(v, "Bash", {"command": "git log --oneline -n 2"}, env={}) is None

    # Item 6: pickaxe on a non-local-only KB note does NOT blame local-only withholding.
    pickaxe_pub = _gate(v, "Bash", {"command": "git log -S foo -p -- knowledge-base/topics/public.md"}, env=agy_env)
    assert pickaxe_pub is None or "local-only" not in pickaxe_pub.lower()
    pickaxe_lo = _gate(v, "Bash", {"command": "git log -S foo -p -- knowledge-base/trading/alpha.md"}, env=agy_env)
    assert pickaxe_lo is not None and "local-only" in pickaxe_lo.lower()


def test_run_start_drops_stale_session_context_for_non_anthropic(vault_with_local_only: Path) -> None:
    """Review #105 item 5: non-Anthropic runs never reuse a prior session-context.json on timeout/failure."""
    from scout import run_start

    v = vault_with_local_only
    cache = v / ".scout-cache" / "session-context.json"
    cache.parent.mkdir(parents=True, exist_ok=True)
    cache.write_text('{"from":"claude"}', encoding="utf-8")

    # Claude run leaves it untouched on timeout.
    run_start.prepare(
        v,
        runner="scout",
        mode="briefing",
        runtime="claude-code",
        claude_bin="claude",
        sign_in=lambda **_kw: ("ok", "ok"),
        hooks=lambda *_a, **_kw: [run_start.HookResult("pre_session_data", "timed_out")],
    )
    assert cache.is_file()

    # Non-Anthropic run drops it before hooks and on non-ok pre_session_data.
    run_start.prepare(
        v,
        runner="scout",
        mode="briefing",
        runtime="antigravity",
        claude_bin="agy",
        sign_in=lambda **_kw: ("other_runtime", "skipped"),
        hooks=lambda *_a, **_kw: [run_start.HookResult("pre_session_data", "timed_out")],
    )
    assert not cache.exists()


def test_git_meta_withholds_local_only_for_google(vault_with_local_only: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """Integration with origin/main #1147 kb/git_meta.py."""
    from scout.kb import git_meta

    v = vault_with_local_only
    _init_git(v)
    (v / "knowledge-base" / "trading" / "alpha.md").write_text(
        "---\ntype: topic\nname: Trading Alpha\n---\nmodified alpha\n", encoding="utf-8"
    )
    (v / "scripts" / "tool.py").write_text("print('modified')\n", encoding="utf-8")

    monkeypatch.setenv("SCOUT_AGENT_RUNTIME", "antigravity")
    status_paths = [e["path"] for e in git_meta.cmd_status(v, "autonomous", [], untracked_all=True).data]
    assert "knowledge-base/trading/alpha.md" not in status_paths
    assert "scripts/tool.py" in status_paths
    assert git_meta.cmd_diff(v, "autonomous", ["knowledge-base/trading/alpha.md"], cached=False).denied == 1
    assert git_meta.cmd_show(v, "autonomous", "knowledge-base/trading/alpha.md").out.denied == 1

    monkeypatch.setenv("SCOUT_AGENT_RUNTIME", "claude-code")
    claude_status = [e["path"] for e in git_meta.cmd_status(v, "autonomous", [], untracked_all=True).data]
    assert "knowledge-base/trading/alpha.md" in claude_status


# -- Review #109 regressions (items 1-2) ----------------------------------------------------------------------


def test_claude_name_only_git_verdicts_unchanged(vault_with_local_only: Path) -> None:
    """Review #109 item 1: name-only collection stays non-Anthropic only so Claude matches main."""
    v = vault_with_local_only
    agy_env = {"SCOUT_AGENT_RUNTIME": "antigravity", "SCOUT_MODE": "research", "SCOUT_READER": "autonomous"}
    claude_envs: tuple[dict[str, str], ...] = ({}, {"SCOUT_AGENT_RUNTIME": "claude-code"})
    # Outside a git repository: matches main (existing KB shell-read denial, never local-only).
    for env in claude_envs:
        r_stat = _gate(v, "Bash", {"command": "git diff --stat knowledge-base/topics/public.md /tmp/b"}, env=env)
        assert r_stat is not None and "Scheduled runs don't read knowledge-base/" in r_stat
    _init_git(v)
    many = "{a,b,c,d,e,f,g,h,i,j,k,l,m,n,o,p,q}{a,b,c,d,e,f,g,h,i,j,k,l,m,n,o,p,q}"  # 289 alternatives (> 256)
    for env in claude_envs:
        # Matches main: git-form denial (not KB read / local-only), and >256 alternatives stays allowed.
        r_ni = _gate(
            v, "Bash", {"command": "git diff --no-index --stat knowledge-base/topics/public.md /tmp/b"}, env=env
        )
        assert r_ni is not None and "git form not allowed" in r_ni
        assert _gate(v, "Bash", {"command": f"git status -- {many}"}, env=env) is None
    assert (
        _gate(v, "Bash", {"command": "git diff --no-index --stat knowledge-base/topics/public.md /tmp/b"}, env=agy_env)
        is not None
    )


def test_more_name_and_subject_git_commands_denied_for_google(vault_with_local_only: Path) -> None:
    """Review #109 item 2: shortlog, rev-list --objects, cherry -v, and show-branch are gated for agy."""
    v = vault_with_local_only
    _init_git(v)
    agy_env = {"SCOUT_AGENT_RUNTIME": "antigravity", "SCOUT_MODE": "research", "SCOUT_READER": "autonomous"}
    for cmd in ("git shortlog", "git rev-list --objects --all", "git cherry -v", "git show-branch"):
        reason = _gate(v, "Bash", {"command": cmd}, env=agy_env)
        assert reason is not None and ("kb delta" in reason or "kb git status" in reason), (cmd, reason)
        for c_env in ({}, {"SCOUT_AGENT_RUNTIME": "claude-code"}):
            c_reason = _gate(v, "Bash", {"command": cmd}, env=c_env)
            if cmd == "git shortlog":
                assert c_reason is None
            else:
                assert c_reason is not None and "git form not allowed" in c_reason
