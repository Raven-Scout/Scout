"""Runs record the changes map's signals and act on the owner's decisions (spec 2026-11-17 §6.1, §6.2, §6.4, §7, §8).

The engine computes verdicts and lists what is due; only the phase text makes a scheduled run record a DM send, a
reply, a recurrence or an away day, commit its self-edits with the trailers the scanner reads, and carry out the
rollbacks and governance decisions the owner made. These pin that text, and that every command it names exists.
"""

from __future__ import annotations

import re
from pathlib import Path

import pytest
from typer.testing import CliRunner

from scout.changes.models import RUN_KINDS, SURFACES
from scout.cli import app as scoutctl
from scout.scripts.bootstrap import BootstrapConfig, _assemble
from scout.scripts.phase_assembly import parse_phase_file

PLUGIN = Path(__file__).resolve().parents[3]
PHASES = PLUGIN / "phases"
FEEDBACK = PHASES / "modes" / "feedback-processing.md"
DECISIONS = PHASES / "modes" / "follow-change-decisions.md"
STEP_1E = "## Step 1e: Test changes and act on your decisions"
PRIVACY = PHASES / "core" / "privacy.md"
CALENDAR = PHASES / "connectors" / "calendar.md"
SLACK = PHASES / "connectors" / "slack.md"
STATUS = PLUGIN / "commands" / "scout-status.md"
GIT_TRAILERS = PHASES / "core" / "git-trailers.md"


def _text(path: Path) -> str:
    return path.read_text(encoding="utf-8")


def _step(body: str, heading: str) -> str:
    """From ``heading`` to the next ``### `` (or ``## ``) heading."""
    start = body.index(heading)
    nxt = re.search(r"\n#{2,3} ", body[start + len(heading) :])
    return body[start : start + len(heading) + nxt.start() if nxt else len(body)]


def _config(connectors: set[str]) -> BootstrapConfig:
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
        enabled_connectors=connectors,
        connector_inputs={},
        skip_jobs=True,
    )


# --- feedback processing ----------------------------------------------------------------------------------------------


def test_feedback_processing_rereads_seven_days_and_records_signals() -> None:
    step_1a = _step(_text(FEEDBACK), "### Step 1a")
    assert "trailing 7 days" in step_1a
    assert "top-level" in step_1a and "48 h" in step_1a  # a top-level owner message answers the newest bot message
    assert "scripts/scoutctl engagement record dm-reply" in step_1a
    assert "engagement record dm-reaction" in step_1a
    assert "--ref <bot ts>/<reply ts>" in step_1a
    assert "<bot ts>/r:<emoji" in step_1a
    assert "--surface slack-dm" in step_1a and "--sentiment" in step_1a and "--ts" in step_1a
    assert "--change" in step_1a
    assert "already recorded" in step_1a
    step_1c = _step(_text(FEEDBACK), "### Step 1c")
    assert "scoutctl engagement record recurrence --surface mistake-audit --ref pattern-<N>@" in step_1c


def test_step_1d_routes_governance_to_a_pending_file() -> None:
    step_1d = _step(_text(FEEDBACK), "### Step 1d")
    assert "governance-pending/<slug>.md" in step_1d
    for field in ("summary", "why", "targets"):
        assert f"`{field}`" in step_1d, field
    assert "```diff" in step_1d or "`diff` block" in step_1d
    assert "never applied by the run that wrote it" in step_1d
    assert "Harness fallback" in step_1d
    # I3: a decision is bound to the file the owner saw, and the wrap says how to make it without an app tab.
    assert "Never edit a pending file once committed" in step_1d and "new slug" in step_1d
    assert "scoutctl changes approve gov-<slug> --diff-hash <its diff_hash>" in step_1d
    assert "approve or reject it in the Changes tab" in step_1d
    # The fallback is the same pending file with `governance: false`, approved in the Changes tab (spec §11).
    fallback = step_1d[step_1d.index("**Harness fallback.**") :]
    assert "`governance: false`" in fallback and "governance-pending/<slug>.md" in fallback
    assert "proposal" not in fallback


