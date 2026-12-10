"""Ranked neighbourhood walk over typed edges and body links (``kb neighbors --ranked``, #969).

A personalised PageRank from the seed notes over an undirected, weighted note graph:

- **Edges.** A pair of notes joined by a typed frontmatter relationship (either direction, any
  type) gets weight :data:`TYPED_WEIGHT`; a pair joined by a body ``[[wikilink]]`` (either
  direction) gets :data:`LINK_WEIGHT`. Presence counts, not the number of links, so a note that
  links a page ten times weighs the same as one that links it once. A pair with both gets both.
- **Walk.** Restart probability :data:`RESTART` to the seeds (uniform over them), no hub damping,
  :data:`ITERATIONS` power iterations. A note with no edges hands its mass back to the seeds.
- **Result.** The top ``limit`` notes of any layer under the KB root (every folder on request),
  seeds excluded, each with its score and one line of why: the edge that brought it the most mass
  on the last step. The walk itself runs through every visible note.

The settings are the Track S prototype's (#967), picked on half the eval items and validated on
the other half. Hidden notes never reach this module: each backend builds the nodes and edges from
its reader's own privacy-filtered view, and placeholder targets (unresolved links, attachments,
issue ids) are not notes, so neither a row nor a why line can name something the reader can't see.

Plain Python on purpose: scipy is not a dependency, and ~40 sparse sweeps over ~45k edges take a
fraction of a second.
"""

from __future__ import annotations

import os
import sys
from collections.abc import Callable, Collection, Iterable, Mapping, Sequence
from dataclasses import dataclass
from operator import itemgetter, mul
from pathlib import Path
from typing import Any

from scout import layout
from scout.kb.name_resolution import AMBIGUOUS, RESOLVED, EntityResolution

if sys.version_info >= (3, 12):
    from math import sumprod
else:  # pragma: no cover - the engine's floor is 3.11; CI runs 3.12

    def sumprod(p: Iterable[float], q: Iterable[float]) -> float:
        return sum(map(mul, p, q))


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


_NO_TYPES: frozenset[str] = frozenset()


class _Pair:
    """What joins two notes, seen from ``a`` (the smaller key) to ``b``.

    Most pairs are only linked, so the typed sets start shared and empty.
    """

    __slots__ = ("links_ab", "links_ba", "typed_ab", "typed_ba")

    def __init__(self) -> None:
        self.typed_ab = self.typed_ba = _NO_TYPES
        self.links_ab = self.links_ba = 0


# The per-kind folders a space holds on layout v2 (scout.layout.SPACE_PATHS, without the space's own root).
_SPACE_KINDS = frozenset(k for k in layout.SPACE_PATHS if k != "root")


def kb_prefix(vault: Path, kb_root: str | None) -> str:
    """The KB root as a vault-relative folder (``knowledge-base``), or ``""`` when it is the vault.

    ``kb_root`` resolves the way :func:`scout.kb.read.load_graph` resolves it.
    """
    kb = Path(kb_root) if kb_root else vault / "knowledge-base"
    rel = os.path.relpath(kb.resolve(), vault.resolve()).replace(os.sep, "/")
    return "" if rel == "." else rel


def in_folder(path: str, folder: str) -> bool:
    """True when ``path`` is inside ``folder`` (``""`` is the whole vault)."""
    return not folder or path.startswith(folder + "/")


def kb_folder(path: str, root: str = "knowledge-base") -> str:
    """The top folder under the KB ``root`` (``projects``, ``people``...), or ``""``."""
    if not in_folder(path, root):
        return ""
    rest = path[len(root) + 1 :] if root else path
    return rest.split("/", 1)[0] if "/" in rest else ""


def matches_layer(node: WalkNode, wanted: Collection[str], root: str = "knowledge-base") -> bool:
    """True when ``node``'s layer or its folder under the KB ``root`` is one of ``wanted``.

    So ``projects`` keeps every note under ``knowledge-base/projects/`` (front pages and
    ``knowledge/`` notes alike), while ``front-page`` or ``knowledge`` picks one kind across folders.
    On layout v2 a kind's folder sits in a space (``knowledge-base/<space>/projects/``), so the
    folder under the space counts too when it is one of the per-space kinds.
    """
    if node.layer in wanted:
        return True
    top = kb_folder(node.key, root)
    if top in wanted:
        return True
    if not top:
        return False
    kind = kb_folder(node.key, f"{root}/{top}" if root else top)
    return kind in _SPACE_KINDS and kind in wanted


