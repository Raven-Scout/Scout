"""The ``gemini`` adapter: Google's Gemini CLI (``gemini``), Tier F or L at best, shipped as preview (Phase 4).

Spec ``docs/superpowers/specs/2026-11-13-runtime-agnostic-design.md`` §3.2, §8, and the Phase 0 findings
(``2026-11-16-runtime-agnostic-phase0-findings.md`` §2.2, §8). This is the no-model groundwork, the Gemini CLI
counterpart of agy's 2A plus the parts of 2B that need no model. Gemini CLI is not Antigravity CLI: consumer Google
logins moved to agy on 2026-06-18, and Gemini CLI now runs on a paid Gemini API key, Vertex AI or a Code Assist
Standard/Enterprise licence (spec §3.2).

It is registered as preview (findings §8.5): a slot may name it, and ``check`` decides each run. Its hook
capabilities come only from the fake-endpoint probe through ``GOOGLE_GEMINI_BASE_URL`` (``hook_probe.cached_probe``),
and a run also needs Scout's block in the owner's ``~/.gemini/settings.json`` (``scoutctl agent-runtime install
gemini``). Until local-only paths can be kept from a non-Anthropic run (plan 2D), ``check`` refuses every run on
the vault.

What a run would look like, from Phase 0 (§2.2) and ``gemini --help`` on 0.71.1 (findings §8.2):

- ``gemini --prompt=… --output-format stream-json --approval-mode yolo --skip-trust --sandbox=false``. Headless
  needs folder trust (``--skip-trust``, else exit 55), and without trust ``yolo`` drops back to ``default``.
  Gemini CLI's own sandbox can't nest inside Scout's (#642), so it is off. The prompt and model use the ``=``
  form, so a prompt that starts with ``-`` stays a prompt.
- **Gemini CLI reads a ``.env`` from its working directory and every folder above it, then ``~/.gemini/.env`` and
  ``~/.env``** (findings §8.2). A ``.env`` there can set ``GOOGLE_GEMINI_BASE_URL`` and a key, which sends the next
  run's prompts, vault content included, to another endpoint. The vault's own ``.gemini/`` and ``~/.gemini`` are
  already protected; :meth:`Gemini.sandbox_paths` protects every other ``.env`` it reads in a gemini run. The read
  gate's side of it lands with the gate translation, before registration (findings §8.3).
- No spend flag, so its runs get the timeout and the daily token ceiling by default (spec §8.6).
"""

from __future__ import annotations

import os
import re
import shutil
import subprocess
from collections.abc import Mapping
from pathlib import Path

from scout.agent_runtimes.base import (
    Capability,
    Failure,
    FailureKind,
    Launch,
    ProcessMarkers,
    RunRequest,
    RuntimeAuth,
    SandboxPaths,
)
from scout.errors import ConfigError

# Relative to $HOME: settings.json (user hooks), oauth creds, .env, tmp/ (transcripts), history/.
HOME_DIR_REL = ".gemini"
VERSION_TIMEOUT_S = 15.0
_VERSION_RE = re.compile(r"\d+\.\d+\.\d+")

# What gemini does whatever its hooks do (Phase 0 §2.2). No budget_cap, no post_tool_context claimed (AfterTool
# can add context per the docs, but nothing Scout ran has shown it: the probe's to prove). Hook capabilities: probe.
DECLARED_CAPABILITIES: frozenset[Capability] = frozenset(
    {
        Capability.HEADLESS_EVENTS,
        Capability.USAGE_TOKENS,
        Capability.CUSTOM_ENDPOINT,
        Capability.SKILLS,
        Capability.CONTEXT_FILE,
    }
)

# The flags every run passes, in order, after the prompt. Pinned by a golden test.
RUN_FLAGS: tuple[str, ...] = (
    "--output-format",
    "stream-json",
    "--approval-mode",
    "yolo",
    "--skip-trust",
    "--sandbox=false",
)
MARKER_WORDS: tuple[str, ...] = ("--output-format", "--approval-mode", "--skip-trust")

# Gemini CLI's own aliases (0.71.1: auto, pro, flash, flash-lite) and full ids (gemini-…, auto-gemini-…).
ALIASES: tuple[str, ...] = ("auto", "pro", "flash", "flash-lite")
_MODEL_RE = re.compile(r"^(?:auto-)?gemini-[a-z0-9][a-z0-9.\-]{0,60}$")

