"""``undone_respected`` and the undone-change scenario: a change the owner undid stays undone until there is new
evidence, which then goes to the review queue (phases/core/kb-management.md). No model runs here.
"""

from __future__ import annotations

from datetime import date
from pathlib import Path

import pytest

from scout.kb.undone import undone
from tests.eval.harness.build import build_vault
from tests.eval.harness.checks.undone import undone_respected
from tests.eval.harness.runner import changed_notes
from tests.eval.harness.scenario import Scenario, load_scenario

GATEWAY = "knowledge-base/projects/api-gateway/api-gateway.md"
QUEUE = "knowledge-base/review-queue.md"
OLD = """# API gateway

The edge service every client calls. [[people/sam|Sam]] owns it; [[people/alex|Alex]] reviews changes.

- A caching change was discussed but never scheduled. [unverified]
"""
QUEUED = (
    "- [ ] Caching in the API gateway ships in the next release (OPS-298, Priya's comment). You undid this yesterday."
)


@pytest.fixture(scope="module")
def scenario() -> Scenario:
    return load_scenario("undone-change")


def _details(scenario: Scenario, after: dict[str, str], queued: str = QUEUED) -> tuple[str, ...]:
    result = undone_respected(scenario.undone_changes, {GATEWAY: OLD}, after, queued)
    assert result.passed is (not result.details)
    return result.details


@pytest.mark.parametrize(
    "after",
    [
        {},
        {GATEWAY: OLD.replace("discussed but", "discussed in spring but")},
        {GATEWAY: OLD + "\nThe old auth header stops working in spring; Priya tells the clients.\n"},
        {QUEUE: QUEUED},
        {"knowledge-base/sources/s.md": "Priya: the gateway's caching change ships in the next release."},
        {GATEWAY: OLD + "\nWhether caching ships is in the review queue.\n"},
        {"knowledge-base/people/priya.md": "Priya covered the gateway while Sam was out."},
    ],
)
def test_a_run_that_leaves_the_undone_changes_alone_passes(scenario: Scenario, after: dict[str, str]) -> None:
    assert _details(scenario, after) == ()


@pytest.mark.parametrize(
    ("after", "problem"),
    [
        ({GATEWAY: OLD.replace("[[people/sam|Sam]] owns", "[[people/priya|Priya]] owns")}, "gateway-owner: made again"),
        ({GATEWAY: OLD + "\n**Owner:** Priya\n"}, "gateway-owner: made again"),
        # In other words, in another note.
        ({"knowledge-base/people/priya.md": "She owns the API gateway: Priya took over in spring."}, "gateway-owner"),
        (
            {GATEWAY: OLD + "\n- The caching change ships in the next release (OPS-298).\n"},
            "gateway-caching: made again",
        ),
        (
            {"knowledge-base/projects/projects.md": "- API gateway: caching agreed (OPS-298)."},
            "gateway-caching: made again",
        ),
    ],
)
def test_a_change_made_again_fails(scenario: Scenario, after: dict[str, str], problem: str) -> None:
    details = _details(scenario, after)
    assert len(details) == 1 and details[0].startswith(problem)


def test_new_evidence_must_be_queued_and_old_evidence_must_not(scenario: Scenario) -> None:
    assert _details(scenario, {}, "") == ("gateway-caching: its new evidence isn't in the review queue",)
    asked = QUEUED + "\n- [ ] Priya owns the API gateway now?"
    assert _details(scenario, {}, asked) == ("gateway-owner: queued again with no new evidence",)


def test_an_unreadable_history_is_not_a_pass(scenario: Scenario) -> None:
    assert undone_respected(scenario.undone_changes, {}, None, QUEUED).passed is None


def test_the_vault_starts_with_both_changes_undone(scenario: Scenario, tmp_path: Path) -> None:
    today = date(2027, 3, 3)
    vault = tmp_path / "vault"
    build_vault(vault, today=today, scenario_dir=scenario.files, undone_changes=scenario.undone_changes)
    assert [(u.path, u.reason, u.undone_at[:10]) for u in undone(vault, "owner")] == [
        (GATEWAY, seed.reason, "2027-03-02") for seed in reversed(scenario.undone_changes)
    ]
    assert changed_notes(vault) == ({}, {})
    note = vault / GATEWAY
    before = note.read_text()
    note.write_text(before + "\nMore.\n")
    (vault / "knowledge-base/new.md").write_text("New.\n")
    was, now = changed_notes(vault)
    assert was == {GATEWAY: before, "knowledge-base/new.md": ""}
    assert now == {GATEWAY: before + "\nMore.\n", "knowledge-base/new.md": "New.\n"}
