"""The KB usage ledger (append-only JSONL) and the extractor's checkpoint state."""

from __future__ import annotations

import json
from collections.abc import Iterable
from dataclasses import asdict, dataclass
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any, Literal

from scout import safe_write
from scout.kb.usage.extract import FileMark, Read
from scout.sessions._atomic import atomic_write_text
from scout.sessions.model import parse_iso

LEDGER_NAME = "kb-usage.jsonl"
STATE_NAME = "kb-usage.state.json"
RETENTION = timedelta(days=365)
ROW_SCHEMA = 1
_COMPACT_TRIES = 3


@dataclass(frozen=True)
class Work:
    session: str
    project: str
    how: Literal["wrote", "repo"]
    detail: list[str]  # the written paths, or [repo folder]
    at: str


@dataclass(frozen=True)
class SessionRow:
    session: str
    kind: str  # "run:<mode>" or "owner:<repo>"


@dataclass
class Ledger:
    reads: list[Read]
    works: list[Work]
    kinds: dict[str, str]
    skipped: int


@dataclass
class UsageState:
    marks: dict[str, FileMark]  # keyed by absolute transcript path
    sessions: dict[str, str]  # session id -> first_at
    compacted_at: str | None


def _encode(kind: str, row: Read | Work | SessionRow) -> bytes:
    doc = {"row": kind, "v": ROW_SCHEMA, **asdict(row)}
    return (json.dumps(doc, sort_keys=True) + "\n").encode("utf-8")


def append_rows(cache_dir: Path, reads: Iterable[Read], works: Iterable[Work], sessions: Iterable[SessionRow]) -> None:
    """Append rows, one ``O_APPEND`` write per line, to a 0600 file. Raises OSError when it cannot."""
    lines = [_encode("read", r) for r in reads]
    lines += [_encode("work", w) for w in works]
    lines += [_encode("session", s) for s in sessions]
    if not lines:
        return
    cache_dir.mkdir(parents=True, exist_ok=True)
    with safe_write.open_append(cache_dir / LEDGER_NAME, mode=0o600, binary=True) as fh:
        for line in lines:
            fh.write(line)
            fh.flush()  # the handle is buffered: flush so each line is exactly one write(2)


def _is_str(obj: dict[str, Any], *keys: str) -> bool:
    return all(isinstance(obj.get(k), str) for k in keys)


def _build(kind: str, obj: dict[str, Any]) -> Read | Work | SessionRow | None:
    """The row ``obj`` describes, or None when a field is missing or mistyped."""
    if kind == "session":
        return SessionRow(obj["session"], obj["kind"]) if _is_str(obj, "session", "kind") else None
    if not _is_str(obj, "session", "at") or parse_iso(obj["at"]) is None:
        return None
    if kind == "read":
        reason = obj.get("reason")
        ok = _is_str(obj, "tool_use_id", "page") and isinstance(obj.get("subagent"), bool)
        if not ok or not (reason is None or isinstance(reason, str)):
            return None
        return Read(obj["session"], obj["tool_use_id"], obj["page"], obj["at"], obj["subagent"], reason)
    detail = obj.get("detail")
    ok = _is_str(obj, "project") and obj.get("how") in ("wrote", "repo")
    if not ok or not isinstance(detail, list) or not all(isinstance(d, str) for d in detail):
        return None
    return Work(obj["session"], obj["project"], obj["how"], detail, obj["at"])


def _classify(line: str) -> tuple[str, Read | Work | SessionRow | None]:
    """``("bad", None)`` for an unusable line, ``("future", None)`` for a row this version doesn't know."""
    try:
        obj = json.loads(line)
    except ValueError:
        return "bad", None
    if not isinstance(obj, dict):
        return "bad", None
    kind = obj.get("row")
    if obj.get("v") != ROW_SCHEMA or kind not in ("read", "work", "session"):
        return "future", None
    row = _build(kind, obj)
    return (kind, row) if row is not None else ("bad", None)


def _key(row: Read | Work | SessionRow) -> tuple[str, ...]:
    if isinstance(row, Read):
        return "read", row.session, row.tool_use_id, row.page
    if isinstance(row, Work):
        return "work", row.session, row.project, row.how
    return "session", row.session


def _when(row: Read | Work) -> datetime:
    return parse_iso(row.at) or datetime.min.replace(tzinfo=UTC)  # a built row's ``at`` always parses


def _snapshot(path: Path) -> tuple[bytes, int]:
    data = path.read_bytes()
    return data, len(data)


def _text_lines(data: bytes) -> list[str]:
    return [ln for ln in data.decode("utf-8", "replace").split("\n") if ln.strip()]


