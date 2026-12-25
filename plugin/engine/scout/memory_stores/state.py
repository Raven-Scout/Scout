"""Each binding and its ledger: ``.scout-state/memory-stores/<name>.json``.

The ledger is what Scout put in a store: one row per record, with the place, the digest and the version. It is how a
later sync knows what to delete, and what somebody else changed. Its path decides what gets written and removed
outside the vault, so, like the delegate links beside it, the file is signed with this computer's key
(:func:`scout.delegate_mirror._sign`) and one that doesn't verify is refused. Mirrors and Agnes never carry
``.scout-state``.
"""

from __future__ import annotations

import contextlib
import dataclasses
import fcntl
import json
import re
from collections.abc import Iterator, Mapping
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from scout import delegate_mirror as dm
from scout import safe_write
from scout.memory_stores.store import Binding
from scout.repo_sync import RepoSyncError, git

SCHEMA_VERSION = 1
STATE_DIR = ".scout-state/memory-stores"
LOCK_REL = f"{STATE_DIR}/.lock"
SIGN_KIND = "memory-store"
_NAME = re.compile(r"[a-z0-9][a-z0-9-]{0,39}")


@dataclass
class Row:
    """One record as it was last written."""

    ref: str
    digest: str
    content_hash: str
    version: int
    recorded_at: str
    commit: str
    path: str  # the note's vault path then


@dataclass
class StoreState:
    binding: Binding
    rows: dict[str, Row] = field(default_factory=dict)
    # What the sync now running is about to write, saved before it writes anything: ``ref -> digest``. Left behind
    # only by a sync that died, so the next one still knows those files are Scout's.
    pending: dict[str, str] = field(default_factory=dict)
    last_sync: str | None = None
    last_head: str | None = None
    # What came back from the agent's own files (:mod:`scout.memory_stores.returned`): the digest of a piece of text
    # -> {"file": where it was, "ulid": the proposal it became, "at": when}. Never the text.
    returned: dict[str, dict[str, str]] = field(default_factory=dict)


def check_name(name: str) -> None:
    if not _NAME.fullmatch(name):
        raise RepoSyncError("bad_name", f"refused: {name!r} isn't a store name (a-z, 0-9 and -, up to 40)")


def _path(vault: Path, name: str) -> Path:
    check_name(name)
    return vault / STATE_DIR / f"{name}.json"


def names(vault: Path) -> list[str]:
    return sorted(p.stem for p in (vault / STATE_DIR).glob("*.json") if _NAME.fullmatch(p.stem))


def load(vault: Path, name: str) -> StoreState:
    path = _path(vault, name)
    rel = f"{STATE_DIR}/{name}.json"
    try:
        with safe_write.open_read(path) as fh:
            data = json.loads(fh.read())
        body = dm._verified(SIGN_KIND, data)
    except FileNotFoundError as e:
        raise RepoSyncError("not_bound", f"refused: no memory store is bound as {name}") from e
    except (OSError, ValueError, RecursionError) as e:
        raise RepoSyncError("state_unreadable", f"refused: {rel} can't be read ({e})") from e
    if body is None or body.get("name") != name:
        raise RepoSyncError(
            "state_unverified",
            f"refused: {rel} wasn't written by Scout on this computer (its signature doesn't match), so nothing in "
            f"it is trusted. Delete it and bind {name} again with --replace",
        )
    return _from_json(body)


def _from_json(body: Mapping[str, Any]) -> StoreState:
    return StoreState(
        binding=Binding(**{f.name: body[f.name] for f in dataclasses.fields(Binding) if f.name in body}),
        rows={k: Row(**v) for k, v in body["rows"].items()},
        pending=dict(body["pending"]),
        last_sync=body["last_sync"],
        last_head=body["last_head"],
        returned={str(k): dict(v) for k, v in body.get("returned", {}).items()},
    )


def save(vault: Path, state: StoreState) -> None:
    key = dm._state_key(create=True)
    assert key is not None
    doc: dict[str, Any] = {
        "schema_version": SCHEMA_VERSION,
        **dataclasses.asdict(state.binding),
        "rows": {k: dataclasses.asdict(r) for k, r in sorted(state.rows.items())},
        "pending": state.pending,
        "last_sync": state.last_sync,
        "last_head": state.last_head,
        "returned": state.returned,
    }
    doc["mac"] = dm._sign(key, SIGN_KIND, doc)
    path = _path(vault, state.binding.name)
    path.parent.mkdir(parents=True, exist_ok=True)
    safe_write.atomic_write_text(path, json.dumps(doc, indent=1, sort_keys=True) + "\n", mode=0o600)


def forget(vault: Path, name: str) -> None:
    _path(vault, name).unlink(missing_ok=True)


def ensure_ignored(vault: Path) -> bool:
    """Keep the state out of the vault's commits. True when a line was added to ``.gitignore``."""
    if git(vault, "check-ignore", "-q", f"{STATE_DIR}/x.json", check=False).returncode == 0:
        return False
    path = vault / ".gitignore"
    text = path.read_text(encoding="utf-8") if path.exists() else ""
    head = text if not text or text.endswith("\n") else text + "\n"
    note = "# Memory stores (scoutctl memory): this computer's state"
    safe_write.atomic_write_text(path, f"{head}{note}\n{STATE_DIR}/\n")
    return True


@contextlib.contextmanager
def locked(vault: Path) -> Iterator[None]:
    """One bind, sync or unbind at a time: refuses (``busy``) while another runs."""
    path = vault / LOCK_REL
    path.parent.mkdir(parents=True, exist_ok=True)
    try:
        fh = safe_write.open_lock(path, on_unsafe=dm._on_unsafe(vault))
    except OSError as e:  # a folder there, or a link put straight back once it was replaced
        raise RepoSyncError("state_unsafe", f"refused: {LOCK_REL} can't be opened ({e.strerror})") from e
    with fh:
        try:
            fcntl.flock(fh.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError as e:
            raise RepoSyncError("busy", "refused: another scoutctl memory command is running") from e
        try:
            yield
        finally:
            fcntl.flock(fh.fileno(), fcntl.LOCK_UN)
