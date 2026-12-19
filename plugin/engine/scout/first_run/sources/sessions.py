"""Claude Code transcripts as ``scoutctl try`` items: one per session, from its first real prompt.

Transcripts are read-only and bounded: the head is scanned for at most 20 user prompts (and
512 KB), the tail is the last 256 KB. A session whose last assistant text ends in ``?`` is
``session_open`` (it ended on a question); anything else is ``session_ask``.
"""

from __future__ import annotations

import json
import re
import time
from collections.abc import Iterator
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from scout.first_run.model import Item, MineContext, SourceReport
from scout.first_run.redact import clip, redact
from scout.sessions.cli_home import encode_dirname, project_path_from_dirname, transcript_paths
from scout.sessions.transcript import read_transcript_head

_HEAD_PROMPTS = 20
_HEAD_BYTES = 512 * 1024
_LINE_CAP = 256 * 1024
_TAIL_BYTES = 256 * 1024
_MIN_PROMPT_CHARS = 15
_REF_CHARS = 60
_REPEAT_KEY_CHARS = 60


@dataclass(frozen=True)
class _Session:
    path: Path
    at: datetime
    cwd: Path
    project: str


_UUID_FILE = re.compile(r"[0-9A-Fa-f-]{8,40}\.jsonl")


def _display_path(path: Path, ctx: MineContext) -> str:
    """The transcript path with the home directory masked, component by component.

    Whole-path redaction would read ``projects/<encoded-cwd>/<uuid>`` as one opaque token and
    drop it. The uuid file name and Claude Code's encoded-cwd directory are structure, not
    secrets; the encoded home prefix (which spells the username) becomes ``~``. Every other
    component still goes through :func:`redact`.
    """
    enc_home = encode_dirname(str(ctx.home))
    try:
        parts = ["~", *path.relative_to(ctx.home).parts]
    except ValueError:
        parts = [*path.parts]
    shown = []
    for part in parts:
        if _UUID_FILE.fullmatch(part):
            shown.append(part)
        elif part.startswith(enc_home):
            shown.append("-~" + part[len(enc_home) :])
        elif part == path.parent.name:
            shown.append(part if re.fullmatch(r"[A-Za-z0-9-]+", part) else redact(part, home=ctx.home))
        else:
            shown.append(redact(part, home=ctx.home))
    return "/".join(shown).replace("//", "/")


def _row(raw: bytes) -> dict[str, Any] | None:
    try:
        obj = json.loads(raw)
    except (ValueError, RecursionError):  # JSONDecodeError and UnicodeDecodeError are ValueErrors
        return None
    return obj if isinstance(obj, dict) else None


def _content(obj: dict[str, Any]) -> Any:
    msg = obj.get("message")
    return msg.get("content") if isinstance(msg, dict) else obj.get("content")


def _text_of(content: Any) -> str:
    """The text of a string or the text blocks of a block list; tool results and junk are ignored."""
    if isinstance(content, str):
        return content
    if isinstance(content, list):
        parts = [
            b["text"]
            for b in content
            if isinstance(b, dict) and b.get("type") == "text" and isinstance(b.get("text"), str)
        ]
        return "\n".join(parts)
    return ""


def _is_real_prompt(text: str) -> bool:
    text = text.strip()
    return len(text) >= _MIN_PROMPT_CHARS and not text.startswith(("/", "<"))


def _first_prompt(path: Path) -> str | None:
    """The first real user prompt among the first 20 user prompts of the head, else None."""
    seen = read = 0
    with path.open("rb") as f:
        while seen < _HEAD_PROMPTS and read < _HEAD_BYTES:
            raw = f.readline(_LINE_CAP)
            if not raw:
                break
            read += len(raw)
            obj = _row(raw)
            if obj is None or obj.get("type") not in ("user", "human") or obj.get("isMeta") is True:
                continue
            text = _text_of(_content(obj))
            if not text.strip():
                continue
            seen += 1
            if _is_real_prompt(text):
                return text.strip()
    return None


