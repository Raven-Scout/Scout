"""``scoutctl agent-runtime install codex|gemini [--check]``: Scout's hook block in each CLI's own config (plan 2C.4).

The probe (:mod:`scout.agent_runtimes.hook_probe`) proves that a CLI version loads a hook config of the generated
shape. This module puts that config where a real run reads it, and says when what is there has drifted:

- codex: ``~/.codex/hooks.json`` ``hooks.PreToolUse``, Scout's entry (no matcher). ``[features] hooks = false``
  in ``~/.codex/config.toml`` turns every hook off, so that is drift too.
- gemini: ``~/.gemini/settings.json`` ``hooks.BeforeTool``, Scout's group (matcher ``*``). ``hooksConfig.enabled:
  false``, or ``scout`` in ``hooksConfig.disabled``, in that file or the vault's ``.gemini/settings.json``, turns it
  off, so that is drift too.

Install merges only Scout's own entry: it drops every earlier Scout entry, puts the generated one first, and keeps
every other key and hook of the owner's. Running it twice changes nothing the second time. A file it can't read
as JSON is left alone (gemini allows comments in its settings): it says so and prints the block to add by hand.

``check`` refuses a run when the installed block has drifted (``version_unverified``, plan 2C.4), because the probe
proves a config of this shape, not the owner's: a run would otherwise go ungated with no sign.

The hook command calls the managed shim (``~/.local/bin/scoutctl``, which an engine upgrade rewrites) when there is
one, else this engine's own launcher; drift is judged against the same choice.
"""

from __future__ import annotations

import json
import os
import tomllib
from collections.abc import Mapping
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from scout import safe_write
from scout.agent_runtimes.base import GateContext

# The runtimes with a hook config to install. Claude Code's hooks come with the plugin.
MANAGED: tuple[str, ...] = ("codex", "gemini")


@dataclass(frozen=True)
class InstallReport:
    runtime: str
    path: str
    changed: bool  # install: the file was written; --check: it would be
    drift: str | None  # what is wrong with the installed config, None when it is intact

    def to_json(self) -> dict[str, Any]:
        return {"runtime": self.runtime, "path": self.path, "changed": self.changed, "drift": self.drift}


class InstallError(Exception):
    """The config can't be merged safely (unreadable, not an object): nothing was written."""


def _home(env: Mapping[str, str]) -> Path:
    return Path(env.get("HOME") or os.path.expanduser("~"))


def launcher(home: Path) -> Path:
    """The scoutctl the hook command calls: the managed shim when installed, else this engine's launcher."""
    from scout.agent_runtimes.hook_probe import default_scoutctl

    shim = home / ".local" / "bin" / "scoutctl"
    return shim if shim.is_file() else default_scoutctl()


def _translator(runtime: str) -> Any:
    if runtime == "codex":
        from scout.agent_runtimes import codex_gate

        return codex_gate
    if runtime == "gemini":
        from scout.agent_runtimes import gemini_gate

        return gemini_gate
    raise KeyError(f"{runtime} has no hook config to install (only {', '.join(MANAGED)} do)")


def _generated(runtime: str, home: Path) -> tuple[Path, dict[str, Any]]:
    gen = _translator(runtime).gate_config(GateContext(scoutctl=launcher(home), home=home))[0]
    return gen.path, json.loads(gen.content)


def _marker(runtime: str) -> str:
    return f"hook pre-tool --agent-runtime {runtime}"


def _is_scout(runtime: str, group: object) -> bool:
    """A hooks-list entry Scout wrote: one of its commands is Scout's hook entry for this runtime."""
    if not isinstance(group, dict):
        return False
    hooks = group.get("hooks")
    return isinstance(hooks, list) and any(
        isinstance(h, dict) and _marker(runtime) in str(h.get("command", "")) for h in hooks
    )


def _read(path: Path) -> dict[str, Any]:
    try:
        text = path.read_text(encoding="utf-8")
    except FileNotFoundError:
        return {}
    except OSError as e:
        raise InstallError(f"can't read {path}: {e}") from e
    if not text.strip():
        return {}
    try:
        data = json.loads(text)
    except json.JSONDecodeError as e:
        raise InstallError(f"{path} isn't plain JSON ({e.msg}, line {e.lineno}), so it was left alone") from e
    if not isinstance(data, dict):
        raise InstallError(f"{path} isn't a JSON object, so it was left alone")
    return data


def _event(runtime: str) -> str:
    return str(_translator(runtime).EVENT)


