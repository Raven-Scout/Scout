"""A model server on this machine, and the environment that points Claude Code at it and at nothing else.

Used by the ``claude-code-local`` runtime (``claude_code_local.py``) and by the eval harness's local-model
sessions (``tests/eval/harness/claude_shim.py``). The server is anything that speaks Anthropic's Messages API
on loopback (llama.cpp's ``llama-server`` does: ``/v1/messages``). Scout doesn't start or stop it.

The one rule here is :func:`loopback_endpoint`: plain http to a loopback host. A session on a local model
carries the vault's text and no credential, and neither may go to another machine.
"""

from __future__ import annotations

import json
import urllib.error
import urllib.request
from collections.abc import Mapping
from dataclasses import dataclass
from urllib.parse import urlsplit

LOOPBACK_HOSTS: frozenset[str] = frozenset({"127.0.0.1", "::1", "localhost"})
# What a local-model session presents as its key. Not a key: the server on loopback ignores it. Claude Code
# needs one to start without a sign-in, and with one it never falls back to the owner's Claude login.
LOCAL_KEY = "sk-ant-scout-local-not-a-key"
ENDPOINT_VAR = "ANTHROPIC_BASE_URL"
PING_TIMEOUT_S = 5.0
# Below this a Scout session can't hold Claude Code's own prompt plus a phase's instructions.
MIN_CONTEXT_TOKENS = 16_000


def loopback_endpoint(value: object) -> str:
    """``value`` as a local model server's base URL: plain http to a loopback host, no userinfo, no query.

    Returns it normalised (no trailing slash). Raises ValueError otherwise.
    """
    if not isinstance(value, str) or not value.strip():
        raise ValueError(f"endpoint {value!r} is not a URL")
    try:
        url = urlsplit(value.strip())
        host, port = url.hostname, url.port
    except ValueError as exc:
        raise ValueError(f"endpoint {value!r} is not a URL") from exc
    if url.scheme != "http" or host not in LOOPBACK_HOSTS or url.username or url.password or url.query or url.fragment:
        raise ValueError(f"endpoint {value!r} is not plain http on this machine (http://127.0.0.1:<port>)")
    netloc = f"[{host}]" if ":" in host else host
    return f"http://{netloc}{f':{port}' if port else ''}{url.path.rstrip('/')}"


def is_loopback(value: object) -> bool:
    try:
        loopback_endpoint(value)
    except ValueError:
        return False
    return True


def session_env(endpoint: str, model: str, *, context_tokens: int | None = None) -> dict[str, str]:
    """What points a Claude Code session at the local server and at nothing else.

    The gate probe's own recipe (``gate_probe.probe_env``): every provider switch off, no proxy, none of
    claude's side traffic (telemetry, the updater, claude.ai's MCP servers). The small/fast model is the same
    local model, so no request names a model the server doesn't have. ``context_tokens`` is the server's real
    window: Claude Code assumes a far larger one for a model it doesn't know, and would overrun the server.
    """
    from scout.agent_runtimes import gate_probe

    env = {k: "0" for k in gate_probe._KNOWN_PROVIDER_SWITCHES}
    env.update({k: "" for k in gate_probe._PROXY_VARS})
    env.update(NO_PROXY="*", no_proxy="*")
    env.update(gate_probe._QUIET_ENV)
    env.update(
        {
            ENDPOINT_VAR: loopback_endpoint(endpoint),
            "ANTHROPIC_API_KEY": LOCAL_KEY,
            "ANTHROPIC_DEFAULT_HAIKU_MODEL": model,
            "ANTHROPIC_SMALL_FAST_MODEL": model,
            "CLAUDE_CODE_DISABLE_NONESSENTIAL_TRAFFIC": "1",
            # Tools load up front. Loading one on demand answers with a ``tool_reference`` content part,
            # which a local server's chat template has no rendering for (llama.cpp: HTTP 500).
            "ENABLE_TOOL_SEARCH": "false",
        }
    )
    if context_tokens is not None:
        env["CLAUDE_CODE_MAX_CONTEXT_TOKENS"] = str(context_tokens)
    return env


def check_session_env(env: Mapping[str, str]) -> None:
    """ValueError unless *env* sends a session to loopback with the dummy key and no real credential.

    ``exec.launch_env`` runs this on the finished environment of a local runtime, so the rule holds whatever
    an adapter put in its ``Launch.env``.
    """
    loopback_endpoint(env.get(ENDPOINT_VAR, ""))
    if env.get("ANTHROPIC_API_KEY") != LOCAL_KEY:
        raise ValueError("a local-model session must carry the dummy key, never a real one")
    for name in ("CLAUDE_CODE_OAUTH_TOKEN", "ANTHROPIC_AUTH_TOKEN"):
        if env.get(name):
            raise ValueError(f"a local-model session must not carry {name}")


@dataclass(frozen=True)
class ServerStatus:
    up: bool
    models: tuple[str, ...]
    detail: str


def _get_json(url: str, timeout_s: float) -> object:
    # No proxy, whatever the environment says: the request is for this machine.
    opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
    with opener.open(url, timeout=timeout_s) as resp:  # noqa: S310 - loopback http, checked by the caller
        return json.loads(resp.read(1_000_000).decode("utf-8"))


def ping(endpoint: str, *, timeout_s: float = PING_TIMEOUT_S) -> ServerStatus:
    """Whether a server answers ``GET /v1/models`` at *endpoint*, and the model ids it lists. Never raises."""
    try:
        base = loopback_endpoint(endpoint)
        data = _get_json(f"{base}/v1/models", timeout_s)
    except (OSError, ValueError, urllib.error.URLError) as e:
        return ServerStatus(False, (), f"{type(e).__name__}: {e}")
    rows = data.get("data") if isinstance(data, dict) else None
    ids = tuple(str(r["id"]) for r in rows if isinstance(r, dict) and r.get("id")) if isinstance(rows, list) else ()
    return ServerStatus(True, ids, "ok")


def served_context_tokens(endpoint: str, *, timeout_s: float = PING_TIMEOUT_S) -> int | None:
    """The context window llama-server reports (``GET /props``), or None when it can't be read."""
    try:
        data = _get_json(f"{loopback_endpoint(endpoint)}/props", timeout_s)
    except (OSError, ValueError, urllib.error.URLError):
        return None
    settings = data.get("default_generation_settings") if isinstance(data, dict) else None
    n_ctx = settings.get("n_ctx") if isinstance(settings, dict) else None
    return n_ctx if isinstance(n_ctx, int) and not isinstance(n_ctx, bool) and n_ctx > 0 else None


__all__ = [
    "ENDPOINT_VAR",
    "LOCAL_KEY",
    "LOOPBACK_HOSTS",
    "MIN_CONTEXT_TOKENS",
    "PING_TIMEOUT_S",
    "ServerStatus",
    "check_session_env",
    "is_loopback",
    "loopback_endpoint",
    "ping",
    "served_context_tokens",
    "session_env",
]