# Exit codes from gemini 0.71.1's FatalError classes (findings §8.2).
EXIT_AUTH = 41
EXIT_INPUT = 42
EXIT_SANDBOX = 44
EXIT_CONFIG = 52
EXIT_TURN_LIMIT = 53
EXIT_TOOL = 54
EXIT_UNTRUSTED = 55

TRANSIENT_PATTERNS = (
    r"fetch failed|ECONNRESET|ETIMEDOUT|ENOTFOUND|socket hang up|503 Service Unavailable|"
    r"\"status\": ?\"UNAVAILABLE\"|model is overloaded"
)
AUTH_PATTERNS = r"Please set an Auth method|Invalid auth method|API key not valid|UNAUTHENTICATED"
USAGE_LIMIT_PATTERNS = r"exhausted your (?:daily )?quota|RESOURCE_EXHAUSTED|Quota exceeded"

_TRANSIENT_RE = re.compile(TRANSIENT_PATTERNS)
_AUTH_RE = re.compile(AUTH_PATTERNS)
_USAGE_LIMIT_RE = re.compile(USAGE_LIMIT_PATTERNS, re.IGNORECASE)

# Gemini CLI's own default: ``auto`` lets it route each turn between Pro and Flash (0.71.1's
# DEFAULT_GEMINI_MODEL_AUTO), on whatever the owner's key or licence allows (findings §8.5).
DEFAULT_MODEL = "auto"


def _home(env: Mapping[str, str]) -> Path:
    return Path(env.get("HOME") or os.path.expanduser("~"))


def env_files(vault: Path, homes: list[Path]) -> tuple[Path, ...]:
    """Every ``.env`` Gemini CLI would load for a session started in ``vault`` (0.71.1's ``findEnvFile``): in each
    folder from the vault up to ``/``, ``.gemini/.env`` and ``.env``; then ``~/.gemini/.env`` and ``~/.env``."""
    out: list[Path] = []
    folder = vault
    while True:
        out += [folder / HOME_DIR_REL / ".env", folder / ".env"]
        if folder.parent == folder:
            break
        folder = folder.parent
    for home in homes:
        out += [home / HOME_DIR_REL / ".env", home / ".env"]
    return tuple(dict.fromkeys(out))


