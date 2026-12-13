"""The vault eval's question format: one JSON object per line, owner-only, outside any repo.

An item extends the Track R :class:`~tests.eval.harness.track_r_golden.GoldenItem` idea with
what the plan needs to score notes against raw sources:

- ``gold_facts``: atomic facts, each with accepted wordings; accuracy needs every required one.
- ``superseded``: values that were true once and are not at ``as_of`` (stale probes).
- ``source_refs``: raw-source references (``slack:C…/p…``, ``PROJ-1234``, ``gmail:…``,
  ``granola:…``, ``github:org/repo#12``) that hold the answer, beside ``gold_paths`` notes.
- ``origin``: who drafted it (``note``, ``source``, ``owner``, ``unanswerable``, ``pilot``).
- ``probe``: ``stale``, ``omission`` or ``none``.
- ``cut``: which cut point's corpora the item runs against; ``as_of_sha`` pins the vault.

``audit_label`` holds the owner's check (``right``, ``wrong`` or ``fix``); items marked
``wrong`` are dropped, not repaired.
"""

from __future__ import annotations

import dataclasses
import hashlib
import json
from collections.abc import Iterable, Mapping, Sequence
from pathlib import Path
from typing import Any

from scout import safe_write

from ..track_r_golden import refuse_public_repo_destination

QTYPES = ("lookup", "people", "decision", "latest_state", "citation", "multi_hop", "abstention")
ORIGINS = ("note", "source", "owner", "unanswerable", "pilot")
PROBES = ("none", "stale", "omission")
AUDIT_LABELS = ("right", "wrong", "fix")
MISTAKE_AUDIT = "knowledge-base/scout-mistake-audit.md"


@dataclasses.dataclass(frozen=True)
class GoldFact:
    id: str
    text: str
    accepted: tuple[str, ...] = ()
    required: bool = True

    def to_dict(self) -> dict[str, Any]:
        return {"id": self.id, "text": self.text, "accepted": list(self.accepted), "required": self.required}

    @classmethod
    def from_dict(cls, raw: Mapping[str, Any]) -> GoldFact:
        return cls(
            id=str(raw["id"]),
            text=str(raw["text"]),
            accepted=tuple(str(a) for a in raw.get("accepted") or ()),
            required=bool(raw.get("required", True)),
        )


