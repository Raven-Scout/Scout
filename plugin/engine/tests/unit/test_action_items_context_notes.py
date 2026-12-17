"""Unit tests for scout.action_items.context_notes — per-item context notes."""

from __future__ import annotations

from pathlib import Path

import pytest
from typer.testing import CliRunner

from scout.action_items.cli import app
from scout.action_items.context_notes import (
    backfill_context,
    context_note_rel,
    creation_spaces,
    render_note,
    snapshot_blocks,
)

runner = CliRunner()

SNAPSHOT = """# Action Items — Monday, Oct 5, 2026

## 🔴 Urgent

- [ ] [#DETX] **Order the roadmap items before the review**
  - 🗓️ Due Tuesday and it has never left Todo.
  - 🔑 The other three wait on the customer; this one does not.

- [ ] [#NESTX] **Plan the cycle with Priya**
  - parent context
  - [ ] [#LBL] **Book the room**
    - child context
  - more parent context
Section prose that ends the block.

- [ ] [#DETX] **A second row that reused the tag**
  - must not win
- [ ] [#OLDTG] **Item that was re-tagged later**
  - context kept under the old tag
"""

DAILY = """# Action Items — Tuesday, Oct 6, 2026

## 🔴 Urgent

- [ ] [#DETX] **Order the roadmap items before the review** — due today …
- [ ] [#NESTX] **Plan the cycle with Priya** …
  - [ ] [#LBL] **Book the room**
- [ ] [#NEWTG] **Item that was re-tagged later** _(re-tagged from `[#OLDTG]` on 2026-10-05)_
- [ ] [#PLN] **Brand-new item with no snapshot entry**
- [x] [#SAM1] **Done item is ignored**
"""

BACKLOG = """# Backlog

## 🟢 Watching

- [ ] [#PLN2] **Backlog item** — watching
"""


def _vault(tmp_path: Path, *, backlog: str | None = BACKLOG, config: str | None = None) -> tuple[Path, Path, Path]:
    vault = tmp_path / "vault"
    ai = vault / "action-items"
    (ai / "archive").mkdir(parents=True)
    snap = ai / "archive" / "action-items-2026-10-05-pre-restructure.md"
    snap.write_text(SNAPSHOT + "- [ ] [#PLN2] **Backlog item**\n  - backlog context\n", encoding="utf-8")
    daily = ai / "action-items-2026-10-06.md"
    daily.write_text(DAILY, encoding="utf-8")
    if backlog is not None:
        (ai / "backlog.md").write_text(backlog, encoding="utf-8")
    if config is not None:
        (vault / "scout-config.yaml").write_text(config, encoding="utf-8")
    return vault, snap, daily


def test_context_note_rel() -> None:
    assert context_note_rel("DETX") == "action-items/context/DETX.md"


def test_first_occurrence_wins() -> None:
    blocks = snapshot_blocks(SNAPSHOT)
    assert blocks["DETX"][0].startswith("- [ ] [#DETX] **Order the roadmap")
    assert all("must not win" not in ln for ln in blocks["DETX"])


def test_nested_child_gets_its_own_block() -> None:
    blocks = snapshot_blocks(SNAPSHOT)
    assert blocks["LBL"] == ["  - [ ] [#LBL] **Book the room**", "    - child context"]
    assert "  - [ ] [#LBL] **Book the room**" in blocks["NESTX"]
    assert blocks["NESTX"][-1] == "  - more parent context"


def test_block_ends_at_column_zero_and_drops_trailing_blanks() -> None:
    blocks = snapshot_blocks(SNAPSHOT)
    assert blocks["DETX"][-1] == "  - 🔑 The other three wait on the customer; this one does not."
    assert all("Section prose" not in ln for ln in blocks["NESTX"])


def test_render_note_frontmatter_and_verbatim_body() -> None:
    text = render_note("DETX", 'Order "the" items', "2026-10-05", ["- [ ] [#DETX] x", "  - y"])
    assert text.startswith(
        '---\ntag: DETX\ntitle: "Order \\"the\\" items"\ncreated: 2026-10-05\nupdated: 2026-10-05\n---\n'
    )
    assert "Restored verbatim from the 2026-10-05 pre-restructure snapshot." in text
    assert text.endswith("- [ ] [#DETX] x\n  - y\n")


def test_backfill_dry_run_reports_and_writes_nothing(tmp_path: Path) -> None:
    vault, snap, daily = _vault(tmp_path)
    report = backfill_context(data_dir=vault, snapshot=snap, daily=daily, write=False)
    assert sorted(report.to_write) == ["DETX", "LBL", "NESTX", "NEWTG", "PLN2"]
    assert report.missing == ["PLN"]
    assert not (vault / "action-items" / "context").exists()


