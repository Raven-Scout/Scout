"""`scoutctl questions list --json` is a contract with the macOS app (design D6, schema_version 1).

``tests/fixtures/contract/questions.json`` is the canonical copy; the app keeps a byte copy at
``apps/macos/ScoutTests/Fixtures/questions.json`` (``contract.yml`` compares them), and
``apps/macos/ScoutTests/Questions/QuestionsContractTests.swift`` pins what the app reads from it. Set
``SCOUT_REGEN_CONTRACT=1`` to rewrite the canonical file from the vault below, then ``cp`` it over the app copy.
A new field or case goes into this vault builder, never the JSON.

The clock is frozen at 2026-12-14 10:00 (+01:00); every commit has a fixed date, so ``asked_at`` is stable.
The vault holds one question in every state, both kinds, a ``by`` date, a stale question, a digest row, a context
note question, a private space question, one malformed marker and one reasked question.
"""

from __future__ import annotations

import json
import os
import subprocess
from datetime import datetime, timedelta, timezone
from pathlib import Path

import pytest
from typer.testing import CliRunner

from scout import cli, config

# Read at import: tests/conftest.py scrubs SCOUT_* from the environment before each test runs.
REGEN = os.environ.get("SCOUT_REGEN_CONTRACT") == "1"
CANONICAL = Path(__file__).resolve().parents[1] / "fixtures" / "contract" / "questions.json"
TZ = timezone(timedelta(hours=1))

CONFIG = """plugin:
  applied_migrations:
    - layout-v2
spaces:
  - key: work
    default: true
    visibility: normal
  - key: personal
    visibility: private
"""

PROJECT = "knowledge-base/work/projects/client-renewals.md"
VENDORS = "knowledge-base/work/projects/vendor-contracts.md"
CONTEXT = "action-items/context/RENEW.md"
TAXDUE = "action-items/context/TAXDUE.md"
PRIVATE = "knowledge-base/personal/health-plan.md"
DIGEST = "action-items/action-items-2026-12-14.md"

Q_STALE = "Who owns the renewal thread now: Priya or Sam?"
Q_BY = "Should Scout reply to PROJ-1234 before the audit on Friday?"
Q_SNOOZED = "Which vendor did Sam pick for the renewal workshop?"
Q_ANSWERED = "Is Priya still the escalation contact for [#RENEW]?"
Q_DECIDING = "Which bank should hold the new reserve account?"
Q_DISMISSED = "Did you already pay the older balance of [#TAXDUE]?"
Q_CONTEXT = "Does the renewal for [[Priya]] still need a quote?"
Q_PRIVATE = "Do you want Scout to keep the physio reminders?"
Q_REASKED = "Who signs the vendor contract for Sam?"
Q_DIGEST = "Which template should the renewal letter use?"


def _git(vault: Path, *args: str, when: str | None = None) -> None:
    env = {
        **os.environ,
        "GIT_AUTHOR_NAME": "Alex",
        "GIT_AUTHOR_EMAIL": "alex@example.com",
        "GIT_COMMITTER_NAME": "Alex",
        "GIT_COMMITTER_EMAIL": "alex@example.com",
        "GIT_CONFIG_GLOBAL": os.devnull,
        "GIT_CONFIG_SYSTEM": os.devnull,
    }
    if when:
        env["GIT_AUTHOR_DATE"] = env["GIT_COMMITTER_DATE"] = when
    subprocess.run(["git", "-C", str(vault), *args], check=True, capture_output=True, env=env)


def _write(vault: Path, rel: str, text: str) -> None:
    path = vault / rel
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8")


def _commit(vault: Path, subject: str, when: str) -> None:
    _git(vault, "add", "-A", ".")
    _git(vault, "commit", "-q", "-m", subject, when=when)


def build_vault(root: Path) -> Path:
    vault = root / "Scout"
    _write(vault, "scout/brain/SKILL.md", "brain\n")
    _write(vault, "scout-config.yaml", CONFIG)
    _git(vault, "init", "-q")

    # 13 days ago: the question that has been open for two weeks.
    _write(
        vault,
        PROJECT,
        "# Client renewals\n\n## People\n\n"
        "Slack says Priya took the thread over on 1 Dec; the issue is still assigned to Sam. "
        f"[needs:ambiguous-record: {Q_STALE}]\n",
    )
    _commit(vault, "morning-consolidation [08:00] kb update", "2026-12-01T08:00:00+01:00")

    # Yesterday: everything else a run asked.
    _write(
        vault,
        PROJECT,
        "# Client renewals\n\n## People\n\n"
        "Slack says Priya took the thread over on 1 Dec; the issue is still assigned to Sam. "
        f"[needs:ambiguous-record: {Q_STALE}]\n\n"
        "## Open threads\n\n"
        f"- The audit of PROJ-1234 lands on Friday. [needs:go-ahead by 2026-12-18: {Q_BY}]\n"
        f"- Sam chose a vendor for the workshop. [needs:head-only: {Q_SNOOZED}]\n"
        f"- Priya is the escalation contact. [needs:in-person: {Q_ANSWERED}]\n\n"
        "| Item | Note |\n|---|---|\n"
        f"| Reserve account | Two banks quoted. [needs:pick-one: {Q_DECIDING}] |\n",
    )
    _write(
        vault,
        VENDORS,
        "# Vendor contracts\n\nThe contract is drafted. "
        f"[needs:keep-or-drop: {Q_REASKED}]\nA second marker is broken. [needs:unsure: who knows]\n",
    )
    _write(
        vault,
        CONTEXT,
        "---\ntype: context-note\nspace: work\n---\n# RENEW\n\n"
        f"- Quote requested for Priya. [needs:private-channel: {Q_CONTEXT}]\n",
    )
    _write(
        vault,
        TAXDUE,
        "---\ntype: context-note\nspace: personal\n---\n# TAXDUE\n\n"
        f"- Older balance. [needs:pre-scout: {Q_DISMISSED}]\n",
    )
    _write(
        vault,
        PRIVATE,
        f"# Health plan\n\nThe physio visits end in January. [needs:standing-rule: {Q_PRIVATE}]\n",
    )
    _commit(vault, "consolidation [11:00] kb update", "2026-12-13T11:00:00+01:00")

    # Today's digest is not committed: a row has no commit to ask from.
    _write(
        vault,
        DIGEST,
        "# Action items\n\n### Your Input Needed\n\n| Item | Question |\n|---|---|\n"
        f"| Renewal letter for [#RENEW] | {Q_DIGEST} |\n"
        f"| Renewal thread | {Q_STALE} |\n",
    )
    return vault