def _ends_on_question(path: Path, size: int) -> bool:
    """Whether the last assistant text block within the final 256 KB ends with ``?``."""
    start = max(0, size - _TAIL_BYTES)
    with path.open("rb") as f:
        f.seek(start)
        data = f.read(_TAIL_BYTES)
    lines = data.split(b"\n")
    if start > 0:
        lines = lines[1:]  # the first line is probably cut in half
    for raw in reversed(lines):
        obj = _row(raw) if raw.strip() else None
        if obj is None or obj.get("type") != "assistant":
            continue
        content = _content(obj)
        blocks = content if isinstance(content, list) else []
        texts = [
            b["text"]
            for b in blocks
            if isinstance(b, dict) and b.get("type") == "text" and isinstance(b.get("text"), str)
        ]
        if texts:
            return texts[-1].rstrip().endswith("?")
    return False


def _excluded(cwd: Path, vault: Path) -> bool:
    try:
        if cwd == vault or cwd.resolve() == vault.resolve():
            return True
        return (cwd / "scout-config.yaml").exists()
    except OSError:
        return False


def _sessions(ctx: MineContext) -> Iterator[_Session]:
    """In-window, non-subagent, non-Scout-vault transcripts, newest first. Stops at the deadline."""
    horizon = ctx.now.timestamp() - ctx.days * 86400
    found: list[tuple[float, Path]] = []
    for path in transcript_paths(ctx.claude_home).values():
        if "subagents" in path.parts:
            continue
        try:
            mtime = path.stat().st_mtime
        except OSError:
            continue
        if mtime >= horizon:
            found.append((mtime, path))
    found.sort(key=lambda t: t[0], reverse=True)
    for mtime, path in found:
        if time.monotonic() > ctx.deadline:
            return
        head = read_transcript_head(path)
        cwd = Path(head.recorded_cwd or project_path_from_dirname(path.parent.name))
        if _excluded(cwd, ctx.vault):
            continue
        yield _Session(path=path, at=datetime.fromtimestamp(mtime, tz=UTC), cwd=cwd, project=cwd.name or "(unknown)")


def session_cwds(ctx: MineContext) -> list[Path]:
    """Distinct recorded working directories of in-window sessions that still exist, newest first."""
    out: list[Path] = []
    for s in _sessions(ctx):
        if s.cwd not in out and s.cwd.is_dir():
            out.append(s.cwd)
    return out


def _repeat_key(project: str, prompt: str) -> tuple[str, str]:
    return project, " ".join(prompt.lower().split())[:_REPEAT_KEY_CHARS]


def mine_sessions(ctx: MineContext) -> SourceReport:
    groups: dict[tuple[str, str], list[tuple[_Session, str]]] = {}
    for s in _sessions(ctx):
        try:
            prompt = _first_prompt(s.path)
        except OSError:
            continue
        if prompt is not None:
            groups.setdefault(_repeat_key(s.project, prompt), []).append((s, prompt))

    items: list[Item] = []
    for members in groups.values():
        session, prompt = max(members, key=lambda m: m[0].at)
        try:
            is_open = _ends_on_question(session.path, session.path.stat().st_size)
        except OSError:
            is_open = False
        text = clip(redact(prompt, home=ctx.home))
        items.append(
            Item(
                project=clip(redact(session.project, home=ctx.home), 80),
                kind="session_open" if is_open else "session_ask",
                text=text,
                ref=f'session "{clip(redact(prompt, home=ctx.home), _REF_CHARS)}"',
                at=session.at,
                path=_display_path(session.path, ctx),
                repeats=len(members),
            )
        )
    items.sort(key=lambda i: i.at, reverse=True)
    sessions = sum(i.repeats for i in items)
    return SourceReport(
        name="sessions",
        items=items,
        counts={"sessions": sessions, "projects": len({i.project for i in items})},
    )
