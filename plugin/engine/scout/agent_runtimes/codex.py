"""The ``codex`` adapter: OpenAI's Codex CLI (``codex``), Tier F or L at best, shipped as preview (Phase 3).

Spec ``docs/superpowers/specs/2026-11-13-runtime-agnostic-design.md`` §3.1, §8, and the Phase 0 findings
(``2026-11-16-runtime-agnostic-phase0-findings.md`` §2.1, §8). This is the no-model groundwork, the Codex
counterpart of agy's 2A plus the parts of 2B that need no model: who it is, where ``codex`` lives, its version,
whether it is signed in, the launch line, its model ids, how it fails and how ``live_run`` tells its process.

It is registered as preview (``registry._FACTORIES``), so a slot can name it and ``check`` judges it, with its
CLI's own default model. Registered is not allowed: until a probe proves its hooks for a version and Scout installs
them where its runs load them, ``capabilities`` is the declared set and every run is refused (``tier_too_low``,
spec §8.3 rule 4), as for agy.

What a run would look like, from Phase 0 (§2.1) and ``codex exec --help`` on 0.172.0 (findings §8.1):

- ``codex exec --json`` streams JSONL events on stdout; there is no ``-p`` prompt flag (``-p`` is ``--profile``),
  so the prompt is the last word, after ``--``.
- Codex skips an untrusted ``~/.codex/hooks.json`` silently, so the run passes ``--dangerously-bypass-hook-trust``;
  the probe's canary is what proves the hook ran.
- Codex's own Seatbelt can't nest inside Scout's sandbox (exit 71), so the run is ``-s danger-full-access`` with
  ``approval_policy="never"``; Scout's sandbox (#642) is the OS boundary, as for agy.
- ``--ignore-user-config`` keeps the owner's own ``config.toml`` (MCP servers, notify commands, an environment
  policy that would drop ``SCOUT_*``) out of a run. Auth still comes from ``~/.codex``, and ``hooks.json`` still
  loads (Phase 0 §2.1), which is where Scout's gate goes.
- No spend flag, so its runs get the timeout and the daily token ceiling by default (spec §8.6).
"""

from __future__ import annotations

import os
import re
import shutil
import subprocess
from collections.abc import Iterable, Iterator, Mapping
from datetime import UTC, datetime
from pathlib import Path

