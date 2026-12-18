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


def test_a_run_cant_read_or_write_another_agy_conversation(vault_with_local_only: Path) -> None:
    v = vault_with_local_only
    home = v.parent / "home"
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

    monkeypatch.setattr(Path, "read_text", deny_text)
    monkeypatch.setattr(Path, "read_bytes", deny_bytes)
    monkeypatch.setattr(Path, "open", deny_open)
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
