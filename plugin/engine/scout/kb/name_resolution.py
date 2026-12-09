"""Resolve what an agent typed into one entity name, for every name-taking graph verb (#968).

Agents pass whatever they last saw: a folder slug, a vault path, a ``[[wikilink]]``
target, an alias or a first name. The graph verbs (``kb neighbors``, ``kb paths``,
``kb related``, ``kb entity``, ``kb traverse``, ``kb path``) take an entity's
``name:``, so before this they returned nothing for any other spelling.

:func:`resolve_entity_name` tries, in order, and stops at the first step that matches:

1. the exact name as typed (behaves as before: no ``resolved`` line);
2. a name, then an alias, case- and accent-insensitively;
3. a vault path, with or without the KB root and ``.md`` (a project folder counts
   for its front page, ``projects/acme/acme.md``);
4. a wikilink target or note stem: the path's last segments, the file stem, or the
   slug spelling of a name (``jane-doe`` for "Jane Doe");
5. a partial name: whole words of a name or alias, when exactly one entity has them.

A step that matches more than one entity stops there as **ambiguous**, with the
candidates: nothing is picked silently. When no step matches, the result is
**not found** with the closest names from ``name_lookup``. Only entities in the
reader's own graph are looked at, so a note the reader can't see is never a
candidate or a suggestion.
"""

from __future__ import annotations

import os
import re
import unicodedata
from collections.abc import Callable, Mapping
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from scout.kb.ontology import KnowledgeGraph

#: How many candidate or suggested names a message shows.
SHOWN = 10
#: A partial name shorter than this never matches: "a" or "jo" would only ever be ambiguous.
PARTIAL_MIN_LEN = 3
#: How many closest names a not-found result suggests.
SUGGESTIONS = 5

RESOLVED = "resolved"
AMBIGUOUS = "ambiguous"
NOT_FOUND = "not_found"


@dataclass(frozen=True)
class EntityResolution:
    """What ``query`` resolved to.

    ``status`` is ``resolved`` (``name`` set, ``matched`` says which step: ``exact``,
    ``name``, ``alias``, ``path``, ``wikilink`` or ``partial``), ``ambiguous``
    (``candidates``) or ``not_found`` (``suggestions``, possibly empty).
    """

    query: str
    status: str
    name: str | None = None
    matched: str | None = None
    candidates: tuple[str, ...] = ()
    suggestions: tuple[str, ...] = ()

    @property
    def changed(self) -> bool:
        """True when the input resolved to a name spelled differently: the CLI says what it became."""
        return self.status == RESOLVED and self.name != self.query

    def target(self) -> str:
        """The name to query with: the resolved name, else the input as typed (today's behaviour)."""
        return self.name if self.name is not None else self.query

    def lines(self) -> list[str]:
        """The one line the CLI prints before a verb's result, if any.

        An exact name prints nothing. Not found prints the closest names, or nothing when there are
        none: the verb's own "not found" says the rest, so a hidden entity reads exactly like a
        missing one.
        """
        if self.changed:
            return [f'resolved "{self.query}" → {self.name}']
        if self.status == NOT_FOUND and self.suggestions:
            return [f'no entity matches "{self.query}"; closest names: {_shown(self.suggestions)}']
        return []

    def error(self) -> str:
        """The message for an ambiguous input."""
        n = len(self.candidates)
        return f'"{self.query}" matches {n} entities: {_shown(self.candidates)}. Pass one of these names.'

    def to_json(self) -> dict[str, Any]:
        return {
            "query": self.query,
            "status": self.status,
            "name": self.name,
            "matched": self.matched,
            "candidates": list(self.candidates),
            "suggestions": list(self.suggestions),
        }


def _shown(names: tuple[str, ...]) -> str:
    more = len(names) - SHOWN
    return ", ".join(names[:SHOWN]) + (f" and {more} more" if more > 0 else "")


def fold(text: str) -> str:
    """Case- and accent-insensitive form: NFKD without combining marks, casefolded, single-spaced."""
    decomposed = unicodedata.normalize("NFKD", text)
    stripped = "".join(c for c in decomposed if not unicodedata.combining(c))
    return " ".join(stripped.casefold().split())


def slug_fold(text: str) -> str:
    """:func:`fold` with spaces, hyphens and underscores alike: ``Jane Doe`` and ``jane_doe`` give ``jane-doe``."""
    return re.sub(r"[\s_\-]+", "-", fold(text)).strip("-")


def _words(text: str) -> list[str]:
    return re.findall(r"\w+", fold(text))


def _clean(text: str) -> tuple[str, bool]:
    """The input without surrounding whitespace or ``[[...]]``; a wikilink loses ``|display`` and ``#heading``.

    Returns ``(cleaned, was_wikilink)``. ``#`` and ``|`` are kept outside ``[[...]]``: a name may hold them.
    """
    text = text.strip()
    match = re.fullmatch(r"!?\[\[(.+?)]]", text)
    if not match:
        return text, False
    inner = match.group(1).split("|", 1)[0].split("#", 1)[0].strip()
    return inner, True


