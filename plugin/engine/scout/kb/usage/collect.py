"""Fill the KB usage ledger from the sessions-index build, and backfill it from old transcripts."""

from __future__ import annotations

import json
import os
import re
import sys
from collections.abc import Callable, Iterable, Mapping, Sequence
from dataclasses import dataclass, field
from datetime import datetime, timedelta
from pathlib import Path
from typing import TYPE_CHECKING, Any

from scout import paths
from scout.errors import error_site
from scout.kb.usage.catalogue import Catalogue, catalogue
from scout.kb.usage.extract import Extract, FileMark, Read, Write, extract_file
from scout.kb.usage.ledger import (
    LEDGER_NAME,
    RETENTION,
    SessionRow,
    UsageState,
    Work,
    append_rows,
    compact,
    load_state,
    save_state,
)
from scout.kb.usage.sessions import context_links, excluded_cwd, session_kind, work_links
from scout.plural import count
from scout.sessions.model import dt_to_iso, parse_iso

if TYPE_CHECKING:
    from scout.sessions.index import BuildOptions
    from scout.sessions.model import AgentSession
    from scout.sessions.stats import BuildStats

COMPACT_BYTES = 5 * 1024 * 1024
COMPACT_EVERY = timedelta(days=7)
_TS_RE = re.compile(r'"timestamp"\s*:\s*"([^"]+)"')
_SCAN_ROWS = 200


@dataclass(frozen=True)
class SessionSource:
    session: str
    origin_cwd: str
    project_key: str
    is_scout_run: bool
    title: str | None
    transcript: Path


@dataclass
class CollectResult:
    files_read: int
    rows: int
    errors: int
    failures: list[str] = field(default_factory=list)  # where each session failure was raised, once each


def subagent_paths(transcript: Path) -> list[Path]:
    return sorted((transcript.parent / transcript.stem / "subagents").glob("*.jsonl"))


def _current(path: Path, mark: FileMark | None) -> bool:
    """Whether ``mark`` still describes ``path``: one stat, no open."""
    if mark is None:
        return False
    try:
        st = path.stat()
    except OSError:
        return False
    return (mark.dev, mark.ino, mark.size, mark.mtime_ns) == (st.st_dev, st.st_ino, st.st_size, st.st_mtime_ns)


def _first_timestamp(path: Path) -> str | None:
    """The first valid timestamp near the top of ``path``."""
    try:
        with path.open("rb") as f:
            for n, raw in enumerate(f):
                if n >= _SCAN_ROWS:
                    return None
                m = _TS_RE.search(raw.decode("utf-8", "replace"))
                if m and parse_iso(m.group(1)) is not None:
                    return m.group(1)
    except OSError:
        return None
    return None


def _prompt_text(row: Any) -> str | None:
    msg = row.get("message") if isinstance(row, dict) else None
    if not isinstance(msg, dict) or msg.get("role") != "user":
        return None
    content = msg.get("content")
    if isinstance(content, str):
        return content
    if isinstance(content, list):
        for block in content:
            if isinstance(block, dict) and isinstance(block.get("text"), str):
                return str(block["text"])
    return None


def _first_prompt(path: Path) -> str | None:
    try:
        with path.open("rb") as f:
            for n, raw in enumerate(f):
                if n >= _SCAN_ROWS:
                    return None
                try:
                    text = _prompt_text(json.loads(raw))
                except ValueError:
                    continue
                if text:
                    return text
    except OSError:
        return None
    return None


def _subagent_reason(path: Path) -> str | None:
    """The parent ``Agent`` call's description, from the sibling ``<agent>.meta.json``; else the first prompt.

    Claude Code writes ``agent-<id>.meta.json`` beside each subagent transcript; it carries the
    ``description`` and the ``toolUseId`` of the parent's ``Agent`` call.
    """
    try:
        meta = json.loads(path.with_suffix(".meta.json").read_text(encoding="utf-8"))
    except (OSError, ValueError):
        meta = None
    description = meta.get("description") if isinstance(meta, dict) else None
    if isinstance(description, str) and description.strip():
        return description
    return _first_prompt(path)


def _catalogue(vault: Path) -> tuple[Catalogue, str]:
    """The project catalogue (front pages only: all ``collect`` uses) and the projects dir; empty when
    the vault's KB can't be read."""
    from scout.kb.structure import load_structure_config

    try:
        return catalogue(vault, "owner", fronts_only=True), load_structure_config(vault).projects_dir
    except Exception:  # noqa: BLE001 - a broken KB must never stop the index build
        return Catalogue({}, frozenset(), frozenset()), ""


