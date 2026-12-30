"""What Claude Code's settings files may not say when a run's model is on this machine (``claude-code-local``).

A settings file's ``env`` replaces the variable a session inherited, and its other keys can name a model, a
provider or an endpoint (https://code.claude.com/docs/en/env-vars, https://code.claude.com/docs/en/settings). So the
environment Scout starts the session with doesn't decide where the vault's text goes on its own. Two things do:

- :func:`session_settings`: the session's variables and its model again, for ``--settings``, which comes before
  every settings file but a managed one, and that model as the only one the session may pick.
- :func:`conflict`: a file that names another model, a provider or an endpoint refuses the run, and says which file
  and which key. A managed file comes before ``--settings``, so it may not set any variable the session sets to
  something else. A file that is there and can't be read refuses too: Scout can't tell what it says. The one key
  that may differ is ``model`` outside a managed file: ``/model`` saves the owner's default there, and the run's
  ``--model`` and ``--settings`` come before it.

The reason quotes the key, never the value: a value can be a credential.
"""

from __future__ import annotations

import json
import plistlib
import re
from collections.abc import Iterator, Mapping, Sequence
from pathlib import Path
from typing import Any

from scout.agent_runtimes import gate_probe, local_endpoint
from scout.errors import ConfigError


class SettingsConflict(ConfigError):
    """A Claude Code settings file could send the run to another model, provider or server."""

    refusal_code = "local_settings_conflict"


# Keys that name a model. One that names only the run's own model says nothing new, and passes. ``model`` counts in a
# managed file only.
MODEL_KEYS: tuple[str, ...] = (
    "model",
    "fallbackModel",
    "modelOverrides",
    "advisorModel",
    "availableModels",
    "deniedModels",
    "agent",  # runs the session as a named agent, on that agent's model
)
# Keys that name a provider or an endpoint, or that fetch a credential or a policy for one.
PROVIDER_KEYS: tuple[str, ...] = (
    "allowedProviders",
    "apiKeyHelper",
    "awsAuthRefresh",
    "awsCredentialExport",
    "customHeadersHelper",
    "forceLoginGatewayUrl",
    "gcpAuthRefresh",
    "inferenceIdpOidc",
    "policyHelper",
)
# The aliases Claude Code resolves through ANTHROPIC_DEFAULT_<name>_MODEL, which the session sets to the run's model.
_PINNED_ALIASES = frozenset({"fable", "haiku", "opus", "sonnet"})
# A variable claude reads that names a model, an endpoint, a provider or a credential for one. Other tools' variables
# (GH_HOST, DATABASE_URL, AWS_SESSION_TOKEN) are none of claude's business and pass.
_CLAUDE_PREFIXES = ("CLAUDE_", "AWS_", "CLOUD_ML_", "VERTEX_")
_NAMES_TARGET_RE = re.compile(
    r"MODEL|URL|ENDPOINT|HOST|GATEWAY|PROVIDER|BEARER|EXTRA_BODY|OAUTH|API_KEY|_AUTH$|ADVISOR", re.IGNORECASE
)
# ... and claude's own switches that such a word is only part of: they turn something off, or are the IDE's.
_HARMLESS_PREFIXES = ("CLAUDE_CODE_DISABLE_", "CLAUDE_CODE_IDE_")
PLUGIN_MANIFEST = ".claude-plugin/plugin.json"
_OFF = frozenset({"", "0", "false", "no", "off"})
# ANTHROPIC_* variables that change neither the endpoint, a credential, a header nor the model: how much is logged, and
# how a model is described in the /model picker. Any other one refuses, one Scout doesn't know included.
_HARMLESS_ANTHROPIC = frozenset(
    {
        "ANTHROPIC_LOG",
        *(
            f"ANTHROPIC_{what}_{part}"
            for what in ("CUSTOM_MODEL_OPTION", *(f"DEFAULT_{alias.upper()}_MODEL" for alias in _PINNED_ALIASES))
            for part in ("DESCRIPTION", "NAME", "SUPPORTED_CAPABILITIES")
        ),
    }
)
# What a session sets that doesn't decide where a request goes: a managed file may differ.
_NOT_ROUTING = frozenset({"DISABLE_AUTOUPDATER", "ENABLE_TOOL_SEARCH"})


