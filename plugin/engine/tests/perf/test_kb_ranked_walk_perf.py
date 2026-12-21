"""Budget test for the ranked ``kb neighbors`` walk (#969) on a vault-sized graph.

The fixture is generated stand-in content shaped like the Track S eval vault (#967): 3,500 notes,
320 of them entities with five typed relationships each, and twelve body links per note, a third
of them onto 60 hub pages (~45k edges).

CI asserts the work each call does, and times each step against compiling the vault
(``build_property_graph``, which ``kb backlinks`` and ``kb link-gaps`` pay too) on the same runner.
A flat ceiling in seconds failed on a loaded CI runner (the walk took 1.11 s against 1 s) with no
change to the walk, and one loose enough for that runner would miss a regression on a fast one.
The compile slows with the runner; the ratios hold. Measured on an M-series Mac (compile ~1.15 s),
and in brackets throttled to its efficiency cores with ``taskpolicy -b`` (compile ~3.2 s):

- **The walk** (``rank_neighbors``: build the adjacency, then 40 sweeps), best of three: 0.23 of
  the compile (0.26-0.28); ceiling 0.75, about the issue's 1 s bar on a fast machine.
- **The first ranked call** on a compiled backend, its caches cold: it compiles nothing more and
  builds one adjacency; 0.26 of the compile (0.32-0.35); ceiling 1, another compile's worth.
- **A warm call** (graph and adjacency cached on the backend, as in a long-lived process) compiles
  nothing and builds no adjacency; seed resolution plus the sweeps, best of three: 0.12 of the
  compile (0.12-0.13); ceiling 0.5.
"""

from __future__ import annotations

import random
import time
from collections.abc import Callable
from pathlib import Path
from typing import Any, TypeVar

import pytest

from scout.kb import backend as backend_mod
from scout.kb.backend import FilesBackend
from scout.kb.export_jsonl import build_property_graph, norm_target
from scout.kb.ontology import clear_frontmatter_cache
from scout.kb.ranked_walk import WalkGraph, rank_neighbors, walk_inputs_from_property_graph

T = TypeVar("T")

pytestmark = pytest.mark.perf

NOTES = 3500
ENTITIES = 320
HUBS = 60
RUNS = 3  # best of, for the steps cheap enough to repeat: a spike on a shared runner only slows one
WALK_CEILING = 0.75  # of the compile's time
WARM_CALL_CEILING = 0.5
OWN_COST_CEILING = 1.0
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


def _timed(call: Callable[[], T]) -> tuple[T, float]:
    start = time.perf_counter()
    result = call()
    return result, time.perf_counter() - start


def _best(call: Callable[[], T]) -> tuple[T, float]:
    runs = [_timed(call) for _ in range(RUNS)]
    return runs[0][0], min(took for _, took in runs)


def test_ranked_walk_budget(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    vault = _write_vault(tmp_path)
    work = {"compiles": 0, "adjacencies": 0}

    def counting_compile(*args: Any, **kwargs: Any) -> Any:
        work["compiles"] += 1
        return build_property_graph(*args, **kwargs)

    class CountedWalkGraph(WalkGraph):
        def __init__(self, *args: Any, **kwargs: Any) -> None:
            work["adjacencies"] += 1
            super().__init__(*args, **kwargs)

    monkeypatch.setattr(backend_mod, "build_property_graph", counting_compile)
    monkeypatch.setattr(backend_mod, "WalkGraph", CountedWalkGraph)

    _cold_caches()
    backend = FilesBackend(vault, "owner")
    pg, compile_s = _timed(backend._ensure_property_graph)
    assert work == {"compiles": 1, "adjacencies": 0}

    # The first ranked call, its caches cold, over the compile it would start with: timing it on its own (rather
    # than a cold call less the compile) keeps two compiles' noise out of a number a third their size.
    _cold_caches()
    work.update(compiles=0)
    cold_rows, own = _timed(lambda: backend.ranked_neighbors("Entity 0"))
    assert work == {"compiles": 0, "adjacencies": 1}, "the ranked call compiled the vault again"

    work.update(compiles=0, adjacencies=0)
    warm_rows, warm = _best(lambda: backend.ranked_neighbors("Entity 0"))
    assert work == {"compiles": 0, "adjacencies": 0}, "a warm call compiled the vault or rebuilt the adjacency"

    nodes, edges = walk_inputs_from_property_graph(pg)
    seeds = [pg.entity_keys["Entity 0"], pg.entity_keys["Entity 1"]]
    rows, walk = _best(lambda: rank_neighbors(nodes, edges, seeds, limit=15))

    print(
        f"\nranked walk: {len(nodes)} notes, {len(edges)} edges; compile {compile_s:.2f}s; "
        f"walk {walk:.3f}s ({walk / compile_s:.2f} of it), cold call's own cost {own:.3f}s ({own / compile_s:.2f}), "
        f"warm call {warm:.3f}s ({warm / compile_s:.2f})"
    )
    assert len(nodes) == NOTES
    assert len(rows) == 15 and len(cold_rows) == 15
    assert warm_rows == cold_rows
    assert walk < WALK_CEILING * compile_s, (
        f"walk took {walk:.2f}s, over {WALK_CEILING} of the {compile_s:.2f}s compile"
    )
    assert warm < WARM_CALL_CEILING * compile_s, (
        f"warm backend call took {warm:.2f}s, over {WARM_CALL_CEILING} of the {compile_s:.2f}s compile"
    )
    assert own < OWN_COST_CEILING * compile_s, f"the ranked call cost {own:.2f}s over the {compile_s:.2f}s compile"
