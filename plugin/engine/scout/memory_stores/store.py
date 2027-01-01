"""What a memory store implements: transport and layout, nothing else.

A store never opens the vault, never sees a label it could change and never decides who may read what.
:mod:`scout.memory_stores.sync` hands it records already filtered for one delegate, in this order: deletes first (a
note that stopped being visible leaves before anything new is written), then changed records, then new ones.

``tests/unit/memory_store_contract.py`` is the suite every store passes.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Protocol

from scout.memory_stores.record import MemoryRecord
from scout.repo_sync import RepoSyncError


@dataclass(frozen=True)
class Binding:
    """One store partition, cut for one delegate. Two delegates never share one."""

    name: str
    delegate: str
    folder: str
    bound_at: str

    @property
    def audience(self) -> str:
        return f"delegate:{self.delegate}"


@dataclass(frozen=True)
class Capabilities:
    """What the sync has to do differently for this store."""

    facts: bool  # keeps a fact as a record of its own; without it, facts are lines in the entity they are about


@dataclass(frozen=True)
class StoreWrite:
    """One record as the store keeps it: where (``ref``) and what. ``digest`` is the sha256 of ``data``."""

    ref: str
    data: bytes
    digest: str


class StoreError(RepoSyncError):
    """The store can't be used as it is: ``code`` a stable word, as every refusal here."""


class MemoryStore(Protocol):
    capabilities: Capabilities

    def check(self, binding: Binding, mark: str) -> None:
        """Raise :class:`StoreError` when the store isn't there, or is marked as another binding's or another vault's
        (``mark``)."""

    def prepare(self, binding: Binding, mark: str) -> None:
        """Put in place whatever the store needs besides records, before the first of them."""

    def from_record(self, record: MemoryRecord) -> StoreWrite:
        """``record`` as this store keeps it. Pure: the same record always gives the same write."""

    def digest(self, ref: str) -> str | None:
        """The digest of what the store holds at ``ref`` now, "" when it can't be read as Scout wrote it, None when
        nothing is there."""

    def read(self, ref: str) -> bytes | None:
        """What the store holds at ``ref`` now, to keep before it is replaced. None when it can't be read."""

    def upsert(self, write: StoreWrite) -> None: ...

    def delete(self, ref: str) -> None:
        """Remove ``ref`` for good. Nothing there is not an error."""