def test_backfill_write_creates_notes(tmp_path: Path) -> None:
    vault, snap, daily = _vault(tmp_path)
    backfill_context(data_dir=vault, snapshot=snap, daily=daily, write=True)
    note = (vault / context_note_rel("DETX")).read_text(encoding="utf-8")
    assert 'title: "Order the roadmap items before the review"' in note
    assert "  - 🗓️ Due Tuesday and it has never left Todo." in note
    assert (vault / context_note_rel("PLN2")).exists()  # backlog item


def test_retag_marker_finds_old_block(tmp_path: Path) -> None:
    vault, snap, daily = _vault(tmp_path)
    backfill_context(data_dir=vault, snapshot=snap, daily=daily, write=True)
    note = (vault / context_note_rel("NEWTG")).read_text(encoding="utf-8")
    assert "tag: NEWTG" in note
    assert "context kept under the old tag" in note


def test_never_overwrites_existing_note(tmp_path: Path) -> None:
    vault, snap, daily = _vault(tmp_path)
    existing = vault / context_note_rel("DETX")
    existing.parent.mkdir(parents=True)
    existing.write_text("written by a session\n", encoding="utf-8")
    report = backfill_context(data_dir=vault, snapshot=snap, daily=daily, write=True)
    assert report.existing == ["DETX"]
    assert existing.read_text(encoding="utf-8") == "written by a session\n"


def test_second_run_writes_nothing(tmp_path: Path) -> None:
    vault, snap, daily = _vault(tmp_path)
    backfill_context(data_dir=vault, snapshot=snap, daily=daily, write=True)
    again = backfill_context(data_dir=vault, snapshot=snap, daily=daily, write=True)
    assert again.to_write == []
    assert sorted(again.existing) == ["DETX", "LBL", "NESTX", "NEWTG", "PLN2"]


def test_over_budget_written_in_full_and_reported(tmp_path: Path) -> None:
    vault, snap, daily = _vault(tmp_path, config="kb_budgets:\n  'action-items/context/**': 200\n")
    report = backfill_context(data_dir=vault, snapshot=snap, daily=daily, write=True)
    tags = {t for t, _ in report.over_budget}
    assert "DETX" in tags
    assert "🔑 The other three" in (vault / context_note_rel("DETX")).read_text(encoding="utf-8")


def test_unbolded_title_and_undated_snapshot(tmp_path: Path) -> None:
    vault = tmp_path / "vault"
    ai = vault / "action-items"
    ai.mkdir(parents=True)
    snap = ai / "snapshot.md"
    snap.write_text("- [ ] [#PLN] plain line with no bold\n  - ctx\n", encoding="utf-8")
    daily = ai / "action-items-2026-10-06.md"
    daily.write_text("- [ ] [#PLN] plain line with no bold\n", encoding="utf-8")
    backfill_context(data_dir=vault, snapshot=snap, daily=daily, write=True)
    note = (vault / context_note_rel("PLN")).read_text(encoding="utf-8")
    assert 'title: "plain line with no bold"' in note
    assert "created: \n" in note


def test_untagged_lines_and_repeated_tags_are_skipped(tmp_path: Path) -> None:
    vault, snap, daily = _vault(tmp_path, backlog="- [ ] [#DETX] **Same tag again in the backlog**\n")
    daily.write_text(DAILY + "- [ ] **Untagged open line**\n", encoding="utf-8")
    report = backfill_context(data_dir=vault, snapshot=snap, daily=daily, write=False)
    assert report.to_write.count("DETX") == 1
    assert sorted(report.to_write) == ["DETX", "LBL", "NESTX", "NEWTG"]


def test_missing_backlog_is_fine(tmp_path: Path) -> None:
    vault, snap, daily = _vault(tmp_path, backlog=None)
    report = backfill_context(data_dir=vault, snapshot=snap, daily=daily, write=False)
    assert "PLN2" not in report.to_write


def test_cli_dry_run_then_write(tmp_path: Path) -> None:
    vault, snap, daily = _vault(tmp_path, config="kb_budgets:\n  'action-items/context/**': 200\n")
    dry = runner.invoke(app, ["backfill-context", "--from", str(snap), "--daily", str(daily)])
    assert dry.exit_code == 0, dry.output
    assert "would write 5 notes" in dry.stdout
    assert "no snapshot entry: PLN" in dry.stdout
    assert "'action-items/context/DETX.md': null" in dry.stdout
    assert not (vault / "action-items" / "context").exists()
    wrote = runner.invoke(app, ["backfill-context", "--from", str(snap), "--daily", str(daily), "--write"])
    assert wrote.exit_code == 0, wrote.output
    assert "wrote 5 notes" in wrote.stdout
    assert (vault / context_note_rel("LBL")).exists()


