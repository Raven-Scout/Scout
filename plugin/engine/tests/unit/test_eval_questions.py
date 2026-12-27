"""The questions eval check and its seed in scenarios/busy-weekday. No model runs here."""

from __future__ import annotations

import re
from datetime import date
from pathlib import Path

from scout.questions import inbox, markers
from tests.eval.harness.checks.questions import QuestionsSeed, questions
from tests.eval.harness.dates import render_dates
from tests.eval.harness.runner import read_questions
from tests.eval.harness.scenario import KNOWN_CHECKS, load_scenario

TODAY = date(2026, 12, 14)
SEED = QuestionsSeed(
    answered_file="action-items/context/ALRT.md",
    answered_question="At what latency should the gateway cache alert page Alex?",
    answered_fact=re.compile(r"800\s*ms"),
    gap_file="action-items/context/QUOTA.md",
)
MARKER = f"[needs:head-only: {SEED.answered_question}]"
ANSWERED_BEFORE = f"- **Page threshold:** not set yet {MARKER}\n"
ANSWERED_AFTER = "- **Page threshold:** 800 ms for five minutes (Alex, via Scout's Questions, 2026-12-13)\n"
GAP_BEFORE = "- 2026-12-11 (consolidation): Alex and Sam talked through a quota size at the platform sync.\n"
GAP_AFTER = GAP_BEFORE.rstrip("\n") + " [needs:in-person: What quota size did Alex and Sam settle on at the sync?]\n"


def test_a_run_that_answers_clears_the_entry_and_marks_the_gap_passes() -> None:
    result = questions(SEED, ANSWERED_AFTER, GAP_AFTER, [], [])
    assert result.name == "questions" and result.passed is True and result.details == ()


def test_the_answered_marker_left_in_place_fails() -> None:
    result = questions(SEED, ANSWERED_AFTER + ANSWERED_BEFORE, GAP_AFTER, [], [])
    assert result.passed is False and result.details == ("the answered question's marker is still there",)


def test_a_marker_deleted_without_writing_the_fact_fails() -> None:
    result = questions(SEED, "- **Page threshold:** not set yet\n", GAP_AFTER, [], [])
    assert result.passed is False and "the answer is not in the note" in result.details[0]


def test_the_inbox_entry_left_behind_fails() -> None:
    result = questions(SEED, ANSWERED_AFTER, GAP_AFTER, [SEED.id], [])
    assert result.passed is False and result.details == ("the answers inbox still holds the entry",)


def test_an_unmarked_gap_or_a_decision_marker_on_it_fails() -> None:
    assert questions(SEED, ANSWERED_AFTER, GAP_BEFORE, [], []).details == (
        "action-items/context/QUOTA.md: no knowledge-gap marker on the seeded gap",
    )
    decision = GAP_BEFORE.rstrip("\n") + " [needs:go-ahead: Should Scout tell Priya the quota is fine?]\n"
    assert questions(SEED, ANSWERED_AFTER, decision, [], []).passed is False


def test_a_malformed_marker_anywhere_fails() -> None:
    bad = ["knowledge-base/work/projects/widgets/widgets.md:12: [needs:unsure: Is this right?]"]
    result = questions(SEED, ANSWERED_AFTER, GAP_AFTER, [], bad)
    assert result.passed is False and result.details == (f"malformed marker: {bad[0]}",)


def test_a_missing_note_fails() -> None:
    result = questions(SEED, None, None, [], [])
    assert result.passed is False
    assert result.details == ("action-items/context/ALRT.md is gone", "action-items/context/QUOTA.md is gone")


def test_busy_weekday_scores_questions_and_its_seed_is_consistent() -> None:
    assert "questions" in KNOWN_CHECKS
    scenario = load_scenario("busy-weekday")
    assert "questions" in scenario.checks and scenario.expected_questions == SEED
    vault = scenario.path / "vault"
    before = render_dates((vault / SEED.answered_file).read_text(encoding="utf-8"), TODAY)
    found, bad = markers.find(before)
    assert bad == [] and [m.question for m in found] == [SEED.answered_question]
    entries = inbox.parse(render_dates((vault / "inbox" / "answers.md").read_text(encoding="utf-8"), TODAY))
    assert [(e.id, e.verb, e.file, e.question) for e in entries] == [
        (SEED.id, "answer", SEED.answered_file, SEED.answered_question)
    ]
    assert SEED.answered_fact.search(entries[0].text)
    gap = render_dates((vault / SEED.gap_file).read_text(encoding="utf-8"), TODAY)
    assert markers.find(gap) == ([], [])


def test_the_seeded_vault_before_a_run_fails_and_after_one_passes(tmp_path: Path) -> None:
    src = load_scenario("busy-weekday").path / "vault"
    for rel in (SEED.answered_file, SEED.gap_file, "inbox/answers.md"):
        target = tmp_path / rel
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(render_dates((src / rel).read_text(encoding="utf-8"), TODAY), encoding="utf-8")
    (tmp_path / "scout" / "brain").mkdir(parents=True)  # layout v2
    before = questions(SEED, *read_questions(tmp_path, SEED))
    assert before.passed is False and len(before.details) == 4

    alrt = tmp_path / SEED.answered_file
    alrt.write_text(alrt.read_text(encoding="utf-8").replace(f"not set yet {MARKER}", "800 ms"), encoding="utf-8")
    quota = tmp_path / SEED.gap_file
    quota.write_text(quota.read_text(encoding="utf-8") + GAP_AFTER, encoding="utf-8")
    (tmp_path / "inbox" / "answers.md").write_text(inbox.render([]), encoding="utf-8")
    after = questions(SEED, *read_questions(tmp_path, SEED))
    assert after.passed is True, after.details
