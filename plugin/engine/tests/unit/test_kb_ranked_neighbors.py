"""Ranked ``kb neighbors`` (#969): the walk, both backends, visibility and the CLI shape.

The walk is a personalised PageRank over typed edges (weight 3) and body links (weight 1, presence
not count), both directions, restart 0.3, 40 iterations. The pure core is checked against a dense
reference and against the Track S prototype's formula. The backends are checked on a small fixture
vault; RelateBackend runs through the in-memory Cypher stub from ``test_kb_relate_backend`` (the real
engine is in ``tests/parity``). The latency budget is ``tests/perf/test_kb_ranked_walk_perf.py``.
"""

from __future__ import annotations

import json
import random
from pathlib import Path
from typing import Any

import pytest
from typer.testing import CliRunner

from scout.cli import app
from scout.kb.backend import FilesBackend, KBBackend
from scout.kb.export_jsonl import PropertyGraph
from scout.kb.name_resolution import AMBIGUOUS, NOT_FOUND, RESOLVED, EntityResolution
from scout.kb.ontology import clear_frontmatter_cache
from scout.kb.ranked_walk import (
    ITERATIONS,
    LINK_WEIGHT,
    RESTART,
    TYPED_WEIGHT,
    WalkEdge,
    WalkGraph,
    WalkNode,
    kb_folder,
    kb_prefix,
    matches_layer,
    note_key,
    rank_neighbors,
    resolve_seeds,
    seed_notes,
    walk_inputs_from_property_graph,
)
from scout.kb.read import cmd_neighbors_ranked
from scout.kb.relate_backend import RelateBackend
from tests.unit.test_kb_relate_backend import _FakeRelateDriver

ENGINE_SCHEMA = Path(__file__).resolve().parent.parent.parent / "scout" / "kb" / "schema.yaml"

ATLAS = "knowledge-base/projects/atlas/atlas.md"
BEACON = "knowledge-base/projects/beacon/beacon.md"
ALEX = "knowledge-base/people/alex.md"
PRIYA = "knowledge-base/people/priya.md"
SAM = "knowledge-base/people/sam.md"
DESIGN = "knowledge-base/projects/atlas/knowledge/atlas-design.md"
REVIEW = "knowledge-base/sources/vendor-review.md"
TOPIC = "knowledge-base/topics/lighthouse.md"
ACTIONS = "action-items-2026-01-05.md"


# --- the pure walk ---------------------------------------------------------------------------------


def _dense_reference(keys: list[str], edges: list[WalkEdge], seeds: list[str], typed_walk: bool) -> dict[str, float]:
    """Textbook personalised PageRank on a dense matrix: the oracle for the sparse walk."""
    idx = {k: i for i, k in enumerate(keys)}
    n = len(keys)
    typed = [[False] * n for _ in range(n)]
    linked = [[False] * n for _ in range(n)]
    for e in edges:
        if e.src == e.dst:
            continue
        a, b = idx[e.src], idx[e.dst]
        grid = typed if e.rel_type is not None else linked
        if grid is linked and typed_walk:
            continue
        grid[a][b] = grid[b][a] = True
    weight = [[TYPED_WEIGHT * typed[i][j] + LINK_WEIGHT * linked[i][j] for j in range(n)] for i in range(n)]
    restart = [1.0 / len(seeds) if k in seeds else 0.0 for k in keys]
    rank = list(restart)
    for _ in range(ITERATIONS):
        nxt = [RESTART * r for r in restart]
        for i in range(n):
            total = sum(weight[i])
            if total == 0:
                for j in range(n):
                    nxt[j] += (1 - RESTART) * rank[i] * restart[j]
                continue
            for j in range(n):
                nxt[j] += (1 - RESTART) * rank[i] * weight[i][j] / total
        rank = nxt
    return dict(zip(keys, rank, strict=True))


@pytest.mark.parametrize("typed_walk", [False, True])
def test_walk_matches_a_dense_personalised_pagerank(typed_walk: bool) -> None:
    rng = random.Random(969)
    keys = [f"knowledge-base/notes/n{i:02d}.md" for i in range(30)]
    edges = [
        WalkEdge(
            rng.choice(keys),
            rng.choice(keys),
            rel_type=rng.choice([None, None, "works_on", "depends_on"]),
            count=rng.randint(1, 4),
        )
        for _ in range(90)
    ]
    seeds = [keys[0], keys[7]]
    nodes = [WalkNode(k) for k in keys]
    want = _dense_reference(keys, edges, seeds, typed_walk)

    rows = rank_neighbors(nodes, edges, seeds, limit=100, typed_walk=typed_walk)

    assert rows, "the random graph reaches something from the seeds"
    for r in rows:
        assert r["score"] == pytest.approx(want[r["path"]], abs=1e-6)
    expected_order = sorted((k for k in keys if k not in seeds and want[k] > 1e-12), key=lambda k: (-want[k], k))
    assert [r["path"] for r in rows] == expected_order


