"""A model server on this machine, and the environment that points Claude Code at it and at nothing else.

Used by the ``claude-code-local`` runtime (``claude_code_local.py``) and by the eval harness's local-model
sessions (``tests/eval/harness/claude_shim.py``). The server is anything that speaks Anthropic's Messages API
on loopback (llama.cpp's ``llama-server`` does: ``/v1/messages``). Scout doesn't start or stop it.

Two rules. :func:`loopback_endpoint`: plain http to a loopback host. And :func:`why_not_local`: the server must
say that it runs the model itself, because a server on this machine can pass a request on to a hosted model.
A session on a local model carries the vault's text, and that may not go to another machine.
"""

from __future__ import annotations

import json
import re
import urllib.error
import urllib.request
from collections.abc import Iterable, Mapping
from dataclasses import dataclass
from typing import Any
from urllib.parse import quote, urlsplit

LOOPBACK_HOSTS: frozenset[str] = frozenset({"127.0.0.1", "::1", "localhost"})
# What a local-model session presents as its key. Not a key: the server on loopback ignores it. Claude Code
# needs one to start without a sign-in, and with one it never falls back to the owner's Claude login.
LOCAL_KEY = "sk-ant-scout-local-not-a-key"
ENDPOINT_VAR = "ANTHROPIC_BASE_URL"
PING_TIMEOUT_S = 5.0
# Below this a Scout session can't hold Claude Code's own prompt plus a phase's instructions.
MIN_CONTEXT_TOKENS = 16_000
# How Ollama names a model it runs in its cloud (https://docs.ollama.com/cloud/models): ``gemma4:cloud``,
# ``gpt-oss:120b-cloud``. Only a quick answer with a clear reason: a list of today's spellings.
# The protection is the owner-only record of the server and model they consented to (``consent.LocalTarget``).
_HOSTED_NAME_RE = re.compile(r"[:-]cloud$", re.IGNORECASE)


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


def names_hosted_model(model: str) -> bool:
    """Whether *model* is spelled like one a local server passes on to a hosted service (``…:cloud``)."""
    return _HOSTED_NAME_RE.search(model.strip()) is not None


def session_env(
    endpoint: str,
    model: str,
    *,
    context_tokens: int | None = None,
    switches: Iterable[str] = (),
    base_urls: Iterable[str] = (),
) -> dict[str, str]:
    """What points a Claude Code session at the local server and at nothing else.

    The gate probe's own recipe (``gate_probe.probe_env``): every provider switch off, no proxy, none of
    claude's side traffic (telemetry, the updater, claude.ai's MCP servers). The small/fast model is the same
    local model, so no request names a model the server doesn't have. ``context_tokens`` is the server's real
    window: Claude Code assumes a far larger one for a model it doesn't know, and would overrun the server.

    ``switches`` and ``base_urls`` are the provider switches and base-URL keys the claude binary and the settings
    files name beyond the known ones (``gate_probe.provider_switches``, ``endpoint_keys``). Each switch is set to
    "0" and each base URL to the endpoint, as the probe does, so a settings file can't turn one back on.
    """
    from scout.agent_runtimes import gate_probe

    env = {k: "0" for k in {*gate_probe._KNOWN_PROVIDER_SWITCHES, *switches}}
    env.update({k: loopback_endpoint(endpoint) for k in base_urls})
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


class _NoRedirect(urllib.request.HTTPRedirectHandler):
    """A redirect is an error: following one could take the request to another machine."""

    def redirect_request(self, *args: Any, **kwargs: Any) -> None:
        return None


def _get_json(url: str, timeout_s: float) -> object:
    # No proxy, whatever the environment says: the request is for this machine.
    opener = urllib.request.build_opener(urllib.request.ProxyHandler({}), _NoRedirect())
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


def _ask(url: str, timeout_s: float) -> dict[str, Any]:
    try:
        data = _get_json(url, timeout_s)
    except (OSError, ValueError, urllib.error.URLError):
        return {}
    return data if isinstance(data, dict) else {}


def why_not_local(endpoint: str, model: str, *, timeout_s: float = PING_TIMEOUT_S) -> str | None:
    """None when the server at *endpoint* says it runs *model* itself, else why not. Can't tell is a reason.

    Two servers document an answer; any other (a proxy, a gateway) gives none, and is refused.

    - Ollama, ``GET /api/tags``: a model that runs elsewhere has ``remote_model`` and ``remote_host``. One that runs
      here has neither, and has the ``digest`` and ``size`` of the file it was loaded from.
    - llama.cpp's ``llama-server``, ``GET /props``: ``model_path``, the file it loaded. In router mode the model is
      named in the query and must be loaded already (``autoload=false``: a check loads nothing).

    This is the server's own word. What holds a run to a server the owner chose is ``consent.LocalTarget``.
    """
    try:
        base = loopback_endpoint(endpoint)
    except ValueError as e:
        return str(e)
    if names_hosted_model(model):
        return f"{model} is the name of a hosted model: the server would send the run to another machine"
    want = model.strip().lower()
    rows = _ask(f"{base}/api/tags", timeout_s).get("models")
    for row in rows if isinstance(rows, list) else []:
        names = {str(row.get(k)).lower() for k in ("name", "model")} if isinstance(row, dict) else set()
        if not names & {want, f"{want}:latest"}:
            continue
        if row.get("remote_host") or row.get("remote_model"):
            return f"the server at {base} runs {model} on another machine ({str(row.get('remote_host'))[:80]})"
        if row.get("digest") and row.get("size"):
            return None
    path = _ask(f"{base}/props?model={quote(want)}&autoload=false", timeout_s).get("model_path")
    if isinstance(path, str) and path.strip():
        return None
    return (
        f"the server at {base} doesn't say that it runs {model} on this machine, and Scout doesn't guess "
        "(llama-server and Ollama say so once the model is there)"
    )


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
    "names_hosted_model",
    "ping",
    "served_context_tokens",
    "session_env",
    "why_not_local",
]