def _git_root(vault: Path) -> Iterator[Path]:
    """The root of the git repo *vault* is in, and the main checkout's when that is a worktree. Claude Code reads
    ``.claude/settings.local.json`` there."""
    for folder in (vault, *vault.parents):
        dotgit = folder / ".git"
        if dotgit.is_dir():
            yield folder
            return
        if dotgit.is_file():
            yield folder
            try:
                text = dotgit.read_text(encoding="utf-8")
            except (OSError, UnicodeDecodeError):
                return
            gitdir = folder / text.partition("gitdir:")[2].strip()
            if gitdir.parent.name == "worktrees":  # <main>/.git/worktrees/<name>
                yield gitdir.parents[2]
            return


def _hook_files(root: Path) -> list[Path]:
    """The hook files a plugin's manifest points to: ``hooks`` is a path, hooks written out, or a list of either."""
    try:
        hooks = json.loads((root / PLUGIN_MANIFEST).read_text(encoding="utf-8")).get("hooks")
    except (OSError, ValueError, AttributeError):
        return []  # no manifest, or one that conflict() refuses because it can't be read
    return [root / h for h in (hooks if isinstance(hooks, list) else [hooks]) if isinstance(h, str)]


def _plugin_files(config: Path) -> list[Path]:
    """Each installed plugin's own hooks and settings (it can name an ``agent``), which load beside the user's. The
    hooks are in ``hooks/hooks.json``, in the manifest, and in the files the manifest points to."""
    try:
        plugins = json.loads((config / "plugins" / "installed_plugins.json").read_text(encoding="utf-8"))["plugins"]
        entries = [e for v in plugins.values() for e in (v if isinstance(v, list) else [v])]
        roots = dict.fromkeys(Path(str(e["installPath"])) for e in entries)
    except (OSError, ValueError, KeyError, TypeError, AttributeError):
        return []  # no plugin Claude Code could load from it either
    fixed = ("hooks/hooks.json", "settings.json", PLUGIN_MANIFEST)
    return [path for root in roots for path in (*(root / rel for rel in fixed), *_hook_files(root))]


def settings_files(vault: Path, env: Mapping[str, str] | None = None) -> list[tuple[Path, bool]]:
    """Each settings file a session on *vault* may load, a plugin's among them, and whether it is a managed one. They
    need not exist."""
    config = gate_probe.claude_config_dir(env)
    managed = [*gate_probe.managed_files(), config / "remote-settings.json"]  # the last: the server-managed ones, kept
    folders = dict.fromkeys([config, *(d / ".claude" for d in (vault, vault.resolve(), *_git_root(vault.resolve())))])
    own = [folder / name for folder in folders for name in gate_probe._SETTINGS_FILES]
    return [(p, True) for p in managed] + [(p, False) for p in (*own, *_plugin_files(config))]


def _load(path: Path) -> Mapping[str, Any] | None:
    """The file as a mapping; None when it isn't there. ValueError or OSError when it can't be read as one."""
    try:
        raw = path.read_bytes()
    except (FileNotFoundError, NotADirectoryError):
        return None
    if not raw.strip():
        return {}
    data = plistlib.loads(raw) if path.suffix == ".plist" else json.loads(raw.decode("utf-8"))
    if not isinstance(data, Mapping):
        raise ValueError("not a mapping")
    return data


def _models(value: object) -> Iterator[str]:
    for item in value if isinstance(value, Sequence) and not isinstance(value, str) else [value]:
        yield item.strip().lower() if isinstance(item, str) else ""


def _names_only(value: object, model: str) -> bool:
    return all(name == model for name in _models(value))