def test_link_presence_not_count_and_typed_outweighs_link() -> None:
    nodes = [WalkNode(k) for k in ("seed", "typed", "once", "often")]
    edges = [
        WalkEdge("seed", "typed", rel_type="works_on"),
        WalkEdge("seed", "once", count=1),
        WalkEdge("often", "seed", count=12),
    ]
    rows = rank_neighbors(nodes, edges, ["seed"])
    assert [r["path"] for r in rows] == ["typed", "often", "once"]
    assert rows[1]["score"] == rows[2]["score"]
    assert rows[0]["score"] == pytest.approx(TYPED_WEIGHT * rows[1]["score"])
    assert [r["why"] for r in rows] == ["typed works_on ← seed", "links to seed ×12", "linked from seed"]


def _prototype_scores(keys: list[str], edges: list[WalkEdge], seeds: list[str]) -> dict[str, float]:
    """The Track S prototype's formula, written out: ``r = α·s + (1−α)·Pᵀr``.

    ``W`` is symmetric, 3 per typed pair plus 1 per linked pair; ``P`` is ``W`` row-normalised; ``s`` is
    uniform over the seeds; ``α`` = 0.3; 40 sweeps from ``r = s``. A note with no edges passes nothing
    on, so its mass leaks; the engine hands it back to the seeds instead (a constant factor overall).
    """
    w: dict[tuple[str, str], float] = {}
    pairs_typed = {frozenset((e.src, e.dst)) for e in edges if e.rel_type is not None and e.src != e.dst}
    pairs_linked = {frozenset((e.src, e.dst)) for e in edges if e.rel_type is None and e.src != e.dst}
    for pair in pairs_typed | pairs_linked:
        a, b = sorted(pair)
        w[(a, b)] = w[(b, a)] = TYPED_WEIGHT * (pair in pairs_typed) + LINK_WEIGHT * (pair in pairs_linked)
    out_total = {k: sum(v for (a, _), v in w.items() if a == k) for k in keys}
    s = {k: (1.0 / len(seeds) if k in seeds else 0.0) for k in keys}
    r = dict(s)
    for _ in range(ITERATIONS):
        nxt = {k: RESTART * s[k] for k in keys}
        for (a, b), v in w.items():
            nxt[b] += (1 - RESTART) * r[a] * v / out_total[a]
        r = nxt
    return r


def test_scores_follow_the_prototype_formula() -> None:
    keys = ["hub", "a", "b", "c", "d", "e", "iso"]
    edges = [
        WalkEdge("hub", "a", rel_type="works_on"),
        WalkEdge("hub", "b", count=4),
        WalkEdge("a", "c"),
        WalkEdge("c", "b"),
        WalkEdge("c", "d"),
        WalkEdge("e", "a", rel_type="depends_on"),
        WalkEdge("e", "a"),
    ]
    nodes = [WalkNode(k) for k in keys]

    # No dangling seed: the same numbers.
    want = _prototype_scores(keys, edges, ["hub"])
    rows = rank_neighbors(nodes, edges, ["hub"], limit=10)
    assert [r["path"] for r in rows] == sorted((k for k in keys if k != "hub" and want[k] > 0), key=lambda k: -want[k])
    for r in rows:
        assert r["score"] == pytest.approx(want[r["path"]], abs=1e-6)

    # A seed with no edges: the prototype leaks its mass, the engine returns it to the seeds, so
    # every score is the prototype's times one constant, and the order is the same.
    want = _prototype_scores(keys, edges, ["hub", "iso"])
    rows = rank_neighbors(nodes, edges, ["hub", "iso"], limit=10)
    assert [r["path"] for r in rows] == sorted(
        (k for k in keys if k not in ("hub", "iso") and want[k] > 0), key=lambda k: -want[k]
    )
    factor = rows[0]["score"] / want[rows[0]["path"]]
    assert factor > 1.0
    for r in rows:
        assert r["score"] == pytest.approx(factor * want[r["path"]], abs=1e-5)


