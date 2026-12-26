"""The mistake audit's Open patterns digest (#931 part 2): what the Critical Blocks Check reads
instead of the whole audit."""

from __future__ import annotations

import datetime as dt
import json
import os
from pathlib import Path

import pytest

from scout import layout
from scout.action_items.audit_digest import AUDIT_DIR, AUDIT_FILE, MAX_PATTERNS, is_open, open_patterns

TODAY = dt.date(2026, 12, 13)

AUDIT = """\
# Scout Mistake Audit

Track errors. Updated 2026-12-12.

## Mistake Log

### Pattern #3: Stale calendar data
- **Error type**: stale data
- **Fix needed**: Alex must re-connect the calendar connector
- **Occurrences**: 2
- **Status**: Open
- First seen 2026-12-01; again 2026-12-10.

#### Instance 2026-12-10
details, and a date from the future 2027-01-05

## Pattern #7 — Wrong attribution [FIXED]
- Status: Fixed 2026-11-03

### **Pattern #9**: Missed thread in [[people/sam|Sam]]'s channel
- Status: **Open** [regression 2026-12-12]
- Fix: answer the open question in the DM
- seen 2026-10-01

```markdown
## Pattern #40: inside a fence is not a pattern
- Status: Open
```

## Pattern Summary

| Pattern | Occurrences | Status | Last Seen |
|---------|------------|--------|-----------|
| #3 Stale calendar data | 2 | Open | 2026-12-10 |
| #12 Only in the table | 4 | 🔴 Open | 2026-11-20 |
| #7 Wrong attribution | 1 | Fixed | 2026-11-03 |
"""


def _vault(tmp_path: Path, audit: str | None = AUDIT) -> Path:
    (tmp_path / "knowledge-base").mkdir()
    if audit is not None:
        (tmp_path / AUDIT_FILE).write_text(audit, encoding="utf-8")
    return tmp_path


def _by_number(digest: dict) -> dict[int, dict]:
    return {p["number"]: p for p in digest["patterns"]}


def test_lists_only_open_patterns_with_their_fields(tmp_path: Path) -> None:
    digest = open_patterns(_vault(tmp_path), TODAY)
    assert digest["status"] == "ok"
    assert digest["total"] == 3 and digest["truncated"] is False
    found = _by_number(digest)
    assert set(found) == {3, 9, 12}  # #7 is Fixed; #40 sits in a code fence
    assert found[3] == {
        "number": 3,
        "title": "Stale calendar data",
        "status": "Open",
        "regression": False,
        "since": "2026-12-01",
        "days_open": 12,
        "last_seen": "2026-12-10",  # 2027-01-05 is after today: ignored
        "occurrences": 2,
        "fix": "Alex must re-connect the calendar connector",
    }


def test_a_layout_v2_vault_keeps_the_audit_in_its_records(tmp_path: Path) -> None:
    records = tmp_path / "scout" / "records"
    records.mkdir(parents=True)
    (tmp_path / "scout" / "brain").mkdir()
    (records / "scout-mistake-audit.md").write_text(AUDIT, encoding="utf-8")
    assert layout.for_vault(tmp_path) is layout.V2
    digest = open_patterns(tmp_path, TODAY)
    assert digest["status"] == "ok" and digest["total"] == 3


def test_a_regression_counts_from_its_regression_date(tmp_path: Path) -> None:
    nine = _by_number(open_patterns(_vault(tmp_path), TODAY))[9]
    assert nine["regression"] is True
    assert nine["since"] == "2026-12-12" and nine["days_open"] == 1
    assert nine["title"] == "Missed thread in Sam's channel"
    assert nine["fix"] == "answer the open question in the DM"


def test_a_pattern_only_the_summary_table_names_takes_its_row(tmp_path: Path) -> None:
    twelve = _by_number(open_patterns(_vault(tmp_path), TODAY))[12]
    assert twelve["status"] == "🔴 Open"
    assert twelve["title"] == "Only in the table"
    assert twelve["occurrences"] == 4
    assert twelve["since"] == "2026-11-20" and twelve["days_open"] == 23


def test_stuck_longest_comes_first(tmp_path: Path) -> None:
    digest = open_patterns(_vault(tmp_path), TODAY)
    assert [p["number"] for p in digest["patterns"]] == [12, 3, 9]


def test_a_missing_audit_says_missing(tmp_path: Path) -> None:
    assert open_patterns(_vault(tmp_path, audit=None), TODAY) == {
        "status": "missing",
        "total": 0,
        "truncated": False,
        "patterns": [],
    }


def test_an_empty_audit_has_no_open_patterns(tmp_path: Path) -> None:
    digest = open_patterns(_vault(tmp_path, audit=""), TODAY)
    assert digest == {"status": "ok", "total": 0, "truncated": False, "patterns": []}


def test_the_new_vault_template_has_no_open_patterns(tmp_path: Path) -> None:
    template = Path(__file__).resolve().parents[3] / "templates" / "scout-mistake-audit.md.tmpl"
    digest = open_patterns(_vault(tmp_path, audit=template.read_text(encoding="utf-8")), TODAY)
    assert digest["status"] == "ok" and digest["patterns"] == []


