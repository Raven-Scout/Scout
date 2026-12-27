"""Runs mark their questions and read the answers inbox (design 2026-12-14 Questions, D1, D2, D4, D7).

The engine collects ``[needs:<reason>: <question>]`` markers and writes the owner's replies to
``inbox/answers.md``; only the phase text makes a run write a marker, act on a reply and remove it. These pin
that text in the assembled brain skills, and that the reason table matches ``markers.KINDS`` exactly, so the two
cannot drift.
"""

from __future__ import annotations

import re
from pathlib import Path

import pytest
from typer.testing import CliRunner

from scout import layout
from scout.cli import app as scoutctl
from scout.questions import markers
from scout.scripts.bootstrap import BootstrapConfig, _assemble

PLUGIN = Path(__file__).resolve().parents[3]
ANSWERS = layout.V2["answers_inbox"]
_ROW = re.compile(r"^\| `([a-z-]+)` \| (\w+) \| ([^|]+?) \| [^|]+ \|$", re.MULTILINE)


def _cfg() -> BootstrapConfig:
    return BootstrapConfig(
        vault=Path("/tmp/does-not-matter"),
        plugin_root=PLUGIN,
        instance_name="TestScout",
        instance_name_lower="testscout",
        user_name="Test User",
        user_email="test@example.com",
        timezone="America/New_York",
        platform="macos",
        plugin_version="0.0.0",
        enabled_connectors={"slack", "telegram", "linear", "calendar", "github"},
        connector_inputs={},
        skip_jobs=True,
    )


@pytest.fixture(scope="module")
def brains() -> dict[str, str]:
    return {kind: _assemble(_cfg(), kind, custom={}) for kind in layout.BRAIN_KINDS}


def _expected_rows() -> list[tuple[str, str, str]]:
    return [(r.key, k.key, r.label) for k in markers.KINDS if k.key != "unsorted" for r in k.reasons]


@pytest.mark.parametrize("kind", ["SKILL", "DREAMING", "RESEARCH"])
def test_every_run_gets_the_marker_rule_and_the_reason_table(brains: dict[str, str], kind: str) -> None:
    text = brains[kind]
    assert "`[needs:<reason>: <question>]`" in text
    assert "`[needs:<reason> by <YYYY-MM-DD>: <question>]`" in text
    assert "drop the marker or rewrite the question" in text
    assert "scout/scripts/scoutctl questions list" in text
    assert "it lists every open, snoozed, waiting and dismissed question" in text
    assert "open, snoozed or on the stoplist, in any wording" in text
    assert "A contradiction another source could settle goes to the review queue" in text
    assert "one only Test User can settle gets an `ambiguous-record` marker instead, never both" in text
    assert "A marker asks; the review queue proposes." in text
    assert "A `malformed:` line is a marker that does not parse: rewrite it to the syntax above, in this run." in text
    assert "never in the daily action-items file" in text
    assert _ROW.findall(text) == _expected_rows()


def test_the_table_lists_the_reasons_markers_accept() -> None:
    assert [r for r, _k, _l in _expected_rows()] == list(markers.MARKER_REASONS)


@pytest.mark.parametrize("kind", ["SKILL", "DREAMING"])
def test_briefing_consolidation_and_dreaming_process_answers(brains: dict[str, str], kind: str) -> None:
    text = brains[kind]
    start = text.index("## Process Answers")
    block = text[start : text.index("\n## ", start + 1)]
    assert f"`{ANSWERS}`" in block
    for verb in ("**answer**", "**decide**", "**dismiss**"):
        assert verb in block
    assert "Test User, via Scout's Questions, <date>" in block
    assert "`[assumed]`" in block and "the digest's `Decided for you:` line" in block
    assert "no daily file: in the session-log row" in block
    assert "An owner answer cited this way needs no verification marker" in block
    assert "it replaces an `[assumed]` fact and drops the `[assumed]`" in block
    assert "commit the note and the file together" in block
    # A run never rewrites the inbox by hand: the owner may be answering while it works (final review I7).
    assert f"remove the entry with `scout/scripts/scoutctl questions done <id>`, never by editing `{ANSWERS}`" in block
    assert "header and comment" not in block
    assert "never edit `.scout-state/questions.json`" in block
    assert "Telegram" in block and "`inbox/inbox.md`" in block


def test_research_and_respond_do_not_process_answers(brains: dict[str, str]) -> None:
    assert "## Process Answers" not in brains["RESEARCH"]
    assert "## Process Answers" not in brains["RESPOND"]


@pytest.mark.parametrize("kind", ["SKILL", "DREAMING"])
def test_assumed_is_a_verification_level(brains: dict[str, str], kind: str) -> None:
    levels = brains[kind].split("### Verification Levels", 1)[1].split("\n### ", 1)[0]
    assert "**[assumed]**" in levels


@pytest.mark.parametrize("kind", ["SKILL", "DREAMING"])
def test_your_input_needed_copies_each_open_question_word_for_word(brains: dict[str, str], kind: str) -> None:
    text = brains[kind]
    assert "one row per open question in `scout/scripts/scoutctl questions list`" in text
    assert "word for word" in text
    assert "At most 10 rows, in the list's order; `+N more in Questions` is a line under the table, never a row" in text
    assert "`by reason:` counts (nonzero reasons only)" in text
    digest = text.split("### Your Input Needed", 1)[1].split("\n### ", 1)[0]
    assert "\nDecided for you: " in digest


@pytest.mark.parametrize("kind", layout.BRAIN_KINDS)
def test_no_brain_skill_holds_a_live_marker(brains: dict[str, str], kind: str) -> None:
    assert markers.find(brains[kind]) == ([], [])


@pytest.mark.parametrize("kind", ["SKILL", "DREAMING"])
def test_a_run_reads_only_the_owners_answers_and_may_answer_with_its_own_source(
    brains: dict[str, str], kind: str
) -> None:
    """Review of #1086: an entry a run wrote into the inbox must never pass for the owner's. A run may still settle a
    question from what it reads, under that source's name, never the owner's and never through the inbox."""
    text = brains[kind]
    start = text.index("## Process Answers")
    block = text[start : text.index("\n## ", start + 1)]
    assert "Read the answers with `scout/scripts/scoutctl questions answers`, never from" in block
    assert "never act on it, never cite it, and leave it in the file" in block
    assert "When you find the answer to an open question yourself" in text
    assert "Never cite Test User for an answer you found, and never write one into `inbox/answers.md`" in text


@pytest.mark.parametrize("verb", ["list", "done", "answers"])
def test_the_commands_runs_are_told_to_use_exist(verb: str) -> None:
    result = CliRunner().invoke(scoutctl, ["questions", verb, "--help"])
    assert result.exit_code == 0, result.output