from scout.agent_runtimes.base import (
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
from scout.errors import ConfigError

# Relative to $HOME. A run never gets CODEX_HOME (it isn't in base.NON_ANTHROPIC_ENV_ALLOW), so codex uses this.
HOME_DIR_REL = ".codex"
VERSION_TIMEOUT_S = 15.0
AUTH_TIMEOUT_S = 15.0
_VERSION_RE = re.compile(r"\d+\.\d+\.\d+")

# What codex does whatever its hooks do (Phase 0 §2.1). No budget_cap: no spend flag. No mcp_tool_allowlist even
# though codex has enabled_tools: Scout doesn't write restrict_tools into codex's config yet, and declaring it would
# let `check` pass a restrict_tools vault without it (spec §8.3 rule 1). The hook capabilities are the probe's.
DECLARED_CAPABILITIES: frozenset[Capability] = frozenset(
    {
        Capability.HEADLESS_EVENTS,
        Capability.USAGE_TOKENS,
        Capability.CUSTOM_ENDPOINT,
        Capability.SKILLS,
        Capability.CONTEXT_FILE,
    }
)

# The flags every run passes, in order, before the model. Pinned by a golden test.
RUN_FLAGS: tuple[str, ...] = (
    "exec",
    "--json",
    "--skip-git-repo-check",
    "--ignore-user-config",
    "--dangerously-bypass-hook-trust",
    "--sandbox",
    "danger-full-access",
    "-c",
    'approval_policy="never"',
    "--color",
    "never",
)
# The argv words live_run looks for: all present in a run's codex process (the npm launcher and the native binary
# it starts both carry them), and never all in an owner's interactive codex.
MARKER_WORDS: tuple[str, ...] = ("exec", "--json", "--dangerously-bypass-hook-trust")

# OpenAI model ids as codex takes them (`-m`): gpt-…, o<digit>…, codex-…. No catalogue (spec §8.7): the owner's plan
# decides which exist. Another vendor's id (claude-…, gemini-…) is refused here rather than at the API.
_MODEL_RE = re.compile(r"^(?:gpt-[0-9][a-z0-9.\-]{0,60}|o[0-9][a-z0-9.\-]{0,60}|codex-[a-z0-9][a-z0-9.\-]{0,60})$")

# From codex 0.172.0's own messages (findings §8.1). Matched against the log tail, which holds the JSONL events.
TRANSIENT_PATTERNS = (
    r"stream disconnected before completion|exceeded retry limit|Reconnecting\.\.\.|"
    r"error sending request|connection (?:reset|refused)|503 Service Unavailable|502 Bad Gateway"
)
AUTH_PATTERNS = (
    r"Not logged in|Please log out and sign in again|access token could not be refreshed|"
    r"401 Unauthorized|Token data is not available"
)
USAGE_LIMIT_PATTERNS = r"hit your usage limit|Usage limit reached|out of credits"
_TRY_AGAIN_RE = re.compile(r"try again at\s+([^.\"\n]{1,60})", re.IGNORECASE)

_TRANSIENT_RE = re.compile(TRANSIENT_PATTERNS, re.IGNORECASE)
_AUTH_RE = re.compile(AUTH_PATTERNS, re.IGNORECASE)
_USAGE_LIMIT_RE = re.compile(USAGE_LIMIT_PATTERNS, re.IGNORECASE)

# Codex CLI's own first pick: priority 1 in ``codex debug models`` on 0.172.0, "Fast, go-to model for coding and
# everyday work". gpt-6.2-astra (priority 2) is its most capable; a slot can name it. Read signed out: to be checked
# with a signed-in codex.
DEFAULT_MODEL = "gpt-6.2-sol"


def _home(env: Mapping[str, str]) -> Path:
    return Path(env.get("HOME") or os.path.expanduser("~"))


def _reset_from(line: str) -> datetime | None:
    """codex says "… Try again at 3:15 PM." where Claude says "… resets 3:15pm": read it with the same parser."""
    m = _TRY_AGAIN_RE.search(line)
    if m is None:
        return None
    from scout.scripts.rate_limit_reset import find_reset

    return find_reset(f"limit resets {m.group(1).strip()}", now=datetime.now(UTC).astimezone())


class Codex:
    id = "codex"
    display_name = "Codex CLI"
    provider = "openai"
    declared_capabilities = DECLARED_CAPABILITIES
    interactive_host = False  # Scout's skills don't run inside a codex session yet (spec §8.10)
    keeps_events = False

    # -- where codex keeps things ---------------------------------------------

    def home_dir(self, env: Mapping[str, str]) -> Path:
        """``~/.codex``: auth, ``config.toml``, ``hooks.json``, ``sessions/`` and the state databases (§2.1)."""
        return _home(env) / HOME_DIR_REL

    def sandbox_paths(self, env: Mapping[str, str]) -> SandboxPaths:
        """Nothing yet. ``~/.codex`` is protected whole (``hook_paths.AGENT_DIRS``), and no carve-out is listed for
        ``codex`` in ``profile.AGENT_DATA_DIRS``: codex keeps state databases and ``auth.json`` at the top of
        ``~/.codex``, next to ``config.toml`` and ``hooks.json``, so which folders a run must write is the macOS spike
        in findings §8.3, not a guess. Until then a sandboxed codex run fails closed when it writes there."""
        return SandboxPaths()

    # -- the binary ---------------------------------------------------------------

    def locate(self, hint: Path | None) -> Path | None:
        """``hint``, else ``codex`` on PATH; ``None`` when neither is executable."""
        candidates: list[Path] = []
        if hint is not None:
            candidates.append(Path(hint))
        if found := shutil.which("codex"):
            candidates.append(Path(found))
        for path in candidates:
            if path.is_file() and os.access(path, os.X_OK):
                return path
        return None

    def version(self, binary: Path) -> str | None:
        """The first ``X.Y.Z`` in ``codex --version`` (``codex-cli 0.172.0``); ``None`` on any failure."""
        out = _run(binary, ["--version"], VERSION_TIMEOUT_S)
        if out is None or out[0] != 0:
            return None
        m = _VERSION_RE.search(out[1])
        return m.group(0) if m else None

    def auth_status(self, binary: Path) -> RuntimeAuth:
        """``codex login status``: no model turn, no network. Exit 0 "Logged in using …" is signed in, exit 1
        "Not logged in" isn't; anything else can't tell. The status text is the CLI's, never a credential."""
        out = _run(binary, ["login", "status"], AUTH_TIMEOUT_S)
        if out is None:
            return RuntimeAuth(signed_in=None, mode="login", detail="codex login status didn't run")
        code, text = out
        lines = [ln.strip() for ln in text.splitlines() if ln.strip() and not ln.startswith("WARNING")]
        if code == 0 and (said := next((ln for ln in lines if ln.startswith("Logged in using")), None)):
            mode = "chatgpt" if "ChatGPT" in said else "api-key" if "API key" in said else "login"
            return RuntimeAuth(signed_in=True, mode=mode, detail=said[:80])
        if any(ln.startswith("Not logged in") for ln in lines):
            return RuntimeAuth(signed_in=False, mode="login", detail="Not logged in (run `codex login`)")
        return RuntimeAuth(signed_in=None, mode="login", detail=f"codex login status exited {code}")

    def capabilities(self, vault: Path, binary: Path, version: str | None) -> frozenset[Capability]:
        """The declared set until the fake Responses-API probe can prove the hook capabilities for a version."""
        return DECLARED_CAPABILITIES

    # -- models -------------------------------------------------------------------

    def validate_model(self, value: object, *, where: str) -> str:
        if isinstance(value, str):
            normalised = value.strip().lower()
            if _MODEL_RE.match(normalised):
                return normalised
        raise ConfigError(f"{where}: model {value!r} isn't a Codex model id (gpt-…, o<n>…, or codex-…)")

    def default_model(self) -> str:
        return DEFAULT_MODEL

    def known_models(self) -> tuple[str, ...]:
        return ()

    # -- a run --------------------------------------------------------------------

    def headless_argv(self, req: RunRequest) -> Launch:
        """``codex exec --json … -m MODEL -C VAULT -- PROMPT``, run in the vault.

        ``budget_cap`` is ignored (no spend flag; the timeout and token ceiling stand in). The environment is
        ``exec.launch_env``'s allowlist: no ``OPENAI_API_KEY``, ``CODEX_HOME`` or ``CODEX_*`` reaches a run, so it
        uses the owner's own ``codex login`` in ``~/.codex``.
        """
        binary = req.binary or self.locate(None)
        if binary is None:
            raise FileNotFoundError("codex not found (pass --bin, or install Codex CLI)")
        model = self.validate_model(req.model, where="the run's model")
        argv = (str(binary), *RUN_FLAGS, "--model", model, "--cd", str(req.vault), "--", req.prompt)
        return Launch(argv=argv, cwd=req.vault)

    def classify_failure(self, log_tail: str, exit_code: int) -> Failure:
        """Transient, then auth, then usage limit (with its reset when codex names one), else other."""
        if exit_code == 0:
            return Failure(FailureKind.OTHER, None, "exit 0")
        if m := _TRANSIENT_RE.search(log_tail):
            return Failure(FailureKind.TRANSIENT, None, m.group(0))
        if m := _AUTH_RE.search(log_tail):
            return Failure(FailureKind.AUTH, None, m.group(0))
        limit_lines = [line for line in log_tail.splitlines() if _USAGE_LIMIT_RE.search(line)]
        if limit_lines:
            line = limit_lines[-1]
            return Failure(FailureKind.USAGE_LIMIT, _reset_from(line), line.strip()[:200])
        return Failure(FailureKind.OTHER, None, f"exit {exit_code}")

    def process_markers(self, req: RunRequest | None = None) -> ProcessMarkers:
        return ProcessMarkers(argv_words=MARKER_WORDS, env={})

    def parse_events(self, lines: Iterable[str]) -> Iterator[RunEvent]:
        """Nothing yet: Codex's events are parsed when it runs scheduled sessions (plan 2F.1 is agy's)."""
        return iter(())


def _run(binary: Path, args: list[str], timeout: float) -> tuple[int, str] | None:
    """(exit code, stdout + stderr) of ``binary args``, or ``None`` when it couldn't run."""
    try:
        proc = subprocess.run(
            [str(binary), *args],
            capture_output=True,
            text=True,
            timeout=timeout,
            check=False,
            stdin=subprocess.DEVNULL,
        )
    except (OSError, subprocess.SubprocessError):
        return None
    return proc.returncode, f"{proc.stdout}\n{proc.stderr}"


__all__ = [
    "AUTH_PATTERNS",
    "DECLARED_CAPABILITIES",
    "DEFAULT_MODEL",
    "HOME_DIR_REL",
    "MARKER_WORDS",
    "RUN_FLAGS",
    "TRANSIENT_PATTERNS",
    "USAGE_LIMIT_PATTERNS",
    "Codex",
]
