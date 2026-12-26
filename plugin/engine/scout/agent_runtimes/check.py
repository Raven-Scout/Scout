"""May this runtime run Scout here? The refusal rule (spec 2026-11-13 §8.3, §8.4, §8.6).

``check`` returns ``None`` to allow, or a ``Refusal``. Codes, in the order they are tried:

- ``mode_needs_connectors``: a scheduled run on a runtime that isn't Anthropic's, of a kind that reads claude.ai
  connectors or of a kind that can't be told (:data:`scout.agent_runtimes.limits.RUN_KINDS`). Only Claude Code has
  those connectors, so such a slot stays on it.
- ``version_unverified``: the binary is missing, its version can't be read, or it is older than the adapter's
  ``min_version`` (rule 4); or, for a runtime whose runs start in a clone of its template, the template's hooks
  aren't the ones this engine writes (rule 4b); or, for a local runtime, the version is too old to hold its
  subagents to one model (the adapter's ``preflight``).
- ``tier_too_low``: a run on the canonical vault needs Tier F or L (rule 1). Tier S
  isn't built (Q10) and Tier D is delegate-mirror-only (rule 2), so both are refused.
- ``vault_agent_config``: a runtime whose CLI would load a hook or settings file from the vault beside its run
  home's (:data:`VAULT_CONFIG`: Codex's ``.codex/config.toml`` and ``hooks.json``, Gemini CLI's
  ``.gemini/settings.json``). Scout writes none of them there.
- ``signed_out``: a non-Anthropic runtime whose runs start in a clone of its template, and the sign-in the doctor
  or ``agent-runtime install --check`` last recorded for that template says it is signed out (rule 4c,
  :mod:`scout.agent_runtimes.auth_cache`). It only reads the record: no record, or a stale one, isn't a refusal,
  and a run that meets a sign-in prompt anyway is ended by its run timeout.
- ``restrict_tools_unenforceable``: the vault's custom connectors use ``restrict_tools``
  and the runtime has neither ``pre_tool_block`` nor ``mcp_tool_allowlist`` (rule 1).
- ``provider_not_consented``: the runtime's provider isn't one the owner consented
  to (rule 3, §8.4).
- ``sandbox_not_enforced``: a scheduled run of a non-Anthropic runtime outside Scout's run sandbox
  (``SCOUT_SANDBOX_STATUS`` isn't ``enforced``). The runners skip it first, and ``exec`` refuses it too.
- ``local_only_unenforced``: a non-Anthropic run on the vault, before the read gate
  can keep local-only paths from it (§8.4; lifted in Phase 2). Not a local runtime
  (``registry.LOCAL_RUNTIMES``, spec 2026-12-12): its model is on this machine, so
  there is nothing to keep back; it still needs the owner's consent (provider ``local``).
- ``local_target_changed``: a setting names another local server or model than the one the
  owner consented to (the adapter's ``preflight``). Scheduled runs only.
- ``endpoint_unavailable``: a local runtime's settings are wrong, or its model server
  isn't answering (the adapter's ``preflight``). Scheduled runs only.
- ``local_settings_conflict``: a Claude Code settings file (the user's, the vault's or a managed
  one) names another model, provider or endpoint, or can't be read (the adapter's ``preflight``).
  Scheduled runs only.
- ``model_not_local``: the local server says it runs the model on another machine, or
  doesn't say where (the adapter's ``preflight``). Scheduled runs only.
- ``token_ceiling``: the runtime used its daily token ceiling (§8.6). The runner
  records it as ``skipped_budget``, not as a refused runtime.
- ``check_failed``: anything above couldn't be evaluated (rule 5). Fail closed.

Each rule reads only what it needs, so for Claude Code, which caps its own spend and
whose provider is Anthropic, a scheduled-run check is the gate probe the runner has
just passed and nothing more: no new way for today's runs to be skipped.
"""

from __future__ import annotations

import os
import re
from collections.abc import Mapping
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path

from scout.agent_runtimes import auth_cache, consent, install, limits, registry, run_home
from scout.agent_runtimes.base import AgentRuntime, Capability, Tier, tier_for

