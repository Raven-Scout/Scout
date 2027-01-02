"""Pluggable domain-level knowledge-base backend interface (:class:`KBBackend`).

Scout's markdown files and git history remain the single source of truth. Any
graph database (such as RelateDB or SQLite+FTS5) runs strictly beside the vault
as a derived, rebuildable, read-only index behind :class:`KBBackend`.

:class:`FilesBackend` is the zero-dependency reference implementation wrapping
today's :class:`~scout.kb.ontology.KnowledgeGraph`, :mod:`scout.kb.read`, and
the lazy property-graph builder in :mod:`scout.kb.export_jsonl`. Nothing changes
for vaults that do not opt into an external backend, and every secondary backend
is parity-tested against :class:`FilesBackend`.
"""

from __future__ import annotations

import math
import os
from collections import Counter, deque
from collections.abc import Collection, Mapping, Sequence
from dataclasses import asdict, dataclass, replace
from pathlib import Path
from typing import Any, Protocol, runtime_checkable

from scout.errors import ConfigError
from scout.kb import note_index, word_forms
from scout.kb.chain import DEFAULT_MAX_DEPTH, Chain, NodeInfo, run_chains, status_text
from scout.kb.export_jsonl import HEADING_RE, PropertyGraph, build_property_graph, layer_of
from scout.kb.lint_config import glob_match
from scout.kb.name_resolution import EntityResolution, resolve_entity_name
from scout.kb.ontology import KnowledgeGraph
from scout.kb.privacy import normalize_rel, reads_any
from scout.kb.ranked_walk import (
    DEFAULT_LIMIT,
    WalkGraph,
    kb_prefix,
    resolve_seeds,
    seed_notes,
    walk_inputs_from_property_graph,
)
from scout.kb.read import Match, load_graph, query_rows, resolve, search, visible_files

BACKEND_ENV = "SCOUT_KB_BACKEND"
DEFAULT_BACKEND_KIND = "files"
SUPPORTED_BACKENDS = ("files", "relate")


@dataclass(frozen=True)
class Capabilities:
    """Feature flags advertised by a :class:`KBBackend` so callers degrade explicitly."""

    pattern_queries: bool = False
    fulltext: bool = False
    regex_search: bool = True
    vector: bool = False
    edge_properties: bool = False
    body_links: bool = True
    transactions: bool = False

    def to_json(self) -> dict[str, bool]:
        return asdict(self)


