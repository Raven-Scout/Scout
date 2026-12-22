"""The project catalogue behind ``kb usage``: front pages, important pages, visible pages."""

from __future__ import annotations

import re
from collections.abc import Mapping
from dataclasses import dataclass, field
from pathlib import Path, PurePosixPath
from typing import TYPE_CHECKING, Any

if TYPE_CHECKING:
    from scout.kb.privacy import Label

IMPORTANT_PRIORITIES = frozenset({"🔴", "🟡"})
_SEPARATORS = re.compile(r"[-_\s]+")


@dataclass(frozen=True)
class Project:
    slug: str
    front: str
    name: str | None
    aliases: tuple[str, ...]
    repos: tuple[str, ...] | None  # None: no `repo` field; (): `repo: []`
    important: bool


@dataclass(frozen=True)
class Catalogue:
    projects: dict[str, Project]
    important: frozenset[str]
    visible: frozenset[str]
    labels: Mapping[str, Label] = field(default_factory=dict)  # visible page -> its privacy label


def norm_name(s: str) -> str:
    """Lowercase, with runs of ``-``, ``_`` and whitespace as one ``-``."""
    return _SEPARATORS.sub("-", s.lower())


def _front_matter(path: Path) -> dict[str, Any]:
    """The page's front matter mapping; ``{}`` when absent, unreadable or malformed."""
    from scout.kb.frontmatter import frontmatter_block
    from scout.kb.privacy import load_frontmatter_yaml

    try:
        block = frontmatter_block(path.read_text(encoding="utf-8").splitlines())
        data = load_frontmatter_yaml("\n".join(block)) if block is not None else None
    except Exception:  # noqa: BLE001 - one bad page must not stop the catalogue
        return {}
    return data if isinstance(data, dict) else {}


def _repos(value: object) -> tuple[str, ...] | None:
    """``repo`` as stripped, non-empty entries; None when absent or not a string or list."""
    if isinstance(value, str):
        value = [value]
    if not isinstance(value, list):
        return None
    return tuple(s for e in value if isinstance(e, str) and (s := e.strip()))


def _aliases(value: object) -> tuple[str, ...]:
    if not isinstance(value, list):
        return ()
    return tuple(a for a in value if isinstance(a, str) and a.strip())


def _slug(rel: str, projects_dir: str) -> str | None:
    """``x`` for ``<projects_dir>/x/x.md``, else None."""
    parts = PurePosixPath(rel).parts
    base = PurePosixPath(projects_dir).parts
    if len(parts) != len(base) + 2 or parts[: len(base)] != base:
        return None
    folder, name = parts[-2], parts[-1]
    return folder if name == f"{folder}.md" else None


def catalogue(vault: Path, reader: str, *, fronts_only: bool = False) -> Catalogue:
    """Projects and important pages among the pages ``reader`` may see.

    ``fronts_only`` looks at the project front pages alone (``<projects_dir>/*/*.md``): ``projects`` is
    the same, and ``important`` and ``visible`` hold only front pages.
    """
    from scout.kb.read import visible_files
    from scout.kb.structure import load_structure_config

    projects_dir = load_structure_config(vault).projects_dir
    root = vault.resolve()
    projects: dict[str, Project] = {}
    important: set[str] = set()
    visible: set[str] = set()
    labels: dict[str, Label] = {}
    globs = [f"{projects_dir}/*/*.md"] if fronts_only else ["knowledge-base/**/*.md"]
    for rel, label in visible_files(vault, reader, globs):
        visible.add(rel)
        labels[rel] = label
        fm = _front_matter(root / rel)
        flag = fm.get("important")
        slug = _slug(rel, projects_dir)
        priority = fm.get("priority")
        by_priority = slug is not None and isinstance(priority, str) and priority.strip() in IMPORTANT_PRIORITIES
        is_important = flag if isinstance(flag, bool) else by_priority
        if is_important:
            important.add(rel)
        if slug is not None:
            name = fm.get("name")
            projects[slug] = Project(
                slug=slug,
                front=rel,
                name=name if isinstance(name, str) else None,
                aliases=_aliases(fm.get("aliases")),
                repos=_repos(fm.get("repo")),
                important=is_important,
            )
    return Catalogue(projects, frozenset(important), frozenset(visible), labels)
