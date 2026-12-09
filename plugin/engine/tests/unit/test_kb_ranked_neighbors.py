"""Ranked ``kb neighbors`` (#969): the walk, both backends, visibility and the CLI shape.

The walk is a personalised PageRank over typed edges (weight 3) and body links (weight 1, presence
not count), both directions, restart 0.3, 40 iterations. The pure core is checked against a dense
reference; the backends are checked on a small fixture vault, and RelateBackend runs through the
in-memory Cypher stub from ``test_kb_relate_backend`` (the real engine is in ``tests/parity``).
The latency budget is ``tests/perf/test_kb_ranked_walk_perf.py``.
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
from scout.kb.ontology import clear_frontmatter_cache
from scout.kb.ranked_walk import (
    ITERATIONS,
    LINK_WEIGHT,
    RESTART,
    TYPED_WEIGHT,
    WalkEdge,
    WalkNode,
    kb_folder,
    rank_neighbors,
    resolve_seeds,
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


def _dense_reference(keys: list[str], edges: list[WalkEdge], seeds: list[str], typed_only: bool) -> dict[str, float]:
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
        if grid is linked and typed_only:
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


@pytest.mark.parametrize("typed_only", [False, True])
def test_walk_matches_a_dense_personalised_pagerank(typed_only: bool) -> None:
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
    want = _dense_reference(keys, edges, seeds, typed_only)

    rows = rank_neighbors(nodes, edges, seeds, limit=100, typed_only=typed_only)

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


def test_resolve_seeds_takes_every_exact_match_or_the_best_fuzzy_one() -> None:
    table = {
        "atlas": [
            {"path": "a.md", "match_strength": "exact"},
            {"path": "b.md", "match_strength": "exact"},
            {"path": "gone.md", "match_strength": "exact"},
        ],
        "alx": [{"path": "c.md", "match_strength": "fuzzy"}, {"path": "d.md", "match_strength": "fuzzy"}],
        "nobody": [],
    }
    seeds = resolve_seeds(lambda n: table[n], ["atlas", "alx", "nobody", "atlas"], {"a.md", "b.md", "c.md", "d.md"})
    assert seeds == ["a.md", "b.md", "c.md"]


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
    return vault


def _backends(vault: Path, reader: str) -> list[KBBackend]:
    return [FilesBackend(vault, reader), RelateBackend(vault, reader, driver=_FakeRelateDriver())]


@pytest.mark.parametrize("reader", ["owner", "elsewhere"])
def test_both_backends_return_the_same_top_n(walk_vault: Path, reader: str) -> None:
    files_b, relate_b = _backends(walk_vault, reader)
    for names in (["Atlas"], ["Alex", "Beacon"], ["atlas-design"]):
        for kwargs in ({}, {"limit": 3}, {"layers": ["people"]}, {"typed_only": True}):
            want = files_b.ranked_neighbors(names, **kwargs)  # type: ignore[arg-type]
            assert relate_b.ranked_neighbors(names, **kwargs) == want, (names, kwargs)  # type: ignore[arg-type]
    assert files_b.ranked_neighbors("Atlas"), "the fixture has a neighbourhood"


def test_ranking_reaches_every_layer_and_puts_typed_first(walk_vault: Path) -> None:
    rows = FilesBackend(walk_vault, "owner").ranked_neighbors("Atlas")
    order = [r["path"] for r in rows]

    assert set(order) >= {ALEX, BEACON, SAM, DESIGN, REVIEW, ACTIONS}, "entities and plain notes alike"
    typed_hop = [order.index(p) for p in (ALEX, BEACON, SAM)]
    link_hop = [order.index(p) for p in (DESIGN, REVIEW, ACTIONS)]
    assert max(typed_hop) < min(link_hop)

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
    assert by_path[ACTIONS]["layer"] == "vault:action-items-2026-01-05"
    assert all(r["label"]["path"] == r["path"] for r in rows)
    assert [r["score"] for r in rows] == sorted((r["score"] for r in rows), reverse=True)


def test_seeds_resolve_by_alias_and_slug(walk_vault: Path) -> None:
    b = FilesBackend(walk_vault, "owner")
    by_name = b.ranked_neighbors("Atlas")
    assert b.ranked_neighbors("Project Atlas") == by_name
    assert b.ranked_neighbors("atlas") == by_name
    assert b.ranked_neighbors("Nobody Here") == []


def test_budget_layer_filter_and_typed_only(walk_vault: Path) -> None:
    b = FilesBackend(walk_vault, "owner")
    full = b.ranked_neighbors("Atlas", limit=50)
    assert b.ranked_neighbors("Atlas", limit=2) == full[:2]
    assert b.ranked_neighbors("Atlas", limit=0) == []

    people = b.ranked_neighbors("Atlas", layers=["people"])
    assert [r["path"] for r in people] == [r["path"] for r in full if r["path"].startswith("knowledge-base/people/")]
    assert {r["path"] for r in b.ranked_neighbors("Atlas", layers=["knowledge", "sources"])} == {DESIGN, REVIEW}

    typed = b.ranked_neighbors("Atlas", typed_only=True)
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
    assert empty.lines == ["No ranked neighbors for 'Nobody Here'."]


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

    typed = json.loads(kb("Atlas", "--ranked", "--typed-only", "--json").stdout)
    assert {r["path"] for r in typed} == {ALEX, BEACON, SAM, PRIYA}

    # Without --ranked: today's typed BFS, with or without --typed-only.
    plain = kb("Atlas", "--json").stdout
    assert plain == kb("Atlas", "--typed-only", "--json").stdout
    assert "hops" in json.loads(plain)[0]

    assert kb("Atlas", "--ranked", "--limit", "0").exit_code == 2
