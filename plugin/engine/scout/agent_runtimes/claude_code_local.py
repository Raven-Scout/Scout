"""The ``claude-code-local`` adapter: Claude Code as the harness, a model server on this machine as the model.

Spec: ``docs/superpowers/specs/2026-12-12-local-model-runtime-design.md``. The CLI is the same ``claude`` the
``claude-code`` runtime starts, so the hooks, the gate probe, the skills and the session store are Claude
Code's own, unchanged. What differs is where the model requests go: ``ANTHROPIC_BASE_URL`` names a server on
loopback (``scout.agent_runtimes.local_endpoint``), the key is a dummy, and the owner's Claude login is never
handed to the session. Every model Claude Code can pick (a subagent's, the small/fast one's) is the run's own.
A settings file comes before the environment a session inherits, so the same variables go in through ``--settings``
too, and a file that names another model, provider or endpoint refuses the run (``local_settings_conflict``,
``scout.agent_runtimes.local_settings``).

**The owner names the server and the model**, once, in the owner-only consent record
(``scout.agent_runtimes.consent``)::

    scoutctl privacy consent-provider local --endpoint http://127.0.0.1:9931 --model inkling-2-mini

``scout-config.yaml``, a slot's ``model:`` and ``SCOUT_MODEL`` are all things a run could change, so they decide
nothing here: each may be left out, and one that names another server or model refuses the run
(``local_target_changed``). That record is the real protection. The checks on a model's name and on what the
server says of it (``local_endpoint``) catch a mistake; they can't hold a run to what the owner chose.

Settings, in ``scout-config.yaml``::

    agent_runtimes:
      claude-code-local:
        context_tokens: 65536             # optional; else the server's own answer (llama-server's /props)
        endpoint: http://127.0.0.1:9931   # optional; must be the recorded one
        model: inkling-2-mini             # optional; must be the recorded one

What a run on it doesn't have:

- **A spend cap.** Claude Code prices a model it doesn't know with made-up numbers, so ``--max-budget-usd``
  is left out and the run timeout and daily token ceiling apply instead (``scout.agent_runtimes.limits``).
- **claude.ai's connectors.** They come with the owner's Claude login, which this session doesn't use. MCP
  servers configured on this machine still load.
- **WebSearch.** Claude Code leaves the search to the server its model requests go to. A local one runs none, so the
  model's own words come back as search results, with no error. WebFetch gets the page itself and stays.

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

import scout.agent_runtimes.base as rt
from scout import models
from scout.agent_runtimes import consent, gate_probe, local_endpoint
from scout.agent_runtimes.base import Capability, Launch, ProcessMarkers, RunRequest, RuntimeAuth
from scout.agent_runtimes.claude_code import DECLARED_CAPABILITIES as CLAUDE_DECLARED
from scout.agent_runtimes.claude_code import MARKER_ENV, ClaudeCode
from scout.agent_runtimes.local_settings import SettingsConflict, session_settings
from scout.agent_runtimes.local_settings import conflict as settings_conflict
from scout.errors import ConfigError

RUNTIME_ID = "claude-code-local"
PROVIDER = "local"
# Claude Code can't cap or price a model it doesn't know.
NOT_LOCAL: frozenset[Capability] = frozenset({Capability.BUDGET_CAP, Capability.COST_ESTIMATE})
DECLARED_CAPABILITIES: frozenset[Capability] = CLAUDE_DECLARED - NOT_LOCAL
# The runners' permission flags, the ones the gate probe proves the hooks with (gate_probe.PROBE_FLAGS).
RUN_FLAGS: tuple[str, ...] = ("--permission-mode", "auto")
# Not offered to the session or its subagents (module docstring). The flag takes a list, so another flag follows it.
NO_WEB_SEARCH: tuple[str, ...] = ("--disallowedTools", "WebSearch")
# A run's argv has no --max-budget-usd, so live_run tells it by these (with the vault's path in the prompt).
MARKER_WORDS: tuple[str, ...] = ("--permission-mode", "--name", "-p")
# The first Claude Code that can hold every subagent to one model (CLAUDE_CODE_SUBAGENT_MODEL_FORCE).
MIN_VERSION = (2, 1, 257)

# The name the local server serves the model under (llama-server's --alias): free-form, since Scout keeps no
# catalogue. A Claude alias or id is refused: it would be a slot or SCOUT_MODEL meant for claude-code.
_MODEL_RE = re.compile(r"^[a-z0-9][a-z0-9._:\-]{0,80}$")
_CLAUDE_RE = re.compile(r"^claude-")

CONSENT_COMMAND = "scoutctl privacy consent-provider local --endpoint http://127.0.0.1:<port> --model <name>"
_NO_TARGET = (
    f"no server and model are recorded for the {RUNTIME_ID} runtime on this vault: {CONSENT_COMMAND} "
    "(the name your local server serves, llama-server's --alias)"
)


class TargetChanged(ConfigError):
    """A setting names another server or model than the one the owner consented to."""

    refusal_code = "local_target_changed"


@dataclass(frozen=True)
class LocalSettings:
    endpoint: str
    context_tokens: int | None


def _block(vault: Path | None) -> Mapping[str, Any]:
    from scout.agent_runtimes.resolve import runtimes_config

    return runtimes_config(vault).get(RUNTIME_ID) or {}


def _target(vault: Path | None) -> consent.LocalTarget:
    from scout import paths

    target = consent.local_target(vault if vault is not None else paths.data_dir())
    if target is None:
        raise ConfigError(_NO_TARGET)
    return target


def _changed(what: str, value: str, recorded: str) -> TargetChanged:
    return TargetChanged(
        f"{what} names {value}, but you consented to {recorded}. Put it back, or consent to the new one: "
        f"{CONSENT_COMMAND}"
    )


def settings(vault: Path | None) -> LocalSettings:
    """The recorded endpoint, and ``agent_runtimes.claude-code-local``'s context window. ConfigError names what is
    missing or wrong; :class:`TargetChanged` when scout-config.yaml names another server."""
    where = f"scout-config.yaml agent_runtimes.{RUNTIME_ID}"
    block = _block(vault)
    target = _target(vault)
    try:
        endpoint = local_endpoint.loopback_endpoint(target.endpoint)
    except ValueError as e:
        raise ConfigError(f"the recorded server: {e}") from e
    if (raw := block.get("endpoint")) is not None:
        try:
            configured = local_endpoint.loopback_endpoint(raw)
        except ValueError as e:
            raise ConfigError(f"{where}.endpoint: {e}") from e
        if configured != endpoint:
            raise _changed(f"{where}.endpoint", configured, endpoint)
    tokens = block.get("context_tokens")
    if tokens is not None and (
        isinstance(tokens, bool) or not isinstance(tokens, int) or tokens < local_endpoint.MIN_CONTEXT_TOKENS
    ):
        raise ConfigError(
            f"{where}.context_tokens: {tokens!r} is not a whole number of tokens, "
            f"at least {local_endpoint.MIN_CONTEXT_TOKENS}"
        )
    return LocalSettings(endpoint, tokens)


def _older_than_min(version: str) -> bool:
    """Whether *version* (``2.1.333 (Claude Code)``) is before :data:`MIN_VERSION`. One that can't be read is."""
    m = re.match(r"\s*(\d+)\.(\d+)\.(\d+)", version)
    return m is None or tuple(int(part) for part in m.groups()) < MIN_VERSION


