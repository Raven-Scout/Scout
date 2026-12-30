"""Claude Code transcripts as ``scoutctl try`` items: one per session, from its first real prompt.

Transcripts are read-only and bounded: the head is scanned for at most 20 user prompts (and
512 KB), the tail is the last 256 KB. A session whose last assistant text ends in ``?`` is
``session_open`` (it ended on a question); anything else is ``session_ask``.
"""

from __future__ import annotations

import json
import os
import re
import time
from collections.abc import Iterator
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path
from typing import Any, BinaryIO

from scout.first_run.model import TRY_MARKER, Item, MineContext, SourceReport, cannot_list
from scout.first_run.redact import clip, redact, redact_path, scrub
from scout.sessions.cli_home import project_path_from_dirname, transcript_paths

_HEAD_PROMPTS = 20
_HEAD_BYTES = 512 * 1024
_LINE_CAP = 256 * 1024
_TAIL_BYTES = 256 * 1024
_MIN_PROMPT_CHARS = 15
_REF_CHARS = 60
_REPEAT_KEY_CHARS = 60
HOME_PROJECT = "home"  # the project name of work done in the home folder itself


@dataclass(frozen=True)
class _Session:
    path: Path
    at: datetime
    cwd: Path
    project: str
    prompt: str | None


_UUID_FILE = re.compile(r"[0-9A-Fa-f-]{8,40}\.jsonl")


def _display_path(path: Path, ctx: MineContext) -> str:
    """The transcript path with the home directory masked. Its uuid file name is structure, not a secret."""
    try:
        parts = ["~", *path.parent.relative_to(ctx.home).parts]
    except ValueError:
        parts = [*path.parent.parts]
    name = path.name if _UUID_FILE.fullmatch(path.name) else redact(path.name, home=ctx.home)
    return f"{redact_path(parts, home=ctx.home)}/{name}"


def _display_folder(path: Path, ctx: MineContext) -> str:
    try:
        return redact_path(["~", *path.relative_to(ctx.home).parts], home=ctx.home)
    except ValueError:
        return redact_path([*path.parts], home=ctx.home)


def _row(raw: bytes) -> dict[str, Any] | None:
    try:
        obj = json.loads(raw)
    except (ValueError, RecursionError):  # JSONDecodeError and UnicodeDecodeError are ValueErrors
        return None
    return obj if isinstance(obj, dict) else None


def _content(obj: dict[str, Any]) -> Any:
    msg = obj.get("message")
    return msg.get("content") if isinstance(msg, dict) else obj.get("content")


def _texts_of(content: Any) -> list[str]:
    """The text of a string, or of each text block of a block list; tool results and junk are ignored."""
    if isinstance(content, str):
        return [content]
    if isinstance(content, list):
        return [
            b["text"]
            for b in content
            if isinstance(b, dict) and b.get("type") == "text" and isinstance(b.get("text"), str)
        ]
    return []


def _is_real_prompt(text: str) -> bool:
    text = text.strip()
    return len(text) >= _MIN_PROMPT_CHARS and not text.startswith(("/", "<"))


def _skip_rest_of_line(f: BinaryIO, read: int) -> int:
    """Consume the remainder of an over-long line in chunks, stopping at the byte budget. Returns bytes read."""
    while read < _HEAD_BYTES:
        chunk = f.readline(_LINE_CAP)
        read += len(chunk)
        if not chunk or chunk.endswith(b"\n"):
            break
    return read


def _scan_head(path: Path) -> tuple[str | None, str | None]:
    """(recorded cwd, first real user prompt) from a bounded head read: <= 512 KB, <= 20 user prompts."""
    cwd: str | None = None
    prompt: str | None = None
    seen = read = 0
    with path.open("rb") as f:
        while seen < _HEAD_PROMPTS and read < _HEAD_BYTES and (cwd is None or prompt is None):
            raw = f.readline(_LINE_CAP)
            if not raw:
                break
            read += len(raw)
            if not raw.endswith(b"\n") and len(raw) >= _LINE_CAP:
                read = _skip_rest_of_line(f, read)
                continue  # an over-long row is never parsed
            obj = _row(raw)
            if obj is None:
                continue
            if cwd is None and isinstance(obj.get("cwd"), str) and obj["cwd"]:
                cwd = obj["cwd"]
            if prompt is not None or obj.get("type") not in ("user", "human"):
                continue
            if obj.get("isMeta") is True or obj.get("isSidechain") is True:
                continue
            texts = [t for t in _texts_of(_content(obj)) if t.strip()]
            if not texts:
                continue
            seen += 1
            prompt = next((t.strip() for t in texts if _is_real_prompt(t)), None)
    return cwd, prompt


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
    """True for Scout's own folders (see :func:`_scouts`), and for a folder where that can't be told."""
    return _scouts(cwd, vault) is not False


