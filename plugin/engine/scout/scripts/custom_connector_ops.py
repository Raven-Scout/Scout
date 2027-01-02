"""add / remove / validate / list for custom connectors — the logic behind `scoutctl connectors custom`.

Kept out of cli.py so the contract the desktop app and the wizards call (one JSON
object + stable exit codes) is unit-testable without Typer. See
docs/superpowers/specs/2026-10-02-custom-connectors-design.md §3.
"""

from __future__ import annotations

import base64
import dataclasses
import datetime
import os
from collections.abc import Callable, Mapping
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import yaml

from scout import custom_connectors as cc
from scout.kb.reader import is_scheduled
from scout.scripts.bootstrap import (
    BootstrapConfig,
    CustomApplyResult,
    _template_vars,
    apply_custom_change,
    config_from_vault,
    write_connector_config,
)
from scout.scripts.bootstrap_lock import LockBusyError, acquire_lock_with_wait, release_lock
from scout.scripts.connector_detect import run_bash_probe
from scout.scripts.custom_assembly import render_custom_sections

_EXIT_CODES = {
    "applied": 0,
    "unchanged": 0,
    "valid": 0,
    "dry-run": 0,
    "error": 1,
    "invalid": 2,
    "probe-failed": 2,
    "deferred": 3,
    "conflict": 3,
    "busy": 4,
}

ProbeRunner = Callable[[str], int]  # command -> exit code


def _message(result: CustomApplyResult) -> str:
    if result.status == "applied":
        return "Live: the next scheduled run reads it."
    if result.status == "unchanged":
        return "Already up to date."
    if result.status == "conflict":
        files = ", ".join(result.sidecars)
        return (
            f"Saved, but {files} needs your review: merge it into the live file, then run "
            f"`scoutctl bootstrap resolve {result.sidecars[0].removesuffix('.proposed-merge')}`."
        )
    if result.waiting:
        files = ", ".join(result.waiting)
        return (
            f"Saved. {files} has a pending review (a .proposed-merge sidecar or unresolved conflict markers); "
            "this change lands after you resolve it and run /scout-update."
        )
    # `before` no longer re-assembles to a snapshot: the plugin changed, or
    # connectors.custom.yaml was hand-edited, since the last install/upgrade.
    files = ", ".join(result.drifted)
    verb = "were" if len(result.drifted) > 1 else "was"
    return (
        f"Saved. {files} {verb} last assembled from a different plugin version or connector file, "
        "so this takes effect at the next `scoutctl bootstrap upgrade` (or /scout-update)."
    )


@dataclass
class Outcome:
    status: str
    key: str = ""
    issues: list[cc.Issue] = field(default_factory=list)
    message: str = ""
    updated: list[str] = field(default_factory=list)
    sidecars: list[str] = field(default_factory=list)
    waiting: list[str] = field(default_factory=list)
    sections: list[dict[str, str]] = field(default_factory=list)

    @property
    def exit_code(self) -> int:
        return _EXIT_CODES[self.status]

    def to_json(self) -> dict[str, Any]:
        return {
            "status": self.status,
            "key": self.key,
            "message": self.message,
            "issues": [{"path": i.path, "message": i.message} for i in self.issues],
            "updated": self.updated,
            "sidecars": self.sidecars,
            "waiting": self.waiting,
            "sections": self.sections,
        }


def _split(raw_def: Any) -> tuple[str, dict[str, Any], list[cc.Issue]]:
    if not isinstance(raw_def, dict):
        return "", {}, [cc.Issue("definition", "must be a mapping with a `key` field")]
    body = dict(raw_def)
    key = body.pop("key", None)
    if not isinstance(key, str) or not key:
        return "", body, [cc.Issue("key", "required: the connector key, e.g. outlook")]
    return key, body, []


def _unexpected(e: Exception) -> str:
    return f"unexpected error: {type(e).__name__}: {e}"


def _key_of(raw_def: Any) -> str:
    key = raw_def.get("key") if isinstance(raw_def, dict) else None
    return key if isinstance(key, str) else ""


