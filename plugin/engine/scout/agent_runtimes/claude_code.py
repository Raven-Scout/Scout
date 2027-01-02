"""The ``claude-code`` adapter: today's scheduled-run launch, behind the interface.

Nothing here changes how a run starts. ``headless_argv`` is the runners' launch line
(``--permission-mode auto --model M --max-budget-usd N --name R -p PROMPT``, spec G4),
and a golden test pins it. ``classify_failure`` is :mod:`scout.run_failure`'s judgement, the
one the retry wrapper and the run ledger go by.
"""

from __future__ import annotations

import os
from collections.abc import Iterable, Iterator, Mapping
from datetime import UTC, datetime
from pathlib import Path

from scout import models
from scout.agent_runtimes.base import (
    HOOK_CAPABILITIES,
    Capability,
    Failure,
    FailureKind,
    Launch,
    ProcessMarkers,
    RunEvent,
    RunRequest,
    RuntimeAuth,
    SandboxPaths,
)

# Everything Claude Code does for Scout once its hooks are proven to load. Not
# path_deny (Scout's OS sandbox is Scout's, not the runtime's) and not
# mcp_tool_allowlist (restrict_tools is enforced by Scout's hook, i.e. pre_tool_block).
FULL_CAPABILITIES: frozenset[Capability] = frozenset(
    {
        Capability.PRE_TOOL_BLOCK,
        Capability.PRE_TOOL_FAIL_CLOSED,
        Capability.HOOK_ENV,
        Capability.TOOL_COVERAGE,
        Capability.GATE_CONFIG_OUTSIDE_SESSION,
        Capability.POST_TOOL_CONTEXT,
        Capability.MCP_STDIO,
        Capability.HEADLESS_EVENTS,
        Capability.USAGE_TOKENS,
        Capability.COST_ESTIMATE,
        Capability.BUDGET_CAP,
        Capability.CUSTOM_ENDPOINT,
        Capability.SKILLS,
        Capability.COMMANDS,
        Capability.CONTEXT_FILE,
    }
)
# What Claude Code does whatever its hooks do: everything above but what the gate probe has to prove.
DECLARED_CAPABILITIES: frozenset[Capability] = FULL_CAPABILITIES - HOOK_CAPABILITIES

# Claude Code's tools a scheduled run doesn't need, by their exact names. hooks.json refuses each in a run, its
# subagents included, and says what to use instead; an owner's session keeps them all. A test holds the two together.
# PowerShell (off unless the owner turned it on, except on Windows): the gates read shell commands as Bash's.
WITHHELD_TOOLS: tuple[str, ...] = (
    "PowerShell",
    "Monitor",
    "Skill",
    "NotebookEdit",
    "ReadMcpResourceTool",
    "ReadMcpResourceDirTool",
    "LSP",
    "Workflow",
    "ShareOnboardingGuide",
    "PublishPlugin",
    "DesignSync",
    "RemoteTrigger",
    "CronCreate",  # a kept job runs later, in the owner's own session
    "EnterWorktree",  # a copy of the vault, whose notes the gates don't know
)

# The argv words live_run.py and kb/hook.py look for in a run's claude process (#595).
MARKER_WORDS: tuple[str, ...] = ("--name", "-p", "--max-budget-usd")
# Claude Code otherwise retitles its process "claude", hiding the argv from ps.
MARKER_ENV: dict[str, str] = {"CLAUDE_CODE_DISABLE_TERMINAL_TITLE": "1"}


def _new_transcript(folder: Path, since: float) -> bool:
    """Whether *folder* holds a ``*.jsonl`` modified at or after *since*. Raises OSError when it can't be read."""
    with os.scandir(folder) as entries:
        return any(e.name.endswith(".jsonl") and e.stat().st_mtime >= since for e in entries)