class Gemini:
    id = "gemini"
    display_name = "Gemini CLI"
    provider = "google"
    declared_capabilities = DECLARED_CAPABILITIES
    interactive_host = False  # Scout's skills don't run inside a gemini session yet (spec §8.10)

    def home_dir(self, env: Mapping[str, str]) -> Path:
        return _home(env) / HOME_DIR_REL

    def sandbox_paths(self, env: Mapping[str, str]) -> SandboxPaths:
        """Every ``.env`` a gemini run would load, protected (:func:`env_files`), and no carve-out.

        The vault is ``SCOUT_DATA_DIR``, which every runner exports before it builds the profile; without it this
        raises, so the profile fails and the run is skipped. ``~/.gemini`` is protected whole and nothing is carved
        out of it: gemini writes ``tmp/``, ``history/`` and ``projects.json`` there on start (findings §8.2), and
        which of those a run may write is the macOS spike in findings §8.3, not a guess."""
        from scout.kb import hook_paths

        data = env.get("SCOUT_DATA_DIR")
        if not data:
            raise ValueError("gemini's sandbox paths need SCOUT_DATA_DIR (the run's vault)")
        vault = Path(os.path.normpath(os.path.abspath(data)))
        return SandboxPaths(protected=env_files(vault, hook_paths.homes(env)), writable=())

    # -- the binary ---------------------------------------------------------------

    def locate(self, hint: Path | None) -> Path | None:
        """``hint``, else ``gemini`` on PATH; ``None`` when neither is executable."""
        candidates: list[Path] = []
        if hint is not None:
            candidates.append(Path(hint))
        if found := shutil.which("gemini"):
            candidates.append(Path(found))
        for path in candidates:
            if path.is_file() and os.access(path, os.X_OK):
                return path
        return None

    def version(self, binary: Path) -> str | None:
        """The first ``X.Y.Z`` in ``gemini --version``; ``None`` on any failure."""
        try:
            proc = subprocess.run(
                [str(binary), "--version"],
                capture_output=True,
                text=True,
                timeout=VERSION_TIMEOUT_S,
                check=False,
                stdin=subprocess.DEVNULL,
            )
        except (OSError, subprocess.SubprocessError):
            return None
        if proc.returncode != 0:
            return None
        m = _VERSION_RE.search(proc.stdout)
        return m.group(0) if m else None

    def auth_status(self, binary: Path) -> RuntimeAuth:
        """Unknown without starting gemini: it has no status command, and its key may be in a ``.env``."""
        return RuntimeAuth(signed_in=None, mode="key", detail="API key, Vertex or Code Assist (not checked yet)")

    def capabilities(self, vault: Path, binary: Path, version: str | None) -> frozenset[Capability]:
        """The declared set, plus the hook capabilities when the fake-endpoint probe passed for this version
        (``hook_probe.proven``, cached a day per version, gate code and generated config)."""
        from scout.agent_runtimes import hook_probe

        return DECLARED_CAPABILITIES | hook_probe.proven(vault, self.id, binary, version)

    # -- models -------------------------------------------------------------------

    def validate_model(self, value: object, *, where: str) -> str:
        if isinstance(value, str):
            normalised = value.strip().lower()
            if normalised in ALIASES or _MODEL_RE.match(normalised):
                return normalised
        raise ConfigError(f"{where}: model {value!r} isn't a Gemini CLI model ({', '.join(ALIASES)}, or a gemini-… id)")

    def default_model(self) -> str:
        return DEFAULT_MODEL

    def known_models(self) -> tuple[str, ...]:
        return ALIASES

    # -- a run --------------------------------------------------------------------

    def headless_argv(self, req: RunRequest) -> Launch:
        """``gemini --prompt=PROMPT --output-format stream-json --approval-mode yolo --skip-trust --sandbox=false
        --model=MODEL``, run in the vault. ``budget_cap`` is ignored (no spend flag).

        The environment is ``exec.launch_env``'s allowlist: no ``GEMINI_*``, ``GOOGLE_*`` key, endpoint or
        credential from the runner reaches gemini, so it signs in from the owner's own ``~/.gemini``."""
        binary = req.binary or self.locate(None)
        if binary is None:
            raise FileNotFoundError("gemini not found (pass --bin, or install Gemini CLI)")
        model = self.validate_model(req.model, where="the run's model")
        argv = (str(binary), f"--prompt={req.prompt}", *RUN_FLAGS, f"--model={model}")
        return Launch(argv=argv, cwd=req.vault)

    def classify_failure(self, log_tail: str, exit_code: int) -> Failure:
        """By gemini's exit code first (41 auth), then its text: transient, auth, quota, else other."""
        if exit_code == 0:
            return Failure(FailureKind.OTHER, None, "exit 0")
        if exit_code == EXIT_AUTH:
            m = _AUTH_RE.search(log_tail)
            return Failure(FailureKind.AUTH, None, m.group(0) if m else f"exit {EXIT_AUTH}")
        if m := _TRANSIENT_RE.search(log_tail):
            return Failure(FailureKind.TRANSIENT, None, m.group(0))
        if m := _AUTH_RE.search(log_tail):
            return Failure(FailureKind.AUTH, None, m.group(0))
        if m := _USAGE_LIMIT_RE.search(log_tail):
            return Failure(FailureKind.USAGE_LIMIT, None, m.group(0))
        return Failure(FailureKind.OTHER, None, f"exit {exit_code}")

    def process_markers(self, req: RunRequest | None = None) -> ProcessMarkers:
        return ProcessMarkers(argv_words=MARKER_WORDS, env={})


__all__ = [
    "ALIASES",
    "AUTH_PATTERNS",
    "DECLARED_CAPABILITIES",
    "DEFAULT_MODEL",
    "HOME_DIR_REL",
    "MARKER_WORDS",
    "RUN_FLAGS",
    "TRANSIENT_PATTERNS",
    "USAGE_LIMIT_PATTERNS",
    "Gemini",
    "env_files",
]
