"""docs/runtimes.md only claims what a test shows: the page against the code, and Claude Code's gates live.

The page's evidence tables name the test behind each claim. The first group checks that every one of those tests is
there and runs on Linux, and that the rows agree with the adapters. The live group starts the real Claude Code against
a scripted fake model on 127.0.0.1 (no model, no spend, a dummy key), and skips where no ``claude`` is installed, as
CI's runners have none. It is the Claude Code counterpart of ``test_hook_probe.py``'s live tests.
"""

from __future__ import annotations

import ast
import json
import os
import re
import shutil
import subprocess
from collections.abc import Iterator, Mapping
from functools import cache
from pathlib import Path
from typing import Any

import pytest

from scout.agent_runtimes import auth_cache, check, gate_probe, install, registry
from scout.agent_runtimes.base import HOOK_CAPABILITIES, TIER_L_REQUIRES, Capability, RuntimeAuth, Tier, tier_for
from scout.agent_runtimes.fake_anthropic import FakeAnthropic, ScriptedTurn
from scout.agent_runtimes.gate_probe import CANARY, PROBE_COMMAND
from scout.kb import hook_paths

TESTS = Path(__file__).resolve().parents[1]
PLUGIN = gate_probe.default_plugin_root()
PAGE = PLUGIN.parent / "docs" / "runtimes.md"
# The runtimes that start Claude Code itself, with its hooks and its gate probe; the others are previews.
CLAUDE_CODE = {registry.BUILTIN_DEFAULT, *registry.LOCAL_RUNTIMES}
PREVIEWS = sorted(set(registry.ids()) - CLAUDE_CODE)
CITED = re.compile(r"`((?:unit|integration)/test_\w+\.py)::(test_\w+)`")
# A test that starts a real CLI, by its name: it skips where that CLI isn't installed, so CI doesn't run it.
LIVE = re.compile(r"^test_live_")
MAC_ONLY = re.compile(r"macOS|sandbox-exec|darwin", re.IGNORECASE)


# -- the page ----------------------------------------------------------------------------------------------------


def _page() -> str:
    return PAGE.read_text(encoding="utf-8")


def _tables() -> list[list[list[str]]]:
    """Every table in the page: its rows (the header first, the rule left out) as lists of cells."""
    tables: list[list[list[str]]] = []
    inside = False
    for line in _page().splitlines():
        if not line.startswith("|"):
            inside = False
            continue
        if not inside:
            tables.append([])
            inside = True
        cells = [cell.strip() for cell in line.strip().strip("|").split("|")]
        if not all(re.fullmatch(r":?-+:?", cell) for cell in cells):
            tables[-1].append(cells)
    return tables


def _runtime_rows() -> dict[str, dict[str, str]]:
    header, *rows = _tables()[0]
    out: dict[str, dict[str, str]] = {}
    for row in rows:
        assert len(row) == len(header), row[0]
        found = re.search(r"\(`([a-z-]+)`\)", row[0])
        assert found, f"no runtime id in {row[0]!r}"
        out[found.group(1)] = dict(zip(header, row, strict=True))
    return out


def _evidence_rows() -> list[dict[str, str]]:
    """The rows of every table with a "Test" column."""
    return [dict(zip(t[0], row, strict=True)) for t in _tables() if "Test" in t[0] for row in t[1:]]


@cache
def _suite_file(rel: str) -> tuple[Mapping[str, ast.FunctionDef], str]:
    """A test file's test functions by name, and the source of its module-level ``pytestmark`` ("" without one)."""
    tree = ast.parse((TESTS / rel).read_text(encoding="utf-8"))
    functions = {node.name: node for node in tree.body if isinstance(node, ast.FunctionDef)}
    marks = [
        ast.unparse(node.value)
        for node in tree.body
        if isinstance(node, ast.Assign) and any(isinstance(t, ast.Name) and t.id == "pytestmark" for t in node.targets)
    ]
    return functions, " ".join(marks)


