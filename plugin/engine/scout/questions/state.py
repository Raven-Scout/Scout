"""Question state, ``.scout-state/questions.json`` (design D5): snoozes and the stoplist.

Engine-owned. A snooze ends on its date without a write, and the next write drops it. An unreadable file raises
``QuestionError`` and is never overwritten.
"""

from __future__ import annotations

import json
from collections.abc import Callable
from dataclasses import dataclass, field
from datetime import date
from pathlib import Path

from scout import config
from scout.errors import QuestionError
from scout.questions.collect import Found
from scout.questions.files import read_regular
from scout.questions.lock import questions_lock
from scout.safe_write import atomic_write_text

SCHEMA_VERSION = 1


def _file(vault: Path) -> Path:
    return vault / ".scout-state" / "questions.json"


@dataclass
class State:
    snoozed: dict[str, date] = field(default_factory=dict)
    stoplist: list[dict[str, str]] = field(default_factory=list)

    def snoozed_until(self, id: str, today: date) -> date | None:
        """The date ``id`` is snoozed until, or None when it is not snoozed or the date has come."""
        until = self.snoozed.get(id)
        return until if until is not None and until > today else None

    def stopped(self, id: str) -> bool:
        return any(row["id"] == id for row in self.stoplist)

    def document(self) -> dict[str, object]:
        return {
            "schema_version": SCHEMA_VERSION,
            "snoozed": {k: v.isoformat() for k, v in sorted(self.snoozed.items())},
            "stoplist": self.stoplist,
        }


def _parse(path: Path, raw: str) -> State:
    def bad(why: str) -> QuestionError:
        return QuestionError(f"{path} is unreadable ({why}); fix or remove it, nothing was changed")

    try:
        doc = json.loads(raw)
    except ValueError as exc:
        raise bad(str(exc)) from None
    if not isinstance(doc, dict) or doc.get("schema_version") != SCHEMA_VERSION:
        raise bad("not a schema_version 1 document")
    snoozed_raw, stop_raw = doc.get("snoozed", {}), doc.get("stoplist", [])
    if not isinstance(snoozed_raw, dict) or not isinstance(stop_raw, list):
        raise bad("snoozed or stoplist has the wrong shape")
    snoozed: dict[str, date] = {}
    for key, value in snoozed_raw.items():
        try:
            snoozed[str(key)] = date.fromisoformat(str(value))
        except ValueError:
            raise bad(f"{key} has no date") from None
    stoplist: list[dict[str, str]] = []
    for row in stop_raw:
        if not isinstance(row, dict) or not isinstance(row.get("id"), str):
            raise bad("a stoplist row has no id")
        stoplist.append({k: str(row.get(k, "")) for k in ("id", "file", "question", "dismissed")})
    return State(snoozed, stoplist)


def load(vault: Path) -> State:
    """The state; empty when the file is missing."""
    path = _file(vault)
    try:
        data = read_regular(path)
        if data is None:
            return State()
        raw = data.decode("utf-8")
    except UnicodeDecodeError:
        raise QuestionError(f"{path} is unreadable (not UTF-8); fix or remove it, nothing was changed") from None
    return _parse(path, raw)


def _update(vault: Path, change: Callable[[State], object]) -> None:
    with questions_lock(vault):
        current = load(vault)
        today = config.today(vault)
        for qid in [k for k, until in current.snoozed.items() if until <= today]:
            del current.snoozed[qid]  # ended: it reads as open already
        change(current)
        path = _file(vault)
        path.parent.mkdir(parents=True, exist_ok=True)
        atomic_write_text(path, json.dumps(current.document(), indent=2, ensure_ascii=False) + "\n")


def snooze(vault: Path, id: str, until: date) -> None:
    _update(vault, lambda s: s.snoozed.__setitem__(id, until))


def unsnooze(vault: Path, id: str) -> None:
    _update(vault, lambda s: s.snoozed.pop(id, None))


def stop(vault: Path, found: Found, today: date | None = None) -> None:
    """Put ``found`` on the stoplist (once), with its file, wording and the day it was dismissed."""
    day = today or config.today(vault)

    def add(s: State) -> None:
        if not s.stopped(found.id):
            s.stoplist.append(
                {"id": found.id, "file": found.file, "question": found.question, "dismissed": day.isoformat()}
            )

    _update(vault, add)


def unstop(vault: Path, id: str) -> None:
    _update(vault, lambda s: s.stoplist.__setitem__(slice(None), [r for r in s.stoplist if r["id"] != id]))