def _path_form(text: str) -> str:
    """A path as typed, compared as: forward slashes, no leading ``./``, no trailing ``/`` or ``.md``, folded."""
    p = text.replace("\\", "/").strip()
    while p.startswith("./"):
        p = p[2:]
    p = p.rstrip("/")
    if p.lower().endswith(".md"):
        p = p[:-3]
    return fold(p)


@dataclass
class _Paths:
    """One entity's path spellings, all without ``.md`` and folded."""

    full: set[str]  # vault-relative, KB-relative and absolute; a project's folder too
    segments: list[list[str]]  # KB-relative segments, slug-folded; a project's folder form too


def _without_md(path: str) -> str:
    return path[:-3] if path.lower().endswith(".md") else path


def _entity_paths(graph: KnowledgeGraph, entity: Mapping[str, Any]) -> _Paths:
    source = Path(str(entity.get("_source_path", "")))
    label = entity.get("_label") or {}
    vault_rel = str(label.get("path", ""))
    kb_rel = Path(os.path.relpath(source.resolve(), Path(str(graph.kb_root)).resolve())).as_posix()
    full: set[str] = set()
    for spelling in {vault_rel, kb_rel, str(source), str(source.resolve())} - {""}:
        stem_path = _without_md(spelling)
        full.add(fold(stem_path))
        # A project's front page sits in a folder of its own name: the folder names it too.
        parent, _, stem = stem_path.rpartition("/")
        if parent and slug_fold(stem) == slug_fold(parent.rpartition("/")[2]):
            full.add(fold(parent))
    parts = [slug_fold(p) for p in _without_md(kb_rel).split("/") if p]
    segments = [parts]
    if len(parts) >= 2 and parts[-1] == parts[-2]:
        segments.append(parts[:-1])
    return _Paths(full=full, segments=segments)


def _ends_with(whole: list[str], tail: list[str]) -> bool:
    return 0 < len(tail) <= len(whole) and whole[-len(tail) :] == tail


def _contains_run(words: list[str], run: list[str]) -> bool:
    n = len(run)
    return any(words[i : i + n] == run for i in range(len(words) - n + 1))


def _aliases(entity: Mapping[str, Any]) -> list[str]:
    declared = entity.get("aliases") or []
    if not isinstance(declared, list):
        return []
    return [str(a) for a in declared if isinstance(a, (str, int, float)) and str(a).strip()]


def resolve_entity_name(graph: KnowledgeGraph, text: str) -> EntityResolution:
    """Resolve ``text`` to one entity of ``graph`` (the reader's own graph): see the module docstring."""
    query = text
    entities = graph.entities
    if text in entities:
        return EntityResolution(query, RESOLVED, name=text, matched="exact")
    cleaned, was_wikilink = _clean(text)
    if not cleaned:
        return EntityResolution(query, NOT_FOUND)
    if cleaned in entities:
        return EntityResolution(query, RESOLVED, name=cleaned, matched="wikilink" if was_wikilink else "exact")

    def step(matched: str, test: Callable[[str, Mapping[str, Any]], bool]) -> EntityResolution | None:
        hits = sorted(name for name, entity in entities.items() if test(name, entity))
        if len(hits) == 1:
            return EntityResolution(query, RESOLVED, name=hits[0], matched=matched)
        if hits:
            return EntityResolution(query, AMBIGUOUS, matched=matched, candidates=tuple(hits))
        return None

    key = fold(cleaned)
    paths: dict[str, _Paths] = {}

    def paths_of(name: str, entity: Mapping[str, Any]) -> _Paths:
        if name not in paths:
            paths[name] = _entity_paths(graph, entity)
        return paths[name]

    path_key = _path_form(cleaned)
    tail = [slug_fold(p) for p in path_key.split("/") if p]
    slug_key = slug_fold(cleaned)
    run = _words(cleaned)
    stop = graph._name_word_stoplist()
    partial_ok = len(" ".join(run)) >= PARTIAL_MIN_LEN and not (len(run) == 1 and run[0] in stop)

    steps: list[tuple[str, Callable[[str, Mapping[str, Any]], bool]]] = [
        ("name", lambda name, _e: fold(name) == key),
        ("alias", lambda _n, e: any(fold(a) == key for a in _aliases(e))),
        ("path", lambda name, e: path_key in paths_of(name, e).full),
        (
            "wikilink",
            lambda name, e: (
                any(_ends_with(segs, tail) for segs in paths_of(name, e).segments)
                or any(slug_fold(v) == slug_key for v in (name, *_aliases(e)))
            ),
        ),
        ("partial", lambda name, e: partial_ok and any(_contains_run(_words(v), run) for v in (name, *_aliases(e)))),
    ]
    for matched, test in steps:
        found = step(matched, test)
        if found is not None:
            return found

    token = path_key.rsplit("/", 1)[-1] if "/" in path_key else cleaned
    lookup = graph.name_lookup(token, max_results=SUGGESTIONS, types=())
    suggestions = tuple(dict.fromkeys(str(c["name"]) for c in lookup))
    return EntityResolution(query, NOT_FOUND, suggestions=suggestions)


__all__ = [
    "AMBIGUOUS",
    "NOT_FOUND",
    "RESOLVED",
    "EntityResolution",
    "fold",
    "resolve_entity_name",
    "slug_fold",
]
