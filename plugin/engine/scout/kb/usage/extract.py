"""Extract KB reads and file writes from one Claude Code transcript, resuming from a byte checkpoint."""

from __future__ import annotations

import hashlib
import json
import os
import re
from collections.abc import Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from scout.kb.usage.match import KB_READ_RE, command_kb_paths, vault_rel
from scout.sessions.model import parse_iso

REASON_MAX = 200
_HEAD_CHECK_BYTES = 4096
_TS_RE = re.compile(rb'"timestamp"\s*:\s*"([^"]+)"')
_WRITE_TOOLS = frozenset({"Write", "Edit", "MultiEdit"})


@dataclass(frozen=True)
class Read:
    session: str
    tool_use_id: str
    page: str
    at: str
    subagent: bool
    reason: str | None


@dataclass(frozen=True)
class Write:
    session: str
    tool_use_id: str
    path: str  # vault-relative inside the roots, else absolute
    at: str


@dataclass(frozen=True)
class FileMark:
    dev: int
    ino: int
    size: int
    mtime_ns: int
    offset: int  # end of the last complete line consumed
    head_sha1: str  # SHA-1 of the first min(4096, offset) bytes
    last_text: str | None  # ``reason_line`` of the last assistant text seen, carried across resumes


@dataclass(frozen=True)
class Extract:
    reads: list[Read]
    writes: list[Write]
    mark: FileMark | None  # None when the file was unreadable
    first_at: str | None = None  # timestamp of the first row with a valid one in the consumed range


def reason_line(text: str | None) -> str | None:
    """The first non-blank line of ``text``, whitespace collapsed, cut at ``REASON_MAX`` characters."""
    if not text:
        return None
    for line in text.splitlines():
        collapsed = " ".join(line.split())
        if collapsed:
            return collapsed[:REASON_MAX]
    return None


def _valid_ts(ts: Any) -> bool:
    return isinstance(ts, str) and parse_iso(ts) is not None


def _decode(line: bytes) -> dict[str, Any] | None:
    try:
        obj = json.loads(line.decode("utf-8", "replace"))
    except json.JSONDecodeError:
        return None
    return obj if isinstance(obj, dict) else None


def _blocks(obj: dict[str, Any]) -> list[dict[str, Any]]:
    msg = obj.get("message")
    content = msg.get("content") if isinstance(msg, dict) else None
    return [b for b in content if isinstance(b, dict)] if isinstance(content, list) else []


def _start(path: Path, st: os.stat_result, mark: FileMark | None) -> int | None:
    """Where to read from: the mark's offset when it still describes this file, else 0.

    None when nothing changed since the mark. Mirrors ``scout.sessions.transcript._route``/``_tail``.
    """
    if mark is None:
        return 0
    if (mark.dev, mark.ino, mark.size, mark.mtime_ns) == (st.st_dev, st.st_ino, st.st_size, st.st_mtime_ns):
        return None
    if (mark.dev, mark.ino) == (st.st_dev, st.st_ino) and st.st_size > mark.size:
        with path.open("rb") as f:
            head = f.read(min(_HEAD_CHECK_BYTES, mark.offset))
        if hashlib.sha1(head).hexdigest() == mark.head_sha1:
            return mark.offset
    return 0


def extract_file(
    path: Path,
    *,
    session: str,
    subagent: bool,
    origin_cwd: Path,
    roots: Sequence[Path],
    mark: FileMark | None,
    fallback_reason: str | None = None,
) -> Extract:
    """KB reads and writes in ``path`` after ``mark`` (the whole file when the mark no longer fits)."""
    try:
        st = path.stat()
        start = _start(path, st, mark)
        if start is None:
            return Extract([], [], mark)
        with path.open("rb") as f:
            f.seek(start)
            data = f.read(max(st.st_size - start, 0))
            end = data.rfind(b"\n") + 1
            offset = start + end
            f.seek(0)
            head = f.read(min(_HEAD_CHECK_BYTES, offset))
    except OSError:
        return Extract([], [], None)

    reads: list[Read] = []
    writes: list[Write] = []
    last_text = mark.last_text if mark is not None and start else None
    first_at: str | None = None
    for line in data[:end].split(b"\n"):
        if first_at is None and (m := _TS_RE.search(line)):
            stamp = m.group(1).decode("utf-8", "replace")
            if _valid_ts(stamp):
                first_at = stamp
        # Decode only what can matter: a tool call, or an assistant row's text (a user row's big
        # tool_result text is skipped undecoded).
        if b'"tool_use"' not in line and not (b'"text"' in line and b'"assistant"' in line):
            continue
        obj = _decode(line)
        if obj is None or obj.get("type") != "assistant":
            continue
        ts = obj.get("timestamp")
        at = ts if _valid_ts(ts) else None
        raw_cwd = obj.get("cwd")
        cwd = Path(raw_cwd) if isinstance(raw_cwd, str) and raw_cwd else origin_cwd
        for block in _blocks(obj):
            kind = block.get("type")
            if kind == "text":
                text = block.get("text")
                if isinstance(text, str):
                    last_text = text
                continue
            if kind != "tool_use" or at is None:
                continue
            tid, name, inp = block.get("id"), block.get("name"), block.get("input")
            if not isinstance(tid, str) or not isinstance(inp, dict):
                continue
            if name in _WRITE_TOOLS:
                raw = inp.get("file_path")
                rel = vault_rel(raw, cwd, roots)
                if rel is not None:
                    writes.append(Write(session, tid, rel, at))
                elif isinstance(raw, str) and raw:
                    p = Path(raw).expanduser()
                    writes.append(Write(session, tid, str(p if p.is_absolute() else cwd / p), at))
                continue
            if name == "Read":
                from scout.kb.raw_read import is_kb_note_path

                rel = vault_rel(inp.get("file_path"), cwd, roots)
                pages = [rel] if rel is not None and is_kb_note_path(rel) else []
                described = None
            elif name == "Bash":
                command = inp.get("command")
                if not isinstance(command, str) or not KB_READ_RE.search(command):
                    continue
                pages = command_kb_paths(command, cwd, roots)
                described = inp.get("description")
                described = described if isinstance(described, str) else None
            else:
                continue
            reason = reason_line(described or last_text or fallback_reason)
            reads.extend(Read(session, tid, page, at, subagent, reason) for page in pages)

    new_mark = FileMark(
        st.st_dev,
        st.st_ino,
        st.st_size,
        st.st_mtime_ns,
        offset,
        hashlib.sha1(head).hexdigest(),
        reason_line(last_text),  # all a resume needs, and at most REASON_MAX characters in the state
    )
    return Extract(reads, writes, new_mark, first_at)