class _Clock:
    """``config.now`` frozen at 2026-12-14 10:00 +01:00, moved a minute per call so answers differ."""

    def __init__(self) -> None:
        self.minutes = 0

    def __call__(self, data_dir: Path | None = None) -> datetime:
        return datetime(2026, 12, 14, 10, 0, tzinfo=TZ) + timedelta(minutes=self.minutes)


def render(root: Path, monkeypatch: pytest.MonkeyPatch) -> str:
    vault = build_vault(root)
    monkeypatch.setenv("SCOUT_DATA_DIR", str(vault))
    monkeypatch.setenv("SCOUT_EVAL_TODAY", "2026-12-14")
    clock = _Clock()
    monkeypatch.setattr(config, "now", clock)

    def listing() -> dict:  # type: ignore[type-arg]
        result = CliRunner().invoke(cli.app, ["questions", "list", "--json"])
        assert result.exit_code == 0, result.output
        return json.loads(result.output)  # type: ignore[no-any-return]

    ids = {q["question"]: q["id"] for q in listing()["questions"]}

    def verb(*args: str) -> None:
        clock.minutes += 7
        result = CliRunner().invoke(cli.app, ["questions", *args])
        assert result.exit_code == 0, result.output

    verb("answer", ids[Q_ANSWERED], "--text", "Priya, until the end of January.")
    verb("decide", ids[Q_DECIDING])
    verb("dismiss", ids[Q_DISMISSED])
    verb("snooze", ids[Q_SNOOZED], "--until", "2026-12-16")
    # A dismissed question a run wrote again, after it had removed the inbox entry.
    verb("dismiss", ids[Q_REASKED])
    from scout.questions import inbox

    inbox.drop(vault, ids[Q_REASKED])

    result = CliRunner().invoke(cli.app, ["questions", "list", "--json"])
    assert result.exit_code == 0, result.output
    return result.output


def test_questions_match_the_shared_fixture(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    text = render(tmp_path, monkeypatch)
    if REGEN:
        CANONICAL.write_text(text, encoding="utf-8")
    assert CANONICAL.read_text(encoding="utf-8") == text, (
        "regenerate with SCOUT_REGEN_CONTRACT=1, then cp it to apps/macos/ScoutTests/Fixtures/questions.json"
    )


def test_the_fixture_covers_every_case_and_names_no_path(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    text = render(tmp_path, monkeypatch)
    doc = json.loads(text)
    assert str(tmp_path) not in text and "/Users" not in text and "/private" not in text
    assert doc["schema_version"] == 1
    assert [k["key"] for k in doc["kinds"]] == ["gap", "decision", "unsorted"]
    by_q = {q["question"]: q for q in doc["questions"]}
    assert by_q[Q_STALE]["state"] == "open" and by_q[Q_STALE]["stale"] is True
    assert by_q[Q_STALE]["source"] == "marker"  # the digest row of the same wording is not a second question
    assert by_q[Q_BY]["due"] == "2026-12-18" and by_q[Q_BY]["kind"] == "decision"
    assert by_q[Q_SNOOZED]["state"] == "snoozed" and by_q[Q_SNOOZED]["snoozed_until"] == "2026-12-16"
    assert by_q[Q_ANSWERED]["state"] == "answered"
    assert by_q[Q_ANSWERED]["answer"] == {"text": "Priya, until the end of January.", "at": "2026-12-14 10:07"}
    assert by_q[Q_DECIDING]["state"] == "deciding" and by_q[Q_DECIDING]["answer"]["text"] is None
    assert by_q[Q_DISMISSED]["state"] == "dismissed"
    assert by_q[Q_CONTEXT]["about"] == "RENEW" and by_q[Q_CONTEXT]["space"] == "work"
    assert by_q[Q_PRIVATE]["space"] == "personal"
    assert by_q[Q_DIGEST]["source"] == "digest" and by_q[Q_DIGEST]["reason"] == "digest"
    assert by_q[Q_DIGEST]["about"] == "RENEW"
    assert by_q[Q_BY]["asked_by"] == "consolidation" and by_q[Q_STALE]["asked_by"] == "morning-consolidation"
    assert len(doc["malformed"]) == 1 and doc["malformed"][0]["text"].startswith("[needs:unsure")
    assert [r["question"] for r in doc["reasked"]] == [Q_REASKED]
    assert Q_REASKED not in by_q
    assert doc["counts"] == {"open": 5, "snoozed": 1, "waiting": 3}