def test_step_1d_writes_no_new_proposals() -> None:
    """Spec §11: a large, structural or uncertain change goes in directly, tested and undoable. Proposals already in
    dreaming-proposals.md are still applied, by the one "Earlier proposals" line; none is written."""
    step_1d = _step(_text(FEEDBACK), "### Step 1d")
    assert "goes in directly too" in step_1d
    mentions = [line for line in step_1d.splitlines() if "dreaming-proposals.md" in line]
    assert len(mentions) == 1 and mentions[0].startswith("**Earlier proposals.**"), mentions
    earlier = mentions[0]
    # Every path main committed an apply with, so a per-file proposal and the archive move together.
    assert "`<the brain file> dreaming-proposals.md dreaming-proposals/ dreaming-proposals-archive.md`" in earlier
    assert "`Approved`" in earlier and "not `Rejected`" in earlier and "Applied — [today's date]" in earlier
    assert "Write no new proposals" in earlier
    assert "as an opt-out proposal" not in step_1d
    hits = [str(p.relative_to(PHASES)) for p in sorted(PHASES.rglob("*.md")) if "Pending (auto-apply after" in _text(p)]
    assert hits == []


def test_step_1e_is_its_own_dreaming_fragment_with_no_connector() -> None:
    (section,) = parse_phase_file(DECISIONS)
    assert section.requires is None
    assert section.mode == ["dreaming"]
    assert STEP_1E in section.body
    # It assembles right after feedback processing (files sort by name within phases/modes/).
    names = sorted(p.name for p in (PHASES / "modes").glob("*.md"))
    assert names.index(DECISIONS.name) == names.index(FEEDBACK.name) + 1
    # Feedback processing points at it by name and no longer carries the loop.
    feedback = _text(FEEDBACK)
    assert "Step 1e (Test changes and act on your decisions)" in feedback
    assert "**Step 1e: Test changes and act on your decisions**" in feedback
    assert "scoutctl changes due" not in feedback


def test_step_1e_acts_on_due() -> None:
    step_1e = _step(_text(DECISIONS), STEP_1E)
    assert "scripts/scoutctl changes due --json" in step_1e
    assert "scoutctl changes rollback <id>" in step_1e
    for trailer in ("Scout-Change-Reverts:", "Scout-Change-Why: owner-ask:undo-", "Scout-Change-Summary:"):
        assert trailer in step_1e, trailer
    assert "verdict:" in step_1e
    assert "scoutctl changes apply" in step_1e and "scoutctl changes discard" in step_1e
    # I2: the move into applied/ makes a governance change, never a trailer; a fallback item is deleted instead.
    assert "Scout-Change-Governance" not in step_1e
    assert "move into `applied/` is what marks the commit as a governance change" in step_1e
    assert "puts the change's lines back; the trailer just names it" in step_1e
    assert "blocked" in step_1e and "edited-since" in step_1e
    # I5: a blocked undo is reported once.
    assert "scripts/scoutctl changes announced --blocked <id>" in step_1e
    # m2: a suspect `undo` would refuse is worded, not offered.
    assert "`undo_blocked`" in step_1e and "only you can undo it, by hand" in step_1e
    # m10: one engagement-targeted change per run, on top of none under test.
    assert "at most one per run" in step_1e
    assert "Never edit a pending file once committed" in step_1e
    assert "Slack" not in step_1e.replace("with or without Slack", "")  # the wrap, whatever its channel
    assert "Undo in the Changes tab, or run `scoutctl changes undo <id>`" in step_1e
    assert "approve or reject it in the Changes tab" in step_1e
    # A harness-fallback item (`governance: false`) is deleted on apply: its commit is an ordinary, undoable change.
    assert "`governance: false`" in step_1e and "deleted instead of moved" in step_1e
    assert "scoutctl changes announced" in step_1e
    assert "engagement_tests_running" in step_1e
    assert "calibration_report_due" in step_1e and "docs/changes-calibration-report.md" in step_1e
    assert "governance-pending/" in step_1e
    assert "`verified` is false" in step_1e
    assert "Engine back-port" in step_1e and "dreaming-proposals.md" in step_1e