@runtime_checkable
class KBBackend(Protocol):
    """Domain-level read interface over a Scout vault for a resolved ``reader``.

    Conventions every backend follows, so a caller can switch backends without changing code:

    - **Lifetime.** Outside a ``with`` block each call reflects the vault as it is now. Inside
      ``with backend:`` the backend may pin one snapshot and hold one connection for the block, so
      a caller making many queries pays the freshness check once; :meth:`close` releases them.
    - **Relationship types.** ``rel_types`` and the relationship names in results are the ontology's
      own names as written in frontmatter (``works_on``, ``depends_on``), never the upper-case edge
      types of the JSONL export (``WORKS_AT``) or a Cypher spelling.
    - **Privacy label.** Results that reproduce an existing engine output keep that output's key:
      ``entity``/``entities`` (frontmatter dicts) and ``neighbors`` (``scoutctl kb traverse`` rows)
      carry ``_label``. New row shapes follow ``kb files`` and ``kb search``: ``related``,
      ``backlinks`` and ``ranked_search`` rows carry ``label``, and a row about a pair carries
      ``source_label`` and ``target_label``. Both backends must use the same key per method.
    - **link_gaps.** One row per directed body link ``source -> target`` between two entities that
      share no typed relationship in either direction; two entities that link each other in prose
      give two rows.
    """

    @property
    def kind(self) -> str: ...

    @property
    def reader(self) -> str: ...

    def capabilities(self) -> Capabilities: ...

    def build(self, *, snapshot_sha: str | None = None) -> dict[str, Any]:
        """Rebuild derived state from the vault's working tree.

        ``snapshot_sha``, when given, must be the working tree's ``HEAD``; a backend refuses
        (``ValueError``) rather than silently describing a different commit. To build an older
        commit, check it out in a separate worktree and point the backend there.
        """
        ...

    def close(self) -> None: ...

    def __enter__(self) -> KBBackend: ...

    def __exit__(self, *exc: object) -> None: ...

    def entities(self, *, visibility: str | None = None, **filters: Any) -> list[dict[str, Any]]: ...

    def entity(self, name: str) -> dict[str, Any] | None: ...

    def related(self, name: str) -> list[dict[str, Any]]: ...

    def neighbors(
        self,
        names: str | Sequence[str],
        *,
        depth: int = 2,
        rel_types: Collection[str] | None = None,
        node_types: Collection[str] | None = None,
        limit: int | None = None,
    ) -> list[dict[str, Any]]: ...

    def ranked_neighbors(
        self,
        names: str | Sequence[str],
        *,
        limit: int = DEFAULT_LIMIT,
        layers: Collection[str] | None = None,
        typed_walk: bool = False,
        all_notes: bool = False,
    ) -> list[dict[str, Any]]:
        """The top ``limit`` notes around ``names`` (#969); see :mod:`scout.kb.ranked_walk`.

        Only notes under the KB root come back unless ``all_notes``; ``typed_walk`` drops body links.
        Each name seeds its entity's note through :meth:`resolve_entity`, else a note by path or slug.
        """
        ...

    def ranked_seeds(self, names: Sequence[str]) -> dict[str, list[str]]:
        """The note keys each of ``names`` seeds in :meth:`ranked_neighbors` (empty: none)."""
        ...

    def paths(
        self,
        source: str,
        target: str,
        *,
        max_hops: int = 6,
        rel_types: Collection[str] | None = None,
        k: int = 1,
    ) -> list[list[tuple[str, str]]]: ...

    def backlinks(self, path: str) -> list[dict[str, Any]]: ...

    def link_gaps(self, *, scope: str | None = None, limit: int = 25) -> list[dict[str, Any]]: ...

    def search(
        self,
        pattern: str,
        *,
        globs: Sequence[str] = (),
        fixed: bool = False,
        ignore_case: bool = False,
        k: int | None = None,
    ) -> list[Match]: ...

    def ranked_search(
        self,
        query_text: str,
        *,
        project: str | None = None,
        limit: int = 10,
    ) -> list[dict[str, Any]]: ...

    def resolve(self, name: str) -> list[dict[str, Any]]: ...

    def resolve_entity(self, name: str) -> EntityResolution:
        """What a graph verb's name argument means: an exact name, alias, path, wikilink or partial name.

        Every name-taking graph verb resolves its argument through this first (#968); see
        :mod:`scout.kb.name_resolution`. Only the reader's own entities are candidates or suggestions.
        """
        ...

    def via(
        self,
        chains: Sequence[Chain],
        *,
        max_depth: int = DEFAULT_MAX_DEPTH,
        exclude_hubs: int | bool | None = None,
        statuses: Collection[str] | None = None,
        types: Collection[str] | None = None,
        limit: int | None = None,
    ) -> dict[str, Any]:
        """The entities at the end of typed relationship chains, intersected, with evidence (:mod:`scout.kb.chain`)."""
        ...

    def name_lookup(
        self,
        token: str,
        *,
        max_results: int = 5,
        distance_threshold: float = 0.7,
        types: Collection[str] | None = None,
    ) -> list[dict[str, Any]]: ...

    def stats(self) -> dict[str, Any]: ...

    def validate(self) -> tuple[list[dict[str, str]], list[dict[str, str]]]: ...


def check_snapshot_sha(vault: Path, snapshot_sha: str | None) -> None:
    """Refuse a ``build(snapshot_sha=...)`` that names a commit other than the working tree's HEAD."""
    if snapshot_sha is None:
        return
    from scout.kb.export_jsonl import _git_head_sha

    want = snapshot_sha.strip().lower()
    head = _git_head_sha(vault).lower()
    if len(want) < 7 or not head or not head.startswith(want):
        raise ValueError(
            f"build(snapshot_sha={snapshot_sha!r}) builds the working tree, whose HEAD is "
            f"{head[:12] or 'unknown'}; check the commit out in its own worktree and build there"
        )