# Each public entry point below ends in a catch-all: the contract (spec §3) is one
# JSON object and exit 1 for any failure that isn't invalid/deferred/conflict, so
# an unexpected exception must never escape as a traceback (exit 70). The lock is
# released by _under_lock's `finally` before the exception reaches the catch-all.


def _input_issues(key: str, connector: cc.CustomConnector | None, inputs: dict[str, str]) -> list[cc.Issue]:
    """Issues for ``--input`` values: names the connector doesn't declare (when it parsed),
    then each value's own problems (multi-line, heading, credential), which need no connector."""
    issues = []
    if connector is not None:
        needs_path = f"connectors.{key}.needs_user_input"
        for name in sorted(set(inputs) - set(connector.needs_user_input)):
            issues.append(cc.Issue(needs_path, f"{name!r} is not an input this connector declares"))
    return issues + cc.input_issues(key, inputs)


def validate(raw_def: Any, *, plugin_root: Path, inputs: dict[str, str] | None = None) -> Outcome:
    try:
        key, body, issues = _split(raw_def)
        if not issues:
            connector, issues = cc.parse_connector(
                key, body, reserved=cc.reserved_keys(plugin_root), presets=cc.load_presets(plugin_root)
            )
            issues += _input_issues(key, connector, inputs or {})
        return Outcome("invalid" if issues else "valid", key, issues)
    except Exception as e:  # noqa: BLE001 — see the contract note above
        return Outcome("error", _key_of(raw_def), message=_unexpected(e))


def _no_vault(vault: Path) -> Outcome | None:
    if (vault / "scout-config.yaml").exists():
        return None
    return Outcome("error", message=f"no Scout vault at {vault} — install Scout first (the Scout app, or install.sh)")


_CONFIG_READ_ERRORS = (yaml.YAMLError, UnicodeDecodeError, OSError, TypeError, ValueError)


def _try_config_from_vault(
    vault: Path, *, plugin_root: Path, plugin_version: str
) -> tuple[BootstrapConfig | None, str | None]:
    """``config_from_vault``, returning ``(None, message)`` instead of raising.

    Shared by ``_read_config`` (add/remove: a read failure is a hard "error"
    Outcome) and ``list_custom`` (a read failure degrades to an empty enabled
    set plus an issue — the listing still shows what connectors.custom.yaml
    holds). Covers a missing/unreadable file, unparseable YAML, and YAML that
    parses but isn't shaped as a mapping (config_from_vault's ValueError).
    """
    try:
        return config_from_vault(vault, plugin_root=plugin_root, plugin_version=plugin_version), None
    except _CONFIG_READ_ERRORS as e:
        return None, f"scout-config.yaml could not be read: {e}"


def _read_config(vault: Path, key: str, *, plugin_root: Path, plugin_version: str) -> BootstrapConfig | Outcome:
    """``config_from_vault``, with a malformed scout-config.yaml surfaced as an Outcome."""
    cfg, error = _try_config_from_vault(vault, plugin_root=plugin_root, plugin_version=plugin_version)
    if error is not None:
        return Outcome("error", key, message=error)
    assert cfg is not None
    return cfg


def _unusable(current: cc.CustomLoad, key: str) -> Outcome | None:
    """A refusal when connectors.custom.yaml was rejected whole: ``raw`` is then empty, not what the
    file holds, and writing it back would delete every other entry and lift its ``restrict_tools``."""
    if not current.file_unusable:
        return None
    problem = current.issues[0]
    return Outcome("error", key, message=f"{problem.path} {problem.message}; fix it by hand first")