def test_runs_never_call_owner_only_commands() -> None:
    step_1e = _text(DECISIONS)
    for cmd in ("approve", "reject", "undo", "wrong", "auto-rollback", "calibrated"):
        assert f"`{cmd}`" in step_1e, cmd
    assert "Never run" in step_1e


def test_step_1f_lists_the_trailers() -> None:
    step_1f = _step(_text(FEEDBACK), "### Step 1f")
    for trailer in ("Scout-Change-Why:", "Scout-Change-Summary:", "Scout-Change-Reverts:"):
        assert trailer in step_1f, trailer
    assert "Scout-Change-Governance" not in step_1f  # I2: a run never claims governance on an ordinary commit
    assert "at most one change per run" in step_1f


_OWNER_ONLY = r"scripts/scoutctl changes (?:approve|reject|undo|wrong|auto-rollback|calibrated)\b"


def test_no_phase_tells_a_run_to_run_an_owner_only_command() -> None:
    """T8: a run executes `scripts/scoutctl ...`. Owner-only commands appear only in the owner-facing wrap line
    ("run `scoutctl changes undo <id>`", no `scripts/` prefix) and in the "Never run" list."""
    hits = [
        f"{p.relative_to(PHASES)}: {line.strip()[:80]}"
        for p in sorted(PHASES.rglob("*.md"))
        for line in _text(p).splitlines()
        if re.search(_OWNER_ONLY, line)
    ]
    assert hits == []
    assert re.search(_OWNER_ONLY, "run `scripts/scoutctl changes undo chg-0123456789ab`")
    assert not re.search(_OWNER_ONLY, "or run `scoutctl changes undo <id>`")


def test_owner_lines_point_at_the_changes_tab() -> None:
    hits = {str(p.relative_to(PHASES)) for p in sorted(PHASES.rglob("*.md")) if "Changes tab" in _text(p)}
    assert hits == {"core/action-items.md", "modes/feedback-processing.md", "modes/follow-change-decisions.md"}
    assert "waits in the Changes tab" in _text(PHASES / "core" / "action-items.md")
    assert "dreaming-proposals" not in _text(PHASES / "modes" / "wishlist.md")


def test_action_items_blocker_covers_governance_only() -> None:
    text = _text(PHASES / "core" / "action-items.md")
    assert "approved-but-unapplied proposal" not in text and "dreaming-proposals" not in text
    assert "governance-pending/" in text


@pytest.mark.parametrize("rel", ["modes/wishlist.md", "modes/kb-deep-work.md"])
def test_governance_routes_to_the_pending_folder(rel: str) -> None:
    assert "governance-pending/" in _text(PHASES / rel)


# --- signals recorded by every run ------------------------------------------------------------------------------------


def test_dm_sent_recorded_only_after_an_owner_dm_send() -> None:
    (section,) = [s for s in parse_phase_file(PRIVACY) if "engagement record dm-sent" in s.body]
    assert section.requires is None and section.mode == []  # every mode sends through this step
    body = section.body
    assert "scripts/scoutctl engagement record dm-sent --surface slack-dm --ref <ts>" in body
    assert "only then" in body
    at = body.index("engagement record dm-sent")
    for other in ("channel", "thread"):
        assert other in body[at - 400 : at + 400], other


def test_owner_away_is_recorded_by_the_inbound_calendar_scan() -> None:
    inbound = [s for s in parse_phase_file(CALENDAR) if s.slot == "inbound-scan"]
    assert len(inbound) == 1
    assert "briefing" in (inbound[0].mode or [])
    assert "scripts/scoutctl engagement record owner-away --surface calendar --ref <YYYY-MM-DD>" in inbound[0].body
    others = [s for s in parse_phase_file(CALENDAR) if s.slot != "inbound-scan"]
    assert not any("owner-away" in s.body for s in others)