class ClaudeCode:
    id = "claude-code"
    display_name = "Claude Code"
    provider = "anthropic"
    declared_capabilities = DECLARED_CAPABILITIES  # includes budget_cap: --max-budget-usd
    interactive_host = True  # the skills run inside the session already running, under its own hooks
    keeps_events = False

    # -- the binary ---------------------------------------------------------

    def locate(self, hint: Path | None) -> Path | None:
        from scout.scripts.bootstrap import resolve_claude_bin

        found = Path(resolve_claude_bin(str(hint) if hint else ""))
        return found if os.access(found, os.X_OK) else None

    def version(self, binary: Path) -> str | None:
        from scout.agent_runtimes.gate_probe import claude_version

        return claude_version(binary)

    def auth_status(self, binary: Path) -> RuntimeAuth:
        from scout import claude_auth

        st = claude_auth.status()
        if st.mode == "token":
            ok = not st.problems and (st.days_left is None or st.days_left >= 0)
            return RuntimeAuth(signed_in=ok, mode="token", detail=st.expiry_text() or st.location)
        # The interactive login: only a session can tell whether it still works.
        return RuntimeAuth(signed_in=None, mode="login", detail=st.location)

    def capabilities(self, vault: Path, binary: Path, version: str | None) -> frozenset[Capability]:
        """The full set when the gate probe passes for this claude, else the set without the hook capabilities.

        Uses the runners' own probe cache (``scoutctl gates probe --cached``), which re-probes, free and
        locally, when the version, hooks, flags or settings changed (spec §8.3 rule 4). Without the
        hooks the tier is D, so ``check`` refuses a run on the canonical vault.
        """
        from scout.agent_runtimes import gate_probe

        try:
            result = gate_probe.cached_probe(vault, binary, plugin_root=gate_probe.default_plugin_root())
        except Exception:  # noqa: BLE001 - a probe that can't run proves nothing
            return DECLARED_CAPABILITIES
        if result.ok and (version is None or result.claude_version == version):
            return FULL_CAPABILITIES
        return DECLARED_CAPABILITIES

    def sandbox_paths(self, env: Mapping[str, str]) -> SandboxPaths:
        """Nothing extra: ~/.claude and the vault's .claude/ are in the sandbox's own list (``kernel_trees``)."""
        return SandboxPaths()

    # -- models -------------------------------------------------------------

    def validate_model(self, value: object, *, where: str) -> str:
        return models.validate_model(value, where=where)

    def default_model(self) -> str:
        return models.BUILTIN_DEFAULT

    def known_models(self) -> tuple[str, ...]:
        return models.ALIASES

    # -- a run ----------------------------------------------------------------

    def headless_argv(self, req: RunRequest) -> Launch:
        """Today's runner launch, word for word. The cap is passed through as text, never re-formatted."""
        binary = req.binary or self.locate(None)
        if binary is None:
            raise FileNotFoundError("claude not found (pass --bin, or install Claude Code)")
        argv: list[str] = [str(binary), "--permission-mode", "auto", "--model", req.model]
        if req.budget_cap is not None:
            argv += ["--max-budget-usd", req.budget_cap]
        argv += ["--name", req.run_name, "-p", req.prompt]
        return Launch(argv=tuple(argv), env=dict(MARKER_ENV), stdin=None)

    def session_started(self, vault: Path, since: float) -> bool | None:
        """Whether a Claude Code session in *vault* has written a transcript since *since* (epoch seconds).

        Claude Code keeps a session's transcript in a folder named after the working directory (the runner
        ``cd``s into the vault). True as soon as any transcript there is that new, so a session someone else
        has open in the vault reads as started. None, "can't tell", when that folder isn't there yet (a
        vault's first run, a moved ``CLAUDE_CONFIG_DIR``), when a folder or file can't be read, or when
        another folder under ``projects/`` got a new transcript meanwhile: the vault's path may be spelled
        differently from the folder Claude Code picked, so "nothing here" proves nothing then. False only
        when all of that was readable and nothing is new (review of #875).
        """
        from scout.scripts import run_cost

        projects = run_cost.projects_dir()
        dirs = run_cost.transcript_dirs(vault, projects)
        if not dirs:
            return None
        try:
            if any(_new_transcript(folder, since) for folder in dirs):
                return True
            with os.scandir(projects) as entries:
                others = [Path(e.path) for e in entries if e.is_dir() and e.stat().st_mtime >= since]
            # A new file bumps its folder's mtime, so only folders touched since then are opened.
            if any(_new_transcript(folder, since) for folder in others if folder not in dirs):
                return None
        except OSError:
            return None
        return False

    def classify_failure(self, log_tail: str, exit_code: int) -> Failure:
        """:func:`scout.run_failure.judge`'s verdict, in the adapters' terms. ``log_tail`` is judged as it is: a
        caller that has the session's transcript uses ``run_failure.judge_attempt``."""
        from scout import run_failure
        from scout.scripts.rate_limit_reset import find_reset

        if exit_code == 0:
            return Failure(FailureKind.OTHER, None, "exit 0")
        verdict = run_failure.judge(run_failure.own_lines(log_tail), exit_code)
        detail = verdict.line or f"exit {exit_code}"
        # An expired access token is retried only by the wrapper, which can renew the login first.
        if verdict.why in ("login_rejected", "login_expired"):
            return Failure(FailureKind.AUTH, None, detail)
        if verdict.retry:
            return Failure(FailureKind.TRANSIENT, None, detail)
        if verdict.why == "usage_limit":
            return Failure(FailureKind.USAGE_LIMIT, find_reset(detail, now=datetime.now(UTC).astimezone()), detail)
        if verdict.why == "budget":
            return Failure(FailureKind.BUDGET, None, detail)
        return Failure(FailureKind.OTHER, None, f"exit {exit_code}")

    def process_markers(self, req: RunRequest | None = None) -> ProcessMarkers:
        return ProcessMarkers(argv_words=MARKER_WORDS, env=dict(MARKER_ENV))

    def parse_events(self, lines: Iterable[str]) -> Iterator[RunEvent]:
        """Nothing: Claude Code's runs are accounted by its Stop hook and transcripts (plan 2F.1)."""
        return iter(())


__all__ = [
    "DECLARED_CAPABILITIES",
    "FULL_CAPABILITIES",
    "MARKER_ENV",
    "MARKER_WORDS",
    "ClaudeCode",
]