@dataclasses.dataclass(frozen=True)
class EvalItem:
    id: str
    question: str
    qtype: str
    origin: str
    cut: str
    as_of_sha: str
    gold_facts: tuple[GoldFact, ...] = ()
    gold_answer: str = ""
    superseded: tuple[str, ...] = ()
    gold_paths: tuple[str, ...] = ()
    source_refs: tuple[str, ...] = ()
    probe: str = "none"
    project: str = ""
    hops: int | None = None
    names_anchor: bool = True
    exclude_paths: tuple[str, ...] = (MISTAKE_AUDIT,)
    audit_label: str | None = None
    checker_flags: tuple[str, ...] = ()
    held_out: bool = False
    notes: str = ""

    @property
    def answerable(self) -> bool:
        return self.qtype != "abstention"

    def validate(self) -> None:
        if not self.id.strip():
            raise ValueError("item id must not be empty")
        if not self.question.strip():
            raise ValueError(f"{self.id}: question must not be empty")
        if self.qtype not in QTYPES:
            raise ValueError(f"{self.id}: qtype {self.qtype!r} not in {QTYPES}")
        if self.origin not in ORIGINS:
            raise ValueError(f"{self.id}: origin {self.origin!r} not in {ORIGINS}")
        if self.probe not in PROBES:
            raise ValueError(f"{self.id}: probe {self.probe!r} not in {PROBES}")
        if self.audit_label is not None and self.audit_label not in AUDIT_LABELS:
            raise ValueError(f"{self.id}: audit_label {self.audit_label!r} not in {AUDIT_LABELS}")
        if not self.as_of_sha.strip():
            raise ValueError(f"{self.id}: as_of_sha must name a vault commit (or 'working-tree')")
        import datetime as dt

        try:
            dt.date.fromisoformat(self.cut)
        except ValueError as exc:
            raise ValueError(f"{self.id}: cut {self.cut!r} is not a YYYY-MM-DD date") from exc
        ids = [f.id for f in self.gold_facts]
        if len(ids) != len(set(ids)):
            raise ValueError(f"{self.id}: gold fact ids must be unique")
        if self.answerable:
            if not any(f.required for f in self.gold_facts):
                raise ValueError(f"{self.id}: an answerable item needs at least one required gold fact")
            if not self.gold_paths and not self.source_refs:
                raise ValueError(f"{self.id}: an answerable item needs a gold note path or a source reference")
        else:
            if self.gold_facts or self.gold_paths or self.source_refs:
                raise ValueError(f"{self.id}: an abstention item carries no gold facts, paths or references")
            if self.probe != "none":
                raise ValueError(f"{self.id}: an abstention item cannot also be a probe")
        if self.probe == "stale" and not self.superseded:
            raise ValueError(f"{self.id}: a stale probe needs at least one superseded value")
        if self.probe == "omission":
            if not self.source_refs:
                raise ValueError(f"{self.id}: an omission probe needs a source reference")
            if self.gold_paths:
                raise ValueError(f"{self.id}: an omission probe's fact is in no note, so gold_paths stays empty")
        if MISTAKE_AUDIT in self.gold_paths:
            raise ValueError(f"{self.id}: the mistake-audit note can't be a gold path")
        if self.hops is not None and self.hops < 1:
            raise ValueError(f"{self.id}: hops must be at least 1")

    def to_dict(self) -> dict[str, Any]:
        out = dataclasses.asdict(self)
        out["gold_facts"] = [f.to_dict() for f in self.gold_facts]
        for key in ("superseded", "gold_paths", "source_refs", "exclude_paths", "checker_flags"):
            out[key] = list(out[key])
        return out

    @classmethod
    def from_dict(cls, raw: Mapping[str, Any]) -> EvalItem:
        fields = {f.name for f in dataclasses.fields(cls)}
        unknown = sorted(set(raw) - fields)
        if unknown:
            raise ValueError(f"item {raw.get('id')!r}: unknown field(s) {', '.join(unknown)}")
        data = dict(raw)
        data["gold_facts"] = tuple(GoldFact.from_dict(f) for f in raw.get("gold_facts") or ())
        for key in ("superseded", "gold_paths", "source_refs", "checker_flags"):
            data[key] = tuple(str(v) for v in raw.get(key) or ())
        data["exclude_paths"] = tuple(str(v) for v in raw.get("exclude_paths", (MISTAKE_AUDIT,)))
        item = cls(**data)
        item.validate()
        return item


def load_items(path: Path, *, drop_wrong: bool = True) -> list[EvalItem]:
    """Read and validate a JSONL item file. Items the owner marked ``wrong`` are dropped."""
    items: list[EvalItem] = []
    seen: set[str] = set()
    for n, line in enumerate(path.read_text(encoding="utf-8").splitlines(), start=1):
        if not line.strip():
            continue
        try:
            raw = json.loads(line)
        except json.JSONDecodeError as exc:
            raise ValueError(f"{path}:{n}: not JSON ({exc.msg})") from exc
        if not isinstance(raw, Mapping):
            raise ValueError(f"{path}:{n}: expected a JSON object")
        item = EvalItem.from_dict(raw)
        if item.id in seen:
            raise ValueError(f"{path}:{n}: duplicate item id {item.id!r}")
        seen.add(item.id)
        if drop_wrong and item.audit_label == "wrong":
            continue
        items.append(item)
    return items


def write_items(path: Path, items: Iterable[EvalItem]) -> Path:
    """Write items owner-only (``0600``, parent ``0700``), refusing any path inside the public repo."""
    refuse_public_repo_destination(path)
    rows = []
    for item in items:
        item.validate()
        rows.append(json.dumps(item.to_dict(), ensure_ascii=False, sort_keys=True))
    path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    safe_write.atomic_write_text(path, "\n".join(rows) + ("\n" if rows else ""), mode=0o600)
    return path


def item_file_sha256(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def summarize_items(items: Sequence[EvalItem]) -> dict[str, Any]:
    def count(key: str) -> dict[str, int]:
        out: dict[str, int] = {}
        for it in items:
            val = str(getattr(it, key))
            out[val] = out.get(val, 0) + 1
        return dict(sorted(out.items()))

    return {
        "total": len(items),
        "answerable": sum(1 for it in items if it.answerable),
        "by_qtype": count("qtype"),
        "by_origin": count("origin"),
        "by_probe": count("probe"),
        "by_cut": count("cut"),
        "audited": sum(1 for it in items if it.audit_label is not None),
        "flagged": sum(1 for it in items if it.checker_flags),
        "held_out": sum(1 for it in items if it.held_out),
    }