def _hook_model(hooks: object, model: str) -> bool:
    """Whether a hook in a ``hooks`` block asks a model of its own (a ``prompt`` or ``agent`` hook's ``model``)."""
    if isinstance(hooks, Mapping):
        named = hooks.get("model")
        if named and not all(name == model or name in _PINNED_ALIASES for name in _models(named)):
            return True
        return any(_hook_model(v, model) for v in hooks.values())
    return isinstance(hooks, list) and any(_hook_model(v, model) for v in hooks)


def _env_key(block: Mapping[Any, Any], ours: Mapping[str, str], *, managed: bool) -> str | None:
    """The first variable in an ``env`` block that could move the session, or None."""
    for raw, value in block.items():
        key, text = str(raw), "" if value is None else str(value).strip()
        if key.startswith("CLAUDE_CODE_USE_"):
            if key not in gate_probe._NOT_PROVIDER_SWITCHES and text.lower() not in _OFF:
                return key
            continue
        if key in ours and key not in _NOT_ROUTING:
            # --settings replaces a value set here, unless the file is managed. One that names a target says so anyway.
            if text == ours[key] or (not text and not managed):
                continue
            if managed:
                return key
        if text and (
            (key.startswith("ANTHROPIC_") and key not in _HARMLESS_ANTHROPIC)
            or (
                key.startswith(_CLAUDE_PREFIXES)
                and not key.startswith(_HARMLESS_PREFIXES)
                and _NAMES_TARGET_RE.search(key)
            )
        ):
            return key
    return None


def _conflicting_key(data: Mapping[str, Any], model: str, ours: Mapping[str, str], *, managed: bool) -> str | None:
    if managed and data.get("availableModels") == []:
        return "availableModels"  # it allows no model by name, the run's own included
    for key in MODEL_KEYS:
        if key == "model" and not managed:
            continue
        if data.get(key) and not (key != "agent" and _names_only(data[key], model)):
            return key
    for key in PROVIDER_KEYS:
        if data.get(key):
            return key
    if _hook_model(data.get("hooks"), model):
        return "hooks (a hook's model)"
    block = data.get("env")
    if isinstance(block, Mapping) and (named := _env_key(block, ours, managed=managed)):
        return f"env.{named}"
    return None


def conflict(vault: Path, endpoint: str, model: str, *, env: Mapping[str, str] | None = None) -> str | None:
    """Why a settings file could take a run of *model* at *endpoint* somewhere else, or None.

    *env* is the environment the settings folder is looked up in (``CLAUDE_CONFIG_DIR``, ``HOME``).
    """
    ours = local_endpoint.session_env(endpoint, model)
    for path, managed in settings_files(vault, env):
        try:
            data = _load(path)
        except Exception as e:  # noqa: BLE001 - whatever a parser raises: Scout can't tell what the file says
            return (
                f"{path} can't be read ({type(e).__name__}), so Scout can't tell whether it names another model or "
                "server; fix or remove it"
            )
        if data is None:
            continue
        if (key := _conflicting_key(data, model, ours, managed=managed)) is not None:
            return (
                f"{path} sets {key}, which could send this run to another model, provider or server than the one you "
                "consented to; take it out to use a model on this machine"
            )
    return None


def session_settings(model: str, env: Mapping[str, str]) -> str:
    """The value for ``--settings``: the session's variables and its model, as JSON.

    ``availableModels`` holds what the environment can't: a model that a skill, a command or a ``/model`` names. By
    Claude Code's docs (https://code.claude.com/docs/en/model-config#restrict-model-selection) such a choice is
    ignored and the session's model is used, and ``enforceAvailableModels`` says the same for the word ``default``.
    """
    held = {"availableModels": [model], "enforceAvailableModels": True, "fallbackModel": [model], "model": model}
    return json.dumps({**held, "env": dict(sorted(env.items()))})


__all__ = ["MODEL_KEYS", "PROVIDER_KEYS", "SettingsConflict", "conflict", "session_settings", "settings_files"]
