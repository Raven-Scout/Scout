"""Startup-latency tests for scoutctl.

These assert that import + help + version paths stay fast so the
scout-app UI doesn't feel laggy when invoking scoutctl on user actions.

Budgets have CI headroom. A heavy import creeping onto the `version` path is
caught by counting modules, which no runner's speed can move.
"""

from __future__ import annotations

import ast
import json
import os
import subprocess
import sys
import time
from pathlib import Path

import pytest

from tests.unit.privacy_vault_helpers import build_privacy_vault

HELP_BUDGET_MS = 250
# `version` runs the same import path as `--help` (typer + scout.cli) and costs
# the same: 52-100ms vs 54-109ms best-of-N on macos-latest, ~63ms on
# ubuntu-latest. It had a tighter 150ms budget that failed on shared macOS
# runners running ~3x slow for a whole test (best of 5: 153ms; #310). Best-of-N
# filters a spike, not a runner that is slow throughout, and CPU time on those
# runners varied as much as wall time did. So it shares the --help ceiling, and
# regressions are caught by `test_scoutctl_version_imports_little_beyond_typer`.
VERSION_BUDGET_MS = HELP_BUDGET_MS
# `scoutctl version` loads 14 modules beyond a bare `import typer` today (scout's
# own, a few typer submodules, dataclasses, json). One extra top-level import
# takes it to: watchdog.observers 31, yaml 38, rich.console 66, textual.app 250+.
VERSION_MAX_EXTRA_MODULES = 20
# What a `kb` read must never load outside a scheduled run: the run broker, the shell reader behind the hooks, and
# the packages other commands use. Every agent lookup is a fresh process, so each import is paid every time.
KB_BANNED_MODULES = ("scout.sandbox.broker", "scout.kb.live_run", "scout.lab", "scout.tui")
KB_BANNED_PACKAGES = frozenset({"jinja2", "markdown_it", "requests", "rich", "socket", "textual", "watchdog"})
# These reads load 37 to 43 of scout's own modules today, 5 of them small ones the CLI always loads.
KB_MAX_SCOUT_MODULES = 45
# `budget show` does real file I/O (vault config + the dotfile probe), so it
# gets a looser budget than --help — but it sits on an interactive scout-app
# path, so a heavy import creeping in must still show up here.
BUDGET_SHOW_BUDGET_MS = 400
# `scoutctl hook connector-log` runs after every tool call in a vault that wires it as a PostToolUse
# hook, so the launcher sends it to the thin entry `python -m scout.hooks` (#927). It reads the vault
# config and the custom connectors and appends one locked row, so it costs more than `--help`'s
# imports do, but it shares that ceiling: through scout.cli it took 2.4x the entry's time.
HOOK_BUDGET_MS = HELP_BUDGET_MS
# Packages one connector-log call must never load (tests/perf/test_no_heavy_imports.py bans the same
# ones from scout.cli's top level); scout.cli, scout.kb and scout.tui are checked by name.
HOOK_BANNED_PACKAGES = frozenset({"typer", "click", "rich", "textual", "jinja2", "watchdog"})
_RUNS = 5

CONNECTOR_LOG_PAYLOAD = json.dumps(
    {
        "session_id": "00000000-0000-4000-8000-000000000000",
        "hook_event_name": "PostToolUse",
        "tool_name": "Bash",
        "tool_input": {"command": "cd repo && gh pr list --limit 5", "description": "List pull requests"},
        "tool_response": {"stdout": "x" * 2000, "stderr": "", "interrupted": False, "isImage": False},
        "tool_use_id": "toolu_0123456789",
    }
)

# Prints the loaded module names at exit. It imports nothing that `import typer`
# or scout.cli wouldn't, so the two runs differ only by what they load.
_LOADED_MODULES = (
    "import atexit, runpy, sys\n"
    "atexit.register(lambda: sys.stderr.write('\\nMODULES=' + repr(sorted(sys.modules)) + '\\n'))\n"
)