def test_a_symlinked_audit_is_not_followed(tmp_path: Path) -> None:
    vault = _vault(tmp_path, audit=None)
    elsewhere = tmp_path / "elsewhere.md"
    elsewhere.write_text(AUDIT, encoding="utf-8")
    (vault / AUDIT_FILE).symlink_to(elsewhere)
    digest = open_patterns(vault, TODAY)
    assert digest["status"].startswith("unreadable") and digest["patterns"] == []


def test_a_non_utf8_audit_says_why(tmp_path: Path) -> None:
    vault = _vault(tmp_path, audit=None)
    (vault / AUDIT_FILE).write_bytes(b"\xff\xfe Pattern #1")
    assert open_patterns(vault, TODAY)["status"] == "unreadable: scout-mistake-audit.md is not UTF-8"


def test_an_audit_that_is_a_folder_says_why(tmp_path: Path) -> None:
    vault = _vault(tmp_path, audit=None)
    (vault / AUDIT_FILE).mkdir()
    assert open_patterns(vault, TODAY)["status"] == "unreadable: scout-mistake-audit.md is not a file"


def test_an_unreadable_audit_says_why(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    vault = _vault(tmp_path)

    def refuse(self: Path, *args: object, **kwargs: object) -> str:
        raise PermissionError(13, "Permission denied")

    monkeypatch.setattr(Path, "read_text", refuse)
    assert open_patterns(vault, TODAY)["status"] == "unreadable: scout-mistake-audit.md: Permission denied"


def test_an_absurdly_large_audit_is_not_parsed(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr("scout.action_items.audit_digest.MAX_AUDIT_BYTES", 100)
    digest = open_patterns(_vault(tmp_path), TODAY)
    assert digest["status"].startswith("too large: scout-mistake-audit.md is ")
    assert digest["patterns"] == []


def test_a_huge_audit_gives_a_small_bounded_digest(tmp_path: Path) -> None:
    """A mature vault's audit runs to hundreds of KB; the digest stays a few KB."""
    blocks = []
    for n in range(1, 401):
        status = "Open" if n % 3 == 0 else "Fixed"
        blocks.append(
            f"## Pattern #{n}: {'very long title ' * 20}\n"
            f"- **Fix needed**: {'a long description of what to do ' * 30}\n"
            f"- **Status**: {status}\n"
            f"- first seen 2026-{(n % 12) + 1:02d}-0{(n % 9) + 1}\n"
            + "".join(f"- evidence 2026-11-{(i % 28) + 1:02d}: {'detail ' * 12}\n" for i in range(6))
        )
    audit = "# Audit\n\n" + "\n".join(blocks)
    assert len(audit.encode()) > 290_000
    digest = open_patterns(_vault(tmp_path, audit=audit), TODAY)
    assert digest["total"] == 133 and digest["truncated"] is True
    assert len(digest["patterns"]) == MAX_PATTERNS
    assert all(len(p["title"]) <= 100 and len(p["fix"]) <= 200 for p in digest["patterns"])
    assert len(json.dumps(digest, ensure_ascii=False).encode()) < 16_000


def test_per_pattern_files_replace_the_main_files_section(tmp_path: Path) -> None:
    vault = _vault(tmp_path)
    shards = vault / AUDIT_DIR
    shards.mkdir()
    (shards / "pattern-3-stale-calendar-data.md").write_text(
        "## Pattern #3: Stale calendar data\n- **Status**: Fixed 2026-12-12\n", encoding="utf-8"
    )
    (shards / "pattern-21-sharded-only.md").write_text(
        "---\nstatus: open\n---\n# Pattern #21: Sharded only\n- Needed from Priya: approve the scope\n"
        "- 2026-12-05 first\n",
        encoding="utf-8",
    )
    (shards / "pattern-22.md").write_text("No heading at all\n- Status: Open\n", encoding="utf-8")
    (shards / "2026-11.md").write_text("## Pattern #50: a month shard is not a pattern file\n- Status: Open\n")
    found = _by_number(open_patterns(vault, TODAY))
    assert 3 not in found  # its own file says Fixed
    assert found[21]["status"] == "open"
    assert found[21]["fix"] == "approve the scope"
    assert found[21]["days_open"] == 8
    assert found[22]["title"] == ""
    assert 50 not in found


def test_a_sharded_audit_with_only_an_index(tmp_path: Path) -> None:
    vault = _vault(tmp_path, audit=None)
    shards = vault / AUDIT_DIR
    shards.mkdir()
    (shards / "pattern-4-x.md").write_text("### Pattern #4 - Something\n| Status | Open |\n", encoding="utf-8")
    (shards / "pattern-5-y.md").write_bytes(b"\xff")
    digest = open_patterns(vault, TODAY)
    assert digest["status"] == "partial: unreadable: pattern-5-y.md is not UTF-8"
    assert [(p["number"], p["title"], p["since"], p["days_open"]) for p in digest["patterns"]] == [
        (4, "Something", "", None)
    ]


def test_an_unreadable_main_file_with_shards_is_partial(tmp_path: Path) -> None:
    vault = _vault(tmp_path, audit=None)
    (vault / AUDIT_FILE).write_bytes(b"\xff")
    shards = vault / AUDIT_DIR
    shards.mkdir()
    (shards / "pattern-4-x.md").write_text("# Pattern #4: X\n- Status: Open\n", encoding="utf-8")
    digest = open_patterns(vault, TODAY)
    assert digest["status"].startswith("partial: unreadable: scout-mistake-audit.md")
    assert [p["number"] for p in digest["patterns"]] == [4]


def test_a_repeated_heading_is_read_once(tmp_path: Path) -> None:
    audit = "## Pattern #2: First\n- Status: Open\n\n## Pattern #2: Again\n- Status: Fixed\n"
    found = _by_number(open_patterns(_vault(tmp_path, audit=audit), TODAY))
    assert found[2]["title"] == "First"


def test_status_in_the_heading_is_the_last_resort(tmp_path: Path) -> None:
    audit = "## Pattern #2: Tagged [OPEN since 2026-12-11]\nno status line\n## Pattern #3: Other (fixed)\n"
    found = _by_number(open_patterns(_vault(tmp_path, audit=audit), TODAY))
    assert set(found) == {2}
    assert found[2]["title"] == "Tagged" and found[2]["status"] == "OPEN"
    assert found[2]["days_open"] == 2


def test_a_heading_closes_a_pattern_at_its_own_depth(tmp_path: Path) -> None:
    audit = "### Pattern #2: Nested\n- Status: Open\n#### Instance\n- Fix: do it\n## Next section\n- Fix: not this\n"
    assert _by_number(open_patterns(_vault(tmp_path, audit=audit), TODAY))[2]["fix"] == "do it"


def test_invalid_dates_are_skipped(tmp_path: Path) -> None:
    audit = "## Pattern #2: Dates\n- Status: Open\n- 2026-02-30 and 2026-13-01 are not dates; 2026-12-03 is\n"
    assert _by_number(open_patterns(_vault(tmp_path, audit=audit), TODAY))[2]["since"] == "2026-12-03"


@pytest.mark.parametrize(
    ("status", "expected"),
    [
        ("Open", True),
        ("**OPEN** [regression 2026-12-01]", True),
        ("🔴 Open", True),
        ("Reopened", True),
        ("re-open", True),
        ("Fixed", False),
        ("Monitoring (was open)", False),
        ("Opened elsewhere", True),
        ("", False),
        ("Openly fixed", False),
    ],
)
def test_is_open(status: str, expected: bool) -> None:
    assert is_open(status) is expected


@pytest.mark.skipif(os.geteuid() == 0, reason="root reads anything")
def test_an_unreadable_shard_folder_entry_is_partial(tmp_path: Path) -> None:
    vault = _vault(tmp_path)
    shards = vault / AUDIT_DIR
    shards.mkdir()
    locked = shards / "pattern-8-locked.md"
    locked.write_text("# Pattern #8: Locked\n- Status: Open\n", encoding="utf-8")
    locked.chmod(0)
    try:
        digest = open_patterns(vault, TODAY)
    finally:
        locked.chmod(0o644)
    assert digest["status"].startswith("partial: unreadable: pattern-8-locked.md")
    assert 8 not in _by_number(digest)


def test_tables_without_a_status_column_and_rows_without_a_number_are_skipped(tmp_path: Path) -> None:
    audit = (
        "| Pattern | Count |\n|---|---|\n| #5 Not a summary | 3 |\n\n"
        "| Pattern | Status |\n|---|---|\n| Total | 2 |\n| #6 Counted | Open |\n"
    )
    assert [p["number"] for p in open_patterns(_vault(tmp_path, audit=audit), TODAY)["patterns"]] == [6]


def test_only_the_audits_own_summary_table_shape_is_read(tmp_path: Path) -> None:
    """A dated log table with a Status column is not the summary: its dates are not pattern numbers
    (review of #1066: a probe got pattern #2026, titled "12-01", as Open)."""
    audit = (
        "| Date | Status | Note |\n|---|---|---|\n| 2026-12-01 | Open | a dated log row |\n\n"
        "| # | Title | Status |\n|---|---|---|\n| 9 | Hash-headed summary | Open |\n| 2026-12-02 | x | Open |\n\n"
        "| Pattern | Status |\n|---|---|\n| #4 Named | Open |\n"
    )
    assert sorted(p["number"] for p in open_patterns(_vault(tmp_path, audit=audit), TODAY)["patterns"]) == [4, 9]


def test_a_shard_file_named_without_a_number_is_skipped(tmp_path: Path) -> None:
    vault = _vault(tmp_path, audit=None)
    shards = vault / AUDIT_DIR
    shards.mkdir()
    (shards / "pattern-index.md").write_text("# Pattern #60: listed in an index\n- Status: Open\n", encoding="utf-8")
    assert open_patterns(vault, TODAY)["patterns"] == []
