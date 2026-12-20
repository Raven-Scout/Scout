"""The ``gemini`` adapter: Google's Gemini CLI (``gemini``), Tier F or L at best, shipped as preview (Phase 4).

Spec ``docs/superpowers/specs/2026-11-13-runtime-agnostic-design.md`` §3.2, §8, and the Phase 0 findings
(``2026-11-16-runtime-agnostic-phase0-findings.md`` §2.2, §8). This is the no-model groundwork, the Gemini CLI
counterpart of agy's 2A plus the parts of 2B that need no model. Gemini CLI is not Antigravity CLI: consumer Google
logins moved to agy on 2026-06-18, and Gemini CLI now runs on a paid Gemini API key, Vertex AI or a Code Assist
Standard/Enterprise licence (spec §3.2).

It is registered as preview (``registry._FACTORIES``), so a slot can name it and ``check`` judges it, with its
CLI's own default model. Registered is not allowed: until a probe proves its hooks for a version and Scout installs
them where its runs load them, ``capabilities`` is the declared set and every run is refused (``tier_too_low``,
spec §8.3 rule 4), as for agy.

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
- **Each run gets a ``HOME`` of its own** (#889, :mod:`scout.agent_runtimes.run_home`), cloned from
  ``~/.scout-agent-homes/gemini/template``: never the owner's ``~/.gemini``, its transcripts, its sign-in or its
  settings. ``scoutctl agent-runtime install gemini`` makes the template with Scout's hooks in its
  ``.gemini/settings.json``, and the owner signs it in once (a sign-in method in that file, and its key in the
  template's ``.gemini/.env``, docs/runtimes.md).
"""

from __future__ import annotations

import os
import re
import shutil
import subprocess
from collections.abc import Iterable, Iterator, Mapping
from pathlib import Path

from scout.agent_runtimes import run_home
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

# Gemini CLI's own default: ``auto`` lets the CLI route each turn between its models. Read signed out: to be checked
# with a signed-in gemini.
DEFAULT_MODEL = "auto"