def test_cli_missing_snapshot_exits_nonzero(tmp_path: Path) -> None:
    vault, _, daily = _vault(tmp_path)
    result = runner.invoke(app, ["backfill-context", "--from", str(vault / "nope.md"), "--daily", str(daily)])
    assert result.exit_code == 2


def test_cli_missing_daily_exits_nonzero(tmp_path: Path) -> None:
    _, snap, daily = _vault(tmp_path)
    result = runner.invoke(app, ["backfill-context", "--from", str(snap), "--daily", str(daily.with_name("typo.md"))])
    assert result.exit_code == 2


def _collision_vault(tmp_path: Path, daily_line: str) -> tuple[Path, Path, Path]:
    vault = tmp_path / "vault"
    ai = vault / "action-items"
    (ai / "archive").mkdir(parents=True)
    snap = ai / "archive" / "action-items-2026-10-05-pre-restructure.md"
    snap.write_text(SNAPSHOT, encoding="utf-8")
    daily = ai / "action-items-2026-10-06.md"
    daily.write_text(f"# Action Items\n\n{daily_line}\n", encoding="utf-8")
    return vault, snap, daily


def test_retag_after_collision_takes_the_title_matched_occurrence(tmp_path: Path) -> None:
    # The second DETX row was re-tagged NEWTG to fix the collision: it must get
    # its own block, not the first DETX row's.
    vault, snap, daily = _collision_vault(
        tmp_path, "- [ ] [#NEWTG] **A second row that reused the tag** _(re-tagged from `[#DETX]`)_"
    )
    report = backfill_context(data_dir=vault, snapshot=snap, daily=daily, write=True)
    assert report.to_write == ["NEWTG"]
    note = (vault / context_note_rel("NEWTG")).read_text(encoding="utf-8")
    assert "  - must not win" in note
    assert "Due Tuesday" not in note


def test_retag_from_a_reused_tag_with_no_title_match_is_ambiguous(tmp_path: Path) -> None:
    vault, snap, daily = _collision_vault(tmp_path, "- [ ] [#NEWTG] **Reworded item** _(re-tagged from `[#DETX]`)_")
    report = backfill_context(data_dir=vault, snapshot=snap, daily=daily, write=True)
    assert report.to_write == []
    assert report.ambiguous == ["NEWTG"]
    assert not (vault / context_note_rel("NEWTG")).exists()


def test_own_tag_prefers_the_title_match_then_the_first_occurrence(tmp_path: Path) -> None:
    vault, snap, daily = _collision_vault(tmp_path / "a", "- [ ] [#DETX] **A second row that reused the tag**")
    backfill_context(data_dir=vault, snapshot=snap, daily=daily, write=True)
    assert "  - must not win" in (vault / context_note_rel("DETX")).read_text(encoding="utf-8")
    vault, snap, daily = _collision_vault(tmp_path / "b", "- [ ] [#DETX] **Reworded since**")
    backfill_context(data_dir=vault, snapshot=snap, daily=daily, write=True)
    assert "Due Tuesday" in (vault / context_note_rel("DETX")).read_text(encoding="utf-8")


def test_long_lines_are_reported(tmp_path: Path) -> None:
    vault, snap, daily = _vault(tmp_path, config="kb_lint:\n  max_line_chars: 100\n")
    long_line = "  - " + "x" * 120
    # An untagged task row in the snapshot opens no block of its own.
    snap.write_text(
        snap.read_text(encoding="utf-8").replace("  - backlog context", long_line) + "- [ ] untagged row\n",
        encoding="utf-8",
    )
    report = backfill_context(data_dir=vault, snapshot=snap, daily=daily, write=False)
    assert report.long_lines == [("PLN2", len(long_line))]


def test_cli_prints_long_line_and_ambiguous_hints(tmp_path: Path) -> None:
    _, snap, daily = _vault(tmp_path, config="kb_lint:\n  max_line_chars: 50\n")
    with daily.open("a", encoding="utf-8") as f:
        f.write("- [ ] [#SAM1] **Reworded** _(re-tagged from `[#DETX]`)_\n")
    result = runner.invoke(app, ["backfill-context", "--from", str(snap), "--daily", str(daily)])
    assert result.exit_code == 0, result.output
    assert "a line over the kb-lint limit" in result.stdout
    assert "SCOUT_LINT_OVERRIDE" in result.stdout
    assert "ambiguous (several snapshot rows, none with this title): SAM1" in result.stdout


