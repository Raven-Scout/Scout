"""Turn a connector Scout ships with (Slack, Gmail, GitHub, …) on or off in a vault that is already set up.

Setup asks which tools to read once. Someone who connects Slack a week later had to edit ``connectors.enabled`` by
hand and then upgrade; ``scoutctl connectors setup``, ``enable`` and ``disable`` do it through here. The change goes
into the live instruction files the way a custom connector's does (``custom_connector_ops``): under the session
lock, merged with the owner's edits.
"""

from __future__ import annotations

import dataclasses
import os
from collections.abc import Collection, Mapping
from pathlib import Path
from typing import Any

from scout import custom_connectors as cc
from scout.kb.reader import is_scheduled
from scout.scripts.bootstrap import BootstrapConfig, apply_custom_change, config_from_vault, write_connector_config
from scout.scripts.connector_detect import Detection, DetectStatus
from scout.scripts.connector_probes import normalize_connector_keys, resolve_registry
from scout.scripts.custom_connector_ops import (
    Outcome,
    _message,
    _no_vault,
    _read_config,
    _under_lock,
    _unexpected,
    _unusable,
)


def shipped_inputs(plugin_root: Path, vault: Path) -> dict[str, list[str]]:
    """Each connector the probe registry knows, and what it asks the owner for. Custom connectors aren't here."""
    custom = cc.load(vault, plugin_root=plugin_root).raw
    registry = resolve_registry(plugin_root=plugin_root, data_dir=vault)
    return {name: list(p.needs_user_input) for name, p in registry.items() if name not in custom}


def change(
    vault: Path,
    *,
    on: Collection[str] = (),
    off: Collection[str] = (),
    inputs: Mapping[str, str] | None = None,
    plugin_root: Path,
    plugin_version: str,
    env: Mapping[str, str] | None = None,
    wait: bool = True,
) -> Outcome:
    """Turn ``on`` and ``off`` in one change. An input left out keeps its stored value; turning a connector off
    keeps its inputs, so turning it on again asks nothing. Never raises."""
    turn_on, turn_off = normalize_connector_keys(set(on)), normalize_connector_keys(set(off))
    label = ",".join(sorted(turn_on | turn_off))
    try:
        if (missing := _no_vault(vault)) is not None:
            return missing
        if is_scheduled(os.environ if env is None else env):
            message = "a scheduled run may not change what Scout reads"
            return Outcome("invalid", label, [cc.Issue("connectors.enabled", message)])
        known = shipped_inputs(plugin_root, vault)
        issues = [
            cc.Issue(f"connectors.{key}", f"not a connector Scout ships with (known: {', '.join(sorted(known))})")
            for key in sorted((turn_on | turn_off) - set(known))
        ]
        asked = {name for key in turn_on & set(known) for name in known[key]}
        issues += [
            cc.Issue("connectors.inputs", f"{name!r} is not an input of what you are turning on")
            for name in sorted(set(inputs or {}) - asked)
        ]
        given = {name: value.strip() for name, value in (inputs or {}).items()}
        # The values go into the instruction files, so the custom connectors' rules hold: one line, no key in it.
        issues += cc.input_issues("inputs", given)
        if issues:
            return Outcome("invalid", label, issues)

        def apply() -> Outcome:
            before = _read_config(vault, label, plugin_root=plugin_root, plugin_version=plugin_version)
            if isinstance(before, Outcome):
                return before
            custom = cc.load(vault, plugin_root=plugin_root)
            if (refused := _unusable(custom, label)) is not None:
                return refused
            after: BootstrapConfig = dataclasses.replace(
                before,
                enabled_connectors=(before.enabled_connectors | turn_on) - turn_off,
                connector_inputs={**before.connector_inputs, **{k: v for k, v in given.items() if v}},
            )
            result = apply_custom_change(before, after, custom_before=custom.connectors, custom_after=custom.connectors)
            write_connector_config(vault, enabled=after.enabled_connectors, inputs=after.connector_inputs)
            return Outcome(
                result.status,
                label,
                message="Live from the next run on." if result.status == "applied" else _message(result),
                updated=result.updated,
                sidecars=result.sidecars,
                waiting=result.waiting,
            )

        return _under_lock(vault, label, apply, wait=wait)
    except Exception as e:  # noqa: BLE001 - one JSON object and an exit code, never a traceback
        return Outcome("error", label, message=_unexpected(e))


def tools(
    vault: Path, *, detections: Mapping[str, Detection], plugin_root: Path, plugin_version: str
) -> dict[str, Any]:
    """`connectors tools --json`: each connector Scout ships with, whether it is on, and whether it answers now."""
    config = config_from_vault(vault, plugin_root=plugin_root, plugin_version=plugin_version)
    rows = []
    for key, needs in sorted(shipped_inputs(plugin_root, vault).items()):
        found = detections.get(key)
        rows.append(
            {
                "key": key,
                "on": key in config.enabled_connectors,
                "status": (found.status if found else DetectStatus.UNKNOWN).value,
                "inputs": {name: str(config.connector_inputs.get(name) or "") for name in needs},
            }
        )
    return {"schema_version": 1, "tools": rows}