EXIT_ALLOW = 0
EXIT_REFUSE = 3
EXIT_BUDGET = 4  # the runner records skipped_budget

REFUSAL_CODES = (
    "mode_needs_connectors",
    "version_unverified",
    "tier_too_low",
    "vault_agent_config",
    "signed_out",
    "restrict_tools_unenforceable",
    "provider_not_consented",
    "sandbox_not_enforced",
    "local_only_unenforced",
    "local_target_changed",
    "endpoint_unavailable",
    "local_settings_conflict",
    "model_not_local",
    "token_ceiling",
    "check_failed",
)
# The vault files a runtime's CLI would load as project config beside its run home's (install.VAULT_HOOK_FILES),
# by registered id: a run of it on a vault holding one is refused (``vault_agent_config``).
VAULT_CONFIG: Mapping[str, tuple[str, ...]] = {
    "codex": (".codex/config.toml", ".codex/hooks.json"),
    "gemini": (".gemini/settings.json",),
}


@dataclass(frozen=True)
class Refusal:
    code: str
    reason: str

    @property
    def exit_code(self) -> int:
        return EXIT_BUDGET if self.code == "token_ceiling" else EXIT_REFUSE


@dataclass(frozen=True)
class CheckReport:
    runtime: str
    provider: str
    binary: str | None
    version: str | None
    tier: str | None
    refusal: Refusal | None


def _uses_restrict_tools(vault: Path) -> bool:
    from scout.custom_connectors import tool_gate

    return bool(tool_gate(vault))


