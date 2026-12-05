"""The owner's baseline of the vault's scripts: the blobs ``scripts/`` held when the owner last upgraded the vault.

A Scout run commits under the owner's own git identity, so a script whose last commit has a run lane's subject
(``dreaming [...]:``) is taken to be a run's (:func:`scout.kb.script_files.run_committed`), and its text is judged
as a run's would be. Most of a mature vault's tooling was written that way and kept by the owner, which made the
gate refuse it (the replay of #840, round 3). ``/scout-update`` (``scoutctl bootstrap upgrade``) now records the blob
of every file under ``scripts/`` at HEAD, in the owner store runs can't write, and a blob recorded there is the
vault's own whatever its commit's subject says (Jordan's decision, review of #840 round 3). A commit made since the
run started, one the run-commit ledger names, and a run's commit after the baseline stay a run's.

The file is ``~/.local/state/scout/scout-change-ledger-owner/script-baseline.json`` (beside the run-commit ledger,
under a protected engine root), one entry per vault (:func:`scout.changes.store.vault_key`):
``{"<vault key>": {"blobs": [...], "head": "<sha>", "recorded": <epoch seconds>}}``. Without an entry nothing changes.

The record reads HEAD: a script the upgrade itself rewrites and doesn't commit is judged as edited (in full) until it
is committed, and a commit after the record is judged by the commit rule again; the next upgrade records it. When a
run is live (or the store can't be written) nothing is recorded, and the upgrade says so.
"""

from __future__ import annotations

import json
import os
import time
from collections.abc import Mapping
from functools import lru_cache
from pathlib import Path

from scout.changes import store

BASELINE_NAME = "script-baseline.json"
# The folder whose files are recorded: the vault's own tooling.
SCRIPTS_DIR = "scripts"
# A sane bound: a vault with more tooling than this is recorded no further (the rest keeps the commit rule).
MAX_BLOBS = 20000


class Baseline:
    """The blobs recorded for one vault, and when."""

    def __init__(self, blobs: frozenset[str], recorded: float) -> None:
        self.blobs = blobs
        self.recorded = recorded


def path() -> Path:
    return store.owner_dir(os.environ) / BASELINE_NAME


def _load() -> dict[str, object]:
    try:
        data = json.loads(path().read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    return data if isinstance(data, dict) else {}


@lru_cache(maxsize=8)
def _read_cached(key: str, mtime_ns: int) -> Baseline | None:
    del mtime_ns  # part of the cache key only: a rewrite is read afresh
    entry = _load().get(key)
    if not isinstance(entry, dict):
        return None
    blobs = entry.get("blobs")
    recorded = entry.get("recorded")
    if not isinstance(blobs, list) or not isinstance(recorded, (int, float)):
        return None
    return Baseline(frozenset(b for b in blobs if isinstance(b, str)), float(recorded))


def read(vault: Path) -> Baseline | None:
    """The baseline recorded for ``vault``, or None (no file, no entry, or one that doesn't parse)."""
    try:
        mtime = path().stat().st_mtime_ns
    except OSError:
        return None
    return _read_cached(store.vault_key(vault), mtime)


def record(vault: Path, env: Mapping[str, str]) -> int | None:
    """Record the blobs of the files under ``scripts/`` at HEAD for ``vault``; how many, or None when it didn't
    (not the owner, no git history, or the store can't be written). Only the owner may: a run's upgrade would bless
    its own scripts."""
    if not store.is_owner_caller(env, vault):
        return None
    from scout.kb.script_files import _git

    head = _git(vault, ["rev-parse", "--verify", "HEAD"], env)
    listing = _git(vault, ["ls-tree", "-r", "-z", "HEAD", "--", f"{SCRIPTS_DIR}/"], env)
    if head is None or listing is None:
        return None
    blobs: list[str] = []
    for row in listing.split("\0"):
        meta = row.split("\t", 1)[0].split()
        if len(meta) == 3 and meta[1] == "blob":
            blobs.append(meta[2])
    blobs = sorted(set(blobs))[:MAX_BLOBS]
    data = _load()
    data[store.vault_key(vault)] = {"blobs": blobs, "head": head.strip(), "recorded": int(time.time())}
    return len(blobs) if store.atomic_write_json(path(), data) else None