def test_git_trailers_name_the_trailers_outside_respond() -> None:
    """The trailer rule is its own core section (it sorts right after git-setup), so respond runs, which never make
    a change on the map, don't carry it."""
    (section,) = parse_phase_file(GIT_TRAILERS)
    assert set(section.mode or []) == {"briefing", "consolidation", "dreaming", "research"}
    rule = section.body
    for needle in (
        "Scout-Change-Why:",
        "Scout-Change-Summary:",
        "Scout-Change-Targets:",
        "`pattern-<N>`",
        "`owner-ask:<Slack ts>`",
        "`wishlist:<slug>`",
        "`research:<slug>`",
        "SKILL.md",
        "DREAMING.md",
        "RESEARCH.md",
        "scripts/",
        "120",
        "engagement_tests_running",
    ):
        assert needle in rule, needle
    assert "Scout-Change-Governance" not in rule  # I2: only the apply step's move makes a governance change
    assert "at most one such change per run" in rule  # m10
    assert "**last paragraph**" in rule  # N3: trailers after more prose are ignored (scan.parse_trailers)
    assert re.search(r'git-safe-commit\.sh "[^"$`\\]*\n\nScout-Change-Why: ', rule)
    for kind in ("SKILL", "DREAMING", "RESEARCH"):
        brain = _assemble(_config(set()), kind, custom={})
        assert "Scout-Change-Why:" in brain and "Scout-Change-Summary:" in brain, kind
        assert "`engagement_tests_running` is 0" in brain, kind
        # Right after git-setup: its last section, session cost reporting, comes just before.
        assert brain.index("## Session Cost Reporting") < brain.index("## Commits That Change TestScout Itself"), kind
    respond = _assemble(_config(set()), "RESPOND", custom={})
    assert "Scout-Change-" not in respond and "## Step 0: Git Setup" in respond


# --- what reaches the brains ------------------------------------------------------------------------------------------


def test_dreaming_brain_carries_the_test_loop() -> None:
    for connectors in ({"slack"}, set()):  # the loop doesn't depend on Slack
        dreaming = _assemble(_config(connectors), "DREAMING", custom={})
        assert "scripts/scoutctl changes rollback <id>" in dreaming, connectors
        assert dreaming.count(STEP_1E) == 1, connectors
    with_slack = _assemble(_config({"slack"}), "DREAMING", custom={})
    assert with_slack.index("## Phase 1: Feedback Processing") < with_slack.index(STEP_1E)
    assert with_slack.index(STEP_1E) < with_slack.index("## Phase 2: KB Deep Work")
    skill = _assemble(_config({"calendar", "slack"}), "SKILL", custom={})
    assert "owner-away" in skill
    assert "dm-sent" in skill


# --- every command the phases name is real ----------------------------------------------------------------------------


def _all_phase_text() -> str:
    return "\n".join(_text(p) for p in sorted(PHASES.rglob("*.md")))


def test_every_changes_subcommand_named_exists() -> None:
    subs = set(re.findall(r"scoutctl changes ([a-z][a-z-]+)", _all_phase_text()))
    assert {"due", "rollback", "apply", "discard", "announced"} <= subs
    for sub in sorted(subs):
        result = CliRunner().invoke(scoutctl, ["changes", sub, "--help"])
        assert result.exit_code == 0, sub


def test_every_engagement_record_names_a_run_kind_and_a_known_surface() -> None:
    calls = re.findall(r"engagement record ([a-z|-]+)((?: --[a-z]+ [^\s`]+)*)", _all_phase_text())
    assert calls
    for kinds, flags in calls:
        for kind in kinds.split("|"):
            assert kind in RUN_KINDS, kind
        surface = re.search(r"--surface ([a-z-]+)", flags)
        if surface:
            assert surface.group(1) in SURFACES, surface.group(1)
    assert {"dm-sent", "dm-reply", "dm-reaction", "recurrence", "owner-away"} <= {
        k for kinds, _ in calls for k in kinds.split("|")
    }