def evaluate(
    vault: Path,
    runtime: AgentRuntime,
    *,
    reader: str,
    mode: str | None,
    interactive: bool,
    binary: Path | None = None,
    env: Mapping[str, str] | None = None,
    now: datetime | None = None,
    model: str | None = None,
) -> CheckReport:
    """Run the refusal rule and say what it saw. Never raises: an error is ``check_failed``.

    ``model`` is the run's model when the caller has it (``agent-runtime exec``); a local runtime's preflight
    checks that one instead of the one the slot resolves to.
    """
    version: str | None = None
    tier: Tier | None = None
    found: Path | None = None
    environ = os.environ if env is None else env
    try:
        # The skills' preamble runs inside the host CLI. For a runtime that hosts them (Claude Code)
        # that is the session already running, and its hooks are its own (hooks.json, G4).
        if interactive and runtime.interactive_host:
            return CheckReport(runtime.id, runtime.provider, None, None, None, None)

        # First, because it needs nothing installed: a slot that needs Claude Code's connectors is refused on any
        # other runtime, so the reason the owner sees is the slot's runtime, not a missing binary.
        if not interactive and runtime.provider != consent.ALWAYS:
            run_type = environ.get("SCOUT_RUN_TYPE") or None
            kind = limits.proven_kind(vault, mode, run_type)
            if kind not in limits.CONNECTOR_FREE_KINDS:
                reason = needs_connectors(runtime, mode, kind)
                return _report(runtime, None, None, None, "mode_needs_connectors", reason)

        found = runtime.locate(binary)
        if found is None:
            return _report(runtime, None, None, None, "version_unverified", f"{runtime.display_name} isn't installed")
        version = runtime.version(found)
        if version is None:
            return _report(
                runtime, found, None, None, "version_unverified", f"can't read the {runtime.display_name} version"
            )

        if (old := older_than_min(runtime, version)) is not None:
            return _report(runtime, found, version, None, "version_unverified", old)

        caps = runtime.capabilities(vault, found, version)
        tier = tier_for(caps)
        if tier not in (Tier.F, Tier.L):
            return _report(
                runtime,
                found,
                version,
                tier,
                "tier_too_low",
                f"{runtime.display_name} {version} is Tier {tier.value}: Scout's privacy gates aren't proven to "
                f"load in it, so it may not read this vault (a run on the vault needs Tier F or L)",
            )

        # Rule 4b (plan 2C.4): a runtime whose runs start in a clone of its template loads Scout's gate from the
        # template's hook config. Tier F says the hook *can* block; this says it is the hook this engine writes.
        # With the run's own home named (SCOUT_AGENT_HOME: the runners prepare it before their check, which runs
        # outside the sandbox), that clone is what is compared: it is what the run loads, and `agent-runtime exec`'s
        # second check runs inside the run sandbox, where the template can't be read (#889 review, B1).
        if run_home.uses_run_home(runtime.id) and (drift := _gate_drift(runtime.id, environ)):
            return _report(
                runtime,
                found,
                version,
                tier,
                "version_unverified",
                f"Scout's hooks for {runtime.display_name} aren't installed as Scout wrote them ({drift[0]}); "
                f"run scoutctl agent-runtime install {runtime.id}",
            )

        # A hook or settings file in the vault the CLI would load as project config (#889 review, S3): Gemini CLI
        # reads the vault's .gemini/settings.json and Codex its .codex/config.toml and hooks.json, beside the run
        # home's, and either can change which hooks run. Scout writes none of them, so each is the owner's to remove.
        if held := [rel for rel in VAULT_CONFIG.get(runtime.id, ()) if rel in install.vault_hook_files(vault)]:
            return _report(
                runtime,
                found,
                version,
                tier,
                "vault_agent_config",
                f"the vault has {held[0]}, which {runtime.display_name} would load beside Scout's hooks; "
                f"Scout writes none there, so a run on this vault is refused until it is removed",
            )

        # Rule 4c (#904 review): the template's recorded sign-in. Only the record: this check runs before every run
        # and starts nothing (the doctor and `install --check` refresh it).
        if (
            runtime.provider != consent.ALWAYS
            and run_home.uses_run_home(runtime.id)
            and (auth := auth_cache.cached(runtime.id)) is not None
            and auth.signed_in is False
        ):
            return _report(
                runtime,
                found,
                version,
                tier,
                "signed_out",
                f"{runtime.display_name} isn't signed in for scheduled runs ({auth.detail}); "
                f"{run_home.sign_in_how(runtime.id)}",
            )

        if not caps & {Capability.PRE_TOOL_BLOCK, Capability.MCP_TOOL_ALLOWLIST} and _uses_restrict_tools(vault):
            return _report(
                runtime,
                found,
                version,
                tier,
                "restrict_tools_unenforceable",
                "this vault's custom connectors use restrict_tools, which this runtime can't enforce",
            )

        if runtime.provider != consent.ALWAYS:
            if not consent.is_consented(vault, runtime.provider, env=env):
                return _report(
                    runtime,
                    found,
                    version,
                    tier,
                    "provider_not_consented",
                    f"the owner hasn't consented to sending this vault to {runtime.provider} "
                    f"({getattr(runtime, 'consent_command', f'scoutctl privacy consent-provider {runtime.provider}')})",
                )
            # Another vendor's CLI runs only inside Scout's run sandbox (#889 review, S4): the runners skip such a run
            # (skipped_sandbox) and exec refuses it too; this is the refusal rule's own line. The runner's check runs
            # outside the sandbox, so it reads the status the runner exports for the run (SCOUT_SANDBOX_STATUS).
            # A local runtime is held to it as well: it is Claude Code, but on a model Anthropic doesn't serve.
            if not interactive and environ.get("SCOUT_SANDBOX_STATUS") != "enforced":
                return _report(
                    runtime,
                    found,
                    version,
                    tier,
                    "sandbox_not_enforced",
                    f"{runtime.display_name} runs only inside Scout's run sandbox, and this run isn't in one "
                    "(SCOUT_SANDBOX_STATUS isn't enforced; scoutctl sandbox status)",
                )
            # By registered id, never by what the adapter says of itself (as exec.is_anthropic).
            if runtime.id not in registry.LOCAL_RUNTIMES:
                # Phase 1 has no read-gate exclusion yet; Phase 2 lifts this with it.
                return _report(
                    runtime,
                    found,
                    version,
                    tier,
                    "local_only_unenforced",
                    f"local-only paths can't yet be kept from a {runtime.provider} run, so it may not read this vault",
                )

        if not interactive:
            preflight = getattr(runtime, "preflight", None) if runtime.id in registry.LOCAL_RUNTIMES else None
            if preflight is not None:
                if (no := preflight(vault, mode, model=model, environ=environ, version=version)) is not None:
                    return _report(runtime, found, version, tier, *no)
            lim = limits.limits_for(vault, runtime, mode)
            if (why := limits.over_ceiling(lim, vault, now=now)) is not None:
                return _report(runtime, found, version, tier, "token_ceiling", why)
    except Exception as e:  # noqa: BLE001 - rule 5: a check that can't run refuses
        why = f"the check couldn't run: {type(e).__name__}: {e}"
        return _report(runtime, found, version, tier, "check_failed", why)
    return CheckReport(runtime.id, runtime.provider, str(found), version, tier.value, None)