SPACE_CONFIG = """spaces:
  - key: svj
    default: true
  - key: work
  - key: personal
    visibility: private
"""


def _space_backfill(
    tmp_path: Path, *, config: str | None = None, existing: str | None = None, heading: str = "## 🟡 To Do"
) -> str:
    vault, snap, daily = _vault(tmp_path, config=config, backlog=None)
    daily.write_text(heading + "\n- [ ] [#XI7391] **Reply to Priya**\n", encoding="utf-8")
    snap.write_text("- [ ] [#XI7391] **Reply to Priya**\n  - context\n", encoding="utf-8")
    note = vault / context_note_rel("XI7391")
    if existing is not None:
        note.parent.mkdir(parents=True)
        note.write_text(existing, encoding="utf-8")
    backfill_context(data_dir=vault, snapshot=snap, daily=daily, write=True)
    return note.read_text(encoding="utf-8")


def test_new_context_note_writes_known_space(tmp_path: Path) -> None:
    assert "\nspace: svj\n" in _space_backfill(tmp_path, config=SPACE_CONFIG)


@pytest.mark.parametrize(("prefix", "newline"), [("\ufeff", "\n"), ("", "\r\n"), ("\ufeff", "\r\n")])
def test_source_space_survives_bom_and_line_endings(tmp_path: Path, prefix: str, newline: str) -> None:
    vault, _, _ = _vault(tmp_path, config=SPACE_CONFIG)
    source = prefix + newline.join(["---", "space: work", "---", "## 🐾 Personal", "- [ ] [#IOTA] Reply"])
    assert creation_spaces(vault, [source]) == {"IOTA": "work"}


@pytest.mark.parametrize(
    ("heading", "expected"),
    [
        ("To Do", "svj"),
        ("Watching", "svj"),
        ("🟢 Watching", "svj"),
        ("Review work", "svj"),
        ("📁 Work", "work"),
        ("* work", "work"),
        ("Work", "work"),
    ],
)
def test_only_space_headings_name_a_space(tmp_path: Path, heading: str, expected: str) -> None:
    config = SPACE_CONFIG + "  - key: do\n  - key: watching\n"
    assert f"\nspace: {expected}\n" in _space_backfill(tmp_path, config=config, heading=f"## {heading}")


def test_new_context_note_omits_unknown_space(tmp_path: Path) -> None:
    assert "\nspace:" not in _space_backfill(tmp_path)


def test_existing_context_note_space_is_preserved(tmp_path: Path) -> None:
    original = "---\nspace: personal\n---\nOriginal\n"
    assert _space_backfill(tmp_path, config=SPACE_CONFIG, existing=original) == original


def test_existing_context_note_missing_space_is_not_patched(tmp_path: Path) -> None:
    original = "---\ntag: XI7391\n---\nOriginal\n"
    assert _space_backfill(tmp_path, config=SPACE_CONFIG, existing=original) == original


def test_personal_uses_the_source_section_not_lane(tmp_path: Path) -> None:
    assert "\nspace: personal\n" in _space_backfill(tmp_path, config=SPACE_CONFIG, heading="## 🐾 Personal")


def test_explicit_registered_source_space_wins(tmp_path: Path) -> None:
    assert "\nspace: work\n" in _space_backfill(
        tmp_path, config=SPACE_CONFIG, heading="---\nspace: work\n---\n## 🐾 Personal"
    )


def test_invalid_registry_does_not_guess_a_space(tmp_path: Path) -> None:
    assert "\nspace:" not in _space_backfill(tmp_path, config="spaces: invalid\n")


def test_lane_prose_does_not_establish_personal_space(tmp_path: Path) -> None:
    vault, snap, daily = _vault(tmp_path, config=SPACE_CONFIG, backlog=None)
    daily.write_text("## 🟡 To Do\n- [ ] [#XI7391] **Reply to Priya**\n  - Lane: Personal\n", encoding="utf-8")
    snap.write_text("- [ ] [#XI7391] **Reply to Priya**\n  - context\n", encoding="utf-8")
    backfill_context(data_dir=vault, snapshot=snap, daily=daily, write=True)
    assert "\nspace: svj\n" in (vault / context_note_rel("XI7391")).read_text(encoding="utf-8")


def test_invalid_source_frontmatter_does_not_break_creation(tmp_path: Path) -> None:
    assert "\nspace: svj\n" in _space_backfill(tmp_path, config=SPACE_CONFIG, heading="---\nspace: [\n---\n## 🟡 To Do")