def _best_latency_ms(args: list[str]) -> tuple[float, str]:
    """Best-of-N startup latency: the minimum elapsed over ``_RUNS`` invocations.

    A single subprocess sample includes OS scheduling / cold-disk / shared-runner
    noise (the source of past CI flakes — a lone 192ms spike against a 150ms
    budget). The *minimum* reflects the achievable floor, which is what actually
    regresses when a heavy top-level import is added — so the guard stays
    meaningful while no longer flaking on one noisy sample. Returns
    ``(best_ms, last_stdout)``.
    """
    best = float("inf")
    stdout = ""
    for _ in range(_RUNS):
        start = time.perf_counter()
        result = subprocess.run(
            [sys.executable, "-m", "scout.cli", *args],
            capture_output=True,
            text=True,
            timeout=5,
        )
        elapsed_ms = (time.perf_counter() - start) * 1000
        assert result.returncode == 0
        stdout = result.stdout
        best = min(best, elapsed_ms)
    return best, stdout


def _loaded_modules(code: str, *, stdin: str | None = None, env: dict[str, str] | None = None) -> set[str]:
    result = subprocess.run(
        [sys.executable, "-c", _LOADED_MODULES + code], input=stdin, env=env, capture_output=True, text=True, timeout=10
    )
    assert result.returncode == 0, result.stderr
    line = next(line for line in result.stderr.splitlines() if line.startswith("MODULES="))
    return set(ast.literal_eval(line.removeprefix("MODULES=")))


@pytest.mark.perf
def test_scoutctl_help_latency() -> None:
    best_ms, _ = _best_latency_ms(["--help"])
    assert best_ms < HELP_BUDGET_MS, (
        f"scoutctl --help took {best_ms:.0f}ms (best of {_RUNS}, budget: {HELP_BUDGET_MS}ms). "
        "Check for heavy top-level imports."
    )


@pytest.mark.perf
def test_scoutctl_version_latency() -> None:
    best_ms, stdout = _best_latency_ms(["version"])
    assert stdout.strip(), "version should emit to stdout"
    assert best_ms < VERSION_BUDGET_MS, (
        f"scoutctl version took {best_ms:.0f}ms (best of {_RUNS}, budget: {VERSION_BUDGET_MS}ms)."
    )


@pytest.mark.perf
def test_scoutctl_version_imports_little_beyond_typer() -> None:
    """`scoutctl version` loads few modules beyond the `import typer` it can't avoid."""
    typer_modules = _loaded_modules("import typer")
    version_modules = _loaded_modules(
        "sys.argv = ['scoutctl', 'version']\nrunpy.run_module('scout.cli', run_name='__main__', alter_sys=True)"
    )
    extra = version_modules - typer_modules
    packages = sorted({name.split(".")[0] for name in extra} - {"scout", "typer"})
    assert len(extra) <= VERSION_MAX_EXTRA_MODULES, (
        f"scoutctl version loads {len(extra)} modules beyond `import typer` (limit {VERSION_MAX_EXTRA_MODULES}). "
        f"New packages besides scout/typer: {packages}. Move heavy imports inside the commands that need them."
    )


@pytest.mark.perf
@pytest.mark.parametrize(
    "args", [["query"], ["neighbors", "priya"], ["search", "gift"], ["files"], ["read", "inbox.md"]], ids=" ".join
)
def test_kb_reads_load_only_what_they_use(tmp_path: Path, args: list[str]) -> None:
    """The modules one `kb` read loads, which no runner's speed can move."""
    vault = build_privacy_vault(tmp_path)
    env = {k: v for k, v in os.environ.items() if not k.startswith("SCOUT_")}
    argv = ["scoutctl", "kb", *args, "--repo", str(vault)]
    modules = _loaded_modules(f"sys.argv = {argv!r}\nrunpy.run_module('scout.cli', run_name='__main__')", env=env)
    assert "scout.kb.read" in modules
    banned = sorted(
        m
        for m in modules
        if m.split(".")[0] in KB_BANNED_PACKAGES or any(m == b or m.startswith(b + ".") for b in KB_BANNED_MODULES)
    )
    assert banned == [], "Move these imports inside the functions that need them."
    own = sorted(m for m in modules if m.split(".")[0] == "scout")
    assert len(own) <= KB_MAX_SCOUT_MODULES, f"{len(own)} of scout's modules (limit {KB_MAX_SCOUT_MODULES}): {own}"


def _run_env(vault: Path) -> dict[str, str]:
    """A scheduled run's environment in ``vault``: connector-log writes nothing outside a run."""
    vault.mkdir(exist_ok=True)
    (vault / "scout-config.yaml").write_text("user: {}\n")
    env = {k: v for k, v in os.environ.items() if not k.startswith("SCOUT_")}
    return {**env, "SCOUT_DATA_DIR": str(vault), "SCOUT_MODE": "morning-briefing"}


