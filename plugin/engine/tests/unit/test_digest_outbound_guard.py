"""Guard: the "What Scout is working on" digest never leaves the machine without ``scoutctl kb check-outbound``.

The Slack phase sends the digest as a weekly DM (changes-map spec §9.2). Its lines quote change summaries and
wishlist titles, which can carry private words. ``--surface slack`` leaves out what the check would stop, but only the
check sees the message as it goes out. These tests make sure no sender skips it:

- every instruction section (phases, commands, skills) that mentions the digest and a send also names
  ``check-outbound`` (or the privacy phase's outbound-draft step, which runs it);
- no engine module but the CLI and the digest itself reads the digest, so a sender added in Python has to come
  through here and say how it is checked (add it to ``ALLOWED_READERS`` only with that check in place).
"""

from __future__ import annotations

import re
from pathlib import Path

PLUGIN = Path(__file__).resolve().parents[3]
ENGINE = PLUGIN / "engine"
INSTRUCTIONS = ("phases", "commands", "skills", "templates")

_HEADING = re.compile(r"^#{1,6} ", re.MULTILINE)
_DIGEST = re.compile(r"changes digest|weekly digest|What Scout is working on", re.IGNORECASE)
_SEND = re.compile(
    r"slack_send_message|slack_schedule_message|telegram|\bsend\b|\bsends\b|\bDM\b|\bpost (?:it|the)\b",
    re.IGNORECASE,
)
_CHECKED = re.compile(r"check-outbound|outbound-draft step", re.IGNORECASE)

# Engine modules allowed to import scout.changes.digest: the CLI prints it for the owner, the digest builds it.
ALLOWED_READERS = {"scout/cli.py", "scout/changes/digest.py"}


def unchecked_digest_sends(text: str) -> list[str]:
    """The first line of each section (split at headings) that mentions the digest and a send but not the check."""
    starts = [m.start() for m in _HEADING.finditer(text)]
    bounds = zip([0, *starts], [*starts, len(text)], strict=True)
    out = []
    for lo, hi in bounds:
        section = text[lo:hi]
        if _DIGEST.search(section) and _SEND.search(section) and not _CHECKED.search(section):
            out.append(section.strip().splitlines()[0] if section.strip() else "")
    return out


def test_the_guard_flags_a_digest_send_without_the_check():
    bad = "## Weekly digest\n\nRun `scoutctl changes digest` and send it to the owner with slack_send_message.\n"
    assert unchecked_digest_sends(bad) == ["## Weekly digest"]
    good = bad + "Write it to the outbound draft and run `scripts/scoutctl kb check-outbound` first.\n"
    assert unchecked_digest_sends(good) == []
    # Reading the digest for the owner's own screen is no send.
    assert unchecked_digest_sends("## Status\n\nShow `scoutctl changes digest` output here.\n") == []


def test_every_instruction_that_sends_the_digest_runs_check_outbound():
    problems = []
    for folder in INSTRUCTIONS:
        for path in sorted((PLUGIN / folder).rglob("*")):
            if path.suffix not in (".md", ".tmpl") or not path.is_file():
                continue
            for first in unchecked_digest_sends(path.read_text(encoding="utf-8")):
                problems.append(f"{path.relative_to(PLUGIN)}: {first}")
    assert not problems, (
        "These sections send the changes digest without `scoutctl kb check-outbound` (its glosses quote mistake "
        "and wishlist titles): " + "; ".join(problems)
    )


def test_the_slack_phase_sends_the_weekly_digest():
    # So the test above has a real sender to judge.
    text = (PLUGIN / "phases" / "connectors" / "slack.md").read_text(encoding="utf-8")
    assert "scoutctl changes digest --weekly --surface slack" in text


def test_only_the_cli_reads_the_digest_in_the_engine():
    readers = set()
    for path in sorted((ENGINE / "scout").rglob("*.py")):
        text = path.read_text(encoding="utf-8")
        if re.search(r"scout\.changes\.digest|from scout\.changes import [^\n]*\bdigest\b", text):
            readers.add(path.relative_to(ENGINE).as_posix())
    assert readers <= ALLOWED_READERS, (
        f"New engine readers of the changes digest: {sorted(readers - ALLOWED_READERS)}. A digest that is sent "
        "anywhere must pass `scoutctl kb check-outbound` first (spec 2026-11-17 §12 step 4)."
    )
