"""The owner's "useful" and "not useful" marks on briefing items (``scoutctl feedback``).

Scout learned from reactions to its Slack DMs only. A mark says the same thing with no chat tool: it is on one task
line of a daily file, or on the whole briefing, with an optional note saying why. Dreaming reads the new ones
(``phases/modes/feedback-processing.md``, Step 1a) and says which it handled.

- **Marks** are the owner's word, so they live in the owner store (:func:`scout.changes.store.owner_dir`), which a run
  can't write: ``item-feedback-<vault key>.jsonl``, one row per press. The newest press for an item and day is the
  mark; ``clear`` takes it back. A row carries the item's title and the owner's note, so the file is 0600 and rows
  older than :data:`KEEP_DAYS` are dropped at the next press.
- **Handled ids** are the run's to write: ``.scout-logs/feedback-handled.jsonl``. A mark that changes gets a new id, so
  it counts as new again.
- Each marked item also counts once a day as engagement on the changes map (kind ``item-feedback``), with no text.

``private`` on a mark says the item named or linked a private note when it was marked (:mod:`scout.item_privacy`; also
true when that couldn't be checked).
"""

from __future__ import annotations

import datetime as _dt
import json
import os
import re
import secrets
from collections.abc import Iterator, Mapping, Sequence
from contextlib import contextmanager
from dataclasses import asdict, dataclass
from pathlib import Path
from typing import Any

from scout import safe_write
from scout.changes.models import Signal
from scout.changes.store import _read, append_signal_once, owner_dir, vault_key

BRIEFING = "briefing"  # the ``item`` of a mark on the whole briefing; a task's is its [#TAG], always upper case
USEFUL, NOT_USEFUL, CLEARED = "useful", "not-useful", "cleared"
VERDICTS = (USEFUL, NOT_USEFUL, CLEARED)
SURFACES = ("scoutctl", "app")
KEEP_DAYS = 60
NOTE_MAX = 500
TITLE_MAX = 200
HANDLED_NAME = "feedback-handled.jsonl"
_ID_RE = re.compile(r"fb-[0-9a-f]{12}")


@dataclass(frozen=True)
class Mark:
    id: str
    ts: str
    date: str  # the daily file's date
    item: str
    verdict: str
    title: str
    note: str
    private: bool
    surface: str

    @classmethod
    def from_row(cls, row: Mapping[str, Any]) -> Mark | None:
        """The row as a mark, or None when it isn't one this engine can read."""
        texts = [row.get(k) for k in ("id", "ts", "date", "item", "verdict", "title", "note", "surface")]
        if not all(isinstance(t, str) for t in texts) or row.get("verdict") not in VERDICTS:
            return None
        if not _ID_RE.fullmatch(row["id"]) or when(row["ts"]) is None:
            return None
        return cls(
            id=row["id"],
            ts=row["ts"],
            date=row["date"],
            item=row["item"],
            verdict=row["verdict"],
            title=row["title"],
            note=row["note"],
            private=row.get("private") is not False,  # missing or odd: private
            surface=row["surface"],
        )


def when(ts: str) -> _dt.datetime | None:
    try:
        at = _dt.datetime.fromisoformat(ts)
    except ValueError:
        return None
    return at if at.tzinfo else at.replace(tzinfo=_dt.UTC)


def marks_path(vault: Path, env: Mapping[str, str]) -> Path:
    return owner_dir(env) / f"item-feedback-{vault_key(vault)}.jsonl"


def look_up(vault: Path, daily: Path, tag: str | None) -> tuple[str, str, bool]:
    """(item, title, private) of the task ``tag`` in ``daily``, or of the briefing itself when it is None.

    Raises ValueError when no open or done task there, at any depth, has the tag. Never gives a task an id."""
    if tag is None:
        return BRIEFING, f"Briefing of {daily.stem.removeprefix('action-items-')}", False
    from scout.action_items.parser import parse_lines
    from scout.action_items.titles import plain_title
    from scout.item_privacy import ItemPrivacy

    want = tag.strip().strip("[]").removeprefix("#").upper()
    lines = daily.read_text(encoding="utf-8").splitlines()
    rows = [row for item in parse_lines(lines) for row in (item, *item.subtasks)]
    found = next((r for r in rows if want and (r.short_prefix or "").upper() == want), None)
    if found is None:
        raise ValueError(f"no item [#{want}] in {daily.name}")
    try:
        private = ItemPrivacy(vault, daily, lines).private(found)
    except Exception:  # noqa: BLE001 - what can't be checked is private
        private = True
    return want, plain_title(found.raw_line, limit=TITLE_MAX), private


