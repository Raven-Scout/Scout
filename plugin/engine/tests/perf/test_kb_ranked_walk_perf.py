"""Budget test for the ranked ``kb neighbors`` walk (#969) on a vault-sized graph.

The fixture is generated stand-in content shaped like the Track S eval vault (#967): 3,500 notes,
320 of them entities with five typed relationships each, and twelve body links per note, a third
of them onto 60 hub pages (~40k distinct links).

- **The walk** (``rank_neighbors`` on the compiled edges) must stay under 1 s: that is the issue's
  bar. Measured on an M-series Mac: ~0.2 s.
- **The whole backend call** also reads and compiles the vault (``build_property_graph``), which
  ``kb backlinks`` and ``kb link-gaps`` already pay. Its ceiling only catches a gross slowdown on
  a slow runner; measured cold ~1.5 s, warm (graph cached in a ``with`` block) ~0.3 s.
"""

from __future__ import annotations

import random
import time
from pathlib import Path

import pytest

from scout.kb.backend import FilesBackend
from scout.kb.ontology import clear_frontmatter_cache
from scout.kb.ranked_walk import rank_neighbors, walk_inputs_from_property_graph

pytestmark = pytest.mark.perf

NOTES = 3500
ENTITIES = 320
HUBS = 60
WALK_CEILING_S = 1.0
COLD_CALL_CEILING_S = 20.0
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


def test_ranked_walk_budget(tmp_path: Path) -> None:
    clear_frontmatter_cache()
    vault = _write_vault(tmp_path)

    cold_backend = FilesBackend(vault, "owner")
    start = time.perf_counter()
    cold_rows = cold_backend.ranked_neighbors("Entity 0")
    cold = time.perf_counter() - start

    pg = cold_backend._ensure_property_graph()
    nodes, edges = walk_inputs_from_property_graph(pg)
    seeds = [pg.entity_keys["Entity 0"], pg.entity_keys["Entity 1"]]
    start = time.perf_counter()
    rows = rank_neighbors(nodes, edges, seeds, limit=15)
    walk = time.perf_counter() - start

    start = time.perf_counter()
    warm_rows = cold_backend.ranked_neighbors("Entity 0")
    warm = time.perf_counter() - start

    print(
        f"\nranked walk: {len(nodes)} notes, {len(edges)} edges; walk {walk:.3f}s, "
        f"backend call cold {cold:.2f}s, warm {warm:.3f}s"
    )
    assert len(nodes) == NOTES
    assert len(rows) == 15 and len(cold_rows) == 15
    assert warm_rows == cold_rows
    assert walk < WALK_CEILING_S, f"walk took {walk:.2f}s"
    assert cold < COLD_CALL_CEILING_S, f"cold backend call took {cold:.2f}s"