# --- commit messages are plain double-quoted strings (I6, #747 review) ------------------------------------------------


def _double_quoted_commits(text: str) -> list[str]:
    """The message of every `git-safe-commit.sh "…"` call that spans lines (one with trailers)."""
    return [m for m in re.findall(r'git-safe-commit\.sh "([^"]*)"', text) if "\n" in m]


@pytest.mark.parametrize("path", [GIT_TRAILERS, DECISIONS])
def test_trailer_commits_use_plain_double_quotes_bash_reads_as_written(path: Path) -> None:
    """`$'…'` may not pass the runner's command check, so a trailer message is a plain double-quoted string with
    real newlines; bash must read it back exactly (an apostrophe included), and nothing in it may expand."""
    import shutil
    import subprocess

    text = _text(path)
    assert "$'" not in text
    assert 'never write `"`, `$`, a backtick or a backslash' in text
    messages = _double_quoted_commits(text)
    assert messages, "the trailer example is double-quoted across lines"
    bash = shutil.which("bash")
    if bash is None:  # pragma: no cover - every CI image has bash
        pytest.skip("no bash")
    for message in messages:
        assert not set(message) & set("$`\\"), message
        out = subprocess.run([bash, "-c", f'printf %s "{message}"'], capture_output=True, text=True, check=True).stdout
        assert out == message and "\n\n" in out and "Scout-Change-" in out, out
    if path == GIT_TRAILERS:
        assert any("'s " in m for m in messages), "the example message carries an apostrophe"


# --- the weekly digest ------------------------------------------------------------------------------------------------


def test_the_slack_wrap_sends_the_weekly_digest_once() -> None:
    (section,) = [s for s in parse_phase_file(SLACK) if "changes digest" in s.body]
    # A wrap section: `notify.wrap_channels` and a vault without Slack leave it out with the wrap DM.
    assert (section.slot, section.requires, section.mode) == ("notification", "slack", ["consolidation", "briefing"])
    step = _step(section.body, "### Weekly Digest")
    send, sent = (
        "scripts/scoutctl changes digest --weekly --surface slack",
        "scripts/scoutctl changes digest --weekly --sent",
    )
    assert step.index(send) < step.index("outbound-draft step") < step.index(sent)
    assert "word for word" in step and "act on none of them" in step
    assert "It prints nothing" in step and "don't mention it" in step
    assert "and only then" in step and "don't run `--sent`" in step


def test_only_a_briefing_or_consolidation_brain_carries_the_weekly_digest() -> None:
    needle = "changes digest --weekly"
    assert needle in _assemble(_config({"slack"}), "SKILL", custom={})
    assert needle not in _assemble(_config({"telegram"}), "SKILL", custom={})
    assert needle not in _assemble(_config({"slack"}), "DREAMING", custom={})


def test_scout_status_shows_the_digest_in_place_of_the_wishlist() -> None:
    text = _text(STATUS)
    assert '"$SCOUTCTL" changes digest --weeks 8 || echo "DIGEST_UNAVAILABLE"' in text
    assert "### What Scout Is Working On" in text and "exactly as printed" in text
    assert "### Wishlist" not in text and "### 3d. Wishlist" not in text
    # What waits is still named, with how to answer it: the digest only counts it.
    assert "Waiting for your OK:" in text and "`scoutctl changes approve|reject|undo <id>`" in text


@pytest.mark.parametrize("args", [["--weekly", "--surface", "slack"], ["--weekly", "--sent"], ["--weeks", "8"]])
def test_the_digest_commands_the_text_names_exist(args: list[str], tmp_path: Path) -> None:
    vault = tmp_path / "vault"
    vault.mkdir()
    result = CliRunner().invoke(
        scoutctl, ["changes", "digest", *args], env={"SCOUT_DATA_DIR": str(vault), "HOME": str(tmp_path)}
    )
    assert result.exit_code == 0, result.output