def handled_path(vault: Path) -> Path:
    return vault / ".scout-logs" / HANDLED_NAME


@contextmanager
def _locked(path: Path) -> Iterator[None]:
    """One press at a time: each rewrites the file. The lock is on the owner folder, so there is no lock file."""
    import fcntl

    path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
    fd = os.open(path.parent, os.O_RDONLY | os.O_DIRECTORY | os.O_CLOEXEC)
    try:
        fcntl.flock(fd, fcntl.LOCK_EX)
        yield
    finally:
        os.close(fd)


def _marks(path: Path) -> list[Mark]:
    return [m for row in _read(path)[0] if (m := Mark.from_row(row)) is not None]


def _newest(marks: Sequence[Mark]) -> dict[tuple[str, str], Mark]:
    """The mark that stands for each (date, item): the last one written."""
    return {(m.date, m.item): m for m in marks}


def record(
    vault: Path,
    env: Mapping[str, str],
    *,
    date: _dt.date,
    item: str,
    verdict: str,
    title: str,
    note: str = "",
    private: bool,
    surface: str = "scoutctl",
    now: _dt.datetime,
) -> Mark | None:
    """Write the owner's mark; None when the one that stands already says this. The caller checks it is the owner.

    A press without a note keeps the note of the same verdict. Raises OSError when the file can't be read or written:
    a file that can't be read is never replaced."""
    path = marks_path(vault, env)
    with _locked(path):
        if path.exists():
            path.read_bytes()  # raises here, where _read would call an unreadable file empty
        marks = _marks(path)
        standing = _newest(marks).get((date.isoformat(), item))
        if standing is None and verdict == CLEARED:
            return None
        if standing is not None and standing.verdict == verdict and note in ("", standing.note):
            return None
        mark = Mark(
            id=f"fb-{secrets.token_hex(6)}",
            ts=now.isoformat(),
            date=date.isoformat(),
            item=item,
            verdict=verdict,
            title=title,
            note=note,
            private=private,
            surface=surface,
        )
        floor = now - _dt.timedelta(days=KEEP_DAYS)
        kept = [m for m in marks if (at := when(m.ts)) is not None and at >= floor]
        # A mark taken back leaves only that it was: its words, and those of the marks before it, go.
        if verdict == CLEARED:
            kept = [m for m in kept if (m.date, m.item) != (mark.date, mark.item)]
        text = "".join(json.dumps(asdict(m), ensure_ascii=False) + "\n" for m in (*kept, mark))
        safe_write.atomic_write_text(path, text, mode=0o600)
    if verdict != CLEARED:
        ref = f"{mark.date}/{item}"
        append_signal_once(Signal(ts=now, kind="item-feedback", surface=surface, ref=ref), vault=vault, env=env)
    return mark


def handled_ids(vault: Path) -> set[str]:
    return {r["id"] for r in _read(handled_path(vault))[0] if isinstance(r.get("id"), str)}


def standing(vault: Path, env: Mapping[str, str], *, since: _dt.datetime) -> list[tuple[Mark, bool]]:
    """Each mark that stands and was made since ``since``, oldest first, with whether a run handled it."""
    done = handled_ids(vault)
    marks = [m for m in _newest(_marks(marks_path(vault, env))).values() if m.verdict != CLEARED]
    kept = [m for m in marks if (at := when(m.ts)) is not None and at >= since]
    return [(m, m.id in done) for m in sorted(kept, key=lambda m: m.ts)]


def mark_handled(vault: Path, env: Mapping[str, str], ids: Sequence[str], *, now: _dt.datetime) -> int:
    """Record that a run handled these marks; how many were new. ValueError for an id no mark has."""
    known = {m.id for m in _marks(marks_path(vault, env))}
    unknown = [i for i in ids if i not in known]
    if unknown:
        raise ValueError(f"no such mark: {', '.join(unknown)}")
    new = [i for i in dict.fromkeys(ids) if i not in handled_ids(vault)]
    path = handled_path(vault)
    path.parent.mkdir(parents=True, exist_ok=True)
    with safe_write.open_append(path, mode=0o600, binary=True) as f:
        f.write("".join(json.dumps({"id": i, "ts": now.isoformat()}) + "\n" for i in new).encode())
    return len(new)