def note_key(name: str, known: Collection[str]) -> str | None:
    """``name`` as one of the walk's notes: a vault-relative path, with or without ``.md``."""
    path = name.strip().replace("\\", "/").strip("/")
    for key in (path, f"{path}.md"):
        if path and key in known:
            return key
    return None


def seed_notes(
    resolve_entity: Callable[[str], EntityResolution],
    resolve: Callable[[str], Sequence[Mapping[str, Any]]],
    names: Iterable[str],
    walk: WalkGraph,
) -> dict[str, list[str]]:
    """The note keys each of ``names`` seeds, in order.

    A name ``resolve_entity`` resolves (#968: a name, alias, slug, path, wikilink or partial name)
    seeds its entity's note. Any other name seeds a note by its path (with or without ``.md``) or
    by its exact matches from ``resolve`` (a plain note's slug); never a fuzzy guess. An ambiguous
    name seeds nothing: the CLI refuses it before it gets here.
    """
    out: dict[str, list[str]] = {}
    for name in names:
        res = resolve_entity(name)
        keys: list[str] = []
        if res.status == RESOLVED and res.name is not None:
            keys = list(walk.by_name.get(res.name, ()))
        if not keys and res.status != AMBIGUOUS:
            key = note_key(name, walk.index)
            if key is not None:
                keys = [key]
            else:
                keys = [
                    str(r["path"])
                    for r in resolve(name)
                    if r.get("match_strength") == "exact" and r.get("path") in walk.index
                ]
        out[name] = keys
    return out


def resolve_seeds(
    resolve_entity: Callable[[str], EntityResolution],
    resolve: Callable[[str], Sequence[Mapping[str, Any]]],
    names: Iterable[str],
    walk: WalkGraph,
) -> list[str]:
    """Every note :func:`seed_notes` finds for ``names``, in order, without duplicates."""
    seeds: list[str] = []
    for keys in seed_notes(resolve_entity, resolve, names, walk).values():
        seeds.extend(k for k in keys if k not in seeds)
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


def _gather(idx: list[int]) -> Callable[[Sequence[float]], Sequence[float]]:
    """A C-speed ``lambda rank: [rank[i] for i in idx]`` (``itemgetter`` returns a bare item for one)."""
    if len(idx) > 1:
        return itemgetter(*idx)
    if idx:
        only = idx[0]
        return lambda rank: (rank[only],)
    return lambda rank: ()