def _earliest(stamps: Iterable[str]) -> str | None:
    found = [(dt, s) for s in stamps if (dt := parse_iso(s)) is not None]
    return min(found)[1] if found else None


def collect(
    *,
    vault: Path,
    sessions: Iterable[SessionSource],
    state: UsageState,
    home: Path,
    roots: Sequence[Path] | None = None,
    cache_dir: Path | None = None,
) -> CollectResult:
    """Append the new reads, work links and session rows of ``sessions``; update ``state`` in place.

    Each session stands alone: one that raises is counted in ``errors`` (and ``failures`` says where),
    writes no rows and no marks, and is tried again next time. The others still get their checkpoint,
    so the caller's ``save_state`` is never skipped and no build appends a session's rows twice.
    """
    result = CollectResult(0, 0, 0)
    cache = cache_dir or paths.cache_dir(vault)
    ctx: list[tuple[Sequence[Path], Catalogue, str, Callable[[str], set[str]]]] = []

    def vault_work() -> tuple[Sequence[Path], Catalogue, str, Callable[[str], set[str]]]:
        """Roots, catalogue and context links: computed once, on the first session that changed."""
        if not ctx:
            from scout.changes.vault import vault_roots

            cat, pdir = _catalogue(vault)
            # use_git=False: the sessions index starts no subprocess, and this runs inside its build.
            found = vault_roots(vault, use_git=False) if roots is None else roots
            ctx.append((found, cat, pdir, context_links(vault)))
        return ctx[0]

    def one(src: SessionSource) -> None:
        key = str(src.transcript)
        if key in state.excluded:
            return  # decided once, by path: no stat, no vault work
        if excluded_cwd(src.origin_cwd, home):
            state.excluded.add(key)
            return
        files = [(src.transcript, False), *((p, True) for p in subagent_paths(src.transcript))]
        if all(_current(p, state.marks.get(str(p))) for p, _ in files):
            return
        roots_, cat, projects_dir, links = vault_work()
        recorded = src.session in state.sessions
        kind = (
            "owner:"
            if recorded
            else session_kind(
                origin_cwd=src.origin_cwd,
                project_key=src.project_key,
                is_scout_run=src.is_scout_run,
                title=src.title,
                transcript=src.transcript,
                roots=roots_,
                home=home,
            )
        )
        if kind is None:  # pragma: no cover - excluded_cwd above already left these out
            return
        reads: list[Read] = []
        writes: list[Write] = []
        marks: dict[str, FileMark] = {}
        parent: Extract | None = None
        for path, is_sub in files:
            prev = state.marks.get(str(path))
            ex = extract_file(
                path,
                session=src.session,
                subagent=is_sub,
                origin_cwd=Path(src.origin_cwd),
                roots=roots_,
                mark=prev,
                fallback_reason=None if not is_sub or _current(path, prev) else _subagent_reason(path),
            )
            if not is_sub:
                parent = ex
            reads += ex.reads
            writes += ex.writes
            if ex.mark is not None and ex.mark != prev:
                marks[str(path)] = ex.mark
                result.files_read += 1
        first = state.sessions.get(src.session)
        if first is None and parent is not None:
            fresh = state.marks.get(str(src.transcript)) is None
            first = (parent.first_at if fresh else _first_timestamp(src.transcript)) or _earliest(
                [r.at for r in reads] + [w.at for w in writes]
            )
        works: list[Work] = []
        if first is not None:
            works = work_links(
                session=src.session,
                kind=kind,
                project_key=src.project_key,
                first_at=first,
                writes=writes,
                catalogue=cat,
                projects_dir=projects_dir,
                roots=roots_,
                home=home,
                action_item_links=links,
            )
            if recorded:
                works = [w for w in works if w.how != "repo"]  # a session's repo link is written once
        new_session = [SessionRow(src.session, kind)] if not recorded and first is not None and (reads or works) else []
        if reads or works:
            try:
                append_rows(cache, reads, works, new_session)
            except OSError:
                result.errors += 1
                return
            result.rows += len(reads) + len(works) + len(new_session)
        if new_session and first is not None:
            state.sessions[src.session] = first
        state.marks.update(marks)

    for src in sessions:
        try:
            one(src)
        except Exception as exc:  # noqa: BLE001 - one bad transcript must not cost the others their checkpoint
            result.errors += 1
            site = error_site(exc)
            if site not in result.failures:
                result.failures.append(site)
    return result


def _ledger_size(cache_dir: Path) -> int | None:
    try:
        return (cache_dir / LEDGER_NAME).stat().st_size
    except OSError:
        return None


