"""``scoutctl lab list --json`` and ``lab show --json`` are a contract with the macOS app.

``lab uses --json`` is too. ``tests/fixtures/contract/lab-list.json``, ``lab-thread.json`` and ``lab-uses.json``
are the canonical copies. Set
``SCOUT_REGEN_CONTRACT=1`` to rewrite them from the checked-in fixture thread; never edit them by hand."""

from __future__ import annotations

import json
import os
import shutil
from datetime import UTC, datetime
from pathlib import Path

from scout.lab import parser, paths, summary
from tests.unit.test_lab_summary import add_evidence_notes

NOW = datetime(2026, 11, 21, 12, 0, tzinfo=UTC)
# Read at import: tests/conftest.py scrubs SCOUT_* from the environment before each test runs.
REGEN = os.environ.get("SCOUT_REGEN_CONTRACT") == "1"
FIXTURES = Path(__file__).resolve().parents[1] / "fixtures"
CANONICAL_LIST = FIXTURES / "contract" / "lab-list.json"
CANONICAL_THREAD = FIXTURES / "contract" / "lab-thread.json"
CANONICAL_USES = FIXTURES / "contract" / "lab-uses.json"
# The fixture thread's files a delegate sees: the front page and both (normal) experiment notes.
SEEN = (
    "knowledge-base/lab/summary-drift/summary-drift.md",
    "knowledge-base/lab/summary-drift/experiments/summary-drift-E1-baseline.md",
    "knowledge-base/lab/summary-drift/experiments/summary-drift-E2-section-hash.md",
    # The visible study notes (never T4, which is private, nor the topic note).
    "knowledge-base/projects/drift-studies/research/drift-T1-length-rule.md",
    "knowledge-base/projects/drift-studies/research/drift-T2-cited-hash.md",
    "knowledge-base/projects/drift-studies/research/drift-T3-prereg.md",
)


def _vault(root: Path) -> Path:
    """The fixture thread, with the owner's record vouching for its two comments on Q3 (as `lab comment` would have
    written them) and not for its thread-level owner comment, so the documents show both ``verified`` values."""
    from scout.lab import vouch

    shutil.copytree(FIXTURES / "lab" / "summary-drift", paths.thread_dir(root, "summary-drift"))
    shutil.copytree(FIXTURES / "lab-projects", root / "knowledge-base" / "projects")
    add_evidence_notes(root)
    thread = parser.load_thread(root, "summary-drift")
    [q3] = [q for q in thread.open if q.qid == "Q3"]
    for c in q3.comments:
        vouch.record(root, "summary-drift", "Q3", c.author, c.stamp or "", c.text)
    return root


def _text(doc: dict) -> str:
    return json.dumps(doc, indent=2, sort_keys=True) + "\n"


def _check_or_regen(path: Path, text: str) -> None:
    if REGEN:
        path.write_text(text, encoding="utf-8")
    assert path.read_text(encoding="utf-8") == text, "regenerate with SCOUT_REGEN_CONTRACT=1"


def test_lab_list_contract(tmp_path: Path) -> None:
    vault = _vault(tmp_path)
    labels = {rel: "normal" for rel in SEEN}
    doc = summary.lab_list(vault, labels, full=False, now=NOW)
    assert doc["schema_version"] == 1 and len(doc["threads"]) == 1
    _check_or_regen(CANONICAL_LIST, _text(doc))


def test_lab_thread_contract(tmp_path: Path) -> None:
    doc = summary.lab_thread(_vault(tmp_path), "summary-drift", now=NOW)
    assert doc["schema_version"] == 1 and doc["slug"] == "summary-drift"
    _check_or_regen(CANONICAL_THREAD, _text(doc))


def test_lab_uses_contract(tmp_path: Path) -> None:
    doc = summary.lab_uses(_vault(tmp_path), full=True)
    assert doc["schema_version"] == 1 and len(doc["notes"]) == 2
    _check_or_regen(CANONICAL_USES, _text(doc))


def test_contract_carries_no_absolute_paths(tmp_path: Path) -> None:
    vault = _vault(tmp_path)
    docs = (
        summary.lab_list(vault, {"knowledge-base/lab/summary-drift/summary-drift.md": "normal"}, full=False, now=NOW),
        summary.lab_thread(vault, "summary-drift", now=NOW),
        summary.lab_uses(vault, full=True),
    )
    for doc in docs:
        text = json.dumps(doc)
        assert str(vault) not in text and "/Users/" not in text


