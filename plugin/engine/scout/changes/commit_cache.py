"""Per-commit results the changes map works out from git, kept between reads and keyed by commit sha (#938).

A commit never changes, so what a reader worked out from one commit alone (what it changed, whether it adds an inline
comment, which governance markers it hits, the row the scanner would write for it in a given ledger lane) is the same
on every read. ``scoutctl changes snapshot`` reads a year of history every few minutes; with this it works out only
the commits that are new since the last read.

**Where it lives.** In the owner store (scout.changes.store.owner_dir), a protected engine root a sandboxed run can't
write, one file per vault: never under ``.scout-cache/``. The governance backstop exists to catch a run that changed
its own rules, and a cache a run could write would let it record "this commit hit nothing" for its own commit.

**What makes an entry stale.** Nothing a commit holds can change, but the code that reads it can: the file records a
fingerprint of the changes engine's own source (:data:`_SOURCES`), and a file written by other code is ignored and
rebuilt. A result is only put here when every git call behind it succeeded (scout.changes.scan.failures), so a
passing failure (a timeout, a missing git) is worked out again on the next read, never remembered.

Best effort, never raises: a file that can't be read or written is an empty cache, and the reader does the work."""

from __future__ import annotations

import hashlib
import json
import os
from collections.abc import Mapping
from pathlib import Path
from typing import Any

from scout.changes import store

SCHEMA = 1
CACHE_DIR = "commit-cache"
# Entries kept per kind, and bytes in the whole file; past either, the entries used longest ago go first (a sha gone
# from history, or out of every window a reader asks for, is never used again). A year of a busy vault is a few
# thousand commits and well under a megabyte.
MAX_ENTRIES = 20_000
MAX_BYTES = 16 * 1024 * 1024
# The modules whose reading of a commit is cached here: any change to one of them starts a new cache.
_SOURCES = ("actions.py", "backstop.py", "commit_cache.py", "governance.py", "inline.py", "models.py", "scan.py")
# What :meth:`CommitCache.get` returns for a key it doesn't hold (``None`` is a value it can hold).
MISSING: Any = object()
_fingerprint: str | None = None


def code_fingerprint() -> str:
    """A hash of the changes engine's source files (:data:`_SOURCES`), worked out once per process."""
    global _fingerprint
    if _fingerprint is None:
        h = hashlib.sha256()
        folder = Path(__file__).resolve().parent
        for name in _SOURCES:
            try:
                h.update(name.encode() + b"\0" + (folder / name).read_bytes() + b"\0")
            except OSError:
                h.update(name.encode() + b"\0missing\0")
        _fingerprint = h.hexdigest()[:32]
    return _fingerprint


class CommitCache:
    """One vault's per-commit results, by kind (``derive``, ``hits``, ``inline``, ``name-status``) and key.

    Read once when opened; :meth:`save` writes it back when anything was added. Values are JSON."""

    def __init__(self, path: Path | None, data: Mapping[str, Mapping[str, Any]] | None = None) -> None:
        self.path = path
        self._data: dict[str, dict[str, Any]] = {k: dict(v) for k, v in (data or {}).items()}
        self._used: dict[str, set[str]] = {}
        self._dirty = False

    @classmethod
    def open(cls, vault: Path, env: Mapping[str, str]) -> CommitCache:
        """The cache for ``vault`` (keyed as the owner store keys vaults), empty when there is none or it can't be
        read, or was written by other code."""
        try:
            path = store.owner_dir(env) / CACHE_DIR / f"{store.vault_key(vault)}.json"
        except Exception:  # noqa: BLE001 - no home to find the owner store in: a cache that keeps nothing
            return cls(None)
        try:
            doc = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, ValueError, RecursionError):
            return cls(path)
        if (
            not isinstance(doc, dict)
            or doc.get("schema") != SCHEMA
            or doc.get("code") != code_fingerprint()
            or not isinstance(doc.get("entries"), dict)
        ):
            return cls(path)
        entries = {k: v for k, v in doc["entries"].items() if isinstance(k, str) and isinstance(v, dict)}
        return cls(path, entries)

    def get(self, kind: str, key: str) -> Any:
        """The value stored for ``key``, or :data:`MISSING`."""
        value = self._data.get(kind, {}).get(key, MISSING)
        if value is not MISSING:
            self._used.setdefault(kind, set()).add(key)
        return value

    def put(self, kind: str, key: str, value: Any) -> None:
        """Store ``value`` for ``key``, counted as used by this read: what it just worked out outlives what it didn't
        touch."""
        self._used.setdefault(kind, set()).add(key)
        bucket = self._data.setdefault(kind, {})
        if bucket.get(key, MISSING) != value:
            bucket.pop(key, None)  # re-inserted last, so the size cap drops the oldest writes first
            bucket[key] = value
            self._dirty = True

    def save(self) -> bool:
        """Write the cache back when anything was added: atomic, 0600. Whether it was saved (or nothing changed)."""
        if not self._dirty:
            return True
        if self.path is None:
            return False
        entries: dict[str, list[str]] = {}
        for kind, bucket in self._data.items():
            used = self._used.get(kind, set())
            # Oldest first: what this read didn't use, then what it did (each in the order it was written).
            entries[kind] = ([k for k in bucket if k not in used] + [k for k in bucket if k in used])[-MAX_ENTRIES:]
        doc = self._doc(entries)
        while len(doc) > MAX_BYTES and any(entries.values()):
            entries = {kind: keys[len(keys) // 2 :] if len(keys) > 1 else [] for kind, keys in entries.items()}
            doc = self._doc(entries)
        try:
            self.path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
        except OSError:
            return False
        saved = _write(self.path, doc)
        self._dirty = not saved
        return saved

    def _doc(self, entries: Mapping[str, list[str]]) -> str:
        """The file's text for ``entries`` (keys per kind, oldest first: the order the size caps drop them in)."""
        kept = {kind: {k: self._data[kind][k] for k in keys} for kind, keys in entries.items()}
        return json.dumps({"schema": SCHEMA, "code": code_fingerprint(), "entries": kept}, separators=(",", ":")) + "\n"


def _write(path: Path, text: str) -> bool:
    """Atomic 0600 write of ``text``."""
    import tempfile

    tmp = None
    try:
        fd, tmp = tempfile.mkstemp(prefix=f".{path.name}.", suffix=".tmp", dir=path.parent)
        with os.fdopen(fd, "w", encoding="utf-8") as f:
            f.write(text)
        os.chmod(tmp, 0o600)
        os.replace(tmp, path)
    except OSError:
        if tmp:
            Path(tmp).unlink(missing_ok=True)
        return False
    return True