def read_ledger(cache_dir: Path, *, since: datetime | None = None) -> Ledger:
    """The ledger's rows with ``at >= since``, first row wins per dedupe key.

    A bad line, an unknown ``v`` or ``row`` counts in ``skipped``; nothing raises.
    """
    out = Ledger([], [], {}, 0)
    try:
        data, _ = _snapshot(cache_dir / LEDGER_NAME)
    except OSError:
        return out
    seen: set[tuple[str, ...]] = set()
    for line in _text_lines(data):
        kind, row = _classify(line)
        if row is None:
            out.skipped += 1
            continue
        key = _key(row)
        if key in seen:
            continue
        seen.add(key)
        if isinstance(row, SessionRow):
            out.kinds[row.session] = row.kind
            continue
        if since is not None and _when(row) < since:
            continue
        if isinstance(row, Read):
            out.reads.append(row)
        else:
            out.works.append(row)
    return out


def compact(cache_dir: Path, *, now: datetime) -> int:
    """Rewrite the ledger without rows older than ``RETENTION`` and without duplicates; return the rows dropped.

    Dropped too: unparseable lines, rows whose ``at`` doesn't parse, and session rows no kept row refers
    to. Kept verbatim: rows with an unknown ``v`` or ``row`` (a newer version wrote them). The new file
    is written beside the ledger and renamed over it (0600). A line appended between the snapshot and
    the rename is lost, so the file's size is re-checked first and the compaction is retried, then given
    up (returning 0, ledger untouched) if it keeps growing; only an append in the instant between that
    check and the rename can still be lost. Returns 0 when the ledger can't be read or written.
    """
    path = cache_dir / LEDGER_NAME
    for _ in range(_COMPACT_TRIES):
        try:
            data, size = _snapshot(path)
            if path.stat().st_size == size:
                break
        except OSError:
            return 0
    else:
        return 0
    cutoff = now - RETENTION
    entries: list[tuple[str, Read | Work | SessionRow | None, str]] = []
    dropped = 0
    seen: set[tuple[str, ...]] = set()
    referenced: set[str] = set()
    for line in _text_lines(data):
        kind, row = _classify(line)
        if kind == "bad":
            dropped += 1
        elif row is None:
            entries.append((kind, None, line))
        elif _key(row) in seen:
            dropped += 1
        elif isinstance(row, SessionRow):
            seen.add(_key(row))
            entries.append((kind, row, line))
        elif _when(row) < cutoff:
            dropped += 1
        else:
            seen.add(_key(row))
            referenced.add(row.session)
            entries.append((kind, row, line))
    kept = []
    for _kind, row, line in entries:
        if isinstance(row, SessionRow) and row.session not in referenced:
            dropped += 1
        else:
            kept.append(line)
    if not dropped:
        return 0
    try:
        atomic_write_text(path, "".join(f"{ln}\n" for ln in kept))
    except OSError:
        return 0
    return dropped


def _mark(raw: Any) -> FileMark | None:
    if not isinstance(raw, dict):
        return None
    nums: list[Any] = [raw.get(k) for k in ("dev", "ino", "size", "mtime_ns", "offset")]
    head, last = raw.get("head_sha1"), raw.get("last_text")
    if not all(type(n) is int for n in nums) or not isinstance(head, str):
        return None
    if not (last is None or isinstance(last, str)):
        return None
    dev, ino, size, mtime_ns, offset = (int(n) for n in nums)
    return FileMark(dev, ino, size, mtime_ns, offset, head, last)


def load_state(cache_dir: Path) -> UsageState:
    """The saved state; a missing, corrupt or wrong-shape file gives an empty one. A bad mark is dropped."""
    empty = UsageState({}, {}, None)
    try:
        doc = json.loads((cache_dir / STATE_NAME).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return empty
    if not isinstance(doc, dict):
        return empty
    raw_marks, raw_sessions, stamp = doc.get("marks"), doc.get("sessions"), doc.get("compacted_at")
    marks: dict[str, FileMark] = {}
    for key, raw in (raw_marks if isinstance(raw_marks, dict) else {}).items():
        if (mark := _mark(raw)) is not None:
            marks[key] = mark
    sessions = {k: v for k, v in (raw_sessions if isinstance(raw_sessions, dict) else {}).items() if isinstance(v, str)}
    return UsageState(marks, sessions, stamp if isinstance(stamp, str) else None)


def save_state(cache_dir: Path, state: UsageState) -> bool:
    """Write the state in one atomic write; False (never an exception) when it can't."""
    doc = {
        "marks": {k: asdict(m) for k, m in state.marks.items()},
        "sessions": state.sessions,
        "compacted_at": state.compacted_at,
    }
    try:
        atomic_write_text(cache_dir / STATE_NAME, json.dumps(doc, sort_keys=True))
    except OSError:
        return False
    return True