def _under_lock(vault: Path, key: str, change: Callable[[], Outcome], *, wait: bool = True) -> Outcome:
    """Run ``change`` holding the session lock.

    ``change`` must do every read of vault state (scout-config.yaml,
    connectors.custom.yaml, the snapshot) itself: a read made before the lock
    is stale by the time a concurrent add/remove has committed, and writing
    whole-file replacements from it would erase that other change.

    ``wait=False`` tries to acquire the lock exactly once (``timeout_s=0``)
    instead of polling for the default window; either way a held lock comes
    back as a ``busy`` Outcome, never ``error``.
    """
    lock = vault / ".scout-logs" / ".scout-session.lock"
    lock.parent.mkdir(parents=True, exist_ok=True)
    try:
        if wait:
            acquire_lock_with_wait(lock)
        else:
            acquire_lock_with_wait(lock, timeout_s=0)
    except LockBusyError:
        return Outcome("busy", key, message="A Scout session is running; try again when it finishes.")
    try:
        return change()
    finally:
        release_lock(lock)


def _commit(
    key: str,
    before: BootstrapConfig,
    after: BootstrapConfig,
    custom_before: dict[str, cc.CustomConnector],
    custom_after: dict[str, cc.CustomConnector],
    raw_after: dict[str, Any],
) -> Outcome:
    """Apply first, then write config, then the definition. The caller holds the lock."""
    vault = after.vault
    result = apply_custom_change(before, after, custom_before=custom_before, custom_after=custom_after)
    # connectors.custom.yaml goes last: if the config write fails, the definition
    # file still says what it said before, so re-running the same add/remove finds
    # the entry where it expects it and converges. The other order could leave a
    # removed entry gone from the file while it stays enabled with its inputs in
    # scout-config.yaml — and a retried `remove` then answers "no such connector".
    write_connector_config(vault, enabled=after.enabled_connectors, inputs=after.connector_inputs)
    cc.write(vault, raw_after)
    return Outcome(
        result.status,
        key,
        message=_message(result),
        updated=result.updated,
        sidecars=result.sidecars,
        waiting=result.waiting,
    )


def _inputs_after(
    before: BootstrapConfig, connector: cc.CustomConnector, inputs: dict[str, str]
) -> tuple[dict[str, str], list[cc.Issue]]:
    """The connector inputs with ``inputs`` namespaced in, plus an issue per declared input still
    empty, or still holding a stored value assembly would skip the connector for (#344)."""
    key = connector.key
    new_inputs = dict(before.connector_inputs)
    for name, value in inputs.items():
        new_inputs[f"{key}__{name}"] = value
    needs_path = f"connectors.{key}.needs_user_input"
    issues = [
        cc.Issue(needs_path, f"no value for {name!r}; pass --input {name}=<value>")
        for name in connector.needs_user_input
        if not new_inputs.get(f"{key}__{name}")
    ]
    return new_inputs, issues + cc.stored_input_issues({key: connector}, new_inputs)


def add(
    vault: Path,
    raw_def: Any,
    *,
    plugin_root: Path,
    plugin_version: str,
    inputs: dict[str, str],
    dry_run: bool = False,
    unverified: bool = False,
    probe_runner: ProbeRunner = run_bash_probe,
    wait: bool = True,
) -> Outcome:
    try:
        return _add(
            vault,
            raw_def,
            plugin_root=plugin_root,
            plugin_version=plugin_version,
            inputs=inputs,
            dry_run=dry_run,
            unverified=unverified,
            probe_runner=probe_runner,
            wait=wait,
        )
    except Exception as e:  # noqa: BLE001 — see the contract note above validate()
        return Outcome("error", _key_of(raw_def), message=_unexpected(e))


