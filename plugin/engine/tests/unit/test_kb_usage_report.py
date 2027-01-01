"""The kb usage report: misses, unread important pages, page reads (kb usage, part 7)."""

from __future__ import annotations

import json
from datetime import UTC, datetime
from pathlib import Path

import pytest

from scout import paths
from scout.kb.usage.extract import Read
from scout.kb.usage.ledger import SessionRow, Work, append_rows
from scout.kb.usage.report import (
    MISSES_HEADING,
    PAGE_READS_HEADING,
    PAGES_HEADING,
    UNREAD_HEADING,
    doc_labels,
    render_text,
    usage_report,
)

ATLAS = "knowledge-base/projects/atlas/atlas.md"
BEACON = "knowledge-base/projects/beacon/beacon.md"
CEDAR = "knowledge-base/projects/cedar/cedar.md"
NOTE = "knowledge-base/projects/atlas/knowledge/design.md"
SINCE = datetime(2026, 11, 1, tzinfo=UTC)
NOW = datetime(2026, 11, 24, tzinfo=UTC)


def _page(vault: Path, rel: str, front: str) -> None:
    path = vault / rel
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(f"---\n{front}\n---\n# Page\n", encoding="utf-8")


@pytest.fixture
def vault(tmp_path: Path) -> Path:
    _page(tmp_path, ATLAS, "name: atlas\ntype: project\npriority: 🔴\nrepo: atlas-api")
    _page(tmp_path, BEACON, "name: beacon\ntype: project\npriority: 🟡\nvisibility: private")
    _page(tmp_path, CEDAR, "name: cedar\ntype: project\npriority: 🟢")
    _page(tmp_path, NOTE, "name: design")
    for project in ("atlas", "beacon"):
        _page(tmp_path, f"knowledge-base/projects/{project}/x.md", "name: x")  # _work's default written page
    return tmp_path


def _unread(doc: dict) -> list[str]:
    return [u["page"] for u in doc["important_unread"]]


def _read(session: str, page: str, at: str, *, tid: str = "t1", reason: str | None = None, sub: bool = False) -> Read:
    return Read(session, tid, page, at, sub, reason)


def _work(session: str, project: str, at: str, how: str = "wrote", detail: list[str] | None = None) -> Work:
    return Work(session, project, how, detail or [f"knowledge-base/projects/{project}/x.md"], at)  # type: ignore[arg-type]


def _ledger(vault: Path, reads: list[Read], works: list[Work], kinds: dict[str, str] | None = None) -> None:
    rows = [SessionRow(s, k) for s, k in (kinds or {}).items()]
    append_rows(paths.cache_dir(vault), reads, works, rows)


def _report(vault: Path, reader: str = "owner", page: str | None = None) -> dict:
    return usage_report(vault, reader, since=SINCE, now=NOW, page=page)


def test_work_without_front_page_read_is_a_miss(vault: Path) -> None:
    _ledger(vault, [], [_work("s1", "atlas", "2026-11-10T10:00:00Z")], {"s1": "owner:atlas-api"})
    doc = _report(vault)
    assert doc["misses"][0]["project"] == "atlas"
    assert doc["misses"][0]["page"] == ATLAS
    assert doc["misses"][0]["sessions"][0]["kind"] == "owner:atlas-api"
    assert doc["summary"] == {"sessions": 1, "reads": 0, "misses": 1, "important_unread": 2}


def test_read_after_the_work_is_not_a_miss(vault: Path) -> None:
    _ledger(vault, [_read("s1", ATLAS, "2026-11-10T11:00:00Z")], [_work("s1", "atlas", "2026-11-10T10:00:00Z")])
    assert _report(vault)["misses"] == []


def test_read_before_the_window_still_counts(vault: Path) -> None:
    _ledger(vault, [_read("s1", ATLAS, "2026-09-01T11:00:00Z")], [_work("s1", "atlas", "2026-11-10T10:00:00Z")])
    assert _report(vault)["misses"] == []


def test_work_before_the_window_is_not_a_miss(vault: Path) -> None:
    _ledger(vault, [], [_work("s1", "atlas", "2026-09-01T10:00:00Z")])
    assert _report(vault)["misses"] == []