FILES_CAPABILITIES = Capabilities(
    pattern_queries=False,
    fulltext=False,
    regex_search=True,
    vector=False,
    edge_properties=False,
    body_links=True,
    transactions=False,
)


def _matches_scope(rel_path: str, scope: str) -> bool:
    if any(ch in scope for ch in "*?"):
        return glob_match(scope, rel_path)
    prefix = scope.rstrip("/")
    return rel_path == prefix or rel_path.startswith(prefix + "/")


class FilesBackend:
    """Reference :class:`KBBackend` backed directly by markdown files and :class:`KnowledgeGraph`."""

    def __init__(
        self,
        vault: Path,
        reader: str,
        *,
        kb_root: str | None = None,
        schema: str | None = None,
        graph: KnowledgeGraph | None = None,
    ) -> None:
        self._vault = vault.resolve()
        self._reader = reader
        self._kb_root = kb_root
        self._schema = schema
        self._graph: KnowledgeGraph | None = graph
        self._prop_graph: PropertyGraph | None = None
        # The ranked walk's adjacency per ``typed_walk``, with the property graph it was built from.
        self._walks: dict[bool, tuple[PropertyGraph, WalkGraph]] = {}

    @property
    def kind(self) -> str:
        return "files"

    @property
    def vault(self) -> Path:
        return self._vault

    @property
    def reader(self) -> str:
        return self._reader

    def capabilities(self) -> Capabilities:
        return FILES_CAPABILITIES

    def _ensure_graph(self) -> KnowledgeGraph:
        if self._graph is None:
            self._graph = load_graph(self._vault, self._reader, self._kb_root, self._schema)
        return self._graph

    def _ensure_property_graph(self) -> PropertyGraph:
        if self._prop_graph is None:
            g = self._ensure_graph()
            self._prop_graph = build_property_graph(
                self._vault,
                self._reader,
                graph=g,
                kb_root=self._kb_root,
                schema=self._schema,
                include_body=False,
            )
        return self._prop_graph

    def close(self) -> None:
        """Drop the cached graphs; the next call reloads from disk."""
        self._graph = None
        self._prop_graph = None

    def __enter__(self) -> FilesBackend:
        return self

    def __exit__(self, *exc: object) -> None:
        self.close()

    def build(self, *, snapshot_sha: str | None = None) -> dict[str, Any]:
        """Refresh the in-memory ontology and body-link graph from disk."""
        check_snapshot_sha(self._vault, snapshot_sha)
        self._graph = load_graph(self._vault, self._reader, self._kb_root, self._schema)
        self._prop_graph = build_property_graph(
            self._vault,
            self._reader,
            graph=self._graph,
            kb_root=self._kb_root,
            schema=self._schema,
            include_body=False,
        )
        return {
            "kind": self.kind,
            "reader": self._reader,
            "requested_sha": snapshot_sha,
            "sha": self._prop_graph.meta["sha"],
            "notes": self._prop_graph.meta["notes"],
            "entities": len(self._graph.entities),
            "relationships": len(self._graph.relationships),
        }

    def entities(self, *, visibility: str | None = None, **filters: Any) -> list[dict[str, Any]]:
        return query_rows(self._ensure_graph(), filters, visibility)

    def entity(self, name: str) -> dict[str, Any] | None:
        return self._ensure_graph().entity(name)

    def related(self, name: str) -> list[dict[str, Any]]:
        g = self._ensure_graph()
        return [{**r, "label": g.label_of(r["target"])} for r in g.related(name)]

    def neighbors(
        self,
        names: str | Sequence[str],
        *,
        depth: int = 2,
        rel_types: Collection[str] | None = None,
        node_types: Collection[str] | None = None,
        limit: int | None = None,
    ) -> list[dict[str, Any]]:
        if depth <= 0 or (limit is not None and limit <= 0):
            return []
        g = self._ensure_graph()
        seeds = [names] if isinstance(names, str) else list(names)
        valid_seeds = [s for s in seeds if s in g.entities]
        if not valid_seeds:
            return []

        allow_rels = set(rel_types) if rel_types else None
        allow_nodes = {t.lower() for t in node_types} if node_types else None
        adj = g._adjacency()

        seen: set[str] = set(valid_seeds)
        queue: deque[tuple[str, int, list[tuple[str, str]]]] = deque((s, 0, []) for s in valid_seeds)
        out: list[dict[str, Any]] = []

        while queue:
            node, hops, path = queue.popleft()
            if hops >= depth:
                continue
            for rtype, target in adj.get(node, []):
                if allow_rels is not None and rtype not in allow_rels:
                    continue
                if target in seen:
                    continue
                seen.add(target)
                new_path = [*path, (rtype, target)]
                queue.append((target, hops + 1, new_path))

                if allow_nodes is not None:
                    ent = g.entities.get(target)
                    etype = str(ent.get("type", "")).lower() if ent else ""
                    if etype not in allow_nodes:
                        continue

                out.append(
                    {
                        "entity": target,
                        "hops": hops + 1,
                        "via": rtype,
                        "path": new_path,
                        "_label": g.label_of(target),
                    }
                )
                if limit is not None and len(out) >= limit:
                    return out
        return out

    def ranked_neighbors(
        self,
        names: str | Sequence[str],
        *,
        limit: int = DEFAULT_LIMIT,
        layers: Collection[str] | None = None,
        typed_walk: bool = False,
        all_notes: bool = False,
    ) -> list[dict[str, Any]]:
        if limit <= 0 or not reads_any(self._reader):
            return []
        walk = self._walk_graph(typed_walk)
        wanted = [names] if isinstance(names, str) else list(names)
        seeds = resolve_seeds(self.resolve_entity, self.resolve, wanted, walk)
        root = kb_prefix(self._vault, self._kb_root)
        return walk.rank(seeds, limit=limit, layers=layers, within=None if all_notes else root, kb_root=root)

    def ranked_seeds(self, names: Sequence[str]) -> dict[str, list[str]]:
        if not reads_any(self._reader):
            return {name: [] for name in names}
        return seed_notes(self.resolve_entity, self.resolve, names, self._walk_graph(False))

    def _walk_graph(self, typed_walk: bool) -> WalkGraph:
        """The ranked walk's adjacency, kept until the property graph is rebuilt."""
        pg = self._ensure_property_graph()
        cached = self._walks.get(typed_walk)
        if cached is None or cached[0] is not pg:
            nodes, edges = walk_inputs_from_property_graph(pg)
            cached = self._walks[typed_walk] = (pg, WalkGraph(nodes, edges, typed_walk=typed_walk))
        return cached[1]

    def paths(
        self,
        source: str,
        target: str,
        *,
        max_hops: int = 6,
        rel_types: Collection[str] | None = None,
        k: int = 1,
    ) -> list[list[tuple[str, str]]]:
        if k <= 0 or max_hops < 0:
            return []
        g = self._ensure_graph()
        if source not in g.entities or target not in g.entities:
            return []
        if source == target:
            return [[]]
        if max_hops == 0:
            return []

        allow_rels = set(rel_types) if rel_types else None
        adj = g._adjacency()

        if k == 1:
            # Fast single-path BFS with visited set (exact match with KnowledgeGraph.path)
            seen = {source}
            q1: deque[tuple[str, list[tuple[str, str]]]] = deque([(source, [])])
            while q1:
                node, p = q1.popleft()
                if len(p) >= max_hops:
                    continue
                for rtype, nxt in adj.get(node, []):
                    if allow_rels is not None and rtype not in allow_rels:
                        continue
                    if nxt in seen:
                        continue
                    new_p = [*p, (rtype, nxt)]
                    if nxt == target:
                        return [new_p]
                    seen.add(nxt)
                    q1.append((nxt, new_p))
            return []

        # Up to k shortest paths (all of minimum hop length, matching Cypher allShortestPaths), in
        # breadth-first discovery order. Every node on a shortest path sits at distance i from the
        # source and L - i from the target, so walking only those edges enumerates exactly the
        # shortest paths; an unreachable target costs one BFS instead of every simple path.
        def allowed(rtype: str) -> bool:
            return allow_rels is None or rtype in allow_rels

        dist_s: dict[str, int] = {source: 0}
        qs: deque[str] = deque([source])
        while qs and target not in dist_s:
            node = qs.popleft()
            if dist_s[node] >= max_hops:
                continue
            for rtype, nxt in adj.get(node, []):
                if allowed(rtype) and nxt not in dist_s:
                    dist_s[nxt] = dist_s[node] + 1
                    qs.append(nxt)
        if target not in dist_s:
            return []
        shortest = dist_s[target]

        reverse: dict[str, list[str]] = {}
        for node, edges in adj.items():
            for rtype, nxt in edges:
                if allowed(rtype):
                    reverse.setdefault(nxt, []).append(node)
        dist_t: dict[str, int] = {target: 0}
        qt: deque[str] = deque([target])
        while qt:
            node = qt.popleft()
            if dist_t[node] >= shortest:
                continue
            for prev in reverse.get(node, []):
                if prev not in dist_t:
                    dist_t[prev] = dist_t[node] + 1
                    qt.append(prev)

        found: list[list[tuple[str, str]]] = []

        def walk(node: str, depth: int, prefix: list[tuple[str, str]]) -> None:
            for rtype, nxt in adj.get(node, []):
                if len(found) >= k:
                    return
                if not allowed(rtype) or dist_s.get(nxt) != depth + 1 or dist_t.get(nxt) != shortest - depth - 1:
                    continue
                step = [*prefix, (rtype, nxt)]
                if nxt == target:
                    found.append(step)
                else:
                    walk(nxt, depth + 1, step)

        walk(source, 0, [])
        return found

    def backlinks(self, path: str) -> list[dict[str, Any]]:
        if not reads_any(self._reader):
            return []
        try:
            rel = normalize_rel(self._vault, path)
        except ValueError:
            return []
        if self._prop_graph is None:  # a graph already built answers at no cost
            indexed = note_index.backlinks(self._vault.resolve(), self._reader, rel)
            if indexed is not None:
                return indexed
        pg = self._ensure_property_graph()
        if rel not in pg.nodes:
            return []
        rows: list[dict[str, Any]] = []
        for edge in pg.edges:
            if edge["type"] == "LINKS_TO" and edge["dst"] == rel:
                src = edge["src"]
                src_node = pg.nodes.get(src, {})
                props = edge["props"]
                rows.append(
                    {
                        "source": src,
                        "count": props.get("count", 1),
                        "lines": list(props.get("lines", [])),
                        "sections": list(props.get("sections", [])),
                        "ambiguous": bool(props.get("ambiguous", False)),
                        "label": src_node.get("_label"),
                    }
                )
        rows.sort(key=lambda r: r["source"])
        return rows

    def link_gaps(self, *, scope: str | None = None, limit: int = 25) -> list[dict[str, Any]]:
        if limit <= 0 or not reads_any(self._reader):
            return []
        g = self._ensure_graph()
        pg = self._ensure_property_graph()
        note_to_entity = {rel_key: ename for ename, rel_key in pg.entity_keys.items()}
        typed_pairs = {(r["source"], r["target"]) for r in g.relationships} | {
            (r["target"], r["source"]) for r in g.relationships
        }

        gaps: list[dict[str, Any]] = []
        for edge in pg.edges:
            if edge["type"] != "LINKS_TO":
                continue
            src_rel, dst_rel = edge["src"], edge["dst"]
            src_ent = note_to_entity.get(src_rel)
            dst_ent = note_to_entity.get(dst_rel)
            if not src_ent or not dst_ent or src_ent == dst_ent:
                continue
            if (src_ent, dst_ent) in typed_pairs:
                continue
            if scope and not (_matches_scope(src_rel, scope) or _matches_scope(dst_rel, scope)):
                continue
            props = edge["props"]
            gaps.append(
                {
                    "source": src_ent,
                    "target": dst_ent,
                    "source_path": src_rel,
                    "target_path": dst_rel,
                    "count": props.get("count", 1),
                    "lines": list(props.get("lines", [])),
                    "source_label": g.label_of(src_ent),
                    "target_label": g.label_of(dst_ent),
                }
            )
        gaps.sort(key=lambda r: (-int(r["count"]), str(r["source"]), str(r["target"])))
        return gaps[:limit]

    def search(
        self,
        pattern: str,
        *,
        globs: Sequence[str] = (),
        fixed: bool = False,
        ignore_case: bool = False,
        k: int | None = None,
    ) -> list[Match]:
        hits = search(self._vault, self._reader, pattern, globs, fixed=fixed, ignore_case=ignore_case)
        if k is not None and k >= 0:
            return hits[:k]
        return hits

    def ranked_search(
        self,
        query_text: str,
        *,
        project: str | None = None,
        limit: int = 10,
    ) -> list[dict[str, Any]]:
        """Deterministic lexical ranked search over visible markdown notes (reference fallback for full-text).

        Words are taken and compared in any language, accents or not (:mod:`scout.kb.word_forms`)."""
        if limit <= 0 or not query_text.strip() or not reads_any(self._reader):
            return []
        # Words that differ only in accents are one, and count once.
        unique_terms = {word_forms.fold(t): word_forms.spellings(t) for t in word_forms.search_words(query_text)}
        if not unique_terms:
            return []

        # A note's umlauts are only spelled out for a word that may be: it doubles the reading.
        spelled = any(pair in f for forms in unique_terms.values() for f in forms for pair in ("ae", "oe", "ue"))

        def written(text: str) -> tuple[str, ...]:
            return word_forms.spellings(text) if spelled else (word_forms.fold(text),)

        allowed_paths: set[str] | None = None
        proj_prefix = ""
        if project:
            pg = self._ensure_property_graph()
            proj_key = pg.entity_keys.get(project)
            if not proj_key:
                return []
            proj_prefix = f"{Path(proj_key).parent.as_posix()}/"
            allowed_paths = {
                e["src"] for e in pg.edges if e["dst"] == proj_key and e["type"] in ("LINKS_TO", "ABOUT")
            } | {e["dst"] for e in pg.edges if e["src"] == proj_key and e["type"] in ("LINKS_TO", "ABOUT")}

        rows: list[dict[str, Any]] = []
        for rel, flabel in visible_files(self._vault, self._reader, ("**/*.md",)):
            if allowed_paths is not None and rel not in allowed_paths and not rel.startswith(proj_prefix):
                continue
            try:
                data = (self._vault / rel).read_bytes()
            except OSError:
                continue
            if b"\x00" in data:
                continue
            text = data.decode("utf-8", errors="replace")
            stem = Path(rel).stem
            title = stem
            for line in text.splitlines()[:40]:
                hm = HEADING_RE.match(line)
                if hm and len(hm.group(1)) == 1:
                    title = f"{stem} {hm.group(2)}"
                    break
            titles, bodies = written(title), written(text)
            title_hits = sum(1 for forms in unique_terms.values() if any(f in t for f in forms for t in titles))
            body_hits = sum(max(b.count(f) for f in forms for b in bodies) for forms in unique_terms.values())
            if title_hits == 0 and body_hits == 0:
                continue
            score = round(2.5 * title_hits + math.log1p(body_hits), 4)
            rows.append(
                {
                    "path": rel,
                    "layer": layer_of(rel),
                    "score": score,
                    "label": flabel.to_json(),
                }
            )
        rows.sort(key=lambda r: (-float(r["score"]), str(r["path"])))
        return rows[:limit]

    def resolve(self, name: str) -> list[dict[str, Any]]:
        return resolve(self._vault, self._reader, self._ensure_graph(), name)

    def resolve_entity(self, name: str) -> EntityResolution:
        return resolve_entity_name(self._ensure_graph(), name)

    def via(
        self,
        chains: Sequence[Chain],
        *,
        max_depth: int = DEFAULT_MAX_DEPTH,
        exclude_hubs: int | bool | None = None,
        statuses: Collection[str] | None = None,
        types: Collection[str] | None = None,
        limit: int | None = None,
    ) -> dict[str, Any]:
        """:func:`~scout.kb.chain.run_chains` over :meth:`KnowledgeGraph.typed_adjacency` (inverses included)."""
        return run_chains(
            _FilesChainGraph(self._ensure_graph()),
            chains,
            max_depth=max_depth,
            exclude_hubs=exclude_hubs,
            statuses=statuses,
            types=types,
            limit=limit,
        )

    def name_lookup(
        self,
        token: str,
        *,
        max_results: int = 5,
        distance_threshold: float = 0.7,
        types: Collection[str] | None = None,
    ) -> list[dict[str, Any]]:
        return self._ensure_graph().name_lookup(
            token,
            max_results=max_results,
            distance_threshold=distance_threshold,
            types=types,
        )

    def stats(self) -> dict[str, Any]:
        g = self._ensure_graph()
        by_type = dict(sorted(Counter(str(e.get("type", "unknown")) for e in g.entities.values()).items()))
        by_rel = dict(sorted(Counter(r["type"] for r in g.relationships).items()))
        return {
            "entities": len(g.entities),
            "relationships": len(g.relationships),
            "by_type": by_type,
            "by_rel_type": by_rel,
        }

    def validate(self) -> tuple[list[dict[str, str]], list[dict[str, str]]]:
        g = self._ensure_graph()
        errors = g.validate()
        return errors, list(g.known_gaps)