class ClaudeCodeLocal(ClaudeCode):
    id = RUNTIME_ID
    display_name = "Claude Code (local model)"
    provider = PROVIDER
    declared_capabilities = DECLARED_CAPABILITIES
    # The skills run inside the owner's own Claude Code session, as for claude-code: nothing for check to add.
    interactive_host = True
    consent_command = CONSENT_COMMAND  # what check tells the owner to run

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
        self,
        vault: Path,
        slot: str | None,
        *,
        model: str | None = None,
        environ: Mapping[str, str] | None = None,
        version: str | None = None,
    ) -> tuple[str, str] | None:
        """Why a run of *slot* can't start here, as (refusal code, reason), or None.

        ``local_target_changed``: a setting names another server or model than the owner consented to.
        ``endpoint_unavailable``: the settings are wrong, or the server isn't answering. ``model_not_local``: the
        server runs the model on another machine, or doesn't say. ``model`` is the run's (``exec`` has it on its
        command line); without it, the one ``model resolve`` would give the slot.
        ``local_settings_conflict``: a Claude Code settings file names another model, provider or endpoint.
        ``version_unverified``: this *version* of Claude Code can't hold its subagents to one model.
        """
        from scout.agent_runtimes.resolve import resolve_model_for

        try:
            endpoint = settings(vault).endpoint
            if model is None:
                model = resolve_model_for(vault, slot, self.id, environ=environ).model
            model = self._recorded_model(vault, model)
        except TargetChanged as e:
            return "local_target_changed", str(e)
        except ConfigError as e:
            return "endpoint_unavailable", str(e)
        if (clash := settings_conflict(vault, endpoint, model, env=environ)) is not None:
            return "local_settings_conflict", clash
        if version is not None and _older_than_min(version):
            need = ".".join(str(part) for part in MIN_VERSION)
            return "version_unverified", (
                f"Claude Code {version} can't hold its subagents to the one model you consented to; "
                f"{need} or later can. Update Claude Code"
            )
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
        """The recorded model (of the vault the command runs on: the one ``settings(None)`` reads)."""
        return _target(None).model

    def _recorded_model(self, vault: Path, model: str) -> str:
        """*model*, normalised, when it is the one the owner consented to; else :class:`TargetChanged`."""
        name = self.validate_model(model, where="the run's model")
        recorded = _target(vault).model
        if name != recorded:
            raise _changed("the run's model (the slot, SCOUT_MODEL or scout-config.yaml)", name, recorded)
        return name

    def known_models(self) -> tuple[str, ...]:
        return ()

    # -- a run ----------------------------------------------------------------

    def headless_argv(self, req: RunRequest) -> Launch:
        """``claude --permission-mode auto --settings S --disallowedTools WebSearch --model M --name R -p PROMPT``,
        pointed at the local server.

        ``budget_cap`` is ignored (see the module docstring). The environment names the endpoint, the dummy
        key, the model and the server's context window; ``exec.launch_env`` checks it and keeps the owner's Claude
        credentials out. ``--settings`` says the same again, since a settings file replaces what the session inherits.
        :class:`SettingsConflict` when one of those files could still move the run.
        """
        binary = req.binary or self.locate(None)
        if binary is None:
            raise FileNotFoundError("claude not found (pass --bin, or install Claude Code)")
        model = self._recorded_model(req.vault, req.model)
        conf = settings(req.vault)
        tokens = conf.context_tokens or local_endpoint.served_context_tokens(conf.endpoint)
        if (clash := settings_conflict(req.vault, conf.endpoint, model)) is not None:
            raise SettingsConflict(clash)
        switches = gate_probe.provider_switches(binary, ())
        env = {
            **MARKER_ENV,
            **local_endpoint.session_env(conf.endpoint, model, context_tokens=tokens, switches=switches),
        }
        held = ("--settings", session_settings(model, env))
        named = ("--model", model, "--name", req.run_name, "-p", req.prompt)
        argv = (str(binary), *RUN_FLAGS, *held, *NO_WEB_SEARCH, *named)
        return Launch(argv=argv, env=env, stdin=None)

    def classify_failure(self, log_tail: str, exit_code: int) -> rt.Failure:
        """Claude Code's own, except that a 401 or a limit here is the local server's: neither the Claude login's
        nor the plan's, so it holds back no other run."""
        failure = super().classify_failure(log_tail, exit_code)
        if failure.kind in (rt.FailureKind.AUTH, rt.FailureKind.USAGE_LIMIT):
            return rt.Failure(rt.FailureKind.OTHER, None, failure.detail)
        return failure

    def process_markers(self, req: RunRequest | None = None) -> ProcessMarkers:
        return ProcessMarkers(argv_words=MARKER_WORDS, env=dict(MARKER_ENV))


__all__ = [
    "DECLARED_CAPABILITIES",
    "MARKER_WORDS",
    "MIN_VERSION",
    "NOT_LOCAL",
    "PROVIDER",
    "RUNTIME_ID",
    "CONSENT_COMMAND",
    "RUN_FLAGS",
    "ClaudeCodeLocal",
    "LocalSettings",
    "TargetChanged",
    "settings",
]