def _scouts(cwd: Path, vault: Path) -> bool | None:
    """Whether ``cwd`` is the Scout vault or under it, under a folder with scout-config.yaml, or under a seed folder an
    earlier ``try`` wrote. None when that can't be told: the folder is locked, isn't a possible path, or loops."""
    try:
        resolved = cwd.resolve()
        vaults = {vault, vault.resolve()}
        for d in (cwd, resolved, *resolved.parents):
            if d in vaults or (d / "scout-config.yaml").exists() or (d / TRY_MARKER).exists():
                return True
    except (OSError, ValueError, RuntimeError):
        return None
    return False


def _locked_part(cwd: Path) -> Path:
    """The outermost folder on the way to ``cwd`` that can't be listed (``cwd`` itself when none can be found)."""
    for d in reversed([cwd, *cwd.parents]):
        if cannot_list(d):
            return d
    return cwd


def same_folder(a: Path, b: Path) -> bool:
    try:
        return a == b or a.samefile(b)
    except (OSError, ValueError):
        return False


def _repo_name(cwd: Path, home: Path) -> str:
    """The repository a directory belongs to: a worktree reports its main repo, no git means the dir name.

    The home folder itself (no repo, or a dotfiles one) gets a neutral name: its own is the account name.
    """
    if same_folder(cwd, home):
        return HOME_PROJECT
    try:
        for d in (cwd, *cwd.parents):
            dot_git = d / ".git"
            if dot_git.is_dir():
                return HOME_PROJECT if same_folder(d, home) else d.name
            if dot_git.is_file():
                with dot_git.open("rb") as f:
                    first = f.readline(2048).decode("utf-8", "replace").strip()
                if first.startswith("gitdir:"):
                    for anc in Path(first.removeprefix("gitdir:").strip()).parents:
                        if anc.name == ".git":
                            return HOME_PROJECT if same_folder(anc.parent, home) else anc.parent.name or d.name
                return d.name
    except OSError:
        pass
    return cwd.name or "(unknown)"


def _sessions(ctx: MineContext, passed_over: list[Path] | None = None) -> Iterator[_Session]:
    """In-window, non-sidechain, non-Scout-vault transcripts, newest first. Stops at the deadline.

    A session whose folder can't be checked is left out, and the locked folder in its way is added to ``passed_over``.
    """
    horizon = ctx.now.timestamp() - ctx.days * 86400
    found: list[tuple[float, Path]] = []
    for path in transcript_paths(ctx.claude_home).values():
        if path.name.startswith("agent-") or "subagents" in path.parts:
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
        try:
            recorded, prompt = _scan_head(path)
        except OSError:
            continue
        cwd = Path(recorded or project_path_from_dirname(path.parent.name))
        scouts = _scouts(cwd, ctx.vault)
        if scouts is None and passed_over is not None and (locked := _locked_part(cwd)) not in passed_over:
            passed_over.append(locked)
        if scouts is not False:
            continue
        yield _Session(
            path=path,
            at=datetime.fromtimestamp(mtime, tz=UTC),
            cwd=cwd,
            project=_repo_name(cwd, ctx.home),
            prompt=prompt,
        )


def session_cwds(ctx: MineContext) -> list[Path]:
    """Distinct recorded working directories of in-window sessions that still exist, newest first."""
    out: list[Path] = []
    for s in _sessions(ctx):
        if s.cwd not in out and os.path.isdir(s.cwd):
            out.append(s.cwd)
    return out


def _repeat_key(project: str, prompt: str) -> tuple[str, str]:
    return project, " ".join(prompt.lower().split())[:_REPEAT_KEY_CHARS]


def mine_sessions(ctx: MineContext) -> SourceReport:
    root = ctx.claude_home / "projects"
    if cannot_list(root):
        counts = {"sessions": 0, "projects": 0}
        return SourceReport(name="sessions", items=[], counts=counts, unreadable=[_display_folder(root, ctx)])
    groups: dict[tuple[str, str], list[tuple[_Session, str]]] = {}
    passed_over: list[Path] = []
    for s in _sessions(ctx, passed_over):
        if s.prompt is not None:
            groups.setdefault(_repeat_key(s.project, s.prompt), []).append((s, s.prompt))

    items: list[Item] = []
    for members in groups.values():
        session, prompt = max(members, key=lambda m: m[0].at)
        is_open = False  # past the deadline the tail isn't read: the session counts as an ask
        if time.monotonic() <= ctx.deadline:
            try:
                is_open = _ends_on_question(session.path, session.path.stat().st_size)
            except OSError:
                pass
        text = scrub(prompt, home=ctx.home)
        if text is None:
            continue
        items.append(
            Item(
                project=clip(redact(session.project, home=ctx.home), 80),
                kind="session_open" if is_open else "session_ask",
                text=text,
                ref=f'session "{clip(text, _REF_CHARS)}"',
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
        unreadable=[
            *(_display_folder(d, ctx) for d in sorted(root.glob("*")) if cannot_list(d)),
            *(_display_folder(d, ctx) for d in passed_over),
        ],
    )
