"""``MemoryRecord``: the one shape a memory store is handed (``scout.memory/v1``).

A record is built only from a delegate's view (:mod:`scout.memory_stores.build`), so its text is already what that
delegate may read. Four things say who and what it is:

- ``scout_id``: Scout's own id. A note's comes from its frontmatter and survives a rename; an ``entity`` shares its
  note's; a ``fact``'s is derived from what it says (:func:`fact_id`), so the same fact always has the same one.
- ``kind``: ``note`` (a whole note, word for word, with the sources it cites), ``entity`` (a person, project, … the
  vault has a typed note for) or ``fact`` (one typed relationship between two entities). Notes are the record;
  entities and facts are an index beside them, never in their place.
- ``audience``: the one ``delegate:<id>`` this copy was cut for. A store for anyone else refuses it.
- ``content_hash``: everything the record says, and nothing about when it was exported. Equal hashes, nothing to do.

``version`` counts a record's changes in one store and only goes up; ``recorded_at`` and ``commit`` name the vault
commit that version was read from. The ledger sets the three (:mod:`scout.memory_stores.sync`).
"""

from __future__ import annotations

import dataclasses
import hashlib
import json
from collections.abc import Mapping
from dataclasses import dataclass
from typing import Any, Literal

SCHEMA = "scout.memory/v1"
Kind = Literal["note", "entity", "fact"]
KINDS: tuple[Kind, ...] = ("note", "entity", "fact")
_CROCKFORD = "0123456789ABCDEFGHJKMNPQRSTVWXYZ"
_UNHASHED = frozenset({"version", "recorded_at", "commit"})


@dataclass(frozen=True)
class Source:
    """Something a note cites: a URL, or one of the vault's own source notes by its ``scout_id`` and path."""

    kind: Literal["url", "note"]
    ref: str
    path: str = ""


@dataclass(frozen=True)
class MemoryRecord:
    scout_id: str
    kind: Kind
    title: str
    text: str
    path: str  # the vault path of the note it comes from
    audience: str
    visibility: str = "normal"
    entity_type: str = ""
    aliases: tuple[str, ...] = ()
    subject: str = ""  # a fact's: the scout_id of the entity it is about
    predicate: str = ""
    object: str = ""  # a fact's: the scout_id of the other entity
    entities: tuple[str, ...] = ()  # the scout_ids of the entities a note links to
    sources: tuple[Source, ...] = ()
    last_verified: str = ""
    version: int = 0
    recorded_at: str = ""
    commit: str = ""

    @property
    def key(self) -> str:
        """What the ledger and the store know it by: a note and the entity it describes share a ``scout_id``."""
        return f"{self.kind}:{self.scout_id}"

    @property
    def content_hash(self) -> str:
        body = {k: v for k, v in dataclasses.asdict(self).items() if k not in _UNHASHED}
        text = json.dumps([SCHEMA, body], sort_keys=True, ensure_ascii=False, separators=(",", ":"))
        return hashlib.sha256(text.encode("utf-8", "surrogatepass")).hexdigest()

    def to_json(self) -> dict[str, Any]:
        doc = dataclasses.asdict(self)
        return {"schema": SCHEMA, **{k: list(v) if isinstance(v, tuple) else v for k, v in doc.items()}}

    @classmethod
    def from_json(cls, data: Mapping[str, Any]) -> MemoryRecord:
        """The record ``to_json`` wrote. ``ValueError`` for another schema or a kind this version doesn't know."""
        if data.get("schema") != SCHEMA:
            raise ValueError(f"not a {SCHEMA} record: {data.get('schema')!r}")
        if data.get("kind") not in KINDS:
            raise ValueError(f"not a kind of record: {data.get('kind')!r}")
        known = {f.name for f in dataclasses.fields(cls)}
        doc = {k: v for k, v in data.items() if k in known}
        for name in ("aliases", "entities"):
            doc[name] = tuple(doc.get(name) or ())
        doc["sources"] = tuple(Source(**s) for s in doc.get("sources") or ())
        return cls(**doc)


def fact_id(subject: str, predicate: str, obj: str) -> str:
    """A fact's ``scout_id``: 128 bits of what it says, written as a ULID is."""
    n = int.from_bytes(hashlib.sha256("\0".join((subject, predicate, obj)).encode()).digest()[:16], "big")
    out = ""
    for _ in range(26):
        out = _CROCKFORD[n % 32] + out
        n //= 32
    return out