def test_several_seeds_where_one_has_no_edges() -> None:
    keys = ["hub", "a", "b", "c", "iso"]
    edges = [WalkEdge("hub", "a", rel_type="works_on"), WalkEdge("a", "b"), WalkEdge("hub", "c")]
    nodes = [WalkNode(k) for k in keys]

    alone = rank_neighbors(nodes, edges, ["hub"])
    both = rank_neighbors(nodes, edges, ["hub", "iso"])
    assert [r["path"] for r in both] == [r["path"] for r in alone] == ["a", "c", "b"]
    assert "iso" not in {r["via"] for r in both}
    # The isolated seed's share comes back to the seeds, so the neighbourhood scales by one factor.
    ratios = [b["score"] / a["score"] for a, b in zip(alone, both, strict=True)]
    assert ratios == pytest.approx([ratios[0]] * len(ratios), rel=1e-4)
    assert rank_neighbors(nodes, edges, ["iso"]) == []

    graph = WalkGraph(nodes, edges)
    seed_idx, rank = graph.scores(["hub", "iso"])
    assert seed_idx == [graph.index["hub"], graph.index["iso"]]
    assert sum(rank) == pytest.approx(1.0), "no mass is lost to the dangling seed"


def test_why_names_the_strongest_edge_from_either_side() -> None:
    nodes = [WalkNode("s", name="Hub"), WalkNode("a"), WalkNode("b", name="Bee"), WalkNode("c")]
    edges = [
        WalkEdge("a", "s", rel_type="about"),
        WalkEdge("s", "a", rel_type="has_about"),  # an inverse: from a's side the outgoing type wins
        WalkEdge("s", "b", count=2),
        WalkEdge("b", "s", count=1),
        WalkEdge("c", "b", count=1),
    ]
    by_path = {r["path"]: r for r in rank_neighbors(nodes, edges, ["s"])}
    assert by_path["a"]["why"] == "typed about → Hub"
    assert by_path["b"]["why"] == "links to and from Hub"
    assert by_path["c"]["why"] == "links to Bee"
    assert by_path["c"]["via"] == "b"


def test_seeds_budget_layers_and_degenerate_inputs() -> None:
    nodes = [
        WalkNode("knowledge-base/projects/p/p.md", layer="front-page"),
        WalkNode("knowledge-base/projects/p/knowledge/k.md", layer="knowledge"),
        WalkNode("knowledge-base/people/x.md", layer="people"),
        WalkNode("knowledge-base/people/y.md", layer="people"),
        WalkNode("lonely.md", layer="vault:lonely"),
    ]
    p, k, x, y, _ = (n.key for n in nodes)
    edges = [WalkEdge(p, k), WalkEdge(p, x), WalkEdge(x, y), WalkEdge(p, "hidden/not-a-node.md")]

    full = rank_neighbors(nodes, edges, [p])
    assert {r["path"] for r in full} == {k, x, y}, "seeds and unreachable notes never come back"
    assert rank_neighbors(nodes, edges, [p], limit=2) == full[:2]
    assert [r["path"] for r in rank_neighbors(nodes, edges, [p], layers=["people"])] == [x, y]
    assert [r["path"] for r in rank_neighbors(nodes, edges, [p], layers=["knowledge"])] == [k]
    assert {r["path"] for r in rank_neighbors(nodes, edges, [p], layers=["projects"])} == {k}
    assert {r["path"] for r in rank_neighbors(nodes, edges, [p, x])} == {k, y}

    assert rank_neighbors(nodes, edges, [p], limit=0) == []
    assert rank_neighbors(nodes, edges, ["missing.md"]) == []
    assert rank_neighbors(nodes, edges, ["lonely.md"]) == []
    assert kb_folder("knowledge-base/people/x.md") == "people"
    assert kb_folder("knowledge-base/index.md") == ""
    assert kb_folder("action-items.md") == ""
    assert kb_folder("kb/people/x.md", "kb") == "people"
    assert kb_folder("people/x.md", "") == "people"


def test_a_layer_names_a_spaces_kind_folder_on_layout_v2() -> None:
    """Layout v2 keeps projects in a space (knowledge-base/<space>/projects/): `--layer projects` still finds them."""
    note = WalkNode("knowledge-base/work/projects/p/knowledge/k.md", layer="knowledge")
    assert matches_layer(note, {"projects"})
    assert matches_layer(note, {"work"})
    assert not matches_layer(note, {"people"})
    assert not matches_layer(WalkNode("knowledge-base/work/notes/k.md"), {"notes"})  # not a per-space kind
    assert matches_layer(WalkNode("work/projects/p/p.md"), {"projects"}, "")


