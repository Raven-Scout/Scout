"""The owner's grant that lets a delegate read as them (``privacy.delegates.<id>.profile: owner``, #550).

``profile: owner`` in ``scout-config.yaml`` is only half of it. A scheduled run can write that file, and a
commit through git-safe-commit makes its edit the committed config too, so the config alone must never let a
delegate see private and kept-home notes. The other half is a grant in the owner store
(``~/.local/state/scout/scout-change-ledger-owner/delegate-owner-trust.json``, :func:`scout.changes.store.owner_dir`:
a protected engine root no run can write), written only by ``scoutctl delegate trust <id>`` from an owner session
(:func:`scout.changes.store.is_owner_caller`) and removed by ``scoutctl delegate untrust <id>``.

:func:`scout.kb.privacy.load_policy` reads the grant on every call, so a revoke takes effect on the next request.
A grant is kept per vault (:func:`scout.changes.store.vault_key`). A record that can't be read grants nothing.
"""

from __future__ import annotations

import json
from collections.abc import Mapping
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

SCHEMA = 1
TRUST_NAME = "delegate-owner-trust.json"


def _path() -> Path:
    from scout.changes.store import owner_dir

    return owner_dir({}) / TRUST_NAME


def _vault_key(vault: Path) -> str:
    from scout.changes.store import vault_key

    return vault_key(vault)


def _read() -> dict[str, Any]:
    try:
        data = json.loads(_path().read_text(encoding="utf-8"))
    except (OSError, ValueError, RecursionError):
        return {}
    if not isinstance(data, dict) or data.get("schema") != SCHEMA or not isinstance(data.get("vaults"), dict):
        return {}
    return data


def trusted_ids(vault: Path) -> frozenset[str]:
    """The delegate ids the owner trusts to read as them in ``vault``. Empty when there is no readable grant."""
    grants = _read().get("vaults", {}).get(_vault_key(vault))
    if not isinstance(grants, dict):
        return frozenset()
    return frozenset(k for k, v in grants.items() if isinstance(k, str) and isinstance(v, dict))


def _write(data: dict[str, Any]) -> None:
    from scout.changes.store import atomic_write_json

    if not atomic_write_json(_path(), data):
        raise OSError(f"can't write {_path()}")


def _owner_only(vault: Path, env: Mapping[str, str]) -> None:
    from scout.changes.store import is_owner_caller

    if not is_owner_caller(env, vault):
        raise PermissionError(
            "trusting a delegate to read as you is the owner's decision; a scheduled run may not make it"
        )


def grant(vault: Path, delegate: str, env: Mapping[str, str]) -> bool:
    """Trust ``delegate`` to read as the owner in ``vault``; whether it wasn't trusted before.

    ``PermissionError`` for anyone but the owner, ``OSError`` when the store can't be written."""
    _owner_only(vault, env)
    data = _read() or {"schema": SCHEMA, "vaults": {}}
    grants = data["vaults"].setdefault(_vault_key(vault), {})
    if not isinstance(grants, dict):
        grants = data["vaults"][_vault_key(vault)] = {}
    new = delegate not in grants
    grants[delegate] = {"granted_at": datetime.now(UTC).isoformat(timespec="seconds"), "vault": str(vault)}
    _write(data)
    return new


def revoke(vault: Path, delegate: str, env: Mapping[str, str]) -> bool:
    """Withdraw the grant; whether there was one. ``PermissionError`` for anyone but the owner."""
    _owner_only(vault, env)
    data = _read()
    grants = data.get("vaults", {}).get(_vault_key(vault))
    if not isinstance(grants, dict) or delegate not in grants:
        return False
    del grants[delegate]
    if not grants:
        del data["vaults"][_vault_key(vault)]
    _write(data)
    return True