def merged(runtime: str, current: dict[str, Any], generated: dict[str, Any]) -> dict[str, Any]:
    """*current* with Scout's entry, and only it, replaced by the generated one, first in its event's list."""
    event = _event(runtime)
    ours = generated["hooks"][event]
    out = dict(current)
    hooks = out.get("hooks")
    if hooks is not None and not isinstance(hooks, dict):
        raise InstallError("its 'hooks' key isn't an object, so it was left alone")
    hooks = dict(hooks or {})
    existing = hooks.get(event)
    if existing is not None and not isinstance(existing, list):
        raise InstallError(f"its 'hooks.{event}' key isn't a list, so it was left alone")
    hooks[event] = [*ours, *(g for g in existing or [] if not _is_scout(runtime, g))]
    out["hooks"] = hooks
    return out


def _switched_off(runtime: str, home: Path, vault: Path | None) -> str | None:
    """A setting that turns Scout's hook off while the block is in place."""
    if runtime == "codex":
        config = home / ".codex" / "config.toml"
        try:
            features = tomllib.loads(config.read_text(encoding="utf-8")).get("features", {})
        except FileNotFoundError:
            return None
        except (OSError, tomllib.TOMLDecodeError) as e:
            return f"can't read {config} to check that hooks are on: {e}"
        if isinstance(features, dict) and features.get("hooks") is False:
            return f"{config} sets [features] hooks = false, which turns Scout's hook off"
        return None
    paths = [home / ".gemini" / "settings.json"]
    if vault is not None:
        paths.append(vault / ".gemini" / "settings.json")
    for path in paths:
        try:
            data = _read(path)
        except InstallError as e:
            return f"can't check that hooks are on: {e}"
        cfg = data.get("hooksConfig")
        if not isinstance(cfg, dict):
            continue
        if cfg.get("enabled") is False:
            return f"{path} sets hooksConfig.enabled to false, which turns Scout's hook off"
        disabled = cfg.get("disabled")
        if isinstance(disabled, list) and "scout" in disabled:
            return f"{path} lists 'scout' in hooksConfig.disabled, which turns Scout's hook off"
    return None


def _drift(runtime: str, current: dict[str, Any], generated: dict[str, Any], path: Path) -> str | None:
    event = _event(runtime)
    hooks = current.get("hooks")
    groups = hooks.get(event) if isinstance(hooks, dict) else None
    ours = [g for g in groups if _is_scout(runtime, g)] if isinstance(groups, list) else []
    if not ours:
        return f"Scout's hook isn't in {path}"
    if ours != generated["hooks"][event]:
        return f"Scout's hook in {path} isn't the one this engine generates (edited, or from another engine)"
    return None


def install(
    runtime: str, *, env: Mapping[str, str] | None = None, vault: Path | None = None, check: bool = False
) -> InstallReport:
    """Merge Scout's hook block into *runtime*'s config, or with *check* only say what is wrong.

    ``KeyError`` for a runtime with nothing to install; :class:`InstallError` when the file can't be merged safely.
    A setting that turns hooks off is reported as drift and never changed: it is the owner's.
    """
    home = _home(os.environ if env is None else env)
    path, generated = _generated(runtime, home)
    current = _read(path)
    drift = _drift(runtime, current, generated, path)
    want = merged(runtime, current, generated)
    changed = want != current
    if not check and changed:
        path.parent.mkdir(parents=True, exist_ok=True)
        safe_write.atomic_write_text(path, json.dumps(want, indent=2) + "\n")
        drift = None
    off = _switched_off(runtime, home, vault)
    return InstallReport(runtime, str(path), changed, drift or off)


def gate_drift(runtime: str, *, env: Mapping[str, str] | None = None, vault: Path | None = None) -> str | None:
    """What is wrong with *runtime*'s installed hook config, or None (also for a runtime with none to install).
    Never writes. Anything that can't be read counts as drift: ``check`` fails closed."""
    if runtime not in MANAGED:
        return None
    try:
        report = install(runtime, env=env, vault=vault, check=True)
    except Exception as e:  # noqa: BLE001 - a config we can't judge is one we can't trust
        return f"can't check Scout's hook config for {runtime}: {e}"
    return report.drift


def fix_command(runtime: str) -> str:
    return f"scoutctl agent-runtime install {runtime}"


def block_text(runtime: str, env: Mapping[str, str] | None = None) -> str:
    """The block to add by hand when the file can't be merged."""
    _, generated = _generated(runtime, _home(os.environ if env is None else env))
    return json.dumps(generated, indent=2)


__all__ = [
    "MANAGED",
    "InstallError",
    "InstallReport",
    "block_text",
    "fix_command",
    "gate_drift",
    "install",
    "launcher",
    "merged",
]