def _entity_facts(ent: Mapping[str, Any]) -> NodeInfo:
    """An entity's type, status and label as both backends report them (:func:`~scout.kb.chain.status_text`)."""
    label = ent.get("_label")
    return NodeInfo(
        type=str(ent.get("type", "")).strip(),
        status=status_text(ent.get("status")),
        label=label if isinstance(label, Mapping) else None,
    )


class _FilesChainGraph:
    """:class:`~scout.kb.chain.ChainGraph` over one reader's :class:`KnowledgeGraph`."""

    def __init__(self, graph: KnowledgeGraph) -> None:
        self._g = graph

    def expand(
        self, nodes: Collection[str], rels: frozenset[str] | None, *, declared: bool = False
    ) -> dict[str, list[tuple[str, str]]]:
        adj = self._g.typed_adjacency(declared=declared)
        return {n: [(t, d) for t, d in adj.get(n, ()) if rels is None or t in rels] for n in nodes}

    def info(self, names: Collection[str]) -> dict[str, NodeInfo]:
        ents, notes = self._g.entities, self._g.notes
        facts = {n: _entity_facts(ents[n]) for n in names if n in ents}
        facts |= {n: replace(_entity_facts(notes[n]), note=True) for n in names if n in notes and n not in ents}
        return facts

    def projects(self) -> dict[str, NodeInfo]:
        facts = {n: _entity_facts(e) for n, e in self._g.entities.items()}
        return {n: f for n, f in facts.items() if f.type.lower() == "project"}

    def rel_types(self) -> set[str]:
        return {r["type"] for r in (*self._g.relationships, *self._g.note_relationships)}


