"""Resolve what an agent typed into one entity name, for every name-taking graph verb (#968).

Agents pass whatever they last saw: a folder slug, a vault path, a ``[[wikilink]]``
target, an alias or a first name. The graph verbs (``kb neighbors``, ``kb paths``,
``kb related``, ``kb entity``, ``kb traverse``, ``kb path``) take an entity's
``name:``, so before this they returned nothing for any other spelling.

:func:`resolve_entity_name` tries, in order, and stops at the first step that matches:

1. the exact name as typed (behaves as before: no ``resolved`` line);
2. what the text would link to in a note's frontmatter, by the graph's own rule
   (:meth:`~scout.kb.ontology.KnowledgeGraph.link_target`): a file stem or path,
   then a declared alias. ``[[acme]]`` and ``acme`` name the entity in ``acme.md``
   even when another entity declares the alias ``acme``, as the graph's edges do;
3. a name, then an alias, case- and accent-insensitively;
4. a vault path, with or without the KB root and ``.md`` (a project folder counts
   for its front page, ``projects/acme/acme.md``), also through a symlinked folder;
5. a wikilink target or note stem: the path's last segments, the file stem, or the
   slug spelling of a name (``jane-doe`` for "Jane Doe");
6. a partial name: whole words of a name or alias, when exactly one entity has them.

A step that matches more than one entity stops there as **ambiguous**, with the
candidates: nothing is picked silently. When no step matches, a ``#heading`` is
dropped and the rest tried again (``people/jane-doe#Background``); failing that the
result is **not found** with the closest names from ``name_lookup``. Only entities
in the reader's own graph are looked at, so a note the reader can't see is never a
candidate or a suggestion.

Every spelling is indexed once per loaded graph (:func:`_index_of`), so a lookup
costs a few dictionary reads and one scan of the words for a partial name.
"""

from __future__ import annotations

import os
import re
import weakref
from collections.abc import Callable, Mapping
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from scout.kb import word_forms
from scout.kb.ontology import KnowledgeGraph

#: How many candidate or suggested names a message shows.
SHOWN = 10
#: A partial name shorter than this never matches: "a" or "jo" would only ever be ambiguous.
PARTIAL_MIN_LEN = 3
#: In Chinese, Japanese and Korean two letters are a whole surname.
PARTIAL_MIN_LEN_DENSE = 2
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
            return [self.unknown()]
        return []

    def unknown(self) -> str:
        """The message for a not-found input, for a verb whose empty result would read as "no connections".

        It is made only of what was typed and the reader's own entities, so a hidden entity gets the
        message a missing one gets.
        """
        hint = f"closest names: {_shown(self.suggestions)}" if self.suggestions else "check the spelling"
        return f'no entity matches "{self.query}"; {hint}'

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
    """Case- and accent-insensitive form (:func:`scout.kb.word_forms.fold`), single-spaced."""
    return " ".join(word_forms.fold(text).split())


def slug_fold(text: str) -> str:
    """:func:`fold` with spaces, hyphens and underscores alike: ``Jane Doe`` and ``jane_doe`` give ``jane-doe``."""
    return re.sub(r"[\s_\-]+", "-", fold(text)).strip("-")


def _words(text: str) -> list[str]:
    return re.findall(r"\w+", fold(text))


_WIKILINK = re.compile(r"!?\[\[(.+?)]]")


def _clean(text: str) -> tuple[str, bool]:
    """The input without surrounding whitespace or ``[[...]]``; a wikilink loses ``|display`` and ``#heading``.

    Returns ``(cleaned, was_wikilink)``. ``#`` and ``|`` are kept outside ``[[...]]``: a name may hold them.
    """
    text = text.strip()
    match = _WIKILINK.fullmatch(text)
    if not match:
        return text, False
    inner = match.group(1).split("|", 1)[0].split("#", 1)[0].strip()
    return inner, True


def _link_text(text: str) -> str:
    """A ``[[target#heading|display]]`` as the graph reads a link: ``target|display``, no heading."""
    match = _WIKILINK.fullmatch(text.strip())
    inner = match.group(1) if match else text.strip()
    left, sep, right = inner.partition("|")
    left = left.split("#", 1)[0].strip()
    return f"{left}|{right.strip()}" if sep else left


