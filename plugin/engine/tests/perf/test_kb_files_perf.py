"""Budget for the labelled read gate on a mature-vault-sized vault (#453, spec §10).

The spec's budget: ``kb files`` and ``kb query`` under 300 ms warm on a 3,000-file
vault. "Warm" is the second call with nothing changed: ``visible_files`` reads its
labels from the stat-keyed ``.scout-cache/privacy-index.json`` (no note is opened),
and the query's graph loads each entity's stored parse from the same index (ruling
R15c: frontmatter is parsed only with pure ``SafeLoader``, so the index is what
keeps a fresh process fast).

CI asserts the work as well as the time: a warm listing opens no note. Two
timings: in process, and the commands as processes (`scoutctl kb files`,
`scoutctl kb query --type task`) net of a baseline measured in the same test, a
process that only imports `scout.cli` (ruling R14: the budget excludes
interpreter start-up and imports). Each is the best of three runs, so one stall
on a loaded runner doesn't fail it. On GitHub's macOS runners the commands get
twice the budget (see ``CLI_BUDGET_S``).
"""

from __future__ import annotations

import os
import random
import subprocess
import sys
import time
from pathlib import Path
from typing import Any

import pytest

from scout import safe_write
from scout.kb import read as kb_read
from scout.kb.ontology import clear_frontmatter_cache

pytestmark = pytest.mark.perf

FILES = 3000
WARM_BUDGET_S = 0.300
# GitHub's macOS runners vary about 2x from job to job: the commands, net of
# the baseline, took 302-321 ms in the four jobs that failed on 2026-11-06
# (#600) and 158-233 ms in others, against 105-120 ms on a dev Mac. Each is a
# best of three, so a slow job is slow throughout, and more runs can't help.
# The import baseline doesn't tell slow jobs from fast ones (70-135 ms vs
# 62-98 ms), so a ratio to it can't either. Twice the budget clears the slow
# floor with 1.9x to spare and fails a 3x regression on a slow job (~930 ms).
# A fast job can miss one, but the Ubuntu legs keep the spec's 300 ms and
# failed every injected 3x and 5x slowdown (PR #608), and so do dev machines.
CLI_BUDGET_S = WARM_BUDGET_S * (2 if os.environ.get("RUNNER_OS") == "macOS" else 1)
SCHEMA = (
    "entity_types:\n"
    "  person: {properties: {required: [name, type]}}\n"
    "  project: {properties: {required: [name, type]}}\n"
    "  task: {properties: {required: [name, type]}}\n"
    "relationship_types:\n"
    "  works_with: {inverse: works_with}\n"
)


def _write_vault(root: Path, n: int) -> Path:
    rnd = random.Random(453)
    vault = root / "vault"
    kb = vault / "knowledge-base"
    (kb / "ontology").mkdir(parents=True)
    (kb / "ontology" / "schema.yaml").write_text(SCHEMA, encoding="utf-8")
    (vault / "scout-config.yaml").write_text("user:\n  name: Alex\n", encoding="utf-8")
    (vault / "knowledge_base").symlink_to("knowledge-base")
    folders = ["knowledge-base/people", "knowledge-base/projects", "knowledge-base/personal", "action-items", "Raw"]
    types = ["person", "project", "task"]
    settled = time.time() - 86_400
    for i in range(n):
        folder = vault / folders[i % len(folders)]
        folder.mkdir(parents=True, exist_ok=True)
        if folder.name == "Raw":
            path = folder / f"scan-{i}.txt"
            path.write_text("scan\n" * rnd.randint(1, 50), encoding="utf-8")
        else:
            vis = "visibility: private\n" if i % 11 == 0 else ""
            fm = "" if i % 7 == 0 else f"---\nname: Entity {i}\ntype: {types[i % 3]}\nstatus: open\n{vis}---\n"
            path = folder / f"note-{i}.md"
            path.write_text(fm + "Body text line.\n" * rnd.randint(20, 200), encoding="utf-8")
        os.utime(path, (settled, settled))
    return vault


def _best_of(fn: Any, runs: int = 3) -> float:
    best = float("inf")
    for _ in range(runs):
        t0 = time.perf_counter()
        fn()
        best = min(best, time.perf_counter() - t0)
    return best


def test_warm_kb_files_and_query_within_budget(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    vault = _write_vault(tmp_path, FILES)
    clear_frontmatter_cache()

    cold = kb_read.visible_files(vault, "owner")
    assert len(cold) >= FILES

    opened: list[str] = []

    def watch(owner: Any, name: str) -> None:
        real = getattr(owner, name)

        def spy(path: Path, *a: Any, **k: Any) -> Any:
            if path.suffix == ".md":
                opened.append(str(path))
            return real(path, *a, **k)

        monkeypatch.setattr(owner, name, spy)

    watch(Path, "open")
    watch(safe_write, "open_read")
    assert kb_read.visible_files(vault, "owner") == cold
    monkeypatch.undo()
    assert opened == [], "a warm listing must not open any note"

    files_s = _best_of(lambda: kb_read.visible_files(vault, "owner"))

    def query() -> None:
        graph = kb_read.load_graph(vault, "owner")
        kb_read.query_rows(graph, {"type": "task"}, visibility=None)

    query()  # cold: fills the per-process frontmatter cache

    # pathlib's relative_to costs ~0.1 ms a call on 3.12 (it builds every parent
    # of the base): once per walked file is most of a warm query's budget.
    relative: list[str] = []
    real_relative_to = Path.relative_to

    def relative_spy(self: Path, *a: Any, **k: Any) -> Any:
        relative.append(str(self))
        return real_relative_to(self, *a, **k)

    monkeypatch.setattr(Path, "relative_to", relative_spy)
    query()
    monkeypatch.undo()
    assert len(relative) < 10, f"a warm query called Path.relative_to {len(relative)} times (once per file?)"

    query_s = _best_of(query)
    print(f"\nwarm kb files: {files_s * 1000:.0f} ms, warm kb query: {query_s * 1000:.0f} ms")
    assert files_s < WARM_BUDGET_S, f"warm kb files took {files_s:.3f}s"
    assert query_s < WARM_BUDGET_S, f"warm kb query took {query_s:.3f}s"


def _proc_s(argv: list[str]) -> float:
    def run() -> None:
        subprocess.run(argv, check=True, capture_output=True)

    return _best_of(run)


def test_warm_cli_kb_files_and_query_within_budget(tmp_path: Path) -> None:
    vault = _write_vault(tmp_path, FILES)
    scoutctl = str(Path(sys.executable).parent / "scoutctl")
    files = [scoutctl, "kb", "files", "--repo", str(vault)]
    query = [scoutctl, "kb", "query", "--type", "task", "--repo", str(vault)]
    for argv in (files, query):  # warm: the privacy index is written
        subprocess.run(argv, check=True, capture_output=True)
    baseline = _proc_s([sys.executable, "-c", "import scout.cli"])
    files_s, query_s = _proc_s(files), _proc_s(query)
    print(
        f"\nbaseline {baseline * 1000:.0f} ms; scoutctl kb files {files_s * 1000:.0f} ms, "
        f"kb query {query_s * 1000:.0f} ms (budget {CLI_BUDGET_S * 1000:.0f} ms each, net)"
    )
    assert files_s - baseline < CLI_BUDGET_S, f"kb files: {files_s:.3f}s vs baseline {baseline:.3f}s"
    assert query_s - baseline < CLI_BUDGET_S, f"kb query: {query_s:.3f}s vs baseline {baseline:.3f}s"