def test_results_scope_to_a_folder_while_the_walk_crosses_it(tmp_path: Path) -> None:
    kb = "knowledge-base"
    nodes = [WalkNode(f"{kb}/projects/p.md"), WalkNode("action-items.md"), WalkNode(f"{kb}/people/x.md")]
    p, actions, x = (n.key for n in nodes)
    edges = [WalkEdge(actions, p), WalkEdge(actions, x)]  # x is reached only through the action items

    graph = WalkGraph(nodes, edges)
    assert [r["path"] for r in graph.rank([p], within=kb)] == [x]
    assert [r["path"] for r in graph.rank([p])] == [actions, x]
    assert graph.rank([p], within=kb)[0]["via"] == actions, "a why line may name a note outside the scope"
    assert [r["path"] for r in graph.rank([p], within=kb, layers=["people"])] == [x]

    vault = tmp_path / "vault"
    vault.mkdir()
    assert kb_prefix(vault, None) == "knowledge-base"
    assert kb_prefix(vault, str(vault / "notes" / "kb")) == "notes/kb"
    assert kb_prefix(vault, str(vault)) == ""


def test_property_graph_adapter_keeps_notes_typed_edges_and_links_only() -> None:
    src = "knowledge-base/sources/s.md"
    pg = PropertyGraph(
        meta={},
        nodes={
            "a.md": {"labels": ["Note"], "props": {"layer": "vault:a"}, "_label": {"path": "a.md"}},
            "e.md": {"labels": ["Entity", "Note", "Person"], "props": {"name": "Eve", "layer": "people"}},
            src: {"labels": ["Note"], "props": {"layer": "sources"}},
            "unresolved:ghost": {"labels": ["Unresolved"], "props": {"target": "ghost"}},
        },
        edges=[
            {
                "src": "e.md",
                "dst": "a.md",
                "type": "WORKS_ON",
                "props": {"origin": "frontmatter", "ontology_type": "works_on"},
            },
            {"src": "a.md", "dst": src, "type": "LINKS_TO", "props": {"origin": "body", "count": 2}},
            {"src": "a.md", "dst": src, "type": "CITES", "props": {"origin": "body", "count": 2}},
            {"src": "a.md", "dst": "unresolved:ghost", "type": "LINKS_TO", "props": {"origin": "body", "count": 1}},
        ],
        labels=[],
        entity_keys={"Eve": "e.md"},
    )
    nodes, edges = walk_inputs_from_property_graph(pg)
    assert nodes == [
        WalkNode("a.md", None, "vault:a", {"path": "a.md"}),
        WalkNode("e.md", "Eve", "people", None),
        WalkNode(src, None, "sources", None),
    ]
    assert edges == [
        WalkEdge("e.md", "a.md", rel_type="works_on"),
        WalkEdge("a.md", src, count=2),
        WalkEdge("a.md", "unresolved:ghost", count=1),  # dropped by the walk: not a note
    ]
    rows = rank_neighbors(nodes, edges, ["a.md"])
    assert [r["path"] for r in rows] == ["e.md", src]


def test_seed_notes_take_the_entity_first_then_a_note_path_or_slug() -> None:
    nodes = [
        WalkNode("knowledge-base/projects/atlas/atlas.md", name="Atlas"),
        WalkNode("knowledge-base/sources/review.md"),
        WalkNode("knowledge-base/topics/plain.md"),
        WalkNode("knowledge-base/people/twin-a.md", name="Twin"),
        WalkNode("knowledge-base/people/twin-b.md", name="Twin"),
    ]
    graph = WalkGraph(nodes, [])
    entities = {
        "atlas": EntityResolution("atlas", RESOLVED, name="Atlas", matched="name"),
        "twin": EntityResolution("twin", RESOLVED, name="Twin", matched="exact"),
        "harbor": EntityResolution("harbor", AMBIGUOUS, candidates=("Harbor North", "Harbor South")),
        "ghost": EntityResolution("ghost", RESOLVED, name="Ghost", matched="exact"),  # no note of its own
    }
    slugs = {
        "plain": [{"path": "knowledge-base/topics/plain.md", "match_strength": "exact"}],
        "plan": [{"path": "knowledge-base/topics/plain.md", "match_strength": "fuzzy"}],
        "ghost": [{"path": "knowledge-base/sources/review.md", "match_strength": "exact"}],
        "harbor": [{"path": "knowledge-base/topics/plain.md", "match_strength": "exact"}],
    }

    def resolve_entity(name: str) -> EntityResolution:
        return entities.get(name, EntityResolution(name, NOT_FOUND))

    names = ["atlas", "twin", "harbor", "knowledge-base/sources/review", "plain", "plan", "ghost", "nobody"]
    assert seed_notes(resolve_entity, lambda n: slugs.get(n, []), names, graph) == {
        "atlas": ["knowledge-base/projects/atlas/atlas.md"],
        "twin": ["knowledge-base/people/twin-a.md", "knowledge-base/people/twin-b.md"],
        "harbor": [],  # ambiguous: refused, never guessed (the CLI exits 2 before this)
        "knowledge-base/sources/review": ["knowledge-base/sources/review.md"],
        "plain": ["knowledge-base/topics/plain.md"],
        "plan": [],  # a fuzzy slug match is not a seed
        "ghost": ["knowledge-base/sources/review.md"],
        "nobody": [],
    }
    seeds = resolve_seeds(resolve_entity, lambda n: slugs.get(n, []), ["plain", "atlas", "plain"], graph)
    assert seeds == ["knowledge-base/topics/plain.md", "knowledge-base/projects/atlas/atlas.md"]
    assert note_key("knowledge-base/sources/review.md", graph.index) == "knowledge-base/sources/review.md"
    assert note_key("  /knowledge-base/sources/review/ ", graph.index) == "knowledge-base/sources/review.md"
    assert note_key("", graph.index) is None