def _path_form(text: str) -> str:
    """A path as typed, compared as: forward slashes, no leading ``./``, no trailing ``/`` or ``.md``, folded."""
    p = text.replace("\\", "/").strip()
    while p.startswith("./"):
        p = p[2:]
    p = p.rstrip("/")
    if p.lower().endswith(".md"):
        p = p[:-3]
    return fold(p)


def _without_md(path: str) -> str:
    return path[:-3] if path.lower().endswith(".md") else path


def _aliases(entity: Mapping[str, Any]) -> list[str]:
    declared = entity.get("aliases") or []
    if not isinstance(declared, list):
        return []
    return [str(a) for a in declared if isinstance(a, (str, int, float)) and str(a).strip()]


def _add(index: dict[Any, set[str]], key: Any, name: str) -> None:
    index.setdefault(key, set()).add(name)


class _Index:
    """Every entity's spellings, folded, built once per loaded graph (:func:`_index_of`).

    Paths are compared as strings: an entity's vault-relative path (its label's), its KB-relative
    path, and its absolute path as walked and under the resolved vault root. No entity's path is
    resolved; the input path is (one ``realpath``), so a path through a symlinked folder matches too.
    """

    def __init__(self, graph: KnowledgeGraph) -> None:
        self.entities = graph.entities
        self.by_name: dict[str, set[str]] = {}
        self.by_alias: dict[str, set[str]] = {}
        self.by_path: dict[str, set[str]] = {}
        self.by_suffix: dict[tuple[str, ...], set[str]] = {}
        self.by_slug: dict[str, set[str]] = {}
        self.words: list[tuple[str, list[list[str]]]] = []
        self.kb_root = os.path.realpath(str(graph.kb_root))
        self.vault_root: str | None = None
        kb_prefix = ""
        for name, entity in self.entities.items():
            source = str(entity.get("_source_path", ""))
            label = entity.get("_label")
            vault_rel = str(label.get("path", "")) if isinstance(label, Mapping) else ""
            if self.vault_root is None and vault_rel and source.endswith("/" + vault_rel):
                self.vault_root = os.path.realpath(source[: -len(vault_rel) - 1])
                kb_prefix = Path(os.path.relpath(self.kb_root, self.vault_root)).as_posix()
            kb_rel = vault_rel
            if kb_prefix not in ("", ".") and vault_rel.startswith(kb_prefix + "/"):
                kb_rel = vault_rel[len(kb_prefix) + 1 :]
            spellings = {vault_rel, kb_rel, source}
            if self.vault_root and vault_rel:
                spellings.add(f"{self.vault_root}/{vault_rel}")
            for spelling in spellings - {""}:
                stem_path = _without_md(spelling)
                _add(self.by_path, fold(stem_path), name)
                # A project's front page sits in a folder of its own name: the folder names it too.
                parent, _, stem = stem_path.rpartition("/")
                if parent and slug_fold(stem) == slug_fold(parent.rpartition("/")[2]):
                    _add(self.by_path, fold(parent), name)
            parts = [slug_fold(p) for p in _without_md(kb_rel).split("/") if p]
            forms = [parts]
            if len(parts) >= 2 and parts[-1] == parts[-2]:
                forms.append(parts[:-1])
            for form in forms:
                for i in range(len(form)):
                    _add(self.by_suffix, tuple(form[i:]), name)
            values = [name, *_aliases(entity)]
            _add(self.by_name, fold(name), name)
            for alias in values[1:]:
                _add(self.by_alias, fold(alias), name)
            for value in values:
                _add(self.by_slug, slug_fold(value), name)
            self.words.append((name, [_words(v) for v in values]))

    def path_hits(self, cleaned: str) -> set[str]:
        """Entities whose path is ``cleaned``: as typed, or resolved against the vault and the KB root."""
        forms = {_path_form(cleaned)}
        raw = cleaned.replace("\\", "/").strip()
        if "/" in raw or raw.lower().endswith(".md"):
            bases = [b for b in (self.vault_root, self.kb_root) if b]
            candidates = [raw] if os.path.isabs(raw) else [os.path.join(b, raw) for b in bases]
            for candidate in candidates:
                real = os.path.realpath(candidate)
                for base in bases:
                    rel = os.path.relpath(real, base)
                    if rel != ".." and not rel.startswith("../"):
                        forms.add(_path_form(Path(rel).as_posix()))
        hits: set[str] = set()
        for form in forms:
            hits |= self.by_path.get(form, set())
        return hits


