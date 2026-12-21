"""Markdown notes as ``scoutctl try`` items: open checkboxes, TODO/Next lines and "Next" sections.

Roots are the user's Obsidian vaults, conventional notes folders, Claude Code memory files and the
``TODO.md``-style files at the top of each repo. Everything is read-only; unreadable or oversized files are
skipped, never fatal.
"""

from __future__ import annotations

import json
import os
import re
import time
from collections.abc import Iterator
from datetime import UTC, datetime, timedelta
from pathlib import Path

from scout.first_run.model import Item, Kind, MineContext, SourceReport
from scout.first_run.redact import clip, redact
from scout.first_run.sources.git import _shown, repo_name
from scout.first_run.sources.sessions import _excluded

NOTES_DAYS = 60
MAX_FILES = 2000
_MAX_FILE_BYTES = 1_000_000
_MAX_ITEMS_PER_FILE = 30
_MAX_SECTION_BULLETS = 10
_SKIP_DIRS = {"archive", "node_modules", "templates"}  # plus every dot-directory (.trash, .obsidian, .git…)
_NOTE_DIRS = (("notes",), ("Notes",), ("Documents", "Notes"))
_REPO_FILES = ("TODO.md", "IDEAS.md", "ROADMAP.md", "BACKLOG.md", "NEXT.md")

_BULLET = r"(?:[-*+]|\d+[.)])"
_CHECKBOX = re.compile(rf"^\s*(?:>\s*)*{_BULLET}\s+\[([ xX])\]\s*(.*)$")
_CALLOUT = re.compile(r"^\s*>\s*\[!(?:todo|task)\][-+]?\s*(.*)$", re.IGNORECASE)
_LEAD = rf"^\s*(?:>\s*)*(?:{_BULLET}\s+)?"
_TODO = re.compile(_LEAD + r"(?:TODO|FIXME)\b\s*:\s*(\S.*)$")
_NEXT = re.compile(_LEAD + r"(?:next(?: up)?|up next|ideas?)\s*:\s*(\S.*)$", re.IGNORECASE)
_HEADING = re.compile(r"^\s{0,3}(#{1,6})\s+(.*?)\s*#*\s*$")
_NEXT_HEADING = re.compile(r"^(?:next(?: up)?|up next|to-?do|todos?|backlog|ideas?)\b", re.IGNORECASE)
_PLAIN_BULLET = re.compile(rf"^\s*{_BULLET}\s+(\S.*)$")
_FENCE = re.compile(r"^\s*(?:```|~~~)")


def _same(a: Path, b: Path) -> bool:
    try:
        return a.samefile(b)
    except OSError:
        return False


_Key = tuple[int, int]


def _key(path: Path, cache: dict[Path, _Key | None]) -> _Key | None:
    """``(st_dev, st_ino)`` of ``path`` (symlinks followed), or None when it can't be stat'ed. Memoised in ``cache``."""
    if path not in cache:
        try:
            st = path.stat()
            cache[path] = (st.st_dev, st.st_ino)
        except OSError:
            cache[path] = None
    return cache[path]


def _ancestor_keys(path: Path, cache: dict[Path, _Key | None]) -> list[_Key]:
    """The keys of every folder above ``path`` once symlinks are resolved (filesystem case is the inode's)."""
    try:
        parents = path.resolve().parents
    except OSError:
        return []
    return [k for p in parents if (k := _key(p, cache)) is not None]


def _obsidian_vaults(ctx: MineContext) -> list[Path]:
    cfg = ctx.home / "Library" / "Application Support" / "obsidian" / "obsidian.json"
    try:
        data = json.loads(cfg.read_text(encoding="utf-8", errors="replace"))
        vaults = data["vaults"].values()
        return [Path(v["path"]) for v in vaults if isinstance(v, dict) and isinstance(v.get("path"), str)]
    except (OSError, ValueError, KeyError, AttributeError, TypeError):
        return []


def _claude_memory(ctx: MineContext) -> list[Path]:
    found = [ctx.claude_home / "CLAUDE.md"]
    try:
        found += sorted(ctx.claude_home.glob("projects/*/memory/*.md"))
    except OSError:
        pass
    return found


def _hidden(path: Path, ctx: MineContext) -> bool:
    """True for a path under a dot-folder (relative to home), except anything under the Claude home."""
    for base in (ctx.claude_home, ctx.claude_home.resolve()):
        if path == base or base in path.parents:
            return False
    for home in (ctx.home, ctx.home.resolve()):
        try:
            return any(part.startswith(".") for part in path.relative_to(home).parts)
        except ValueError:
            continue
    return any(part.startswith(".") for part in path.parts)


def _clean(name: str, ctx: MineContext) -> str:
    return clip(redact(name, home=ctx.home), 80)