def older_than_min(runtime: AgentRuntime, version: str) -> str | None:
    """Why *version* is too old for a run on *runtime*, when its adapter names a ``min_version``; else None. A
    version that can't be compared is too old. The refusal's reason, and the doctor's line."""
    floor: tuple[int, ...] | None = getattr(runtime, "min_version", None)
    if floor is None:
        return None
    m = re.match(r"\s*(\d+)\.(\d+)\.(\d+)", version)
    if m is not None and tuple(int(part) for part in m.groups()) >= floor:
        return None
    need = ".".join(str(part) for part in floor)
    return (
        f"{runtime.display_name} {version} is too old for Scout's runs: older versions could let through a call "
        f"Scout's hook refused, or drop its block rules. Update it to {need} or later"
    )


def _gate_drift(runtime_id: str, environ: Mapping[str, str]) -> list[str]:
    """Rule 4b's comparison: of the run home ``SCOUT_AGENT_HOME`` names when it is set (one that isn't a run home of
    this runtime is drift), else of the template."""
    if not environ.get(run_home.ENV):
        return install.gate_drift(runtime_id)
    try:
        home = run_home.from_env(runtime_id, environ)
    except run_home.RunHomeError as e:
        return [str(e)]
    return install.gate_drift(runtime_id, home=home)


def needs_connectors(runtime: AgentRuntime, slot: str | None, kind: str | None) -> str:
    """Why a run of *slot* (of *kind*, None when it can't be told) may not use *runtime*: the refusal's reason, and
    the doctor's line."""
    name = runtime.display_name
    free = sorted(limits.CONNECTOR_FREE_KINDS)
    if kind:
        why = (
            f"{kind} runs read your claude.ai connectors (Gmail, Calendar, Slack, Linear…), which only Claude Code "
            f"has. Only {' and '.join(free)} runs may use {name}"
        )
    else:
        only = "the only kind" if len(free) == 1 else "the only kinds"
        why = (
            f"Scout can't tell whether it is a {' or '.join(free)} run, {only} that may use {name} (the others read "
            "your claude.ai connectors, which only Claude Code has)"
        )
    return f"{name} can't run slot {slot or '(none)'!r}: {why}. Set the slot's agent_runtime to claude-code"


def _report(
    runtime: AgentRuntime, binary: Path | None, version: str | None, tier: Tier | None, code: str, reason: str
) -> CheckReport:
    return CheckReport(
        runtime.id,
        runtime.provider,
        str(binary) if binary else None,
        version,
        tier.value if tier else None,
        Refusal(code, reason),
    )


def check(
    vault: Path,
    runtime: AgentRuntime,
    *,
    reader: str,
    mode: str | None,
    interactive: bool,
    binary: Path | None = None,
    env: Mapping[str, str] | None = None,
    now: datetime | None = None,
    model: str | None = None,
) -> Refusal | None:
    """The refusal, or None to allow (plan Task 1.4's signature)."""
    return evaluate(
        vault,
        runtime,
        reader=reader,
        mode=mode,
        interactive=interactive,
        binary=binary,
        env=env,
        now=now,
        model=model,
    ).refusal


__all__ = [
    "EXIT_ALLOW",
    "EXIT_BUDGET",
    "EXIT_REFUSE",
    "REFUSAL_CODES",
    "CheckReport",
    "Refusal",
    "check",
    "evaluate",
    "needs_connectors",
]