# What auth_status says of a run home: the runners' check refuses a run while the recorded answer is signed out
# (check.py, ``signed_out``).
RUN_HOME_AUTH_MODE = "per-run home"
RUN_HOME_NO_TEMPLATE = "no run template yet (scoutctl agent-runtime install gemini)"
RUN_HOME_NO_METHOD = (
    "the run template has no sign-in method (security.auth.selectedType in its .gemini/settings.json, docs/runtimes.md)"
)
# XDG_* would point git and gh at the owner's config folders past the home a run is given: they find it through
# run_home.account_config_env instead, as agy's runs do.
HOME_ENV_UNSET: tuple[str, ...] = ("XDG_*",)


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
    keeps_events = False

    def home_dir(self, env: Mapping[str, str]) -> Path:
        return _home(env) / HOME_DIR_REL

    def sandbox_paths(self, env: Mapping[str, str]) -> SandboxPaths:
        """Every ``.env`` a gemini run would load, protected (:func:`env_files`), and no carve-out.

        The vault is ``SCOUT_DATA_DIR``, which every runner exports before it builds the profile; without it this
        raises, so the profile fails and the run is skipped. ``~/.gemini`` is protected whole and nothing is carved
        out of it: gemini writes ``tmp/``, ``history/`` and ``projects.json`` there on start (findings §8.2), and
        which of those a run may write is the macOS spike in findings §8.3, not a guess. No run reads ``~/.gemini``
        either (``profile.agent_dir_read_rules``), so gemini needs a read carve-out of its own before it can run."""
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
        """Whether a run's ``HOME`` can sign in, from the template's files alone: gemini has no status command.

        No template is signed out, and so is one whose ``.gemini/settings.json`` names no sign-in method
        (``security.auth.selectedType``): gemini exits 41 without one. With one, it can't tell without a model turn
        (its key may be in a ``.env``, or expired). Never the owner's own ``~/.gemini``, which a run doesn't use."""
        import json

        template = run_home.template_dir(self.id)
        if template.is_symlink() or not template.is_dir():
            return RuntimeAuth(signed_in=False, mode=RUN_HOME_AUTH_MODE, detail=RUN_HOME_NO_TEMPLATE)
        settings = template / HOME_DIR_REL / "settings.json"
        try:
            loaded = json.loads(settings.read_text(encoding="utf-8")) if not settings.is_symlink() else None
        except (OSError, UnicodeDecodeError, ValueError):
            loaded = None
        security = loaded.get("security") if isinstance(loaded, dict) else None
        auth = security.get("auth") if isinstance(security, dict) else None
        method = auth.get("selectedType") if isinstance(auth, dict) else None
        if not isinstance(method, str) or not method:
            return RuntimeAuth(signed_in=False, mode=RUN_HOME_AUTH_MODE, detail=RUN_HOME_NO_METHOD)
        return RuntimeAuth(signed_in=None, mode=RUN_HOME_AUTH_MODE, detail=f"{method[:40]} (not checked without a run)")

    def run_env(self, home: Path) -> dict[str, str]:
        """What a run's gemini is given on top of ``exec.launch_env``'s allowlist: ``HOME`` in the run home, and the
        owner's git and gh config (``run_home.account_config_env``)."""
        return {"HOME": str(home), **run_home.account_config_env(self.id)}

    def capabilities(self, vault: Path, binary: Path, version: str | None) -> frozenset[Capability]:
        """The declared set until the fake-endpoint probe can prove the hook capabilities for a version."""
        return DECLARED_CAPABILITIES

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
        --model=MODEL``, run in the vault with ``HOME`` set to the run's own (``req.home``). ``budget_cap`` is
        ignored (no spend flag).

        The rest of the environment is ``exec.launch_env``'s allowlist: no ``GEMINI_*``, ``GOOGLE_*`` key, endpoint
        or credential from the runner reaches gemini, so it signs in from the run home's ``.gemini``, cloned from
        the template. A request with no run home, or one that isn't a run home, is a ConfigError: gemini never
        starts with the owner's ``~/.gemini``."""
        if req.home is None:
            raise ConfigError(
                f"a gemini run needs its own HOME ({run_home.ENV}; `scoutctl agent-runtime home prepare`)"
            )
        try:
            home = run_home.check(req.home, self.id)
        except run_home.RunHomeError as e:
            raise ConfigError(f"a gemini run needs its own HOME: {e}") from e
        return Launch(argv=self.run_argv(req), env=self.run_env(home), cwd=req.vault, env_unset=HOME_ENV_UNSET)

    def run_argv(self, req: RunRequest) -> tuple[str, ...]:
        """The run's argv (see :meth:`headless_argv`) without its ``HOME`` rule. Only for the free gate probe
        (``hook_probe``), which runs gemini against a fake model in a throwaway home of its own: a run always goes
        through :meth:`headless_argv`."""
        binary = req.binary or self.locate(None)
        if binary is None:
            raise FileNotFoundError("gemini not found (pass --bin, or install Gemini CLI)")
        model = self.validate_model(req.model, where="the run's model")
        return (str(binary), f"--prompt={req.prompt}", *RUN_FLAGS, f"--model={model}")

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

    def parse_events(self, lines: Iterable[str]) -> Iterator[RunEvent]:
        """Nothing yet: Gemini CLI's events are parsed when it runs scheduled sessions (plan 2F.1 is agy's)."""
        return iter(())


__all__ = [
    "ALIASES",
    "AUTH_PATTERNS",
    "DECLARED_CAPABILITIES",
    "DEFAULT_MODEL",
    "HOME_DIR_REL",
    "MARKER_WORDS",
    "RUN_FLAGS",
    "RUN_HOME_AUTH_MODE",
    "RUN_HOME_NO_METHOD",
    "RUN_HOME_NO_TEMPLATE",
    "TRANSIENT_PATTERNS",
    "USAGE_LIMIT_PATTERNS",
    "Gemini",
    "env_files",
]
