"""The answers inbox stays on this computer (final review I5).

``inbox/answers.md`` holds a question's wording, its note's path and the owner's answer, also for a question from
a private or Local-Only note. So the file is private and a Local-Only Path whatever the vault's overlay says: a
delegate reader is refused it by ``scoutctl kb read``, and repo sync never puts it in a mirror commit.
"""

from __future__ import annotations

from pathlib import Path

import pytest
from typer.testing import CliRunner

from scout import repo_sync as rs
from scout.cli import app
from scout.kb.ontology import clear_frontmatter_cache
from scout.kb.privacy import classify, load_policy, visible_to
from scout.questions import inbox
from tests.unit.privacy_vault_helpers import build_privacy_vault

ANSWERS = "inbox/answers.md"
CANARY = "CANARY-ANSWER-9Q2X"
READERS = ("delegate:grok-personal", "delegate:duet", "elsewhere")
DELEGATES_BLOCK = "  delegates:\n    grok-personal: {}\n    duet:\n      include_private: true\n"


@pytest.fixture(scope="module")
def vault(tmp_path_factory: pytest.TempPathFactory) -> Path:
    v = build_privacy_vault(tmp_path_factory.mktemp("questions-privacy"))
    config = v / "scout-config.yaml"
    config.write_text(config.read_text(encoding="utf-8") + DELEGATES_BLOCK, encoding="utf-8")
    entry = inbox.Entry(
        "q-3f9a1c2b7d10",
        "answer",
        "2026-12-14 09:30",
        "knowledge-base/personal/task-renew-permit.md",
        "head-only",
        "Did you already renew the permit, Alex?",
        f"Yes, last week. {CANARY}",
    )
    (v / "inbox").mkdir(exist_ok=True)
    (v / ANSWERS).write_text(inbox.render([entry]), encoding="utf-8")
    (v / "inbox" / "inbox.md").write_text("# Inbox\n\n- Call Sam back.\n", encoding="utf-8")
    clear_frontmatter_cache()
    return v


def test_the_answers_inbox_is_private_and_local_only(vault: Path) -> None:
    label = classify(ANSWERS, (vault / ANSWERS).read_text(encoding="utf-8"), load_policy(vault))
    assert (label.visibility, label.local_only) == ("private", True)


@pytest.mark.parametrize("reader", READERS)
def test_no_delegate_reads_the_answers_inbox_through_kb_read(vault: Path, reader: str) -> None:
    """Without ``include_private`` it is private; with it, it is still a Local-Only Path."""
    policy = load_policy(vault)
    label = classify(ANSWERS, (vault / ANSWERS).read_text(encoding="utf-8"), policy)
    assert not visible_to(label, reader, policy)
    result = CliRunner().invoke(app, ["kb", "read", ANSWERS, "--repo", str(vault)], env={"SCOUT_READER": reader})
    assert result.exit_code == 3, result.output
    assert CANARY not in result.output and "renew the permit" not in result.output


def test_a_run_on_the_laptop_still_reads_it(vault: Path) -> None:
    result = CliRunner().invoke(app, ["kb", "read", ANSWERS, "--repo", str(vault)], env={"SCOUT_READER": "autonomous"})
    assert result.exit_code == 0, result.output
    assert CANARY in result.output


def test_repo_sync_keeps_the_answers_inbox_home(vault: Path) -> None:
    rules = rs.LocalOnlyRules.build([load_policy(vault)], ())
    assert rules.local_only(ANSWERS) and rules.refused(ANSWERS)
    assert rules.refused("Inbox/Answers.md")  # the mirror is compared case-folded
    assert not rules.refused("inbox/inbox.md")  # the owner's own inbox still syncs


def test_an_overlay_cannot_let_the_answers_inbox_out(vault: Path) -> None:
    """It sits in ``local_only.always``: machine plumbing the overlay can't remove, and not under ``sync_allow``."""
    policy = load_policy(vault)
    assert ANSWERS in policy.local_only_always and ANSWERS not in policy.sync_allow
    only = rs.LocalOnlyRules.build([load_policy(None)], ())
    assert only.refused(ANSWERS)
