"""Classify a session (run or owner) and link the work it did to KB projects."""

from __future__ import annotations

import re
import tempfile
from collections.abc import Callable, Mapping, Sequence
from datetime import UTC, datetime
from pathlib import Path, PurePosixPath
from typing import Any

from scout.hooks.run_context import mode_from_prompt
from scout.kb.usage.catalogue import Catalogue, Project, norm_name
from scout.kb.usage.extract import Write
from scout.kb.usage.ledger import Work
from scout.sessions.derive import SCOUT_RUN_TITLE_RE
from scout.sessions.model import parse_iso

CONTEXT_PREFIX = "action-items/context/"
_WIKILINK_RE = re.compile(r"\[\[([^\]|#]+)(?:[#|][^\]]*)?\]\]")
_TEMP_DIRS = ("/tmp", "/private/tmp", "/private/var/folders")  # noqa: S108 - paths to exclude, not to write
_LATEST = datetime.max.replace(tzinfo=UTC)


def _resolved(p: str | Path) -> Path:
    return Path(p).expanduser().resolve()


def _under(path: Path, base: Path) -> bool:
    """Whether ``path`` is ``base`` or inside it, compared component-wise (``/tmpfoo`` is not under ``/tmp``)."""
    return path == base or base in path.parents


def _inside_roots(path: Path, roots: Sequence[Path]) -> bool:
    return any(_under(path, _resolved(r)) for r in roots)


def _title_mode(title: str | None) -> str | None:
    """``research`` for ``scout-research-20261124-0300``; a mode may hold hyphens."""
    if not title or not SCOUT_RUN_TITLE_RE.match(title):
        return None
    return title[len("scout-") :].rsplit("-", 2)[0]


def excluded_cwd(origin_cwd: str, home: Path) -> bool:
    """Whether a session started in ``origin_cwd`` is left out: an empty cwd (it would resolve to this
    process's cwd), or one under a temp dir or ``~/.scout-worktrees``. Paths only: no transcript is read."""
    if not origin_cwd.strip():
        return True
    cwd = _resolved(origin_cwd)
    excluded = (tempfile.gettempdir(), *_TEMP_DIRS, str(home / ".scout-worktrees"))
    return any(_under(cwd, _resolved(d)) for d in excluded)


def session_kind(
    *,
    origin_cwd: str,
    project_key: str,
    is_scout_run: bool,
    title: str | None,
    transcript: Path,
    roots: Sequence[Path],
    home: Path,
) -> str | None:
    """``run:<mode>``, ``owner:<repo folder>``, or None for a session that is not counted."""
    if excluded_cwd(origin_cwd, home):
        return None
    if _inside_roots(_resolved(origin_cwd), roots):
        mode = (_title_mode(title) if is_scout_run else None) or mode_from_prompt(transcript)
        if mode:
            return f"run:{mode}"
    return f"owner:{Path(project_key or origin_cwd).name}"


def _repo_matches(entry: str, folder: str, key_path: Path, home: Path) -> bool:
    if norm_name(entry) == folder:
        return True
    if entry == "~" or entry.startswith("~/"):
        return _resolved(home / entry[2:]) == key_path
    return False


def linked_projects(project_key: str, projects: Mapping[str, Project], roots: Sequence[Path], home: Path) -> set[str]:
    """Slugs of the projects whose repo link matches the session's repo ``project_key``."""
    if not project_key:
        return set()
    key_path = _resolved(project_key)
    if _inside_roots(key_path, roots):
        return set()
    folder = norm_name(Path(project_key).name)
    if not folder:
        return set()
    found: set[str] = set()
    for slug, project in projects.items():
        names = {norm_name(n) for n in (slug, project.name, *project.aliases) if n}
        by_name = project.repos != () and folder in names
        by_repo = any(_repo_matches(e, folder, key_path, home) for e in project.repos or ())
        if by_name or by_repo:
            found.add(slug)
    return found


def _project_of(rel: str, projects_dir: str, projects: Mapping[str, Project]) -> str | None:
    parts = PurePosixPath(rel).parts
    base = PurePosixPath(projects_dir).parts
    if len(parts) > len(base) + 1 and parts[: len(base)] == base and parts[len(base)] in projects:
        return parts[len(base)]
    return None


def _earliest(stamps: Sequence[str]) -> str:
    return min(stamps, key=lambda s: parse_iso(s) or _LATEST)


def work_links(
    *,
    session: str,
    kind: str,
    project_key: str,
    first_at: str,
    writes: Sequence[Write],
    catalogue: Catalogue,
    projects_dir: str,
    roots: Sequence[Path],
    home: Path,
    action_item_links: Callable[[str], set[str]],
) -> list[Work]:
    """One ``wrote`` link per project written to, then one ``repo`` link per matching repo."""
    by_front = {p.front: slug for slug, p in catalogue.projects.items()}
    wrote: dict[str, list[Write]] = {}
    for w in writes:
        if Path(w.path).is_absolute():
            continue  # outside the roots: never leaves the machine's own paths in the ledger
        slugs: set[str] = set()
        direct = _project_of(w.path, projects_dir, catalogue.projects)
        if direct:
            slugs.add(direct)
        if w.path.startswith(CONTEXT_PREFIX):
            slugs.update(by_front[f] for f in action_item_links(w.path) if f in by_front)
        for slug in sorted(slugs):
            wrote.setdefault(slug, []).append(w)
    links = [
        Work(
            session=session,
            project=slug,
            how="wrote",
            detail=list(dict.fromkeys(w.path for w in ws)),
            at=_earliest([w.at for w in ws]),
        )
        for slug, ws in wrote.items()
    ]
    if not kind.startswith("run:"):
        folder = Path(project_key).name
        links.extend(
            Work(session=session, project=slug, how="repo", detail=[folder], at=first_at)
            for slug in sorted(linked_projects(project_key, catalogue.projects, roots, home))
        )
    return links


def context_links(vault: Path) -> Callable[[str], set[str]]:
    """A function from an ``action-items/context/`` path to the front pages its wikilinks name.

    Results are cached per path for the function's lifetime. Wikilinks that do not
    resolve contribute nothing, and an unreadable file gives the empty set.
    """
    cache: dict[str, set[str]] = {}
    graph: list[Any] = []  # loaded once, on the first link to resolve

    def resolve_name(name: str) -> set[str]:
        from scout.kb.read import load_graph, resolve

        try:
            if not graph:
                graph.append(load_graph(vault, "owner"))
            return {r["path"] for r in resolve(vault, "owner", graph[0], name)}
        except Exception:  # noqa: BLE001 - a broken KB must not stop the index build
            return set()

    def links(rel: str) -> set[str]:
        if rel not in cache:
            try:
                text = (vault / rel).read_text(encoding="utf-8")
            except (OSError, UnicodeDecodeError):
                text = ""
            found: set[str] = set()
            for name in dict.fromkeys(m.strip() for m in _WIKILINK_RE.findall(text)):
                found |= resolve_name(name)
            cache[rel] = found
        return cache[rel]

    return links
