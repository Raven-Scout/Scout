"""Ranked neighbourhood walk over typed edges and body links (``kb neighbors --ranked``, #969).

A personalised PageRank from the seed notes over an undirected, weighted note graph:

- **Edges.** A pair of notes joined by a typed frontmatter relationship (either direction, any
  type) gets weight :data:`TYPED_WEIGHT`; a pair joined by a body ``[[wikilink]]`` (either
  direction) gets :data:`LINK_WEIGHT`. Presence counts, not the number of links, so a note that
  links a page ten times weighs the same as one that links it once. A pair with both gets both.
- **Walk.** Restart probability :data:`RESTART` to the seeds (uniform over them), no hub damping,
  :data:`ITERATIONS` power iterations. A note with no edges hands its mass back to the seeds.
- **Result.** The top ``limit`` notes of any layer, seeds excluded, each with its score and one
  line of why: the edge that brought it the most mass on the last step.

The settings are the Track S prototype's (#967), picked on half the eval items and validated on
the other half. Hidden notes never reach this module: each backend builds the nodes and edges from
its reader's own privacy-filtered view, and placeholder targets (unresolved links, attachments,
issue ids) are not notes, so neither a row nor a why line can name something the reader can't see.

Plain Python on purpose: scipy is not a dependency, and ~40 sparse sweeps over ~45k edges take a
fraction of a second.
"""

from __future__ import annotations

from collections.abc import Callable, Collection, Iterable, Mapping, Sequence
from dataclasses import dataclass
from operator import mul
from typing import Any

RESTART = 0.3
TYPED_WEIGHT = 3.0
LINK_WEIGHT = 1.0
ITERATIONS = 40
DEFAULT_LIMIT = 15
SCORE_DIGITS = 6


@dataclass(frozen=True)
class WalkNode:
    """A visible note: its vault-relative path, entity name (if any), layer and privacy label."""

    key: str
    name: str | None = None
    layer: str = ""
    label: Mapping[str, Any] | None = None


@dataclass(frozen=True)
class WalkEdge:
    """A directed edge between two notes: typed (``rel_type`` set) or a body link (``count`` links)."""

    src: str
    dst: str
    rel_type: str | None = None
    count: int = 1


@dataclass
class _Pair:
    """What joins two notes, seen from ``a`` (the smaller key) to ``b``."""

    typed_ab: set[str]
    typed_ba: set[str]
    links_ab: int = 0
    links_ba: int = 0


def kb_folder(path: str) -> str:
    """The top folder under ``knowledge-base/`` (``projects``, ``people``...), or ``""``."""
    parts = path.split("/")
    return parts[1] if len(parts) > 2 and parts[0] == "knowledge-base" else ""


def matches_layer(node: WalkNode, wanted: Collection[str]) -> bool:
    """True when ``node``'s layer or its ``knowledge-base/`` folder is one of ``wanted``.

    So ``projects`` keeps every note under ``knowledge-base/projects/`` (front pages and
    ``knowledge/`` notes alike), while ``front-page`` or ``knowledge`` picks one kind across folders.
    """
    return node.layer in wanted or kb_folder(node.key) in wanted


def resolve_seeds(
    resolve: Callable[[str], Sequence[Mapping[str, Any]]],
    names: Iterable[str],
    known: Collection[str],
) -> list[str]:
    """Seed note keys for ``names``, through the backend's own ``resolve()``.

    Every exact match of a name is a seed; a name with no exact match takes only its best fuzzy
    match. Paths outside ``known`` (the walk's notes) are dropped. Order is kept, duplicates go.
    """
    seeds: list[str] = []
    for name in names:
        rows = [r for r in resolve(name) if r.get("path") in known]
        exact = [r for r in rows if r.get("match_strength") == "exact"]
        for row in exact or rows[:1]:
            path = str(row["path"])
            if path not in seeds:
                seeds.append(path)
    return seeds


def _display(node: WalkNode) -> str:
    return node.name or node.key


def _why(other: WalkNode, pair: _Pair, node_is_a: bool) -> str:
    out_types, in_types = (pair.typed_ab, pair.typed_ba) if node_is_a else (pair.typed_ba, pair.typed_ab)
    links_out, links_in = (pair.links_ab, pair.links_ba) if node_is_a else (pair.links_ba, pair.links_ab)
    who = _display(other)
    if out_types:
        return f"typed {sorted(out_types)[0]} → {who}"
    if in_types:
        return f"typed {sorted(in_types)[0]} ← {who}"

    def times(n: int) -> str:
        return f" ×{n}" if n > 1 else ""

    if links_out and links_in:
        return f"links to and from {who}"
    if links_in:
        return f"linked from {who}{times(links_in)}"
    return f"links to {who}{times(links_out)}"