# --- both backends on a fixture vault --------------------------------------------------------------


def _write(vault: Path, rel: str, text: str) -> None:
    p = vault / rel
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text(text, encoding="utf-8")


@pytest.fixture
def walk_vault(tmp_path: Path) -> Path:
    clear_frontmatter_cache()
    vault = tmp_path / "vault"
    _write(vault, "scout-config.yaml", "schema_version: 1\n")
    _write(vault, "knowledge-base/ontology/schema.yaml", ENGINE_SCHEMA.read_text(encoding="utf-8"))
    _write(
        vault,
        ATLAS,
        "---\nname: Atlas\ntype: project\naliases: [Project Atlas]\nrelationships:\n"
        "  - type: depends_on\n    target: Beacon\n---\n# Atlas\n\nDesign lives in [[atlas-design]].\n",
    )
    _write(vault, BEACON, "---\nname: Beacon\ntype: project\n---\n# Beacon\n")
    _write(
        vault,
        ALEX,
        "---\nname: Alex\ntype: person\nrelationships:\n  - type: works_on\n    target: Atlas\n---\n"
        "# Alex\n\nPairs with [[Priya]].\n",
    )
    _write(
        vault,
        PRIYA,
        "---\nname: Priya\ntype: person\nrelationships:\n  - type: works_on\n    target: Beacon\n---\n# Priya\n",
    )
    _write(
        vault,
        SAM,
        "---\nname: Sam\ntype: person\nvisibility: private\nrelationships:\n"
        "  - type: works_on\n    target: Atlas\n---\n# Sam\n\nPrivate notes on [[Atlas]] and [[Lighthouse]].\n",
    )
    _write(vault, DESIGN, "# Atlas design\n\nBuilt by [[Alex]] for [[Atlas]].\n")
    _write(vault, REVIEW, "# Vendor review\n\n[[Atlas]] pricing, [[Atlas]] support, [[Atlas]] exit terms.\n")
    _write(vault, TOPIC, "# Lighthouse\n\nOnly ever mentioned in a private note and [[Beacon]].\n")
    _write(vault, ACTIONS, "# Action items\n\n- [ ] Chase the [[Atlas]] contract\n")
    # Two look-alike projects with no edges: "harbor" is ambiguous, and nothing reaches them.
    _write(
        vault, "knowledge-base/projects/harbor-north/harbor-north.md", "---\nname: Harbor North\ntype: project\n---\n"
    )
    _write(
        vault, "knowledge-base/projects/harbor-south/harbor-south.md", "---\nname: Harbor South\ntype: project\n---\n"
    )
    return vault


def _backends(vault: Path, reader: str) -> list[KBBackend]:
    return [FilesBackend(vault, reader), RelateBackend(vault, reader, driver=_FakeRelateDriver())]


@pytest.mark.parametrize("reader", ["owner", "elsewhere"])
def test_both_backends_return_the_same_top_n(walk_vault: Path, reader: str) -> None:
    files_b, relate_b = _backends(walk_vault, reader)
    for names in (["Atlas"], ["Alex", "Beacon"], ["atlas-design"]):
        for kwargs in ({}, {"limit": 3}, {"layers": ["people"]}, {"typed_walk": True}, {"all_notes": True}):
            want = files_b.ranked_neighbors(names, **kwargs)  # type: ignore[arg-type]
            assert relate_b.ranked_neighbors(names, **kwargs) == want, (names, kwargs)  # type: ignore[arg-type]
    assert files_b.ranked_neighbors("Atlas"), "the fixture has a neighbourhood"


