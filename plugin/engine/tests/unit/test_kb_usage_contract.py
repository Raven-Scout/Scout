"""``scoutctl kb usage --json`` is a contract with the macOS app (its first client).

``tests/fixtures/contract/kb-usage.json`` is the canonical copy. Set ``SCOUT_REGEN_CONTRACT=1`` to rewrite it
from the deterministic vault and ledger below; never edit it by hand. One document exercises every section:
two misses (a ``wrote`` link and a repo link), an important page nobody read, a page read by a run and by the
owner, and ``page_reads``. Every page carries its privacy label; the unread page is a private one."""

from __future__ import annotations

import json
import os
from datetime import UTC, datetime
from pathlib import Path

from scout import paths
from scout.kb.usage.extract import Read
from scout.kb.usage.ledger import SessionRow, Work, append_rows
from scout.kb.usage.report import SCHEMA_VERSION, usage_report

# Read at import: tests/conftest.py scrubs SCOUT_* from the environment before each test runs.
REGEN = os.environ.get("SCOUT_REGEN_CONTRACT") == "1"
CANONICAL = Path(__file__).resolve().parents[1] / "fixtures" / "contract" / "kb-usage.json"
NOW = datetime(2026, 11, 24, 12, 0, tzinfo=UTC)
SINCE = datetime(2026, 11, 1, tzinfo=UTC)
ATLAS = "knowledge-base/projects/atlas/atlas.md"
BEACON = "knowledge-base/projects/beacon/beacon.md"
CEDAR = "knowledge-base/projects/cedar/cedar.md"
DESIGN = "knowledge-base/projects/atlas/knowledge/design.md"
BEACON_NOTE = "knowledge-base/projects/beacon/knowledge/roadmap.md"


def _page(vault: Path, rel: str, front: str) -> None:
    path = vault / rel
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(f"---\n{front}\n---\n# Page\n", encoding="utf-8")


def _build(tmp_path: Path) -> Path:
    vault = tmp_path / "vault"
    _page(vault, ATLAS, "name: atlas\ntype: project\npriority: 🔴\nrepo: atlas-api")
    _page(vault, BEACON, "name: beacon\ntype: project\npriority: 🟡\nvisibility: private")
    _page(vault, CEDAR, "name: cedar\ntype: project\npriority: 🟢")
    _page(vault, DESIGN, "name: design")
    _page(vault, BEACON_NOTE, "name: roadmap")
    reads = [
        Read("run-0001", "tool-01", ATLAS, "2026-11-20T06:00:00Z", False, "Load the project page before the briefing"),
        Read("run-0001", "tool-02", DESIGN, "2026-11-20T06:01:00Z", True, None),
        Read("own-0001", "tool-03", ATLAS, "2026-11-22T09:30:00Z", False, "Check the plan before touching the API"),
        Read("own-0002", "tool-04", BEACON_NOTE, "2026-11-23T08:00:00Z", False, None),
    ]
    works = [
        Work("own-0002", "beacon", "wrote", [BEACON_NOTE], "2026-11-23T08:30:00Z"),
        Work("own-0003", "atlas", "repo", ["atlas-api"], "2026-11-23T10:00:00Z"),
    ]
    kinds = [
        SessionRow("run-0001", "run:morning-briefing"),
        SessionRow("own-0001", "owner:atlas-api"),
        SessionRow("own-0002", "owner:beacon"),
        SessionRow("own-0003", "owner:atlas-api"),
    ]
    append_rows(paths.cache_dir(vault), reads, works, kinds)
    return vault


def _text(doc: dict) -> str:
    return json.dumps(doc, indent=2, sort_keys=True) + "\n"


def test_kb_usage_contract_matches_canonical(tmp_path: Path) -> None:
    doc = usage_report(_build(tmp_path), "owner", since=SINCE, now=NOW, page=ATLAS)
    text = _text(doc)
    if REGEN:
        CANONICAL.write_text(text, encoding="utf-8")
    assert CANONICAL.read_text(encoding="utf-8") == text, "regenerate with SCOUT_REGEN_CONTRACT=1"


def test_the_fixture_exercises_every_section(tmp_path: Path) -> None:
    doc = json.loads(CANONICAL.read_text(encoding="utf-8"))
    assert doc["schema_version"] == SCHEMA_VERSION
    details = {tuple(s["detail"]) for m in doc["misses"] for s in m["sessions"]}
    assert (BEACON_NOTE,) in details and ("atlas-api",) in details
    assert [(u["page"], u["label"]["visibility"]) for u in doc["important_unread"]] == [(BEACON, "private")]
    assert all(m["label"]["path"] == m["page"] for m in doc["misses"])
    assert doc["page_label"]["path"] == ATLAS
    row = next(p for p in doc["pages"] if p["page"] == ATLAS)
    assert row["by_kind"]["run"] == 1 and row["by_kind"]["owner"] == 1
    assert len(doc["page_reads"]) == 2


def test_the_report_carries_no_absolute_paths(tmp_path: Path) -> None:
    text = _text(usage_report(_build(tmp_path), "owner", since=SINCE, now=NOW, page=ATLAS))
    assert str(tmp_path) not in text
