"""The ``claude-code-local`` adapter: Claude Code as the harness, a model server on this machine as the model.

Spec: ``docs/superpowers/specs/2026-12-12-local-model-runtime-design.md``. The CLI is the same ``claude`` the
``claude-code`` runtime starts, so the hooks, the gate probe, the skills and the session store are Claude
Code's own, unchanged. What differs is where the model requests go: ``ANTHROPIC_BASE_URL`` names a server on
loopback (``scout.agent_runtimes.local_endpoint``), the key is a dummy, and the owner's Claude login is never
handed to the session.

Settings, in ``scout-config.yaml``::

    agent_runtimes:
      claude-code-local:
        endpoint: http://127.0.0.1:9931   # required; plain http on loopback only
        model: inkling-2-mini             # the name the server serves; required (here, a slot, or SCOUT_MODEL)
        context_tokens: 65536             # optional; else the server's own answer (llama-server's /props)

What a run on it doesn't have:

- **A spend cap.** Claude Code prices a model it doesn't know with made-up numbers, so ``--max-budget-usd``
  is left out and the run timeout and daily token ceiling apply instead (``scout.agent_runtimes.limits``).
- **claude.ai's connectors.** They come with the owner's Claude login, which this session doesn't use. MCP
  servers configured on this machine still load.

Scout doesn't start the server. ``preflight`` (called by ``check``) refuses a run when it isn't answering, so a
stopped server is one skipped run and not a row of failed retries. It also refuses one when the server doesn't
say that it runs the model itself (``local_endpoint.why_not_local``): a server here can pass requests on.
"""

from __future__ import annotations

import re
from collections.abc import Mapping
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from scout import models
from scout.agent_runtimes import gate_probe, local_endpoint
from scout.agent_runtimes.base import Capability, Launch, ProcessMarkers, RunRequest, RuntimeAuth
from scout.agent_runtimes.claude_code import DECLARED_CAPABILITIES as CLAUDE_DECLARED
from scout.agent_runtimes.claude_code import MARKER_ENV, ClaudeCode
from scout.errors import ConfigError

RUNTIME_ID = "claude-code-local"
PROVIDER = "local"
# Claude Code can't cap or price a model it doesn't know.
NOT_LOCAL: frozenset[Capability] = frozenset({Capability.BUDGET_CAP, Capability.COST_ESTIMATE})
DECLARED_CAPABILITIES: frozenset[Capability] = CLAUDE_DECLARED - NOT_LOCAL
# The runners' permission flags, the ones the gate probe proves the hooks with (gate_probe.PROBE_FLAGS).
RUN_FLAGS: tuple[str, ...] = ("--permission-mode", "auto")
# A run's argv has no --max-budget-usd, so live_run tells it by these (with the vault's path in the prompt).
MARKER_WORDS: tuple[str, ...] = ("--permission-mode", "--name", "-p")

# The name the local server serves the model under (llama-server's --alias): free-form, since Scout keeps no
# catalogue. A Claude alias or id is refused: it would be a slot or SCOUT_MODEL meant for claude-code.
_MODEL_RE = re.compile(r"^[a-z0-9][a-z0-9._:\-]{0,80}$")
_CLAUDE_RE = re.compile(r"^claude-")

_NO_DEFAULT = (
    f"the {RUNTIME_ID} runtime has no default model: set agent_runtimes.{RUNTIME_ID}.model in scout-config.yaml "
    "to the name your local server serves (llama-server's --alias)"
)


@dataclass(frozen=True)
class LocalSettings:
    endpoint: str
    context_tokens: int | None


def _block(vault: Path | None) -> Mapping[str, Any]:
    from scout.agent_runtimes.resolve import runtimes_config

    return runtimes_config(vault).get(RUNTIME_ID) or {}


def settings(vault: Path | None) -> LocalSettings:
    """``agent_runtimes.claude-code-local`` from scout-config.yaml. ConfigError names what is missing or wrong."""
    where = f"scout-config.yaml agent_runtimes.{RUNTIME_ID}"
    block = _block(vault)
    raw = block.get("endpoint")
    if raw is None:
        raise ConfigError(f"{where}.endpoint is not set (your local model server, e.g. http://127.0.0.1:9931)")
    try:
        endpoint = local_endpoint.loopback_endpoint(raw)
    except ValueError as e:
        raise ConfigError(f"{where}.endpoint: {e}") from e
    tokens = block.get("context_tokens")
    if tokens is not None and (
        isinstance(tokens, bool) or not isinstance(tokens, int) or tokens < local_endpoint.MIN_CONTEXT_TOKENS
    ):
        raise ConfigError(
            f"{where}.context_tokens: {tokens!r} is not a whole number of tokens, "
            f"at least {local_endpoint.MIN_CONTEXT_TOKENS}"
        )
    return LocalSettings(endpoint, tokens)


def _settings_blocks(vault: Path) -> list[Mapping[str, Any]]:
    """The ``env`` blocks the session's claude would load: the user's, the managed ones and the vault's own."""
    blocks = gate_probe.settings_env_blocks()
    for name in gate_probe._SETTINGS_FILES:
        data = gate_probe._load_settings(vault / ".claude" / name)
        block = data.get("env") if data is not None else None
        if isinstance(block, Mapping):
            blocks.append(block)
    return blocks


