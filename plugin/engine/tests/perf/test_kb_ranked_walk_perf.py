"""Budget test for the ranked ``kb neighbors`` walk (#969) on a vault-sized graph.

The fixture is generated stand-in content shaped like the Track S eval vault (#967): 3,500 notes,
320 of them entities with five typed relationships each, and twelve body links per note, a third
of them onto 60 hub pages (~45k edges). Measured on an M-series Mac under load:

- **The walk** (``rank_neighbors``: build the adjacency, then 40 sweeps) must stay under 1 s, the
  issue's bar: ~0.4 s.
- **A warm call** (graph and adjacency cached on the backend, as in a long-lived process): seed
  resolution plus the sweeps, ~0.35 s; ceiling 1 s.
- **The ranked call's own cost** on a cold backend, over compiling the vault (``build_property_graph``,
  which ``kb backlinks`` and ``kb link-gaps`` pay too): ~0.8 s; ceiling 2 s. Comparing against the
  compile on the same runner keeps the check meaningful on a slow machine, where a flat ceiling
  on the whole call would have to be loose enough to miss a regression.
"""

from __future__ import annotations

import random
import time
from pathlib import Path

import pytest

from scout.kb.backend import FilesBackend
from scout.kb.export_jsonl import norm_target
from scout.kb.ontology import clear_frontmatter_cache
from scout.kb.ranked_walk import rank_neighbors, walk_inputs_from_property_graph

pytestmark = pytest.mark.perf

NOTES = 3500
ENTITIES = 320
HUBS = 60
WALK_CEILING_S = 1.0
WARM_CALL_CEILING_S = 1.0
OWN_COST_CEILING_S = 2.0
ENGINE_SCHEMA = Path(__file__).resolve().parent.parent.parent / "scout" / "kb" / "schema.yaml"


def _write_vault(root: Path) -> Path:
    rng = random.Random(969)
    vault = root / "vault"
    (vault / "knowledge-base" / "ontology").mkdir(parents=True)
    (vault / "scout-config.yaml").write_text("schema_version: 1\n", encoding="utf-8")
    (vault / "knowledge-base" / "ontology" / "schema.yaml").write_text(
        ENGINE_SCHEMA.read_text(encoding="utf-8"), encoding="utf-8"
    )
    folders = ["people", "projects", "sources", "topics", "meetings"]
    for i in range(NOTES):
        folder = folders[i % len(folders)]
        links = " ".join(
            f"[[note-{rng.randrange(HUBS) if rng.random() < 0.33 else rng.randrange(NOTES):04d}]]" for _ in range(12)
        )
        fm = ""
        if i < ENTITIES:
            rels = "".join(f"  - type: works_on\n    target: Entity {rng.randrange(ENTITIES)}\n" for _ in range(5))
            etype = "person" if folder == "people" else "project"
            fm = f"---\nname: Entity {i}\ntype: {etype}\nrelationships:\n{rels}---\n"
        path = vault / "knowledge-base" / folder / f"note-{i:04d}.md"
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(f"{fm}# Note {i}\n\n{links}\n\n" + "Stand-in text. " * 60, encoding="utf-8")
    return vault


def _cold_caches() -> None:
    clear_frontmatter_cache()
    norm_target.cache_clear()


def test_ranked_walk_budget(tmp_path: Path) -> None:
    vault = _write_vault(tmp_path)

    _cold_caches()
    start = time.perf_counter()
    pg = FilesBackend(vault, "owner")._ensure_property_graph()
    compile_s = time.perf_counter() - start

    _cold_caches()
    backend = FilesBackend(vault, "owner")
    start = time.perf_counter()
    cold_rows = backend.ranked_neighbors("Entity 0")
    cold = time.perf_counter() - start

    start = time.perf_counter()
    warm_rows = backend.ranked_neighbors("Entity 0")
    warm = time.perf_counter() - start

    nodes, edges = walk_inputs_from_property_graph(pg)
    seeds = [pg.entity_keys["Entity 0"], pg.entity_keys["Entity 1"]]
    start = time.perf_counter()
    rows = rank_neighbors(nodes, edges, seeds, limit=15)
    walk = time.perf_counter() - start

    overhead = cold - compile_s
    print(
        f"\nranked walk: {len(nodes)} notes, {len(edges)} edges; walk {walk:.3f}s; compile {compile_s:.2f}s, "
        f"cold call {cold:.2f}s (own cost {overhead:.2f}s), warm call {warm:.3f}s"
    )
    assert len(nodes) == NOTES
    assert len(rows) == 15 and len(cold_rows) == 15
    assert warm_rows == cold_rows
    assert walk < WALK_CEILING_S, f"walk took {walk:.2f}s"
    assert warm < WARM_CALL_CEILING_S, f"warm backend call took {warm:.2f}s"
    assert overhead < OWN_COST_CEILING_S, f"the ranked call cost {overhead:.2f}s over the {compile_s:.2f}s compile"