def _add(
    vault: Path,
    raw_def: Any,
    *,
    plugin_root: Path,
    plugin_version: str,
    inputs: dict[str, str],
    dry_run: bool,
    unverified: bool,
    probe_runner: ProbeRunner,
    wait: bool = True,
) -> Outcome:
    if (missing := _no_vault(vault)) is not None:
        return missing
    # Outside the lock: everything that depends only on the definition and the flags.
    key, body, issues = _split(raw_def)
    if issues:
        return Outcome("invalid", key, issues)
    connector, issues = cc.parse_connector(
        key, body, reserved=cc.reserved_keys(plugin_root), presets=cc.load_presets(plugin_root)
    )
    issues += _input_issues(key, connector, inputs)
    if issues or connector is None:
        return Outcome("invalid", key, issues)

    if dry_run:  # reads only, writes nothing, never takes the lock
        before = _read_config(vault, key, plugin_root=plugin_root, plugin_version=plugin_version)
        if isinstance(before, Outcome):
            return before
        if (refused := _unusable(cc.load(vault, plugin_root=plugin_root), key)) is not None:
            return refused
        new_inputs, issues = _inputs_after(before, connector, inputs)
        if issues:
            return Outcome("invalid", key, issues)
        dry_run_vars = _template_vars(
            dataclasses.replace(
                before, enabled_connectors=before.enabled_connectors | {key}, connector_inputs=new_inputs
            )
        )
        sections = [
            {"target": f"{kind}.md", "activity": s.activity, "body": s.rendered_body}
            for kind in ("SKILL", "RESEARCH")
            for s in render_custom_sections(plugin_root, kind, {key: connector}, {key}, dry_run_vars, new_inputs)
        ]
        return Outcome("dry-run", key, sections=sections)

    if connector.probe.kind == "bash" and not unverified:
        rc = probe_runner(connector.probe.value)
        if rc != 0:
            message = f"`{connector.probe.value}` exited {rc}"
            return Outcome("probe-failed", key, [cc.Issue(f"connectors.{key}.probe", message)])

    def change() -> Outcome:
        assert connector is not None
        before = _read_config(vault, key, plugin_root=plugin_root, plugin_version=plugin_version)
        if isinstance(before, Outcome):
            return before
        current = cc.load(vault, plugin_root=plugin_root)
        if (refused := _unusable(current, key)) is not None:
            return refused
        new_inputs, missing_inputs = _inputs_after(before, connector, inputs)
        if missing_inputs:  # needs the stored values, so it is checked under the lock
            return Outcome("invalid", key, missing_inputs)
        after = dataclasses.replace(
            before, enabled_connectors=before.enabled_connectors | {key}, connector_inputs=new_inputs
        )
        return _commit(
            key,
            before,
            after,
            current.connectors,
            {**current.connectors, key: connector},
            {**current.raw, key: body},
        )

    return _under_lock(vault, key, change, wait=wait)


def enable_builtin(vault: Path, key: str, *, plugin_root: Path, plugin_version: str, wait: bool = False) -> Outcome:
    """Turn on a connector the plugin ships that needs no inputs (``telegram``), as ``add`` does a custom one: its
    sections go into the live brain files when they can, then ``connectors.enabled`` is written."""

    def change() -> Outcome:
        before = _read_config(vault, key, plugin_root=plugin_root, plugin_version=plugin_version)
        if isinstance(before, Outcome):
            return before
        custom = cc.load(vault, plugin_root=plugin_root)
        if (refused := _unusable(custom, key)) is not None:
            return refused
        if key in before.enabled_connectors:
            return Outcome("unchanged", key, message="Already on.")
        after = dataclasses.replace(before, enabled_connectors=before.enabled_connectors | {key})
        result = apply_custom_change(before, after, custom_before=custom.connectors, custom_after=custom.connectors)
        write_connector_config(vault, enabled=after.enabled_connectors, inputs=after.connector_inputs)
        return Outcome(
            result.status,
            key,
            message=_message(result),
            updated=result.updated,
            sidecars=result.sidecars,
            waiting=result.waiting,
        )

    if (missing := _no_vault(vault)) is not None:
        return missing
    try:
        return _under_lock(vault, key, change, wait=wait)
    except Exception as e:  # noqa: BLE001 — see the contract note above validate()
        return Outcome("error", key, message=_unexpected(e))