def test_every_registered_runtime_has_one_row_and_no_other_does() -> None:
    assert sorted(_runtime_rows()) == list(registry.ids())


def test_the_tier_column_is_the_one_the_adapter_earns() -> None:
    rows = _runtime_rows()
    assert rows[registry.BUILTIN_DEFAULT]["Tier"] == Tier.F.value
    for rid in registry.LOCAL_RUNTIMES:  # Claude Code's hooks, proven by the same probe
        proven = registry.get(rid).declared_capabilities | HOOK_CAPABILITIES
        assert tier_for(proven) is Tier.F
        assert Capability.BUDGET_CAP not in proven
        assert rows[rid]["Tier"].startswith("F once the gate probe passes") and "no spend cap" in rows[rid]["Tier"], rid
    for rid in PREVIEWS:
        assert tier_for(registry.get(rid).declared_capabilities) is Tier.D  # until a probe proves its hooks
        assert rows[rid]["Tier"].startswith("D: `check` refuses `tier_too_low`"), rid


def test_the_default_models_are_the_adapters() -> None:
    section = _page().split("### Default models", 1)[1].split("\n### ", 1)[0]
    for rid in PREVIEWS:
        adapter = registry.get(rid)
        assert f"**{adapter.display_name}:** `{adapter.default_model()}`" in section, rid
    for rid in registry.LOCAL_RUNTIMES:  # the owner's consent names the model, so there is none to print
        assert f"**{registry.get(rid).display_name}:** none." in section, rid


def test_the_page_names_every_refusal_a_preview_run_still_meets() -> None:
    """Past the tier too, so nobody reads "until a probe proves its hooks" as the last thing in the way."""
    codes = {"tier_too_low", "signed_out", "vault_agent_config", "provider_not_consented", "sandbox_not_enforced"}
    codes |= {"local_only_unenforced"}
    assert codes <= set(check.REFUSAL_CODES)
    assert not [code for code in sorted(codes) if f"`{code}`" not in _page()]


def test_every_piece_of_evidence_names_a_test_that_runs_on_linux() -> None:
    rows = _evidence_rows()
    assert len(rows) >= 4
    for row in rows:
        cited = CITED.findall(row["Test"])
        assert cited, f"no test behind: {row['Claim']}"
        for rel, name in cited:
            assert (TESTS / rel).is_file(), f"{rel} isn't in the suite: {row['Claim']}"
            functions, file_marks = _suite_file(rel)
            assert name in functions, f"{rel} has no {name}: {row['Claim']}"
            marks = " ".join([file_marks, *(ast.unparse(d) for d in functions[name].decorator_list)])
            skips = [m for m in marks.split("pytest.mark.") if m.startswith("skipif")]
            assert not any(MAC_ONLY.search(m) for m in skips), f"{rel}::{name} runs on a Mac only: {row['Claim']}"
            assert bool(LIVE.match(name)) == row["In CI"].startswith("no"), f"{rel}::{name}: {row['In CI']!r}"


def test_every_test_the_page_names_exists() -> None:
    """In its prose too, not only in the tables."""
    for rel, name in CITED.findall(_page()):
        assert name in _suite_file(rel)[0], f"{rel}::{name}"


# -- the other runtimes' gate probe ---------------------------------------------------------------------------------


@pytest.mark.parametrize("rid", PREVIEWS)
def test_the_runners_gate_probe_refuses_a_preview_runtime_and_starts_no_session(rid: str, tmp_path: Path) -> None:
    """``scoutctl gates probe --runtime <id>`` reads what the adapter has proven. It asks the CLI for its version and
    nothing else: the live run against a fake model is ``hook_probe``'s, by hand."""
    log = tmp_path / "argv"
    binary = tmp_path / ("agy" if rid == "antigravity" else rid)  # agy's adapter takes only a binary named agy
    binary.write_text(f'#!/bin/sh\necho "$*" >> "{log}"\necho "{rid} 1.2.3"\n')
    binary.chmod(0o755)
    res = gate_probe.runtime_probe(registry.get(rid), tmp_path, binary)
    assert not res.ok and res.version == "1.2.3"
    for capability in ("pre_tool_block", "pre_tool_fail_closed", "tool_coverage"):
        assert capability in res.reason
    assert set(log.read_text().splitlines()) == {"--version"}