def test_ranking_reaches_every_layer_and_puts_typed_first(walk_vault: Path) -> None:
    b = FilesBackend(walk_vault, "owner")
    rows = b.ranked_neighbors("Atlas")
    order = [r["path"] for r in rows]

    assert set(order) >= {ALEX, BEACON, SAM, DESIGN, REVIEW}, "entities and plain notes alike"
    assert ACTIONS not in order, "only the KB root by default"
    typed_hop = [order.index(p) for p in (ALEX, BEACON, SAM)]
    link_hop = [order.index(p) for p in (DESIGN, REVIEW)]
    assert max(typed_hop) < min(link_hop)

    everything = b.ranked_neighbors("Atlas", all_notes=True)
    assert [r for r in everything if r["path"] != ACTIONS] == rows, "the walk is the same either way"
    actions = next(r for r in everything if r["path"] == ACTIONS)
    assert actions["layer"] == "vault:action-items-2026-01-05"

    by_path = {r["path"]: r for r in rows}
    assert by_path[ALEX]["why"] == "typed works_on → Atlas"
    assert by_path[ALEX]["name"] == "Alex"
    assert by_path[REVIEW] | {"score": 0, "label": None} == {
        "path": REVIEW,
        "name": None,
        "layer": "sources",
        "score": 0,
        "why": "links to Atlas ×3",
        "via": ATLAS,
        "label": None,
    }
    assert by_path[DESIGN]["why"] == "links to and from Atlas"
    assert by_path[DESIGN]["layer"] == "knowledge"
    assert all(r["label"]["path"] == r["path"] for r in rows)
    assert [r["score"] for r in rows] == sorted((r["score"] for r in rows), reverse=True)


def test_seeds_resolve_by_alias_and_slug(walk_vault: Path) -> None:
    b = FilesBackend(walk_vault, "owner")
    by_name = b.ranked_neighbors("Atlas")
    assert b.ranked_neighbors("Project Atlas") == by_name
    assert b.ranked_neighbors("atlas") == by_name
    assert b.ranked_neighbors("Nobody Here") == []


def test_kb_root_scopes_the_results(walk_vault: Path) -> None:
    people_only = FilesBackend(walk_vault, "owner", kb_root=str(walk_vault / "knowledge-base" / "people"))
    rows = people_only.ranked_neighbors("Alex", limit=50)
    assert ATLAS in {r["path"] for r in FilesBackend(walk_vault, "owner").ranked_neighbors("Alex", limit=50)}
    assert PRIYA in {r["path"] for r in rows}
    assert all(r["path"].startswith("knowledge-base/people/") for r in rows)


