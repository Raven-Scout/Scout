"""How long a delegate's proposals may wait for the owner before Scout rejects them (bulk review, D4).

``scoutctl delegate inbox <id> --expire-after 30d`` writes it from an owner session, ``--no-expiry`` removes it. It
lives in the owner store, never in ``scout-config.yaml`` (a run can write that), for the same reasons and in the same
shape as :mod:`scout.kb.delegate_trust`. There is no limit until the owner sets one, and a record that can't be read
expires nothing. Expiry only ever rejects.
"""

from __future__ import annotations

import json
from collections.abc import Mapping
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

SCHEMA = 1
NAME = "delegate-inbox-expiry.json"
MAX_DAYS = 365


def _path() -> Path:
    from scout.changes.store import owner_dir

    return owner_dir({}) / NAME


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


def valid_days(days: object) -> bool:
    return isinstance(days, int) and not isinstance(days, bool) and 1 <= days <= MAX_DAYS


def limits(vault: Path) -> dict[str, int]:
    """``{delegate: days}`` for the delegates with a limit in ``vault``; a malformed one is left out."""
    rows = _read().get("vaults", {}).get(_vault_key(vault))
    if not isinstance(rows, dict):
        return {}
    return {k: v["days"] for k, v in rows.items() if isinstance(v, dict) and valid_days(v.get("days"))}


def set_limit(vault: Path, delegate: str, days: int | None, env: Mapping[str, str]) -> None:
    """Set ``delegate``'s limit in ``vault``, or with None remove it.

    ``PermissionError`` for anyone but the owner, ``ValueError`` for days out of range, ``OSError`` when the store
    can't be written."""
    from scout.changes.store import atomic_write_json, is_owner_caller

    if not is_owner_caller(env, vault):
        raise PermissionError("how long proposals may wait is the owner's decision; a scheduled run may not make it")
    if days is not None and not valid_days(days):
        raise ValueError(f"a limit is 1 to {MAX_DAYS} days")
    data = _read() or {"schema": SCHEMA, "vaults": {}}
    key = _vault_key(vault)
    rows = data["vaults"].get(key)
    rows = dict(rows) if isinstance(rows, dict) else {}
    if days is None:
        if rows.pop(delegate, None) is None:
            return
    else:
        rows[delegate] = {"days": days, "set_at": datetime.now(UTC).isoformat(timespec="seconds")}
    data["vaults"][key] = rows
    if not atomic_write_json(_path(), data):
        raise OSError(f"can't write {_path()}")
