"""The action-items phase reads the #931 part 2 digests instead of doing the reading, counting and date
arithmetic itself, and keeps every judgment rule. Checked on the phase file and on the assembled brain."""

from __future__ import annotations

import datetime as dt
import sys
from pathlib import Path

import pytest

from scout.action_items.day_counts import day_counts
from scout.scripts.pre_session_data import SessionContext

PHASE = Path(__file__).resolve().parents[3] / "phases" / "core" / "action-items.md"
sys.path.insert(0, str(Path(__file__).resolve().parent))
from test_brain_size_budget import _assemble, _config  # noqa: E402


@pytest.fixture(scope="module")
def skill() -> str:
    return _assemble(_config(), "SKILL", custom={})


def test_every_digest_the_phase_names_is_a_session_context_field() -> None:
    fields = SessionContext.__dataclass_fields__
    text = PHASE.read_text(encoding="utf-8")
    for name in ("open_audit_patterns", "surface_triggers", "day_counts", "unaccepted_research"):
        assert name in fields
        assert f"`{name}`" in text, name


def test_the_digest_keys_the_phase_names_are_written(tmp_path: Path) -> None:
    (tmp_path / "action-items").mkdir()
    (tmp_path / "action-items" / "action-items-2026-12-13.md").write_text("- [ ] [#AAA1] **x** — y\n")
    text = PHASE.read_text(encoding="utf-8")
    for key in ("blocks_to_log", "scheduled_today", "open_todos"):
        assert f"`{key}`" in text and key in day_counts(tmp_path, dt.date(2026, 12, 13))
    for key in ("`live`", "`muted`", "`judge`", "`unevaluated`", "`surface`", "`label`", "`past_due`"):
        assert key in text, key
    for key in ("`title`", "`fix`", "`since`", "`days_open`", "`truncated`"):
        assert key in text, key


def test_the_assembled_brain_reads_the_digests_not_the_whole_audit(skill: str) -> None:
    critical = skill[skill.index("## Step 0.5: Critical Blocks Check") :]
    critical = critical[: critical.index("\n## ", 1)]
    assert "`open_audit_patterns`" in critical
    # The audit itself is read only as the fallback, never as the first step.
    assert critical.index("`open_audit_patterns`") < critical.index("kb read knowledge-base/scout-mistake-audit.md")
    assert "only when" in critical


def test_step_0_is_the_engines_move_now(skill: str) -> None:
    step0 = skill[skill.index("## Step 0: Archive Old Action Items") :]
    step0 = step0[: step0.index("\n## ", 1)]
    assert "scoutctl action-items materialize" in step0
    assert "mkdir -p" not in step0 and "Move files older than 7 days" not in step0
    assert "name both paths" in step0  # the run still commits the move


def test_the_judgment_rules_stay(skill: str) -> None:
    for rule in (
        "carries a Test User-facing blocker",
        "If still unresolved and >24h old, surface it today.",
        "If stuck 48h+, call it out explicitly",
        "do not render it, do not flag it stale, do not mention it in the wrap notification",
        "*Past-Due Tasks Step Down* applies",
        "**explicit transition framing drawn from the entity**",
        '**Forbid "nothing hard-due / quiet day" framing while any task\'s trigger window is live.**',
        "this run's own* connector scan or computed watch value shows",
        "Skip it in weekend briefings and when the user has already planned today.",
    ):
        assert rule in skill, rule


def test_judge_rows_cover_daily_tasks_and_date_distances(skill: str) -> None:
    """A ``surface_daily`` task's event trigger still forces 🔴, and a date distance the engine left in
    ``judge`` is the run's to compute: neither may be skipped as scan-only (review of #1066)."""
    for rule in (
        "a date distance included (compute it against today)",
        "with `surface_daily` it renders anyway and one firing forces 🔴",
        "or the date distance you compute says so",
    ):
        assert rule in skill, rule


def test_the_mechanical_instructions_are_gone(skill: str) -> None:
    for gone in (
        "read the mistake audit with",
        "query the parser for `type: task`",
        "compute the `always_visible_if` triggers",
        "check today's plan with",
    ):
        assert gone not in skill, gone