def rank_neighbors(
    nodes: Iterable[WalkNode],
    edges: Iterable[WalkEdge],
    seeds: Sequence[str],
    *,
    limit: int = DEFAULT_LIMIT,
    layers: Collection[str] | None = None,
    typed_only: bool = False,
    restart: float = RESTART,
    iterations: int = ITERATIONS,
) -> list[dict[str, Any]]:
    """Rank the notes around ``seeds`` and return the top ``limit`` rows.

    Rows: ``path``, ``name`` (entity name or None), ``layer``, ``score``, ``why``, ``via`` (the
    neighbour the why line names) and ``label``. Ordered by score, then path. ``layers`` keeps
    only notes that :func:`matches_layer`; the walk itself still runs through every note.
    ``typed_only`` drops body links from the walk.
    """
    if limit <= 0:
        return []
    by_key = {n.key: n for n in nodes}
    keys = sorted(by_key)
    index = {k: i for i, k in enumerate(keys)}
    seed_idx = sorted({index[s] for s in seeds if s in index})
    if not seed_idx:
        return []

    pairs: dict[tuple[str, str], _Pair] = {}
    for e in edges:
        if e.src == e.dst or e.src not in index or e.dst not in index:
            continue
        if e.rel_type is None and typed_only:
            continue
        a, b = (e.src, e.dst) if e.src < e.dst else (e.dst, e.src)
        pair = pairs.get((a, b))
        if pair is None:
            pair = pairs[(a, b)] = _Pair(set(), set())
        forward = e.src == a
        if e.rel_type is not None:
            (pair.typed_ab if forward else pair.typed_ba).add(e.rel_type)
        elif forward:
            pair.links_ab += max(1, e.count)
        else:
            pair.links_ba += max(1, e.count)

    n = len(keys)
    neighbours: list[list[tuple[int, float]]] = [[] for _ in range(n)]
    for (a, b), pair in sorted(pairs.items()):
        w = (TYPED_WEIGHT if pair.typed_ab or pair.typed_ba else 0.0) + (
            LINK_WEIGHT if pair.links_ab or pair.links_ba else 0.0
        )
        ia, ib = index[a], index[b]
        neighbours[ia].append((ib, w))
        neighbours[ib].append((ia, w))

    # The graph is undirected, so a note's in-neighbours are its neighbours. Each one sends the
    # share w / its total weight; pulling those sums with map() keeps the inner loop in C.
    totals = [sum(w for _, w in nbrs) for nbrs in neighbours]
    in_idx = [[j for j, _ in nbrs] for nbrs in neighbours]
    in_w = [[w / totals[j] for j, w in nbrs] for nbrs in neighbours]
    # Mass reaches other notes only along edges, so only a seed can be dangling and hold mass.
    dangling = [s for s in seed_idx if not totals[s]]

    share = 1.0 / len(seed_idx)
    rank = [0.0] * n
    for s in seed_idx:
        rank[s] = share
    walk = 1.0 - restart
    for _ in range(iterations):
        # A note with no edges hands its mass back to the seeds, like the restart does.
        back = (restart + walk * sum(rank[i] for i in dangling)) * share
        get = rank.__getitem__
        rank = [walk * sum(map(mul, map(get, idx), ws)) for idx, ws in zip(in_idx, in_w, strict=True)]
        for s in seed_idx:
            rank[s] += back

    seed_set = set(seed_idx)
    wanted = set(layers) if layers else None
    candidates = [
        i
        for i in range(n)
        if i not in seed_set and rank[i] > 0.0 and (wanted is None or matches_layer(by_key[keys[i]], wanted))
    ]
    candidates.sort(key=lambda i: (-round(rank[i], 12), keys[i]))

    rows: list[dict[str, Any]] = []
    for i in candidates[:limit]:
        node = by_key[keys[i]]
        # The neighbour whose last step brought this note the most mass, ties to the smaller path.
        _, best_j = min(((-round(rank[j] * w / totals[j], 12), keys[j]), j) for j, w in neighbours[i])
        other = by_key[keys[best_j]]
        a, b = (node.key, other.key) if node.key < other.key else (other.key, node.key)
        rows.append(
            {
                "path": node.key,
                "name": node.name,
                "layer": node.layer,
                "score": round(rank[i], SCORE_DIGITS),
                "why": _why(other, pairs[(a, b)], node.key == a),
                "via": other.key,
                "label": dict(node.label) if node.label is not None else None,
            }
        )
    return rows


def walk_inputs_from_property_graph(pg: Any) -> tuple[list[WalkNode], list[WalkEdge]]:
    """Walk nodes and edges from a :class:`~scout.kb.export_jsonl.PropertyGraph`.

    Only ``Note`` nodes take part; ``CITES`` duplicates a ``LINKS_TO`` and is skipped.
    """
    nodes = [
        WalkNode(
            key=key,
            name=node["props"].get("name"),
            layer=str(node["props"].get("layer", "")),
            label=node.get("_label"),
        )
        for key, node in pg.nodes.items()
        if "Note" in node.get("labels", ())
    ]
    edges: list[WalkEdge] = []
    for e in pg.edges:
        props = e.get("props") or {}
        if props.get("origin") == "frontmatter":
            edges.append(WalkEdge(e["src"], e["dst"], rel_type=str(props.get("ontology_type") or e["type"])))
        elif e["type"] == "LINKS_TO":
            edges.append(WalkEdge(e["src"], e["dst"], count=int(props.get("count") or 1)))
    return nodes, edges
