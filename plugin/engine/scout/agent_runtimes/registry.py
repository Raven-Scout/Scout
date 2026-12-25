"""The agent runtimes Scout knows, by id (spec §8.2).

Phase 1 registered only ``claude-code``. Phase 2B adds ``antigravity``: registered is not
allowed, since ``check`` refuses a runtime until a probe proves its hooks (spec §8.3 rule 4).
``codex`` and ``gemini`` join as preview the same way: their fake-model probe exists (#843), so they can be probed.
A runtime joins only once it can be probed (spec §14 Q11), so this list stays short on purpose.
``claude-code-local`` is Claude Code itself with a model server on this machine (spec 2026-12-12),
so Claude Code's own gate probe is its probe.
"""

from __future__ import annotations

from collections.abc import Callable, Mapping

from scout.agent_runtimes.base import HOOK_CAPABILITIES, AgentRuntime

BUILTIN_DEFAULT = "claude-code"
ENV_VAR = "SCOUT_AGENT_RUNTIME"
# The runtimes whose model provider is Anthropic, by id. ``exec`` and the provider rules go by this, never by
# an adapter's own ``provider`` (review of #806).
ANTHROPIC_RUNTIMES: frozenset[str] = frozenset({BUILTIN_DEFAULT})
# The runtimes whose model runs on this machine, by id: Claude Code pointed at a loopback server. Nothing a
# run reads leaves the machine through the model, so the local-only rule has nothing to keep back, and
# ``exec`` holds their environment to a loopback endpoint (``local_endpoint.check_session_env``).
LOCAL = "claude-code-local"
LOCAL_RUNTIMES: frozenset[str] = frozenset({LOCAL})


def is_local_run(env: Mapping[str, str]) -> bool:
    """Whether ``env`` is that of a run whose model is on this machine (the runners export ``$SCOUT_AGENT_RUNTIME``)."""
    return env.get(ENV_VAR, "").strip() in LOCAL_RUNTIMES


def check_adapter(adapter: AgentRuntime) -> None:
    """``ValueError`` for an adapter that declares a hook capability: those are a probe's to prove
    (``gate_probe.runtime_probe`` trusts ``capabilities()``, which adds the declared set)."""
    if overlap := adapter.declared_capabilities & HOOK_CAPABILITIES:
        names = ", ".join(sorted(c.value for c in overlap))
        raise ValueError(f"{adapter.id} declares hook capabilities, which only a probe may prove: {names}")


def _claude_code() -> AgentRuntime:
    from scout.agent_runtimes.claude_code import ClaudeCode

    return ClaudeCode()


def _claude_code_local() -> AgentRuntime:
    from scout.agent_runtimes.claude_code_local import ClaudeCodeLocal

    return ClaudeCodeLocal()


def _antigravity() -> AgentRuntime:
    from scout.agent_runtimes.antigravity import Antigravity

    return Antigravity()


def _codex() -> AgentRuntime:
    from scout.agent_runtimes.codex import Codex

    return Codex()


def _gemini() -> AgentRuntime:
    from scout.agent_runtimes.gemini import Gemini

    return Gemini()


# id -> factory, so importing the registry doesn't import every adapter.
_FACTORIES: dict[str, Callable[[], AgentRuntime]] = {
    BUILTIN_DEFAULT: _claude_code,
    LOCAL: _claude_code_local,
    "antigravity": _antigravity,
    "codex": _codex,
    "gemini": _gemini,
}
# The ids no ``register`` may take or remove: each keeps the runner's environment (``exec.launch_env``).
_BUILTIN: frozenset[str] = frozenset({BUILTIN_DEFAULT, LOCAL})
_INSTANCES: dict[str, AgentRuntime] = {}


def ids() -> tuple[str, ...]:
    """Every registered runtime id, sorted."""
    return tuple(sorted(_FACTORIES))


def get(runtime_id: str) -> AgentRuntime:
    """The adapter for *runtime_id*. ``KeyError`` names the known ids."""
    if runtime_id not in _FACTORIES:
        raise KeyError(f"unknown agent runtime {runtime_id!r}; known: {', '.join(ids())}")
    if runtime_id not in _INSTANCES:
        adapter = _FACTORIES[runtime_id]()
        check_adapter(adapter)
        _INSTANCES[runtime_id] = adapter
    return _INSTANCES[runtime_id]


def register(adapter: AgentRuntime) -> None:
    """Add an adapter instance (tests register dummies this way; see ``unregister``). The built-in default's id
    can't be taken, and an adapter that declares a hook capability is refused (``check_adapter``)."""
    if adapter.id in _BUILTIN:
        raise ValueError(f"{adapter.id} is built in")
    check_adapter(adapter)
    _FACTORIES[adapter.id] = lambda: adapter
    _INSTANCES[adapter.id] = adapter


def unregister(runtime_id: str) -> None:
    """Remove an adapter added with ``register``. A built-in runtime can't be removed."""
    if runtime_id in _BUILTIN:
        raise ValueError(f"{runtime_id} is built in")
    _FACTORIES.pop(runtime_id, None)
    _INSTANCES.pop(runtime_id, None)


__all__ = [
    "ANTHROPIC_RUNTIMES",
    "BUILTIN_DEFAULT",
    "ENV_VAR",
    "LOCAL",
    "LOCAL_RUNTIMES",
    "check_adapter",
    "get",
    "ids",
    "register",
    "unregister",
]