class WalkGraph:
    """The walk's weighted, undirected adjacency: built once per graph, reused for every seed set.

    Building it (pairing ~45k directed edges, normalising weights) costs about as much as one walk,
    so each backend keeps one per compiled graph or snapshot and ``typed_walk`` setting.
    """

    def __init__(self, nodes: Iterable[WalkNode], edges: Iterable[WalkEdge], *, typed_walk: bool = False) -> None:
        self.by_key = {n.key: n for n in nodes}
        self.keys = sorted(self.by_key)
        self.index = {k: i for i, k in enumerate(self.keys)}
        #: Entity name -> the note keys that define it (one, unless two notes claim the name).
        self.by_name: dict[str, list[str]] = {}
        for note in self.keys:
            name = self.by_key[note].name
            if name:
                self.by_name.setdefault(name, []).append(note)
        index = self.index

        pairs: dict[tuple[str, str], _Pair] = {}
        for e in edges:
            src, dst, rtype = e.src, e.dst, e.rel_type
            if src == dst or src not in index or dst not in index or (rtype is None and typed_walk):
                continue
            forward = src < dst
            key = (src, dst) if forward else (dst, src)
            pair = pairs.get(key)
            if pair is None:
                pair = pairs[key] = _Pair()
            if rtype is not None:
                if forward:
                    pair.typed_ab = pair.typed_ab | {rtype}
                else:
                    pair.typed_ba = pair.typed_ba | {rtype}
            elif forward:
                pair.links_ab += max(1, e.count)
            else:
                pair.links_ba += max(1, e.count)
        self.pairs = pairs

        n = len(self.keys)
        neighbours: list[list[tuple[int, float]]] = [[] for _ in range(n)]
        for (a, b), pair in sorted(pairs.items()):
            w = (TYPED_WEIGHT if pair.typed_ab or pair.typed_ba else 0.0) + (
                LINK_WEIGHT if pair.links_ab or pair.links_ba else 0.0
            )
            ia, ib = index[a], index[b]
            neighbours[ia].append((ib, w))
            neighbours[ib].append((ia, w))
        self.neighbours = neighbours
        self.totals = [sum(w for _, w in nbrs) for nbrs in neighbours]
        totals = self.totals
        # The graph is undirected, so a note's in-neighbours are its neighbours. Each one sends the
        # share w / its total weight; gathering and summing those in C keeps the sweep fast.
        self._sweep = [(_gather([j for j, _ in nbrs]), [w / totals[j] for j, w in nbrs]) for nbrs in neighbours]

    def scores(
        self, seeds: Sequence[str], *, restart: float = RESTART, iterations: int = ITERATIONS
    ) -> tuple[list[int], list[float]]:
        """``(seed indexes, rank vector)`` of the personalised PageRank from ``seeds``."""
        seed_idx = sorted({self.index[s] for s in seeds if s in self.index})
        rank = [0.0] * len(self.keys)
        if not seed_idx:
            return seed_idx, rank
        # Mass reaches other notes only along edges, so only a seed can be dangling and hold mass.
        dangling = [s for s in seed_idx if not self.totals[s]]
        share = 1.0 / len(seed_idx)
        for s in seed_idx:
            rank[s] = share
        walk = 1.0 - restart
        sweep = self._sweep
        for _ in range(iterations):
            # A note with no edges hands its mass back to the seeds, like the restart does.
            back = (restart + walk * sum(rank[i] for i in dangling)) * share
            rank = [walk * sumprod(gather(rank), ws) for gather, ws in sweep]
            for s in seed_idx:
                rank[s] += back
        return seed_idx, rank

    def rank(
        self,
        seeds: Sequence[str],
        *,
        limit: int = DEFAULT_LIMIT,
        layers: Collection[str] | None = None,
        within: str | None = None,
        kb_root: str = "knowledge-base",
        restart: float = RESTART,
        iterations: int = ITERATIONS,
    ) -> list[dict[str, Any]]:
        """The top ``limit`` rows around ``seeds``.

        Rows: ``path``, ``name`` (entity name or None), ``layer``, ``score``, ``why``, ``via`` (the
        neighbour the why line names) and ``label``. Ordered by score, then path. Only notes inside
        the folder ``within`` (None: anywhere) that :func:`matches_layer` ``layers`` (folders under
        ``kb_root``) are returned; the walk itself still runs through every note.
        """
        if limit <= 0:
            return []
        seed_idx, rank = self.scores(seeds, restart=restart, iterations=iterations)
        if not seed_idx:
            return []
        keys, by_key = self.keys, self.by_key
        seed_set = set(seed_idx)
        wanted = set(layers) if layers else None
        candidates = [
            i
            for i in range(len(keys))
            if i not in seed_set
            and rank[i] > 0.0
            and (within is None or in_folder(keys[i], within))
            and (wanted is None or matches_layer(by_key[keys[i]], wanted, kb_root))
        ]
        candidates.sort(key=lambda i: (-round(rank[i], 12), keys[i]))

        rows: list[dict[str, Any]] = []
        totals = self.totals
        for i in candidates[:limit]:
            node = by_key[keys[i]]
            # The neighbour whose last step brought this note the most mass, ties to the smaller path.
            _, best_j = min(((-round(rank[j] * w / totals[j], 12), keys[j]), j) for j, w in self.neighbours[i])
            other = by_key[keys[best_j]]
            a, b = (node.key, other.key) if node.key < other.key else (other.key, node.key)
            rows.append(
                {
                    "path": node.key,
                    "name": node.name,
                    "layer": node.layer,
                    "score": round(rank[i], SCORE_DIGITS),
                    "why": _why(other, self.pairs[(a, b)], node.key == a),
                    "via": other.key,
                    "label": dict(node.label) if node.label is not None else None,
                }
            )
        return rows


def rank_neighbors(
    nodes: Iterable[WalkNode],
    edges: Iterable[WalkEdge],
    seeds: Sequence[str],
    *,
    limit: int = DEFAULT_LIMIT,
    layers: Collection[str] | None = None,
    typed_walk: bool = False,
    within: str | None = None,
    restart: float = RESTART,
    iterations: int = ITERATIONS,
) -> list[dict[str, Any]]:
    """One-off :meth:`WalkGraph.rank`: build the adjacency for ``nodes``/``edges`` and rank ``seeds``.

    ``typed_walk`` drops body links from the walk.
    """
    graph = WalkGraph(nodes, edges, typed_walk=typed_walk)
    return graph.rank(seeds, limit=limit, layers=layers, within=within, restart=restart, iterations=iterations)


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