_INDEXES: weakref.WeakKeyDictionary[KnowledgeGraph, _Index] = weakref.WeakKeyDictionary()


def _index_of(graph: KnowledgeGraph) -> _Index:
    """``graph``'s :class:`_Index`, built on first use and again only after the graph reloads."""
    index = _INDEXES.get(graph)
    if index is None or index.entities is not graph.entities:
        index = _INDEXES[graph] = _Index(graph)
    return index


def _contains_run(words: list[str], run: list[str]) -> bool:
    n = len(run)
    return any(words[i : i + n] == run for i in range(len(words) - n + 1))


def _link_target(graph: KnowledgeGraph, text: str, was_wikilink: bool) -> tuple[str, str] | None:
    """The entity ``[[text]]`` in a note's frontmatter links to, and the step to report; None when none."""
    name = graph.link_target(text)
    if name is None:
        return None
    left = text.partition("|")[0]
    if graph.link_target(left, aliases=False) == name:
        return name, "path" if "/" in left else "wikilink"
    return name, "wikilink" if was_wikilink else "alias"


def resolve_entity_name(graph: KnowledgeGraph, text: str) -> EntityResolution:
    """Resolve ``text`` to one entity of ``graph`` (the reader's own graph): see the module docstring."""
    found = _resolve(graph, text, text)
    if found.status != NOT_FOUND:
        return found
    # A bare ``people/jane-doe#Background``: the heading names a section of the note.
    cleaned = _clean(text)[0]
    head = cleaned.split("#", 1)[0].strip()
    if head and head != cleaned:
        again = _resolve(graph, head, text)
        if again.status != NOT_FOUND:
            return again
    return found


def _resolve(graph: KnowledgeGraph, text: str, query: str) -> EntityResolution:
    entities = graph.entities
    if text in entities:
        return EntityResolution(query, RESOLVED, name=text, matched="exact")
    cleaned, was_wikilink = _clean(text)
    if not cleaned:
        return EntityResolution(query, NOT_FOUND)
    if cleaned in entities:
        return EntityResolution(query, RESOLVED, name=cleaned, matched="wikilink" if was_wikilink else "exact")
    link = _link_target(graph, _link_text(text) if was_wikilink else cleaned, was_wikilink)
    if link is not None:
        return EntityResolution(query, RESOLVED, name=link[0], matched=link[1])

    index = _index_of(graph)
    key = fold(cleaned)
    path_key = _path_form(cleaned)
    tail = tuple(slug_fold(p) for p in path_key.split("/") if p)
    run = _words(cleaned)
    stop = graph._name_word_stoplist()
    least = PARTIAL_MIN_LEN_DENSE if word_forms.is_dense(cleaned) else PARTIAL_MIN_LEN
    partial_ok = len(" ".join(run)) >= least and not (len(run) == 1 and run[0] in stop)

    steps: list[tuple[str, Callable[[], set[str]]]] = [
        ("name", lambda: index.by_name.get(key, set())),
        ("alias", lambda: index.by_alias.get(key, set())),
        ("path", lambda: index.path_hits(cleaned)),
        ("wikilink", lambda: index.by_suffix.get(tail, set()) | index.by_slug.get(slug_fold(cleaned), set())),
        (
            "partial",
            lambda: {n for n, values in index.words if partial_ok and any(_contains_run(w, run) for w in values)},
        ),
    ]
    for matched, hits_of in steps:
        hits = sorted(hits_of())
        if len(hits) == 1:
            return EntityResolution(query, RESOLVED, name=hits[0], matched=matched)
        if hits:
            return EntityResolution(query, AMBIGUOUS, matched=matched, candidates=tuple(hits))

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