def _compaction_due(cache_dir: Path, state: UsageState, now: datetime) -> bool:
    """Due when the last compaction is more than ``COMPACT_EVERY`` old, or the ledger is over
    ``COMPACT_BYTES`` and more than twice the size it had right after the last compaction."""
    last = parse_iso(state.compacted_at) if state.compacted_at else None
    if last is None or now - last > COMPACT_EVERY:
        return True
    size = _ledger_size(cache_dir)
    return size is not None and size > COMPACT_BYTES and size > 2 * (state.compacted_size or 0)


def _prune(state: UsageState, now: datetime, live: Sequence[SessionSource]) -> None:
    """Drop the marks and exclusions of files that are gone or untouched for ``RETENTION``, and the
    sessions first seen before it. What this build looked up (``live``, with its subagent files) stays."""
    cutoff = now - RETENTION
    cutoff_ns = int(cutoff.timestamp()) * 1_000_000_000
    paths_ = {str(s.transcript) for s in live}
    ids = {s.session for s in live}

    def stale(key: str) -> bool:
        if key in paths_ or f"{Path(key).parent.parent}.jsonl" in paths_:
            return False
        try:
            return os.stat(key).st_mtime_ns < cutoff_ns
        except OSError:
            return True

    state.marks = {k: m for k, m in state.marks.items() if not stale(k)}
    state.excluded = {k for k in state.excluded if not stale(k)}
    state.sessions = {
        s: at for s, at in state.sessions.items() if s in ids or ((dt := parse_iso(at)) is not None and dt >= cutoff)
    }


def update_from_index(
    opts: BuildOptions,
    sessions: Sequence[AgentSession],
    stats: BuildStats,
    *,
    transcripts: Mapping[str, Path],
) -> None:
    """Collect the sessions whose transcript was looked up this build (``transcripts``: session id -> path)."""
    vault = opts.data_dir
    cache = paths.cache_dir(vault)
    sources = [
        SessionSource(s.cli_session_id or s.id, s.origin_cwd, s.project_key, s.is_scout_run, s.title, transcripts[s.id])
        for s in sessions
        if s.id in transcripts
    ]
    state = load_state(cache)
    before = (dict(state.marks), dict(state.sessions), set(state.excluded))
    result = collect(vault=vault, sessions=sources, state=state, home=Path.home(), cache_dir=cache)
    errors = result.errors
    changed = (state.marks, state.sessions, state.excluded) != before
    due = _compaction_due(cache, state, opts.now)
    if changed or due:  # only a build that saves the state prunes it
        _prune(state, opts.now, sources)
    if changed and not save_state(cache, state):
        errors += 1
    # None: another process holds the ledger lock; no stamp, so the next build tries again.
    if due and compact(cache, now=opts.now) is not None:
        state.compacted_at = dt_to_iso(opts.now)
        state.compacted_size = _ledger_size(cache)  # recorded even when nothing was dropped
        if not save_state(cache, state):
            errors += 1
    stats.kb_usage_rows += result.rows
    if errors:
        stats.kb_usage_errors += errors
        where = f" ({'; '.join(result.failures)})" if result.failures else ""
        print(f"scout: kb usage: {count(errors, 'error')} while recording KB reads{where}", file=sys.stderr)


def _transcript_cwd(path: Path) -> str | None:
    try:
        with path.open("rb") as f:
            for n, raw in enumerate(f):
                if n >= _SCAN_ROWS:
                    return None
                try:
                    row = json.loads(raw)
                except ValueError:
                    continue
                cwd = row.get("cwd") if isinstance(row, dict) else None
                if isinstance(cwd, str) and cwd:
                    return cwd
    except OSError:
        return None
    return None


def backfill(vault: Path, claude_home: Path, *, since: datetime, home: Path) -> CollectResult:
    """Collect every transcript under ``claude_home/projects`` modified since ``since``."""
    from scout.sessions import derive

    cutoff = since.timestamp()
    sources: list[SessionSource] = []
    for path in sorted((claude_home / "projects").glob("*/*.jsonl")):
        try:
            if os.stat(path).st_mtime < cutoff:
                continue
        except OSError:
            continue
        cwd = _transcript_cwd(path)
        if cwd is None:
            continue
        sources.append(
            SessionSource(
                path.stem,
                cwd,
                derive.resolve_project_key(cwd, toplevel=derive.repo_root),
                derive.is_scout_run(origin_cwd=cwd, title=None, scheduled_task_id=None, vault=vault),
                None,
                path,
            )
        )
    cache = paths.cache_dir(vault)
    state = load_state(cache)
    result = collect(vault=vault, sessions=sources, state=state, home=home, cache_dir=cache)
    if not save_state(cache, state):
        result.errors += 1
    return result