class ClaudeCodeLocal(ClaudeCode):
    id = RUNTIME_ID
    display_name = "Claude Code (local model)"
    provider = PROVIDER
    declared_capabilities = DECLARED_CAPABILITIES
    # The skills run inside the owner's own Claude Code session, as for claude-code: nothing for check to add.
    interactive_host = True

    def auth_status(self, binary: Path) -> RuntimeAuth:
        """No sign-in: "signed in" here means the local server answers."""
        try:
            endpoint = settings(None).endpoint
        except ConfigError as e:
            return RuntimeAuth(signed_in=False, mode="local", detail=str(e)[:200])
        status = local_endpoint.ping(endpoint)
        return RuntimeAuth(signed_in=status.up, mode="local", detail=endpoint if status.up else status.detail[:200])

    def capabilities(self, vault: Path, binary: Path, version: str | None) -> frozenset[Capability]:
        """Claude Code's, proven by the same gate probe (the same binary and flags), minus the spend cap."""
        return super().capabilities(vault, binary, version) - NOT_LOCAL

    def preflight(
        self, vault: Path, slot: str | None, *, model: str | None = None, environ: Mapping[str, str] | None = None
    ) -> tuple[str, str] | None:
        """Why a run of *slot* can't start here, as (refusal code, reason), or None.

        ``endpoint_unavailable``: the settings are wrong, or the server isn't answering. ``model_not_local``: the
        server runs the model on another machine, or doesn't say. ``model`` is the run's (``exec`` has it on its
        command line); without it, the one ``model resolve`` would give the slot.
        """
        from scout.agent_runtimes.resolve import resolve_model_for

        try:
            endpoint = settings(vault).endpoint
            if model is None:
                model = resolve_model_for(vault, slot, self.id, environ=environ).model
            else:
                model = self.validate_model(model, where="the run's model")
        except ConfigError as e:
            return "endpoint_unavailable", str(e)
        status = local_endpoint.ping(endpoint)
        if not status.up:
            why = f"no model server answers at {endpoint} ({status.detail[:120]}); start it, then run again"
            return "endpoint_unavailable", why
        if (why_not := local_endpoint.why_not_local(endpoint, model)) is not None:
            return "model_not_local", why_not
        return None

    # -- models -------------------------------------------------------------

    def validate_model(self, value: object, *, where: str) -> str:
        if isinstance(value, str):
            normalised = value.strip().lower()
            if normalised in models.ALIASES or _CLAUDE_RE.match(normalised):
                raise ConfigError(
                    f"{where}: {value!r} is a Claude model, which the {RUNTIME_ID} runtime can't run; "
                    "name the model your local server serves"
                )
            if local_endpoint.names_hosted_model(normalised):
                raise ConfigError(
                    f"{where}: {value!r} is the name of a hosted model, which the server would run on another "
                    f"machine; the {RUNTIME_ID} runtime only uses a model that runs on this one"
                )
            if _MODEL_RE.match(normalised):
                return normalised
        raise ConfigError(f"{where}: model {value!r} isn't a local model name (letters, digits, . _ : -)")

    def default_model(self) -> str:
        raise ConfigError(_NO_DEFAULT)

    def known_models(self) -> tuple[str, ...]:
        return ()

    # -- a run ----------------------------------------------------------------

    def headless_argv(self, req: RunRequest) -> Launch:
        """``claude --permission-mode auto --model M --name R -p PROMPT``, pointed at the local server.

        ``budget_cap`` is ignored (see the module docstring). The environment names the endpoint, the dummy
        key and the server's context window; ``exec.launch_env`` checks it and keeps the owner's Claude
        credentials out.
        """
        binary = req.binary or self.locate(None)
        if binary is None:
            raise FileNotFoundError("claude not found (pass --bin, or install Claude Code)")
        model = self.validate_model(req.model, where="the run's model")
        conf = settings(req.vault)
        tokens = conf.context_tokens or local_endpoint.served_context_tokens(conf.endpoint)
        env = dict(MARKER_ENV)
        blocks = _settings_blocks(req.vault)
        env.update(
            local_endpoint.session_env(
                conf.endpoint,
                model,
                context_tokens=tokens,
                switches=gate_probe.provider_switches(binary, blocks),
                base_urls=gate_probe.endpoint_keys(blocks)[0],
            )
        )
        argv = (str(binary), *RUN_FLAGS, "--model", model, "--name", req.run_name, "-p", req.prompt)
        return Launch(argv=argv, env=env, stdin=None)

    def process_markers(self, req: RunRequest | None = None) -> ProcessMarkers:
        return ProcessMarkers(argv_words=MARKER_WORDS, env=dict(MARKER_ENV))


__all__ = [
    "DECLARED_CAPABILITIES",
    "MARKER_WORDS",
    "NOT_LOCAL",
    "PROVIDER",
    "RUNTIME_ID",
    "RUN_FLAGS",
    "ClaudeCodeLocal",
    "LocalSettings",
    "settings",
]
