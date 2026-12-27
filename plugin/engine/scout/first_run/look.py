"""One look at the computer, kept so that a later ``scoutctl try --look FILE`` uses it instead of looking again.

The Mac app's setup shows what ``try --dry-run --json`` found and then asks before anything goes to Claude. Its yes
is for the snippets on screen, and a second scan could find others, so the app hands the first one's ``look`` back:
the same items and the same clock give the same prompt, byte for byte. Once Claude has written a briefing it is part
of the look too, so putting the list in the Scout folder later never asks Claude again.

The items were redacted when they were read, as everywhere in :mod:`scout.first_run`. The caller owns the file.
"""

from __future__ import annotations

import json
from dataclasses import asdict, dataclass, replace
from datetime import datetime
from pathlib import Path

from scout.first_run.claude import Briefing, Entry
from scout.first_run.mine import MineResult
from scout.first_run.model import Item, SourceReport
from scout.first_run.rank import KIND_WEIGHT

LOOK_VERSION = 1
SECTIONS = ("focus", "todo", "watching")
_SOURCES = ("sessions", "git", "notes")


class LookError(Exception):
    """The file isn't a look this version of ``try`` saved; the message is a short human reason."""


@dataclass(frozen=True)
class Look:
    now: datetime  # when the computer was read: the ages in the prompt count from here
    items: list[Item]
    reports: list[SourceReport]  # without their items, which are all in ``items``
    briefing: Briefing | None = None  # only one Claude wrote

    def mined(self) -> MineResult:
        return MineResult(items=self.items, reports=self.reports, elapsed_s=0.0)


def to_doc(look: Look) -> dict[str, object]:
    said = look.briefing
    briefing: dict[str, object] | None = None
    if said is not None:
        briefing = {
            s: [{"title": e.title, "body": e.body, "ids": list(e.item_ids)} for e in getattr(said, s)] for s in SECTIONS
        }
        briefing["summaries"] = said.summaries
    return {
        "look_version": LOOK_VERSION,
        "now": look.now.isoformat(),
        "sources": [
            {"name": r.name, "counts": r.counts, "skipped": r.skipped, "unreadable": r.unreadable} for r in look.reports
        ],
        "items": [{**asdict(i), "at": i.at.isoformat()} for i in look.items],
        "briefing": briefing,
    }


def load(path: Path) -> Look:
    """The look saved in ``path``; :class:`LookError` for anything :func:`to_doc` wouldn't have written."""
    try:
        raw = json.loads(path.read_text(encoding="utf-8"))
    except OSError as exc:
        raise LookError(f"couldn't read it: {exc.strerror or type(exc).__name__}") from exc
    except (ValueError, RecursionError) as exc:
        raise LookError("it isn't JSON") from exc
    if not isinstance(raw, dict) or raw.get("look_version") != LOOK_VERSION:
        raise LookError("it isn't a look this version of Scout saved")
    try:
        items = [_item(i) for i in raw["items"]]
        look = Look(now=_when(raw["now"]), items=items, reports=[_report(r) for r in raw["sources"]])
        ids = {i.id for i in items}
        if len(ids) != len(items) or "" in ids:
            raise ValueError("ids")
        if raw["briefing"] is None:
            return look
        return replace(look, briefing=_briefing(raw["briefing"], ids))
    except (AttributeError, KeyError, OverflowError, TypeError, ValueError) as exc:
        raise LookError("it is damaged") from exc


def _str(value: object) -> str:
    if not isinstance(value, str):
        raise TypeError("not text")
    return value


def _when(value: object) -> datetime:
    at = datetime.fromisoformat(_str(value))
    if at.tzinfo is None:
        raise ValueError("no time zone")
    return at


def _item(raw: dict[str, object]) -> Item:
    kind, repeats = _str(raw["kind"]), raw["repeats"]
    if kind not in KIND_WEIGHT or type(repeats) is not int:
        raise ValueError("item")
    return Item(
        project=_str(raw["project"]),
        kind=kind,  # type: ignore[arg-type]
        text=_str(raw["text"]),
        ref=_str(raw["ref"]),
        at=_when(raw["at"]),
        path=_str(raw["path"]),
        repeats=repeats,
        id=_str(raw["id"]),
    )


def _report(raw: dict[str, object]) -> SourceReport:
    name, counts, skipped, unreadable = _str(raw["name"]), raw["counts"], raw["skipped"], raw["unreadable"]
    if name not in _SOURCES or not isinstance(counts, dict) or not isinstance(unreadable, list):
        raise ValueError("source")
    if not all(isinstance(k, str) and type(n) is int for k, n in counts.items()):
        raise ValueError("counts")
    return SourceReport(
        name=name,
        items=[],
        counts=counts,
        skipped=None if skipped is None else _str(skipped),
        unreadable=[_str(u) for u in unreadable],
    )


def _briefing(raw: dict[str, object], known: set[str]) -> Briefing:
    def entries(section: str) -> list[Entry]:
        group = raw[section]
        if not isinstance(group, list):
            raise TypeError(section)
        out = [Entry(_str(e["title"]), _str(e["body"]), tuple(_str(i) for i in e["ids"])) for e in group]
        if not all(e.item_ids and known.issuperset(e.item_ids) for e in out):
            raise ValueError("an entry cites an item that isn't in the look")
        return out

    summaries = raw["summaries"]
    if not isinstance(summaries, dict):
        raise TypeError("summaries")
    return Briefing(
        focus=entries("focus"),
        todo=entries("todo"),
        watching=entries("watching"),
        summaries={_str(k): _str(v) for k, v in summaries.items()},
        by="claude",
    )