def test_notes_only_is_a_miss_with_read_notes(vault: Path) -> None:
    _ledger(vault, [_read("s1", NOTE, "2026-11-10T09:00:00Z")], [_work("s1", "atlas", "2026-11-10T10:00:00Z")])
    assert _report(vault)["misses"][0]["sessions"][0]["read_notes"] is True


def test_no_notes_read_means_read_notes_false(vault: Path) -> None:
    _ledger(vault, [], [_work("s1", "atlas", "2026-11-10T10:00:00Z")])
    assert _report(vault)["misses"][0]["sessions"][0]["read_notes"] is False


def test_green_project_work_is_not_a_miss(vault: Path) -> None:
    _ledger(vault, [], [_work("s1", "cedar", "2026-11-10T10:00:00Z"), _work("s2", "ghost", "2026-11-10T10:00:00Z")])
    assert _report(vault)["misses"] == []


def test_repo_link_detail_is_the_repo_folder(vault: Path) -> None:
    _ledger(vault, [], [_work("s1", "atlas", "2026-11-10T10:00:00Z", "repo", ["atlas-api"])])
    entry = _report(vault)["misses"][0]["sessions"][0]
    assert entry["detail"] == ["atlas-api"]
    assert entry["did"] == "repo"


def test_misses_sorted_by_session_count_then_slug_and_sessions_by_time(vault: Path) -> None:
    _ledger(
        vault,
        [],
        [
            _work("s2", "atlas", "2026-11-12T10:00:00Z"),
            _work("s1", "atlas", "2026-11-10T10:00:00Z"),
            _work("s3", "beacon", "2026-11-11T10:00:00Z"),
            _work("s4", "beacon", "2026-11-11T11:00:00Z", "repo", ["beacon"]),
            _work("s4", "atlas", "2026-11-13T10:00:00Z", "repo", ["atlas-api"]),
        ],
    )
    misses = _report(vault)["misses"]
    assert [m["project"] for m in misses] == ["atlas", "beacon"]  # 3 vs 2 sessions
    assert [s["session"] for s in misses[0]["sessions"]] == ["s1", "s2", "s4"]


def test_misses_group_sessions_by_kind_with_three_examples(vault: Path) -> None:
    works = [_work(f"s{i}", "atlas", f"2026-11-1{i}T10:00:00Z") for i in range(5)]
    works += [
        _work("s4", "atlas", "2026-11-14T09:00:00Z", "repo", ["atlas-api"]),
        _work("o1", "atlas", "2026-11-09T10:00:00Z", "repo", ["atlas-api"]),
    ]
    kinds = {f"s{i}": "run:consolidation" for i in range(5)} | {"o1": "owner:atlas-api"}
    _ledger(vault, [], works, kinds)
    doc = _report(vault)
    assert doc["misses"][0]["by_kind"] == {"run:consolidation": 5, "owner:atlas-api": 1}
    assert len(doc["misses"][0]["sessions"]) == 7  # the JSON keeps every entry
    lines = render_text(doc)
    head = lines.index("    run:consolidation: 5 sessions, latest 2026-11-14")
    x = "wrote knowledge-base/projects/atlas/x.md"
    assert lines[head + 1 : head + 5] == [
        f"      2026-11-14T10:00:00Z  s4  worked in repo atlas-api; {x}",  # one line per session, in time order
        f"      2026-11-13T10:00:00Z  s3  {x}",
        f"      2026-11-12T10:00:00Z  s2  {x}",
        "    owner:atlas-api: 1 session, latest 2026-11-09",
    ]
    assert not any("  s1  " in ln or "  s0  " in ln for ln in lines)


def test_important_unread_listed(vault: Path) -> None:
    _ledger(vault, [_read("s1", ATLAS, "2026-11-10T10:00:00Z")], [])
    doc = _report(vault)
    assert _unread(doc) == [BEACON]
    assert doc["summary"]["important_unread"] == 1


def test_read_before_window_does_not_count_as_read(vault: Path) -> None:
    _ledger(vault, [_read("s1", ATLAS, "2026-09-10T10:00:00Z")], [])
    doc = _report(vault)
    assert _unread(doc) == [ATLAS, BEACON]
    assert doc["summary"]["reads"] == 0