def note_roots(ctx: MineContext, repo_roots: list[Path]) -> list[tuple[str, Path]]:
    """(project, root) pairs: directories to walk or single files, de-duplicated and never the Scout vault.

    A directory inside another root is dropped (it is walked as part of the outer one), as is a file inside a
    walked directory or one already listed. Paths are compared by inode, so a symlink or a differently-cased
    spelling of the same folder counts once; each file costs one stat per folder above it (no pairwise checks: a
    heavy user has hundreds of Claude memory files).
    """
    dirs: list[tuple[str, Path]] = [(_clean(v.name, ctx), v) for v in _obsidian_vaults(ctx)]
    dirs += [("notes", ctx.home.joinpath(*parts)) for parts in _NOTE_DIRS]
    files: list[tuple[str, Path]] = [("claude-memory", f) for f in _claude_memory(ctx)]
    for repo in repo_roots:
        project = _clean(repo_name(repo, ctx.deadline), ctx)  # a worktree is its main repo, as in the git source
        files += [(project, repo / name) for name in _REPO_FILES]

    cands: list[tuple[str, Path]] = []
    for project, d in dirs:
        try:
            if d.is_dir() and not _hidden(d, ctx) and not _excluded(d, ctx.vault):
                cands.append((project, d))
        except OSError:
            continue
    cache: dict[Path, _Key | None] = {}
    cand_keys = [_key(d, cache) for _, d in cands]
    all_dirs = {k for k in cand_keys if k is not None}
    final: list[tuple[str, Path]] = []
    walked: set[_Key] = set()
    for i, (project, d) in enumerate(cands):
        k = cand_keys[i]
        if k is None or k in cand_keys[:i]:
            continue  # gone, or the same folder as an earlier root
        if any(a in all_dirs for a in _ancestor_keys(d, cache)):
            continue  # inside another root, which walks it
        final.append((project, d))
        walked.add(k)
    listed: set[_Key] = set()
    for project, f in files:
        try:
            if not f.is_file() or _hidden(f, ctx) or _excluded(f.parent, ctx.vault):
                continue
            st = f.stat()
        except OSError:
            continue
        k = (st.st_dev, st.st_ino)
        if k in listed or any(a in walked for a in _ancestor_keys(f, cache)):
            continue  # the same file already listed, or inside a walked directory
        listed.add(k)
        final.append((project, f))
    return final


def _pruned(d: Path, ctx: MineContext) -> bool:
    if d.name.startswith(".") or d.name.lower() in _SKIP_DIRS:
        return True
    return os.path.exists(d / "scout-config.yaml") or _same(d, ctx.vault)


def _markdown_files(root: Path, ctx: MineContext) -> Iterator[Path]:
    if root.is_file():
        yield root
        return
    for current, dirnames, filenames in os.walk(root):
        if time.monotonic() > ctx.deadline:
            return
        here = Path(current)
        dirnames[:] = sorted(d for d in dirnames if not _pruned(here / d, ctx))
        for name in sorted(filenames):
            if name.lower().endswith(".md"):
                yield here / name


def _lines_to_items(text: str) -> list[tuple[int, Kind, str]]:
    """(line number, kind, raw text) for every open item in a note, at most a few per file."""
    out: list[tuple[int, Kind, str]] = []
    in_fence = False
    in_section = False
    level = 0
    bullets = 0
    for number, line in enumerate(text.splitlines(), 1):
        if _FENCE.match(line):
            in_fence = not in_fence
            continue
        if in_fence:
            continue
        heading = _HEADING.match(line)
        if heading:
            depth = len(heading.group(1))
            if in_section and depth > level:
                continue  # a sub-heading stays inside the section
            in_section = bool(_NEXT_HEADING.match(heading.group(2)))
            level = depth
            bullets = 0
            continue
        found: tuple[Kind, str] | None = None
        if m := _CHECKBOX.match(line):
            if m.group(1) == " " and m.group(2).strip():
                found = ("checkbox", m.group(2))
            elif m.group(1) != " ":
                continue  # a finished box is not an open item, whatever else the line says
        elif m := _CALLOUT.match(line):
            found = ("note_line", m.group(1)) if m.group(1).strip() else None
        elif m := _TODO.match(line):
            found = ("note_line", m.group(1))
        elif m := _NEXT.match(line):
            found = ("note_line", m.group(1))
        elif in_section and bullets < _MAX_SECTION_BULLETS and (m := _PLAIN_BULLET.match(line)):
            bullets += 1
            found = ("note_line", m.group(1))
        if found:
            out.append((number, found[0], found[1]))
            if len(out) >= _MAX_ITEMS_PER_FILE:
                break
    return out


def _file_items(path: Path, root: Path, project: str, ctx: MineContext) -> list[Item]:
    try:
        st = path.stat()
        if st.st_size > _MAX_FILE_BYTES:
            return []
        text = path.read_text(encoding="utf-8", errors="replace")
    except OSError:
        return []
    at = datetime.fromtimestamp(st.st_mtime, tz=UTC)
    shown = _shown(path, ctx)
    if root.is_file():
        base = shown
    else:
        base = redact("/".join([root.name, *path.relative_to(root).parts]), home=ctx.home)
    return [
        Item(
            project=project,
            kind=kind,
            text=clip(redact(raw, home=ctx.home)),
            ref=f"{base}:{number}",
            at=at,
            path=shown,
        )
        for number, kind, raw in _lines_to_items(text)
    ]


def mine_notes(ctx: MineContext, repo_roots: list[Path]) -> SourceReport:
    """Open items from Markdown notes modified in the last 60 days."""
    roots = note_roots(ctx, repo_roots)
    horizon = (ctx.now - timedelta(days=NOTES_DAYS)).timestamp()
    seen: set[tuple[int, int]] = set()
    items: list[Item] = []
    files = 0
    for project, root in roots:
        if files >= MAX_FILES or time.monotonic() > ctx.deadline:
            break
        for path in _markdown_files(root, ctx):
            if files >= MAX_FILES or time.monotonic() > ctx.deadline:
                break
            try:
                st = path.stat()
                if not path.is_file() or st.st_mtime < horizon or st.st_size > _MAX_FILE_BYTES:
                    continue
            except OSError:
                continue
            key = (st.st_dev, st.st_ino)
            if key in seen:
                continue
            seen.add(key)
            files += 1
            items += _file_items(path, root, project, ctx)
    items.sort(key=lambda i: i.at, reverse=True)
    folders = sum(1 for _, root in roots if root.is_dir())
    return SourceReport(
        name="notes",
        items=items,
        counts={"roots": len(roots), "folders": folders, "files": files, "items": len(items)},
    )