def test_contract_checkpoint_bytes(tmp_path: Path) -> None:
    """Every thread row carries ``checkpoint_bytes`` (0 for the fixture thread, which has no checkpoints), and
    the canonical fixture the app reads says so."""
    canonical = json.loads(CANONICAL_LIST.read_text(encoding="utf-8"))
    assert [t["checkpoint_bytes"] for t in canonical["threads"]] == [0]
    vault = _vault(tmp_path)
    folder = paths.thread_dir(vault, "summary-drift") / "experiments" / "summary-drift-E1-baseline" / "checkpoints"
    (folder / "deep").mkdir(parents=True)
    (folder / "a.bin").write_bytes(b"x" * 1000)
    (folder / "deep" / "b.bin").write_bytes(b"y" * 234)
    (folder / "link.bin").symlink_to(folder / "a.bin")  # a link is neither followed nor counted
    other = paths.thread_dir(vault, "summary-drift") / "experiments" / "summary-drift-E1-baseline" / "out.bin"
    other.write_bytes(b"z" * 77)  # not under checkpoints/: not counted
    [row] = summary.lab_list(vault, None, full=True, now=NOW)["threads"]
    assert row["checkpoint_bytes"] == 1000 + 234


def test_checkpoint_bytes_leave_out_what_a_partial_reader_may_not_see(tmp_path: Path) -> None:
    vault = _vault(tmp_path)
    thread = paths.thread_dir(vault, "summary-drift")
    for eid_dir, size in (("summary-drift-E1-baseline", 100), ("summary-drift-E2-section-hash", 50)):
        folder = thread / "experiments" / eid_dir / "checkpoints"
        folder.mkdir(parents=True)
        (folder / "w.bin").write_bytes(b"x" * size)
        os.link(folder / "w.bin", folder / "same-inode.bin")  # one inode: counted once
    front = "knowledge-base/lab/summary-drift/summary-drift.md"
    e1 = "knowledge-base/lab/summary-drift/experiments/summary-drift-E1-baseline.md"
    e2 = "knowledge-base/lab/summary-drift/experiments/summary-drift-E2-section-hash.md"
    both = summary.lab_list(vault, {front: "normal", e1: "normal", e2: "normal"}, full=False, now=NOW)
    assert both["threads"][0]["checkpoint_bytes"] == 150
    partial = summary.lab_list(vault, {front: "normal", e1: "normal", e2: "private"}, full=False, now=NOW)
    assert partial["threads"][0]["checkpoint_bytes"] == 100
    full = summary.lab_list(vault, None, full=True, now=NOW)
    assert full["threads"][0]["checkpoint_bytes"] == 150


CANONICAL_DETACHED = FIXTURES / "contract" / "lab-list-detached.json"


def test_contract_running_detached(tmp_path: Path) -> None:
    """A running experiment carries ``detached``, ``elapsed`` and ``deadline`` in ``running_detail``; the canonical
    copy with one detached run is ``lab-list-detached.json``."""
    from datetime import timedelta

    from scout.lab import runs

    vault = _vault(tmp_path / "vault")
    front = paths.front_page(vault, "summary-drift")
    text = front.read_text(encoding="utf-8")
    running = text.replace("· planned · runs after 2026-11-21 13:00", "· running · started 2026-11-21 10:55")
    assert running != text
    front.write_text(running, encoding="utf-8")
    env = {"HOME": str(tmp_path / "home")}
    started = NOW - timedelta(hours=1, minutes=5)
    rec = runs.RunRecord(started.isoformat(), (started + timedelta(hours=12)).isoformat(), 1)
    runs.write(runs.record_path(vault, "summary-drift", "E2", env), rec)
    labels = {rel: "normal" for rel in SEEN}
    doc = summary.lab_list(vault, labels, full=False, now=NOW, env=env)
    [row] = doc["threads"]
    assert row["experiments"]["running"] == ["E2"]
    assert row["experiments"]["running_detail"] == [
        {"eid": "E2", "detached": True, "elapsed": "1h05m", "deadline": "12h00m", "finished": False}
    ]
    _check_or_regen(CANONICAL_DETACHED, _text(doc))
    attached = summary.lab_list(vault, labels, full=False, now=NOW, env={"HOME": str(tmp_path / "other")})
    assert attached["threads"][0]["experiments"]["running_detail"] == [
        {"eid": "E2", "detached": False, "elapsed": None, "deadline": None, "finished": None}
    ]


def test_contract_marks_each_comment_verified_or_not(tmp_path: Path) -> None:
    """The canonical thread document marks the vouched owner comments verified, the unvouched thread-level one not
    (listed in ``unverified_comments``), and Scout's replies null; only verified comments count as unanswered."""
    doc = json.loads(CANONICAL_THREAD.read_text(encoding="utf-8"))
    [q3] = [q for q in doc["open"] if q["qid"] == "Q3"]
    assert [c["verified"] for c in q3["comments"]] == [True, True]
    assert [r["verified"] for r in q3["comments"][0]["replies"]] == [None]
    assert [c["verified"] for c in doc["comments"]] == [False]
    assert doc["unverified_comments"] == [{"target": "thread", "author": "alex", "stamp": None, "line": 46}]
    assert doc["unanswered_comments"] == 1
    listed = json.loads(CANONICAL_LIST.read_text(encoding="utf-8"))
    assert listed["threads"][0]["unverified_comments"] == 1 and listed["needs_you"]["unverified_comments"] == 1