def allow_shared_notes(
    vault: Path,
    key: str,
    *,
    plugin_root: Path,
    plugin_version: str,
    env: Mapping[str, str] | None = None,
    wait: bool = True,
) -> Outcome:
    """List Agnes's three read-only shared-notes tools on the restricted connector ``key``.

    The allowlist lives in each vault's ``connectors.custom.yaml``, so a plugin
    release can't change it; this is how a reader's vault gets the tools. Only
    those three, only where the owner names the connector, and a scheduled run
    may not call it: a run never widens its own allowlist.
    """
    try:
        return _allow_shared_notes(
            vault,
            key,
            plugin_root=plugin_root,
            plugin_version=plugin_version,
            env=os.environ if env is None else env,
            wait=wait,
        )
    except Exception as e:  # noqa: BLE001 — see the contract note above validate()
        return Outcome("error", key, message=_unexpected(e))


def _allow_shared_notes(
    vault: Path, key: str, *, plugin_root: Path, plugin_version: str, env: Mapping[str, str], wait: bool
) -> Outcome:
    if (missing := _no_vault(vault)) is not None:
        return missing
    base = f"connectors.{key}"
    if is_scheduled(env):
        return Outcome("invalid", key, [cc.Issue(base, "a scheduled run may not widen a connector's allowlist")])

    def change() -> Outcome:
        before = _read_config(vault, key, plugin_root=plugin_root, plugin_version=plugin_version)
        if isinstance(before, Outcome):
            return before
        current = cc.load(vault, plugin_root=plugin_root)
        if (refused := _unusable(current, key)) is not None:
            return refused
        body = current.raw.get(key)
        if not isinstance(body, dict):
            return Outcome("invalid", key, [cc.Issue(base, "no custom connector has this key")])
        server = body.get("server")
        if body.get("restrict_tools") is not True or not isinstance(server, str):
            issue = cc.Issue(f"{base}.restrict_tools", "this connector has no restrict_tools allowlist to add to")
            return Outcome("invalid", key, [issue])
        block = body.get("lookup")
        lookup = dict(block) if isinstance(block, dict) else {}
        listed = list(lookup.get("tools") or [])
        new_tools = [t for t in (f"mcp__{server}__{name}" for name in cc.SHARED_READ_TOOLS) if t not in listed]
        if not new_tools:
            return Outcome("unchanged", key, message="Already allowed.")
        lookup["tools"] = listed + new_tools
        lookup.setdefault("when", cc.SHARED_NOTES_WHEN)
        new_body = {**body, "lookup": lookup}
        connector, issues = cc.parse_connector(
            key, new_body, reserved=cc.reserved_keys(plugin_root), presets=cc.load_presets(plugin_root)
        )
        if issues or connector is None:
            return Outcome("invalid", key, issues)
        return _commit(
            key,
            before,
            before,
            current.connectors,
            {**current.connectors, key: connector},
            {**current.raw, key: new_body},
        )

    return _under_lock(vault, key, change, wait=wait)


def remove(vault: Path, key: str, *, plugin_root: Path, plugin_version: str, wait: bool = True) -> Outcome:
    try:
        return _remove(vault, key, plugin_root=plugin_root, plugin_version=plugin_version, wait=wait)
    except Exception as e:  # noqa: BLE001 — see the contract note above validate()
        return Outcome("error", key, message=_unexpected(e))


def _remove(vault: Path, key: str, *, plugin_root: Path, plugin_version: str, wait: bool = True) -> Outcome:
    if (missing := _no_vault(vault)) is not None:
        return missing
    unknown = Outcome("invalid", key, [cc.Issue(f"connectors.{key}", "no such custom connector")])
    # Cheap early answer without waiting for the lock; re-checked under it below.
    first_look = cc.load(vault, plugin_root=plugin_root)
    if (refused := _unusable(first_look, key)) is not None:
        return refused
    if key not in first_look.raw:
        return unknown

    def change() -> Outcome:
        current = cc.load(vault, plugin_root=plugin_root)
        if (refused := _unusable(current, key)) is not None:
            return refused
        if key not in current.raw:
            return unknown
        before = _read_config(vault, key, plugin_root=plugin_root, plugin_version=plugin_version)
        if isinstance(before, Outcome):
            return before
        after = dataclasses.replace(
            before,
            enabled_connectors=before.enabled_connectors - {key},
            connector_inputs={k: v for k, v in before.connector_inputs.items() if not k.startswith(f"{key}__")},
        )
        return _commit(
            key,
            before,
            after,
            current.connectors,
            {k: c for k, c in current.connectors.items() if k != key},
            {k: v for k, v in current.raw.items() if k != key},
        )

    return _under_lock(vault, key, change, wait=wait)