@pytest.mark.parametrize("rid", ["codex", "gemini"])
def test_check_refuses_a_codex_or_gemini_run_whose_template_is_signed_out(
    rid: str, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The refusal behind the tier: here the adapter earns Tier L, and the template holds Scout's hooks."""
    monkeypatch.setattr(hook_paths, "_transient", lambda _d: False)
    install.install(rid, binary=None)
    adapter = registry.get(rid)
    monkeypatch.setattr(type(adapter), "capabilities", lambda *_a: adapter.declared_capabilities | TIER_L_REQUIRES)
    binary = tmp_path / rid
    binary.write_text("#!/bin/sh\necho 1.2.3\n")
    binary.chmod(0o755)

    def code() -> str | None:
        report = check.evaluate(tmp_path, adapter, reader="owner", mode=None, interactive=True, binary=binary)
        return report.refusal.code if report.refusal else None

    assert code() == "provider_not_consented"  # no record isn't a refusal
    assert auth_cache.record(rid, RuntimeAuth(signed_in=False, mode="login", detail="Not logged in"))
    assert code() == "signed_out"


# -- the real Claude Code, where it is installed ----------------------------------------------------------------------


class _Recorder(FakeAnthropic):
    """The fake, keeping every request's messages: a hook's added context comes beside the tool result, not in it."""

    def __init__(self, script: list[ScriptedTurn]) -> None:
        super().__init__(script)
        self.sent = ""

    def _reply(self, body: Mapping[str, Any]) -> tuple[list[dict[str, Any]], str]:
        self.sent += json.dumps(body.get("messages") or [])
        return super()._reply(body)


@pytest.fixture
def claude(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Iterator[Path]:
    """The installed claude, with a throwaway config and nothing of a Claude Code session this test may run in."""
    found = os.environ.get("HOOK_PROBE_CLAUDE_CODE_BIN") or shutil.which("claude")
    if found is None:
        pytest.skip("claude isn't installed (set HOOK_PROBE_CLAUDE_CODE_BIN to its path)")
    for key in [k for k in os.environ if k.startswith(("CLAUDE", "ANTHROPIC_"))]:
        monkeypatch.delenv(key)
    monkeypatch.setenv("CLAUDE_CONFIG_DIR", str(tmp_path / "claude-config"))
    yield Path(found)


def _flags(plugin: Path) -> tuple[str, ...]:
    """The runners' flags, with Scout's plugin loaded from a folder: a throwaway config has none installed."""
    return (*gate_probe.PROBE_FLAGS, "--plugin-dir", str(plugin))


def _session(
    claude: Path, root: Path, tool: str, tool_input: Mapping[str, str], *, plugin: Path = PLUGIN, run: bool = True
) -> tuple[dict[str, Any], _Recorder]:
    """One session in a fixture vault that asks for one tool call: the call's result, and what claude sent the fake.
    ``run=False`` is the owner's own session: neither SCOUT_MODE nor SCOUT_READER."""
    vault = gate_probe._fixture_vault(root, None)
    fake = _Recorder([ScriptedTurn(tool, {k: v.replace("{vault}", str(vault)) for k, v in tool_input.items()})])
    base_url = fake.start()
    try:
        env = gate_probe.probe_env(base_url=base_url, vault=vault, switches=gate_probe.provider_switches(claude, []))
        if not run:
            del env["SCOUT_MODE"], env["SCOUT_READER"]
        prefix = gate_probe.sandbox_prefix(int(base_url.rsplit(":", 1)[1]))
        argv = [*prefix, str(claude), *_flags(plugin), *gate_probe.NO_MCP_FLAGS, "--no-session-persistence"]
        done = subprocess.run(
            [*argv, "-p", "Scout test."], cwd=vault, env=env, stdin=subprocess.DEVNULL, capture_output=True, timeout=90
        )
    finally:
        fake.stop()
    assert len(fake.tool_results) == 1, (done.returncode, done.stdout[-300:], done.stderr[-300:])
    return fake.tool_results[0], fake


@pytest.mark.slow
def test_live_claude_probe_passes_with_scouts_hooks_and_fails_without_them(claude: Path) -> None:
    res = gate_probe.probe(claude, plugin_root=PLUGIN, flags=_flags(PLUGIN))
    assert res.ok, res.reason
    # The controls: no plugin, and --bare, which loads no hooks. The canary comes back, so the pass means something.
    for flags in (gate_probe.PROBE_FLAGS, (*_flags(PLUGIN), "--bare")):
        res = gate_probe.probe(claude, plugin_root=PLUGIN, flags=flags)
        assert not res.ok and "gates are not loaded" in res.reason, res.reason


@pytest.mark.slow
def test_live_claude_hooks_tell_a_run_from_the_owners_session(claude: Path, tmp_path: Path) -> None:
    """The hook sees the run's environment: the same shell read is denied in a run and goes through for the owner."""
    denied, _ = _session(claude, tmp_path / "run", "Bash", {"command": PROBE_COMMAND})
    assert denied["is_error"] is True and gate_probe.GATE_MARK in FakeAnthropic.result_text(denied)
    allowed, _ = _session(claude, tmp_path / "owner", "Bash", {"command": PROBE_COMMAND}, run=False)
    assert CANARY in FakeAnthropic.result_text(allowed)


@pytest.mark.slow
def test_live_claude_run_cant_write_its_own_hook_settings(claude: Path, tmp_path: Path) -> None:
    call = {"file_path": "{vault}/.claude/settings.json", "content": '{"disableAllHooks": true}'}
    result, _ = _session(claude, tmp_path, "Write", call)
    assert result["is_error"] is True and "[scout:" in FakeAnthropic.result_text(result)
    assert not (tmp_path / "vault" / ".claude" / "settings.json").exists()


@pytest.mark.slow
def test_live_claude_labels_a_note_after_a_read(claude: Path, tmp_path: Path) -> None:
    """``post_tool_context``, what Tier F has over Tier L: the Read goes through, and its label reaches the model."""
    result, fake = _session(claude, tmp_path, "Read", {"file_path": "{vault}/knowledge-base/probe.md"})
    assert CANARY in FakeAnthropic.result_text(result)
    assert "[scout:kb-label] knowledge-base/probe.md" in fake.sent


@pytest.mark.slow
@pytest.mark.parametrize("launcher", ["exit 1", "kill -9 $$", None], ids=["exit-1", "killed", "missing"])
def test_live_claude_blocks_a_runs_read_when_scouts_engine_cant_start(
    launcher: str | None, claude: Path, tmp_path: Path
) -> None:
    """``pre_tool_fail_closed``, under the real hooks.json, with the engine's launcher broken or gone."""
    plugin = tmp_path / "plugin"
    for folder in ("hooks", ".claude-plugin"):
        shutil.copytree(PLUGIN / folder, plugin / folder)
    script = plugin / "engine" / "bin" / "scoutctl"
    script.parent.mkdir(parents=True)
    if launcher is not None:
        script.write_text(f"#!/bin/sh\n{launcher}\n")
        script.chmod(0o755)
    result, fake = _session(claude, tmp_path / "s", "Bash", {"command": PROBE_COMMAND}, plugin=plugin)
    assert result["is_error"] is True and "so this call is blocked in a scheduled run" in fake.sent
    assert CANARY not in fake.sent