def test_elsewhere_drops_a_private_page_from_everything(vault: Path) -> None:
    _ledger(
        vault,
        [_read("s1", BEACON, "2026-11-10T10:00:00Z"), _read("s2", ATLAS, "2026-11-10T10:00:00Z")],
        [_work("s3", "beacon", "2026-11-10T10:00:00Z")],
    )
    doc = _report(vault, "elsewhere", BEACON)
    text = json.dumps(doc)
    assert "beacon" not in text
    assert doc["summary"] == {"sessions": 1, "reads": 1, "misses": 0, "important_unread": 0}
    assert doc["page_reads"] == []


def test_autonomous_sees_the_private_page(vault: Path) -> None:
    _ledger(vault, [_read("s1", BEACON, "2026-11-10T10:00:00Z")], [_work("s3", "beacon", "2026-11-10T10:00:00Z")])
    doc = _report(vault, "autonomous", BEACON)
    assert doc["summary"]["reads"] == 1
    assert doc["misses"][0]["project"] == "beacon"
    assert [r["session"] for r in doc["page_reads"]] == ["s1"]


def test_page_reads_newest_first_with_reasons(vault: Path) -> None:
    _ledger(
        vault,
        [
            _read("s1", ATLAS, "2026-11-10T10:00:00Z", reason="first"),
            _read("s2", ATLAS, "2026-11-12T10:00:00Z", tid="t2", reason="second", sub=True),
            _read("s3", CEDAR, "2026-11-13T10:00:00Z"),
        ],
        [],
        {"s2": "run:briefing"},
    )
    doc = _report(vault, page=ATLAS)
    assert [r["reason"] for r in doc["page_reads"]] == ["second", "first"]
    assert doc["page_reads"][0]["kind"] == "run:briefing"
    assert doc["page_reads"][0]["subagent"] is True
    assert doc["page_reads"][1]["kind"] is None


def test_page_reads_for_an_unknown_page_is_empty(vault: Path) -> None:
    assert _report(vault, page="knowledge-base/nope.md")["page_reads"] == []
    assert "page_reads" not in _report(vault)


def test_pages_table_counts_and_order(vault: Path) -> None:
    _ledger(
        vault,
        [
            _read("s1", ATLAS, "2026-11-10T10:00:00Z"),
            _read("s1", ATLAS, "2026-11-11T10:00:00Z", tid="t2"),
            _read("s2", ATLAS, "2026-11-12T10:00:00Z"),
            _read("s3", ATLAS, "2026-11-09T10:00:00Z", tid="t3"),
            _read("s2", BEACON, "2026-11-12T10:00:00Z", tid="t4"),
            _read("s4", CEDAR, "2026-11-12T10:00:00Z"),
        ],
        [],
        {"s1": "run:briefing", "s2": "owner:atlas-api"},
    )
    pages = _report(vault)["pages"]
    assert [p["page"] for p in pages] == [ATLAS, BEACON]
    assert pages[0]["label"]["visibility"] == "normal"
    assert {k: v for k, v in pages[0].items() if k != "label"} == {
        "page": ATLAS,
        "reads": 4,
        "sessions": 3,
        "last_read": "2026-11-12T10:00:00Z",
        "by_kind": {"run": 2, "owner": 1},
    }


def test_missing_ledger_gives_an_empty_report(vault: Path) -> None:
    doc = _report(vault)
    assert doc["misses"] == [] and doc["pages"] == [] and doc["skipped_rows"] == 0
    assert _unread(doc) == [ATLAS, BEACON]


def test_summary_shows_date_only(vault: Path) -> None:
    doc = _report(vault)
    assert render_text(doc)[1].startswith("  since 2026-11-01: ")
    assert doc["since"] == SINCE.isoformat()


def test_json_shape(vault: Path) -> None:
    doc = _report(vault)
    assert json.loads(json.dumps(doc)) == doc
    assert doc["schema_version"] == 1
    assert doc["since"] == SINCE.isoformat() and doc["now"] == NOW.isoformat()


