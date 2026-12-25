"""A per-run-home runtime's sign-in, as last checked, in the owner store (#904 review).

Telling whether a run home is signed in means cloning the template and starting the CLI (``auth_status``: agy's
``models``, up to 10 s). Run health is read often and must start nothing, and the runners' check runs before every
run. So the doctor and ``agent-runtime install --check`` check for real (:func:`status` with ``refresh``) and
record the answer here; health and the check read only the record (:func:`cached`). The doctor (every 10 minutes
from the app) asks again only once the record is stale: the template changed since (its folders' mtimes,
:func:`stamp`), or a signed-in answer is older than :data:`TTL_S`. A signed-out answer holds until the template
changes, since signing in changes it: so the runners' check keeps refusing without the app (#904 re-review, N1).
``install`` records the signed-out answer its first start already gave.

The record is the owner's: a run can't write it (``hook_paths.AGENT_AUTH_NAME`` is protected in both layers, and
:func:`record` refuses a caller that isn't the owner, as ``lab.vouch`` does), so a run can neither refuse the next
runs nor hide a signed-out template. A "can't tell" answer isn't recorded.
"""

from __future__ import annotations

import hashlib
import json
import os
import time
from pathlib import Path
from typing import Any

from scout import safe_write
from scout.agent_runtimes import run_home
from scout.agent_runtimes.base import AgentRuntime, RuntimeAuth
from scout.kb import hook_paths

TTL_S = 3600.0
SCHEMA = 1
# How deep into the template the stamp looks: agy's sign-in and config live two folders down (.gemini/config,
# .gemini/antigravity-cli).
STAMP_DEPTH = 3
RUN_HOME_AUTH_MODE = "per-run home"


def store_path() -> Path:
    """``~/.local/state/scout/<AGENT_AUTH_NAME>`` under the account's home, never ``$HOME`` (a run sets its own)."""
    return hook_paths.account_home() / ".local" / "state" / "scout" / hook_paths.AGENT_AUTH_NAME


def no_template(runtime_id: str) -> RuntimeAuth:
    """A runtime with no template: no run can sign in. Told by a file check, without starting anything."""
    return RuntimeAuth(
        signed_in=False,
        mode=RUN_HOME_AUTH_MODE,
        detail=f"no run template yet (scoutctl agent-runtime install {runtime_id})",
    )


def _has_template(runtime_id: str, base: Path | None) -> bool:
    try:
        template = run_home.template_dir(runtime_id, base)
    except run_home.RunHomeError:
        return False
    return not template.is_symlink() and template.is_dir()


def stamp(runtime_id: str, base: Path | None = None) -> str | None:
    """A digest of the template's folders and their mtimes, :data:`STAMP_DEPTH` deep, links not followed: it changes
    when something is made or removed in one (a sign-in, a re-install). ``None`` with no template."""
    if not _has_template(runtime_id, base):
        return None
    template = run_home.template_dir(runtime_id, base)
    seen: list[str] = []

    def walk(folder: Path, depth: int) -> None:
        try:
            st = os.lstat(folder)
            seen.append(f"{folder.relative_to(template).as_posix()}\0{st.st_mtime_ns}")
            if depth >= STAMP_DEPTH:
                return
            with os.scandir(folder) as entries:
                subs = sorted(e.name for e in entries if e.is_dir(follow_symlinks=False))
        except OSError:
            return
        for name in subs:
            walk(folder / name, depth + 1)

    walk(template, 0)
    return hashlib.sha256("\n".join(seen).encode()).hexdigest()


def _load() -> dict[str, Any]:
    try:
        data = json.loads(store_path().read_text(encoding="utf-8"))
    except (OSError, UnicodeDecodeError, ValueError):
        return {}
    if not isinstance(data, dict) or data.get("schema") != SCHEMA or not isinstance(data.get("runtimes"), dict):
        return {}
    return data


def cached(runtime_id: str, *, now: float | None = None, base: Path | None = None) -> RuntimeAuth | None:
    """The recorded answer for ``runtime_id`` while it is fresh (same :func:`stamp`, and for a signed-in answer
    younger than :data:`TTL_S`); :func:`no_template` when there is no template; else ``None``. Starts nothing."""
    current = stamp(runtime_id, base)
    if current is None:
        return no_template(runtime_id)
    row = _load().get("runtimes", {}).get(runtime_id)
    if not isinstance(row, dict) or row.get("stamp") != current:
        return None
    signed_in, mode, detail = row.get("signed_in"), row.get("mode"), row.get("detail")
    if not isinstance(signed_in, bool) or not isinstance(mode, str) or not isinstance(detail, str):
        return None
    checked = row.get("checked_at")
    now = time.time() if now is None else now
    if signed_in and (not isinstance(checked, int | float) or not 0 <= now - checked < TTL_S):
        return None
    return RuntimeAuth(signed_in=signed_in, mode=mode, detail=detail)


def _not_the_owner() -> str | None:
    """Why this process isn't shown to be the owner's (``broker.scheduled_caller``, as ``lab.vouch`` and the engine
    broker's commands ask), or None."""
    from scout import paths
    from scout.sandbox import broker

    try:
        return broker.scheduled_caller(broker.owner_env(os.environ), paths.data_dir())
    except Exception as e:  # noqa: BLE001 - can't tell is not the owner
        return f"the owner check failed ({type(e).__name__})"


def record(runtime_id: str, auth: RuntimeAuth, *, now: float | None = None, base: Path | None = None) -> bool:
    """Record ``auth`` for the template as it is now; ``False`` when it isn't (a "can't tell" answer, no template, a
    caller that isn't the owner, or the store unwritable: a run's sandbox, an account with no home)."""
    current = stamp(runtime_id, base)
    if auth.signed_in is None or current is None or _not_the_owner() is not None:
        return False
    data = _load() or {"schema": SCHEMA, "runtimes": {}}
    data["runtimes"][runtime_id] = {
        "stamp": current,
        "checked_at": time.time() if now is None else now,
        "signed_in": auth.signed_in,
        "mode": auth.mode,
        "detail": auth.detail,
    }
    text = json.dumps(data, indent=2, sort_keys=True) + "\n"
    try:
        # Each folder from the account's home down is opened with no link followed, and a missing one made 0700.
        with safe_write.nofollow_dir(hook_paths.account_home(), (".local", "state", "scout"), create=True) as fd:
            if fd is None:  # pragma: no cover - create=True makes it or raises
                return False
            safe_write.atomic_write_bytes_at(fd, hook_paths.AGENT_AUTH_NAME, text.encode(), mode=0o600)
    except OSError:
        return False
    return True


def status(adapter: AgentRuntime, binary: Path, *, refresh: bool = False, base: Path | None = None) -> RuntimeAuth:
    """``adapter``'s sign-in. For a per-run-home runtime: the record while it is fresh, unless ``refresh``; else
    ``auth_status`` (which starts the CLI), recorded. Any other runtime's ``auth_status`` as it is."""
    if not run_home.uses_run_home(adapter.id):
        return adapter.auth_status(binary)
    if not refresh and (known := cached(adapter.id, base=base)) is not None:
        return known
    auth = adapter.auth_status(binary)
    record(adapter.id, auth, base=base)
    return auth


__all__ = ["RUN_HOME_AUTH_MODE", "SCHEMA", "TTL_S", "cached", "no_template", "record", "stamp", "status", "store_path"]