def resolve_backend_kind(
    vault: Path,
    *,
    kind: str | None = None,
    env: Mapping[str, str] | None = None,
) -> str:
    """Resolve active KB backend kind: explicit arg -> ``SCOUT_KB_BACKEND`` -> ``scout-config.yaml`` -> ``files``."""
    environ = os.environ if env is None else env
    chosen = kind or environ.get(BACKEND_ENV)
    if not chosen:
        from scout.config import load_config

        cfg = load_config(vault)
        kb_cfg = cfg.get("kb")
        if isinstance(kb_cfg, dict):
            backend_cfg = kb_cfg.get("backend")
            if isinstance(backend_cfg, str):
                chosen = backend_cfg
            elif isinstance(backend_cfg, dict) and isinstance(backend_cfg.get("kind"), str):
                chosen = backend_cfg["kind"]
    resolved = (chosen or DEFAULT_BACKEND_KIND).strip().lower() or DEFAULT_BACKEND_KIND
    if resolved not in SUPPORTED_BACKENDS:
        allowed = ", ".join(SUPPORTED_BACKENDS)
        raise ConfigError(f"Unsupported KB backend {resolved!r} (supported: {allowed})")
    return resolved


def open_backend(
    vault: Path,
    reader: str,
    *,
    kind: str | None = None,
    kb_root: str | None = None,
    schema: str | None = None,
    env: Mapping[str, str] | None = None,
    graph: KnowledgeGraph | None = None,
) -> KBBackend:
    """Open the configured :class:`KBBackend` for ``(vault, reader)``."""
    resolved = resolve_backend_kind(vault, kind=kind, env=env)
    if resolved == "relate":
        from scout.kb.relate_backend import RelateBackend

        return RelateBackend(vault, reader, kb_root=kb_root, schema=schema)
    return FilesBackend(vault, reader, kb_root=kb_root, schema=schema, graph=graph)