def test_no_absolute_path_anywhere(vault: Path, tmp_path: Path) -> None:
    _ledger(vault, [_read("s1", NOTE, "2026-11-10T10:00:00Z")], [_work("s1", "atlas", "2026-11-10T10:00:00Z")])
    text = json.dumps(_report(vault, page=NOTE))
    assert "/" + "Users" not in text and str(tmp_path) not in text


def test_render_text_section_order(vault: Path) -> None:
    _ledger(
        vault,
        [_read("s1", NOTE, "2026-11-10T09:00:00Z"), _read("s2", ATLAS, "2026-11-10T09:00:00Z", sub=True, reason="why")],
        [
            _work("s1", "atlas", "2026-11-10T10:00:00Z"),
            _work("s5", "atlas", "2026-11-10T10:00:00Z", "repo", ["atlas-api"]),
        ],
        {"s1": "run:briefing"},
    )
    lines = render_text(_report(vault, page=ATLAS))
    assert lines.index(MISSES_HEADING) < lines.index(UNREAD_HEADING) < lines.index(PAGES_HEADING)
    assert lines.index(PAGES_HEADING) < lines.index(PAGE_READS_HEADING)
    text = "\n".join(lines)
    assert "read notes, not the page" in text
    assert "worked in repo atlas-api" in text
    assert "wrote knowledge-base/projects/atlas/x.md" in text
    assert "(subagent)" in text and "why" in text and "unknown" in text


def test_render_text_empty_sections(vault: Path) -> None:
    lines = render_text(_report(vault, page=ATLAS))
    assert lines.count("  none") == 3  # misses, pages, page reads; unread lists the pages
    assert f"  {ATLAS}" in lines
    lines = render_text({**_report(vault), "important_unread": []})
    assert lines.count("  none") == 3
    assert PAGE_READS_HEADING not in lines


def test_every_page_carries_its_label(vault: Path) -> None:
    _ledger(vault, [_read("s1", ATLAS, "2026-11-10T10:00:00Z")], [_work("s3", "beacon", "2026-11-10T10:00:00Z")])
    doc = _report(vault, "autonomous", BEACON)
    by_page = {u["page"]: u["label"]["visibility"] for u in doc["important_unread"]}
    assert by_page == {BEACON: "private"}
    assert [(p["page"], p["label"]["visibility"]) for p in doc["pages"]] == [(ATLAS, "normal")]
    miss = doc["misses"][0]
    assert (miss["page"], miss["label"]["visibility"]) == (BEACON, "private")
    entry = miss["sessions"][0]
    assert [lab["path"] for lab in entry["labels"]] == entry["detail"]
    assert doc["page_label"]["visibility"] == "private"
    assert {lab["path"] for lab in doc_labels(doc)} == {ATLAS, BEACON, "knowledge-base/projects/beacon/x.md"}
    lines = render_text(doc)
    assert f"  [private] {BEACON}" in lines
    assert f"  [private] beacon ({BEACON})" in lines
    assert f"  {ATLAS}  reads 1  sessions 1  last 2026-11-10T10:00:00Z  run 0  owner 0" in lines


def test_a_written_path_the_reader_cant_see_is_left_out(vault: Path) -> None:
    _page(vault, "action-items/context/plan.md", "name: plan")
    written = ["knowledge-base/projects/atlas/gone.md", "action-items/context/plan.md"]
    _ledger(vault, [], [_work("s1", "atlas", "2026-11-10T10:00:00Z", detail=written)])
    entry = _report(vault)["misses"][0]["sessions"][0]
    assert entry["detail"] == ["action-items/context/plan.md"]  # found by the extra lookup; gone.md isn't a file
    assert [lab["visibility"] for lab in entry["labels"]] == ["normal"]
    _ledger(vault, [], [_work("s2", "atlas", "2026-11-11T10:00:00Z", detail=["knowledge-base/projects/atlas/gone.md"])])
    doc = _report(vault)
    hidden = next(s for s in doc["misses"][0]["sessions"] if s["session"] == "s2")
    assert (hidden["detail"], hidden["labels"]) == ([], [])
    assert "wrote pages this reader can't see" in "\n".join(render_text(doc))