def _rows_logged(vault: Path) -> int:
    return sum(len(f.read_text().splitlines()) for f in vault.glob(".scout-logs/connector-calls-*.jsonl"))


def _best_hook_latency_ms(module_args: list[str], env: dict[str, str]) -> float:
    """Best-of-N latency of one connector-log call, as :func:`_best_latency_ms` measures a command."""
    best = float("inf")
    for _ in range(_RUNS):
        start = time.perf_counter()
        result = subprocess.run(
            [sys.executable, "-m", *module_args],
            input=CONNECTOR_LOG_PAYLOAD,
            env=env,
            capture_output=True,
            text=True,
            timeout=10,
        )
        elapsed_ms = (time.perf_counter() - start) * 1000
        assert (result.returncode, result.stdout, result.stderr) == (0, "", "")
        best = min(best, elapsed_ms)
    return best


@pytest.mark.perf
def test_connector_log_hook_latency(tmp_path: Path) -> None:
    """A vault that wires connector-log as a PostToolUse hook pays this after every tool call (#927)."""
    env = _run_env(tmp_path / "vault")
    best_ms = _best_hook_latency_ms(["scout.hooks", "connector-log"], env)
    assert _rows_logged(tmp_path / "vault") == _RUNS, "every call should log its row"
    assert best_ms < HOOK_BUDGET_MS, (
        f"`python -m scout.hooks connector-log` took {best_ms:.0f}ms (best of {_RUNS}, budget: {HOOK_BUDGET_MS}ms). "
        "Check what scout.hooks.connector_log imports."
    )


@pytest.mark.perf
def test_connector_log_hook_starts_faster_than_the_cli_command(tmp_path: Path) -> None:
    """The thin entry must beat ``scoutctl hook connector-log`` through scout.cli, on any runner.

    Both are best-of-N on the same machine in the same test, so a slow runner slows both. The CLI
    path costs the entry's work plus `import typer` and scout.cli, about 2x the entry's time.
    """
    thin_ms = _best_hook_latency_ms(["scout.hooks", "connector-log"], _run_env(tmp_path / "thin"))
    cli_ms = _best_hook_latency_ms(["scout.cli", "hook", "connector-log"], _run_env(tmp_path / "cli"))
    assert _rows_logged(tmp_path / "thin") == _rows_logged(tmp_path / "cli") == _RUNS
    assert thin_ms < cli_ms * 0.85, (
        f"the thin entry took {thin_ms:.0f}ms and scout.cli took {cli_ms:.0f}ms (best of {_RUNS} each): "
        "the entry should skip typer and scout.cli."
    )


@pytest.mark.perf
def test_connector_log_hook_loads_no_cli_or_heavy_package(tmp_path: Path) -> None:
    """What one logged call loads, which no runner's speed can move: never the CLI or a package it is kept clear of."""
    env = _run_env(tmp_path / "vault")
    hook = "sys.argv = ['scout.hooks', 'connector-log']\nrunpy.run_module('scout.hooks', run_name='__main__')"
    modules = _loaded_modules(hook, stdin=CONNECTOR_LOG_PAYLOAD, env=env)
    assert _rows_logged(tmp_path / "vault") == 1
    assert "scout.hooks.connector_log" in modules
    heavy = sorted(
        m
        for m in modules
        if m.split(".")[0] in HOOK_BANNED_PACKAGES or m == "scout.cli" or m.startswith(("scout.kb", "scout.tui"))
    )
    assert heavy == [], "Move these imports out of scout.hooks.connector_log and what it imports."


@pytest.mark.perf
def test_scoutctl_budget_show_latency() -> None:
    """scout-app calls this when the Settings pane opens."""
    best_ms, stdout = _best_latency_ms(["budget", "show", "--json"])
    assert "skip_threshold_usd" in stdout
    assert best_ms < BUDGET_SHOW_BUDGET_MS, (
        f"scoutctl budget show took {best_ms:.0f}ms (best of {_RUNS}, "
        f"budget: {BUDGET_SHOW_BUDGET_MS}ms). Check for heavy top-level imports."
    )