def _jsonable(value: Any) -> Any:
    """``value`` with everything JSON cannot encode made encodable.

    ``yaml.safe_load`` yields dates, datetimes, sets and bytes for plain YAML
    scalars (``notes: 2026-10-01``); ``list`` echoes definitions as written, so
    it must convert them rather than crash the one-JSON-object contract."""
    if isinstance(value, dict):
        return {k if isinstance(k, str) else str(k): _jsonable(v) for k, v in value.items()}
    if isinstance(value, (list, tuple)):
        return [_jsonable(v) for v in value]
    if isinstance(value, (set, frozenset)):
        try:
            ordered = sorted(value)
        except TypeError:
            ordered = list(value)
        return [_jsonable(v) for v in ordered]
    if isinstance(value, (datetime.date, datetime.datetime)):
        return value.isoformat()
    if isinstance(value, (bytes, bytearray)):
        return base64.b64encode(bytes(value)).decode("ascii")
    if value is None or isinstance(value, (str, int, float, bool)):
        return value
    return str(value)


def list_custom(vault: Path, *, plugin_root: Path) -> dict[str, Any]:
    try:
        return _list_custom(vault, plugin_root=plugin_root)
    except Exception as e:  # noqa: BLE001 — see the contract note above validate()
        return {"connectors": [], "issues": [{"path": "", "message": _unexpected(e)}]}


def _issues_for_key(issues: list[cc.Issue], key: str) -> list[dict[str, str]]:
    """This key's own issues: path equal to ``connectors.<key>`` or nested under it."""
    base = f"connectors.{key}"
    return [{"path": i.path, "message": i.message} for i in issues if i.path == base or i.path.startswith(f"{base}.")]


def _list_custom(vault: Path, *, plugin_root: Path) -> dict[str, Any]:
    current = cc.load(vault, plugin_root=plugin_root)
    issues = list(current.issues)
    enabled: set[str] = set()
    if (vault / "scout-config.yaml").exists():
        cfg, error = _try_config_from_vault(vault, plugin_root=plugin_root, plugin_version="")
        if error is not None:
            issues.append(cc.Issue("scout-config.yaml", error))
        else:
            assert cfg is not None
            enabled = cfg.enabled_connectors
            issues += cc.stored_input_issues(current.connectors, cfg.connector_inputs)
    valid_rows = [
        {
            "key": c.key,
            "display_name": c.display_name,
            "enabled": c.key in enabled,
            "server": c.server,
            "health_key": c.health_key,
            "preset": c.preset,
            "activities": [a for a in cc.ACTIVITIES if a in c.activities],
            "valid": True,
            "definition": _jsonable(current.raw[c.key]),
        }
        for c in current.connectors.values()
    ]
    invalid_rows = [
        {
            "key": key,
            "valid": False,
            "enabled": key in enabled,
            "display_name": raw_def.get("display_name") if isinstance(raw_def, dict) else None,
            "definition": _jsonable(raw_def),
            "issues": _issues_for_key(current.issues, key),
        }
        for key, raw_def in current.raw.items()
        if key not in current.connectors
    ]
    for row in invalid_rows:
        if not isinstance(row["display_name"], str):
            row["display_name"] = None
    rows = sorted([*valid_rows, *invalid_rows], key=lambda r: r["key"])
    return {"connectors": rows, "issues": [{"path": i.path, "message": i.message} for i in issues]}


def presets_json(plugin_root: Path) -> dict[str, Any]:
    return {"presets": cc.load_presets(plugin_root)}