def test_backends_keep_the_walk_graph_per_compiled_graph(walk_vault: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    files_b = FilesBackend(walk_vault, "owner")
    first = files_b.ranked_neighbors("Atlas")
    walk = files_b._walks[False][1]
    assert files_b.ranked_neighbors("Beacon") and files_b._walks[False][1] is walk
    files_b.ranked_neighbors("Atlas", typed_walk=True)
    assert files_b._walks[True][1] is not walk
    files_b.build()
    assert files_b.ranked_neighbors("Atlas") == first
    assert files_b._walks[False][1] is not walk, "a rebuilt graph gets a new walk graph"

    relate_b = RelateBackend(walk_vault, "owner", driver=_FakeRelateDriver())
    reads: list[str] = []
    query = relate_b._query_ro

    def counting(cypher: str, params: Any = None) -> list[dict[str, Any]]:
        if cypher.startswith("MATCH (n:Note) RETURN n.key AS key"):
            reads.append(cypher)
        return query(cypher, params)

    monkeypatch.setattr(relate_b, "_query_ro", counting)
    assert relate_b.ranked_neighbors("Atlas") == first
    assert relate_b.ranked_neighbors(["Atlas"], limit=3) == first[:3]
    assert len(reads) == 1, "the same snapshot reuses its walk graph"
    relate_b.ranked_neighbors("Atlas", typed_walk=True)
    assert len(reads) == 2


def test_budget_layer_filter_and_typed_walk(walk_vault: Path) -> None:
    b = FilesBackend(walk_vault, "owner")
    full = b.ranked_neighbors("Atlas", limit=50)
    assert b.ranked_neighbors("Atlas", limit=2) == full[:2]
    assert b.ranked_neighbors("Atlas", limit=0) == []

    people = b.ranked_neighbors("Atlas", layers=["people"])
    assert [r["path"] for r in people] == [r["path"] for r in full if r["path"].startswith("knowledge-base/people/")]
    assert {r["path"] for r in b.ranked_neighbors("Atlas", layers=["knowledge", "sources"])} == {DESIGN, REVIEW}

    typed = b.ranked_neighbors("Atlas", typed_walk=True)
    assert {r["path"] for r in typed} == {ALEX, BEACON, SAM, PRIYA}
    assert all(r["why"].startswith("typed ") for r in typed)


def test_hidden_notes_never_appear_in_rows_or_why_lines(walk_vault: Path) -> None:
    owner_rows = FilesBackend(walk_vault, "owner").ranked_neighbors("Atlas", limit=50)
    assert SAM in {r["path"] for r in owner_rows}
    assert any(r["via"] == SAM for r in owner_rows), "the owner reaches the topic through the private note"

    for b in _backends(walk_vault, "elsewhere"):
        rows = b.ranked_neighbors(["Atlas", "Beacon"], limit=50)
        assert rows
        for r in rows:
            assert SAM not in (r["path"], r["via"])
            assert "Sam" not in r["why"]
        assert b.ranked_neighbors("Sam") == []

    for b in _backends(walk_vault, "agent:person:alex@example.com"):
        assert b.ranked_neighbors("Atlas") == []


def test_cmd_neighbors_ranked_output(walk_vault: Path) -> None:
    out = cmd_neighbors_ranked(walk_vault, "owner", ["Atlas"], limit=4, layers="people,sources")
    # Sam has a typed edge and a body link to Atlas; Priya is two typed hops out; the source one link.
    assert [r["path"] for r in out.data] == [SAM, ALEX, PRIYA, REVIEW]
    assert out.lines[0].startswith("  [private] ")
    assert out.lines[1] == "  0.1028  knowledge-base/people/alex.md (Alex) — typed works_on → Atlas"
    assert out.lines[3].endswith("knowledge-base/sources/vendor-review.md — links to Atlas ×3")
    assert out.lines[-1] == "\n4 notes, ranked from Atlas."
    assert len(out.labels) == 4

    empty = cmd_neighbors_ranked(walk_vault, "owner", ["Nobody Here"])
    assert empty.data == []
    assert empty.lines == []
    assert empty.resolution == ['no entity matches "Nobody Here"; check the spelling']


def test_cli_ranked_flags(walk_vault: Path) -> None:
    runner = CliRunner()

    def kb(*args: str, reader: str = "owner") -> Any:
        return runner.invoke(app, ["kb", "neighbors", *args, "--repo", str(walk_vault)], env={"SCOUT_READER": reader})

    res = kb("Atlas", "--ranked", "--seed", "Beacon", "--layer", "people", "--limit", "2", "--json")
    assert res.exit_code == 0, res.output
    rows = json.loads(res.stdout)
    want = FilesBackend(walk_vault, "owner").ranked_neighbors(["Atlas", "Beacon"], limit=2, layers=["people"])
    assert [r["path"] for r in rows] == [r["path"] for r in want]
    assert len(rows) == 2 and all(r["path"].startswith("knowledge-base/people/") for r in rows)

    text = kb("Atlas", "--ranked", reader="elsewhere")
    assert text.exit_code == 0 and "ranked from Atlas" in text.stdout
    assert "sam" not in text.stdout.lower()

    walked = json.loads(kb("Atlas", "--ranked", "--typed-walk", "--json").stdout)
    assert {r["path"] for r in walked} == {ALEX, BEACON, SAM, PRIYA}
    assert ACTIONS not in {r["path"] for r in json.loads(kb("Atlas", "--ranked", "--json").stdout)}
    assert ACTIONS in {r["path"] for r in json.loads(kb("Atlas", "--ranked", "--all-notes", "--json").stdout)}

    assert kb("Atlas", "--ranked", "--limit", "0").exit_code == 2


def test_cli_typed_only_is_todays_typed_bfs(walk_vault: Path) -> None:
    runner = CliRunner()

    def kb(*args: str) -> Any:
        return runner.invoke(app, ["kb", "neighbors", *args, "--repo", str(walk_vault)], env={"SCOUT_READER": "owner"})

    plain = kb("Atlas", "--json")
    assert plain.exit_code == 0, plain.output
    assert "hops" in json.loads(plain.stdout)[0]
    # --typed-only reproduces today's output, with or without --ranked, so ranked can become the default.
    assert kb("Atlas", "--typed-only", "--json").stdout == plain.stdout
    assert kb("Atlas", "--ranked", "--typed-only", "--json").stdout == plain.stdout
    assert kb("Atlas", "--ranked", "--typed-only").stdout == kb("Atlas").stdout
    deep = kb("Atlas", "--depth", "1", "--json")
    assert kb("Atlas", "--ranked", "--typed-only", "--depth", "1", "--json").stdout == deep.stdout
    assert kb("Atlas", "--typed-only", "--limit", "2", "--json").stdout == kb("Atlas", "--limit", "2", "--json").stdout


@pytest.mark.parametrize(
    ("args", "message"),
    [
        (["--seed", "Beacon"], "--seed only apply to the ranked walk: they need --ranked"),
        (["--layer", "people"], "--layer only apply to the ranked walk: they need --ranked"),
        (["--typed-walk", "--all-notes"], "--typed-walk, --all-notes only apply to the ranked walk"),
        (["--ranked", "--typed-only", "--layer", "people"], "--layer only apply to the ranked walk: --typed-only"),
        (["--ranked", "--depth", "3"], "--depth only apply to the typed BFS, not --ranked"),
        (["--ranked", "--rels", "works_on", "--node-types", "person"], "--rels, --node-types only apply"),
    ],
)
def test_cli_refuses_flags_the_mode_would_ignore(walk_vault: Path, args: list[str], message: str) -> None:
    res = CliRunner().invoke(
        app, ["kb", "neighbors", "Atlas", *args, "--repo", str(walk_vault)], env={"SCOUT_READER": "owner"}
    )
    assert res.exit_code == 2, res.output
    assert message in res.output


@pytest.mark.parametrize("reader", ["owner", "elsewhere"])
def test_ranked_seeds_resolve_like_kb_neighbors(walk_vault: Path, reader: str) -> None:
    for b in _backends(walk_vault, reader):
        exact = b.ranked_neighbors("Atlas")
        assert exact
        for spelling in ("atlas", "Project Atlas", ATLAS, "knowledge-base/projects/atlas/atlas", "[[Atlas]]"):
            assert b.ranked_neighbors(spelling) == exact, (b.kind, spelling)
        # A plain note seeds by its path (with or without .md) or slug.
        by_path = b.ranked_neighbors(REVIEW)
        assert by_path and ATLAS in {r["path"] for r in by_path}
        assert b.ranked_neighbors(REVIEW.removesuffix(".md")) == by_path == b.ranked_neighbors("vendor-review")
        assert b.ranked_seeds(["harbor", "vendor-review", "atlsa"]) == {
            "harbor": [],
            "vendor-review": [REVIEW],
            "atlsa": [],
        }
        assert b.ranked_neighbors("harbor") == []


def test_cli_ranked_seeds_print_what_they_resolved_to(walk_vault: Path) -> None:
    runner = CliRunner()

    def kb(*args: str, reader: str = "owner") -> Any:
        return runner.invoke(app, ["kb", "neighbors", *args, "--repo", str(walk_vault)], env={"SCOUT_READER": reader})

    exact = kb("Atlas", "--ranked", "--json")
    assert exact.exit_code == 0 and exact.stderr == ""
    for spelling in ("atlas", ATLAS, "[[Atlas]]"):
        res = kb(spelling, "--ranked", "--json")
        assert res.exit_code == 0, res.output
        assert json.loads(res.stdout) == json.loads(exact.stdout)
        assert res.stderr.strip() == f'resolved "{spelling}" → Atlas'

    text = kb("atlas", "--ranked", "--seed", "Beacon").stdout.splitlines()
    assert text[0] == 'resolved "atlas" → Atlas'
    assert text[-1].endswith(" notes, ranked from Atlas, Beacon.")

    # A plain note is a seed too, without a "no entity matches" line.
    note = kb(REVIEW, "--ranked", "--json")
    assert note.exit_code == 0 and note.stderr == ""
    assert ATLAS in {r["path"] for r in json.loads(note.stdout)}

    amb = kb("Atlas", "--ranked", "--seed", "harbor")
    assert amb.exit_code == 2 and amb.stdout == ""
    assert '"harbor" matches 2 entities: Harbor North, Harbor South' in amb.stderr

    missing = kb("atlsa", "--ranked")
    assert missing.exit_code == 0
    lines = missing.stdout.splitlines()
    assert lines[0].startswith('no entity matches "atlsa"; closest names: ') and "Atlas" in lines[0]
    assert len(lines) == 1

    hidden = kb("sam", "--ranked", reader="elsewhere")
    assert hidden.exit_code == 0 and "Sam" not in hidden.stdout and "sam.md" not in hidden.stdout


def test_cli_typed_only_still_resolves_the_name(walk_vault: Path) -> None:
    runner = CliRunner()

    def kb(*args: str) -> Any:
        return runner.invoke(app, ["kb", "neighbors", *args, "--repo", str(walk_vault)], env={"SCOUT_READER": "owner"})

    bfs = kb("atlas", "--ranked", "--typed-only")
    assert bfs.exit_code == 0, bfs.output
    assert bfs.stdout.splitlines()[0] == 'resolved "atlas" → Atlas'
    assert bfs.stdout == kb("atlas").stdout == kb("atlas", "--typed-only").stdout
    assert bfs.stdout.splitlines()[1:] == kb("Atlas").stdout.splitlines()
    assert kb("harbor", "--ranked", "--typed-only").exit_code == 2
