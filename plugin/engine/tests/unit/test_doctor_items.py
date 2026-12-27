"""The doctor's lines as grouped items (scout.doctor_items, health messages redesign step 1)."""

from __future__ import annotations

import hashlib

import pytest

from scout import doctor_items
from scout import health_groups as hg
from scout.doctor_triage import TriageEntry
from scout.scripts.bootstrap_auto import doctor_dict
from scout.scripts.bootstrap_doctor import DoctorReport, Severity


def _entry(
    summary: str,
    *,
    kind: str = "install",
    wid: str = "warning.abc",
    reviewed_at: str | None = None,
    reviewable: bool = True,
    items: tuple[str, ...] = (),
) -> TriageEntry:
    return TriageEntry(wid, kind, "medium", None, summary, items, "0123456789abcdef", reviewed_at, reviewable)


# One line per template family, in the doctor's own words (paths and names made up).
CASES = [
    ("error", "vault directory missing: /tmp/v", "install.vault_missing", hg.BROKEN, hg.REPAIR_ENGINE),
    ("error", "schedule.yaml invalid: line 3", "install.schedule", hg.BROKEN, hg.INVESTIGATE),
    ("error", "scout-config.yaml: plugin.version_at_last_setup missing", "install.config", hg.BROKEN, hg.INVESTIGATE),
    ("error", "cat-1 file empty: CLAUDE.md", "install.core_file", hg.BROKEN, hg.REPAIR_ENGINE),
    ("error", "launchd: com.scout.tick not registered", "install.jobs", hg.BROKEN, hg.REPAIR_ENGINE),
    ("error", "cron: scout heartbeat not installed. Fix: x", "install.jobs", hg.BROKEN, hg.REPAIR_ENGINE),
    (
        "error",
        "run-scout.sh: CLAUDE_BIN=/x is not an executable claude CLI",
        "install.claude_bin",
        hg.BROKEN,
        hg.INVESTIGATE,
    ),
    (
        "error",
        "Codex (codex) isn't installed, or isn't on the PATH scheduled runs see",
        "install.runtime_missing",
        hg.BROKEN,
        hg.INVESTIGATE,
    ),
    (
        "warning",
        "brain file missing: RESPOND.md — runs that use it go without",
        "install.brain_missing",
        hg.FIX,
        hg.UPDATE_SCOUT,
    ),
    (
        "warning",
        "snapshot missing: .scout-state/last-assembled/BRIEFING.md",
        "install.snapshot",
        hg.FIX,
        hg.UPDATE_SCOUT,
    ),
    (
        "warning",
        "BRIEFING.md.proposed-merge pending — upgrades leave BRIEFING.md as is",
        "install.sidecar",
        hg.WAITING,
        hg.MERGE_WITH_CLAUDE,
    ),
    (
        "warning",
        "the Scout folder keeps no history: it isn't a git repository, most likely because git was missing",
        "install.vault_history",
        hg.FIX,
        "repair_engine",
    ),
    (
        "warning",
        "runner backup present: run-scout.sh.bak.1 (hand-edit detected on prior update)",
        "install.runner_backup",
        hg.FYI,
        None,
    ),
    (
        "warning",
        "vault edit to scripts/x.sh conflicts with a plugin update — your version is still running",
        "install.drift_conflict",
        hg.WAITING,
        hg.REVIEW_DRIFT,
    ),
    ("warning", "scripts/scout-tz.sh date +%Y printed x, not a year", "install.scout_tz", hg.FIX, hg.UPDATE_SCOUT),
    (
        "warning",
        "scout/scripts/scout-tz.sh date +%Y printed x, not a year",  # layout v2
        "install.scout_tz",
        hg.FIX,
        hg.UPDATE_SCOUT,
    ),
    (
        "warning",
        "2 leftover undo temp files from an interrupted undo: a, b.",
        "install.undo_leftovers",
        hg.FIX,
        hg.INVESTIGATE,
    ),
    (
        "warning",
        "engine pointer names a missing scoutctl (/x) — re-run",
        "install.engine_pointer",
        hg.FIX,
        hg.REPAIR_ENGINE,
    ),
    ("warning", "launchctl unavailable — skipped job registration check", "install.job_check_skipped", hg.FYI, None),
    (
        "warning",
        "connectors.custom.yaml: x: bad (skipped until fixed)",
        "config.connectors_custom",
        hg.FIX,
        hg.INVESTIGATE,
    ),
    (
        "warning",
        "slack is not enabled. Add the channel's connector to connectors.enabled or change "
        "notify.wrap_channels, then run x",
        "config.wrap_channels",
        hg.FIX,
        hg.INVESTIGATE,
    ),
    ("warning", "scout-config.yaml: vault_maintenance: bad value", "config.vault_maintenance", hg.FIX, hg.INVESTIGATE),
    (
        "warning",
        "scout-config.yaml: heartbeat.min_gap_minutes: -5 is out of range (0–1440), using the default 90",
        "config.heartbeat",
        hg.FIX,
        hg.INVESTIGATE,
    ),
    (
        "warning",
        "scout-config.yaml budget.per_runtime.codex: ignored x. Only the owner can loosen a run limit",
        "limits.ignored",
        hg.WAITING,
        hg.INVESTIGATE,
    ),
    (
        "warning",
        "action items: 2026-12-12.md is past its hard limit — x",
        "action_items.size",
        hg.FIX,
        hg.RUN_MAINTENANCE,
    ),
    (
        "warning",
        "action items: [#t1] open twice with different text",
        "action_items.duplicates",
        hg.WAITING,
        hg.INVESTIGATE,
    ),
    (
        "warning",
        "kb-lint: the kb_lint config can't be read (x), so no size check blocks",
        "kb_lint.unreadable",
        hg.FIX,
        hg.INVESTIGATE,
    ),
    (
        "warning",
        "kb-lint: x is missing from your kb_lint.report_exclude_globs, so",
        "kb_lint.exclude",
        hg.FIX,
        hg.INVESTIGATE,
    ),
    (
        "warning",
        "kb-lint: x has a 40 KB size budget (your kb_lint.budgets or kb_budgets)",
        "kb_lint.budget",
        hg.FIX,
        hg.INVESTIGATE,
    ),
    (
        "warning",
        "unverified owner-attributed comments in the Lab: x.",
        "lab.unverified_comments",
        hg.WAITING,
        hg.INVESTIGATE,
    ),
    ("warning", "the Lab migration's grouping has been pending for 3 days", "lab.migration", hg.FIX, hg.INVESTIGATE),
    (
        "warning",
        "git has stopped packing the vault's history: an interrupted git process",
        "vault.git_store",
        hg.FIX,
        hg.RUN_MAINTENANCE,
    ),
    (
        "warning",
        ".scout-logs holds more than 500 MB. Nothing trims this folder",
        "vault.git_store",
        hg.FIX,
        hg.RUN_MAINTENANCE,
    ),
    ("warning", "could not check vault drift: denied", "scan.failed", hg.FIX, hg.CHECK_AGAIN),
    ("warning", "privacy: could not check the vault's scripts and runners: x", "scan.failed", hg.FIX, hg.CHECK_AGAIN),
    (
        "warning",
        "privacy: 2 commits in the last 7 days were made while the privacy check could not run",
        "privacy.unchecked",
        hg.BROKEN,
        hg.INVESTIGATE,
    ),
    (
        "warning",
        "privacy: 3 blocked outbound checks in the last 7 days (.scout-logs/kb-reads.jsonl)",
        "privacy.blocked",
        hg.GUARDED,
        None,
    ),
    (
        "warning",
        "repo sync: the Local-Only list isn't cached, so the commit hook can't block",
        "privacy.repo_sync_cache",
        hg.FIX,
        hg.INVESTIGATE,
    ),
    (
        "warning",
        ".scout-logs/usage-tracker.jsonl has 2 rows dated in the future.",
        "limits.usage_future_rows",
        hg.FIX,
        hg.INVESTIGATE,
    ),
    (
        "warning",
        "gate probe failed (exit 1, claude 2.0): x. Scheduled runs are skipped until it passes.",
        "gates.probe",
        hg.BROKEN,
        hg.INVESTIGATE,
    ),
    (
        "warning",
        "Claude Code's shell snapshot (x) runs `rg` as its embedded grep",
        "gates.shell_snapshot",
        hg.FIX,
        hg.UPDATE_SCOUT,
    ),
    (
        "warning",
        "run sandbox: failed (x). Scheduled runs are skipped until `scoutctl sandbox status` says enforced.",
        "sandbox.status",
        hg.BROKEN,
        hg.OPEN_SETTINGS,
    ),
    (
        "warning",
        "run sandbox: conflict (x). Scheduled runs go ahead under Claude Code's sandbox only.",
        "sandbox.status",
        hg.FIX,
        hg.OPEN_SETTINGS,
    ),
    (
        "warning",
        "delegate inboxes: 2 copy files of what agents wrote were committed (from before V4b)",
        "delegate.tracked_copies",
        hg.FIX,
        hg.INVESTIGATE,
    ),
    ("warning", "delegate mirrors: state unreadable", "delegate.sync", hg.FIX, hg.INVESTIGATE),
    (
        "warning",
        "slot morning: 3 runs in 7 days were stopped at the run timeout (failure_class timeout).",
        "runs.timeout",
        hg.WAITING,
        hg.INVESTIGATE,
    ),
    (
        "warning",
        "codex's run template isn't as Scout writes it (x), so the runs are refused",
        "runtime.setup",
        hg.FIX,
        hg.INVESTIGATE,
    ),
    (
        "warning",
        "the long-lived Claude token scheduled runs use expires in 5 days; renew it: x",
        "auth.token_expiry",
        hg.FIX,
        hg.SIGN_IN,
    ),
    (
        "warning",
        "a long-lived Claude token is stored, but this vault's scripts/claude-with-retry.sh predates it",
        "auth.wrapper_predates_token",
        hg.FIX,
        hg.UPDATE_SCOUT,
    ),
    ("warning", "a scoutctl sign-in has been waiting 3 h (pid 1: x).", "process.stale_sign_in", hg.FIX, hg.INVESTIGATE),
    ("note", "run sandbox: enforced (this session runs inside it)", "status.sandbox", hg.FYI, None),
    ("note", "gate probe passed for claude 2.0 at x: Scout's privacy hooks load.", "status.gate_probe", hg.FYI, None),
    ("note", "run brokers: on on the last run (no reason given)", "status.brokers", hg.FYI, None),
    ("note", "Scheduled runs use your interactive Claude login.", "status.sign_in", hg.FYI, None),
    ("note", "delegate mirror kb: last synced 3 min ago", "status.delegate", hg.FYI, None),
    (
        "note",
        "4 plugin-owned files carry vault edits that upgrades keep: x",
        "install.vault_edits",
        hg.FYI,
        hg.REVIEW_DRIFT,
    ),
    (
        "note",
        "an upgrade replaced 2 files and parked the previous copies: x",
        "install.parked",
        hg.FYI,
        hg.REVIEW_DRIFT,
    ),
    (
        "note",
        "kb: 2 project pages wait for an interactive rebuild, too big for the nightly pass",
        "kb.interactive",
        hg.FYI,
        hg.INVESTIGATE,
    ),
    (
        "note",
        "kb search: no rg (ripgrep) binary on the PATH scheduled runs get",
        "kb.search_rg",
        hg.FIX,
        hg.INVESTIGATE,
    ),
    (
        "warning",
        "the MCP server on port 8765 runs engine 1.2.0 but the vault's is 1.3.0: install engine 1.3.0 in x",
        "mcp.engine_version",
        hg.FIX,
        hg.INVESTIGATE,
    ),
    (
        "note",
        "MCP server: can't read its status file x; restart the server to rewrite it",
        "mcp.engine_version",
        hg.FIX,
        hg.INVESTIGATE,
    ),
    ("note", "kb: the dreaming fact-check pass was skipped 3 times in the last 7 days", "kb.fact_check", hg.FYI, None),
    ("note", "run timeout off; awake run lengths vs the planned timeout: x", "runs.timeout_readiness", hg.FYI, None),
    ("note", "long-running scoutctl process: pid 1, running 3 h: x", "process.long_running", hg.FYI, None),
    ("note", "run health could not be evaluated: boom", "health.unavailable", hg.BROKEN, hg.INVESTIGATE),
    (
        "warning",
        "SKILL.md: 34% of it (12 of 35 bytes) was edited in place, not assembled from the plugin's phases or x",
        "brain.drift",
        hg.FIX,
        hg.INVESTIGATE,
    ),
    (
        "warning",
        "phases.local/SKILL/ has rules SKILL.md doesn't carry yet — run `scoutctl phases apply-local`",
        "brain.overlay_pending",
        hg.FIX,
        hg.INVESTIGATE,
    ),
    (
        "warning",
        "2 phases.local/ paths not committed (phases.local/SKILL/10-x.md, x) — assembly folds a rule in",
        "brain.overlay_uncommitted",
        hg.FIX,
        hg.INVESTIGATE,
    ),
    (
        "warning",
        "phases.local/SKILL/20-bad.md is not UTF-8 text — it is left out of SKILL.md",
        "brain.overlay_refused",
        hg.FIX,
        hg.INVESTIGATE,
    ),
    ("note", "brain drift (share of each brain file not from x): 3%", "status.brain_drift", hg.FYI, None),
    ("note", "could not measure brain drift: boom", "status.brain_drift", hg.FYI, None),
]


@pytest.mark.parametrize(("source", "text", "check", "group", "act"), CASES)
def test_each_template_family_gets_its_check_and_group(
    source: str, text: str, check: str, group: str, act: str | None
) -> None:
    got_check, got_group, got_action = doctor_items.classify_line(text, source)
    assert (got_check, got_group) == (check, group)
    assert (got_action or {}).get("kind") == act


@pytest.mark.parametrize(
    ("kind", "check", "group"),
    [
        ("privacy.script-raw-kb-read", "privacy.script-raw-kb-read", hg.WAITING),
        ("privacy.script-raw-kb-read.internal", "privacy.script-raw-kb-read.internal", hg.FYI),
        ("privacy.runner-no-reader", "privacy.runner_no_reader", hg.FIX),
    ],
)
def test_privacy_drift_goes_by_triage_kind(kind: str, check: str, group: str) -> None:
    assert doctor_items.classify_line("privacy: scripts/x.py reads the KB", "warning", kind)[:2] == (check, group)


def test_action_targets() -> None:
    assert doctor_items.classify_line("action items: x.md is past its hard limit — y", "warning")[2] == {
        "kind": hg.RUN_MAINTENANCE,
        "target": "action_items_fit",
    }
    sync = doctor_items.classify_line("delegate mirror agent-b: the last sync failed (x); see why", "warning")
    assert sync == ("delegate.sync", hg.FIX, {"kind": hg.SYNC_DELEGATE, "target": "agent-b"})
    # Sync now only syncs the mirror, which pulls nothing in: an inbox gets Investigate.
    inbox = doctor_items.classify_line("delegate inbox agent-b: the last pull failed (x); see why", "warning")
    assert inbox == ("delegate.inbox", hg.FIX, {"kind": hg.INVESTIGATE, "target": None})


def test_a_rule_only_matches_its_own_source() -> None:
    # "run sandbox: ..." as a note is a status line, as a warning a problem.
    assert doctor_items.classify_line("run sandbox: off; turn it back on with `scoutctl sandbox on`", "note")[0] == (
        "status.sandbox"
    )
    assert doctor_items.classify_line("vault directory missing: /x", "warning")[0] == doctor_items.OTHER


@pytest.mark.parametrize(
    ("source", "group", "act"),
    [("error", hg.BROKEN, hg.INVESTIGATE), ("warning", hg.FIX, hg.INVESTIGATE), ("note", hg.FYI, None)],
)
def test_unmatched_falls_back_by_source(source: str, group: str, act: str | None) -> None:
    check, got_group, got_action = doctor_items.classify_line("something nobody has seen before", source)
    assert (check, got_group) == (doctor_items.OTHER, group)
    assert (got_action or {}).get("kind") == act


def test_build_items_shapes_and_ids() -> None:
    err = "vault directory missing: /tmp/v"
    note = "kb: the dreaming fact-check pass was skipped 3 times"
    items = doctor_items.build_items([err, err], [note], [_entry("runner backup present: a.bak", wid="warning.x")])
    digest = hashlib.sha256(err.encode()).hexdigest()[:12]
    assert [i["id"] for i in items] == [
        f"error.{digest}",
        f"error.{digest}#2",
        "warning.x",
        f"note.{hashlib.sha256(note.encode()).hexdigest()[:12]}",
    ]
    assert [i["source"] for i in items] == ["error", "error", "warning", "note"]
    first = items[0]
    assert first == {
        "id": f"error.{digest}",
        "check": "install.vault_missing",
        "group": hg.BROKEN,
        "severity": "red",
        "action": {"kind": hg.REPAIR_ENGINE, "target": None},
        "text": err,
        "items": [],
        "source": "error",
        "review": None,
        "covered_by": None,
    }
    assert items[2]["severity"] == "note"


def test_reviewed_warning_item_keeps_review() -> None:
    entry = _entry(
        "privacy: 2 vault scripts read the knowledge base directly",
        kind="privacy.script-raw-kb-read.internal",
        wid="privacy.script-raw-kb-read.internal",
        reviewed_at="2026-12-01T10:00:00Z",
        items=("scripts/a.py", "scripts/b.py"),
    )
    (item,) = doctor_items.build_items([], [], [entry])
    assert item["id"] == "privacy.script-raw-kb-read.internal"
    assert item["items"] == ["scripts/a.py", "scripts/b.py"]
    assert item["review"] == {
        "reviewable": True,
        "fingerprint": "0123456789abcdef",
        "reviewed_at": "2026-12-01T10:00:00Z",
    }
    assert (item["check"], item["group"]) == ("privacy.script-raw-kb-read.internal", hg.FYI)


def test_doctor_dict_carries_items() -> None:
    report = DoctorReport(
        severity=Severity.RED,
        errors=["cat-1 file missing: CLAUDE.md"],
        notes=["run sandbox: enforced (this session runs inside it)"],
        warning_triage=[_entry("snapshot missing: x", wid="warning.y")],
    )
    d = doctor_dict(report)
    assert d is not None
    assert [(i["check"], i["group"]) for i in d["items"]] == [
        ("install.core_file", hg.BROKEN),
        ("install.snapshot", hg.FIX),
        ("status.sandbox", hg.FYI),
    ]
    # The doctor's own verdict is untouched (D2).
    assert d["severity"] == "red"


def _covered(entries: list, run_health: list[tuple[str, str]]) -> dict[str, str | None]:
    return {i["id"]: i["covered_by"] for i in doctor_items.build_items([], [], entries, run_health=run_health)}


def test_a_line_run_health_also_reports_is_marked_covered() -> None:
    # Spec 4.6.1: the gate probe's doctor line and run health's gates.probe_unsafe are the same condition. The
    # item stays (older apps still show the line) and says which finding covers it.
    probe = _entry("gate probe failed: the hook didn't answer", wid="warning.probe")
    mirror = _entry("delegate mirror agent-b: the last sync failed (x)", wid="warning.mirror")
    assert _covered([probe, mirror], [("gates.probe_unsafe", "s")]) == {
        "warning.probe": "gates.probe_unsafe",
        "warning.mirror": None,
    }
    assert _covered([probe, mirror], []) == {"warning.probe": None, "warning.mirror": None}


def test_the_doctors_drift_line_is_covered_by_run_healths_brain_drift() -> None:
    drift = _entry("SKILL.md: 34% of it (12 of 35 bytes) was edited in place, not assembled", wid="warning.drift")
    pending = _entry("phases.local/SKILL/ has rules SKILL.md doesn't carry yet — run x", wid="warning.pending")
    covered = _covered([drift, pending], [("brain.drift", "s")])
    assert covered == {"warning.drift": "brain.drift", "warning.pending": None}


@pytest.mark.parametrize(
    ("line", "check", "covered"),
    [
        ("delegate mirror x: the last sync failed (net); retry", "delegate.sync_failed", True),
        ("delegate mirror x: the last sync failed (net); retry", "delegate.sync_stalled", False),
        ("delegate mirror x: a push didn't finish; the next sync checks the remote", "delegate.sync_failed", False),
        ("delegate mirror x: a push didn't finish; the next sync checks the remote", "delegate.sync_stalled", False),
        ("delegate mirror x: behind HEAD, and no sync has tried for over an hour", "delegate.sync_stalled", True),
        ("delegate inbox x: the last pull failed (net); see why", "delegate.inbox_failed", True),
        ("delegate inbox x: the last pull failed (net); see why", "delegate.inbox_untaken", False),
        ("delegate inbox x: not pulled for over a day; is the tick running?", "delegate.inbox_stalled", True),
        ("delegate inbox x: not pulled for over a day; is the tick running?", "delegate.inbox_failed", False),
        ("delegate inbox x: 3 files in its copies folder no pull took", "delegate.inbox_untaken", True),
        ("delegate inbox x: 1 file in its copies folder no pull took", "delegate.inbox_untaken", True),
    ],
)
def test_a_delegate_line_is_covered_only_by_its_own_condition(line: str, check: str, covered: bool) -> None:
    finding = f"Delegate {'mirror' if 'mirror' in line else 'inbox'} x: something"
    assert _covered([_entry(line, wid="w")], [(check, finding)]) == {"w": check if covered else None}


@pytest.mark.parametrize(
    ("line", "finding", "covered"),
    [
        ("delegate mirror agent-b: the last sync failed (x)", "Delegate mirror agent-b failed to sync (x)", True),
        ("delegate mirror agent-b: the last sync failed (x)", "Delegate mirror agent-c failed to sync (x)", False),
        ("delegate inbox agent-b: the last pull failed (x)", "Delegate inbox agent-b: the last pull failed", True),
        ("delegate inbox agent-b: the last pull failed (x)", "Delegate inbox agent-bb: the last pull failed", False),
    ],
)
def test_a_delegate_line_is_covered_only_by_its_own_delegate(line: str, finding: str, covered: bool) -> None:
    check = "delegate.sync_failed" if "mirror" in line else "delegate.inbox_failed"
    assert _covered([_entry(line, wid="w")], [(check, finding)]) == {"w": check if covered else None}


@pytest.mark.parametrize(
    ("line", "finding", "covered"),
    [
        ("run sandbox: failed (x). Scheduled runs are skipped until `scoutctl sandbox status` says enforced.",
         "sandbox.failed", True),
        ("run sandbox: failed (x). Scheduled runs are skipped until `scoutctl sandbox status` says enforced.",
         "runs.sandbox_env_off", False),
        ("the last scheduled run ran without the write sandbox: SCOUT_RUN_SANDBOX=off was in the environment",
         "runs.sandbox_env_off", True),
        ("run sandbox: couldn't check (x); see `scoutctl sandbox status`", "runs.sandbox_env_off", False),
        ("run sandbox: conflict (x). Scheduled runs go ahead under Claude Code's sandbox only.",
         "runs.sandbox_env_off", False),
        ("SKILL.md.proposed-merge pending: merge it with Claude", "update.sidecars", True),
        ("SKILL.md has conflict markers", "update.sidecars", False),
    ],
)  # fmt: skip
def test_only_the_same_problem_is_covered(line: str, finding: str, covered: bool) -> None:
    assert _covered([_entry(line, wid="w")], [(finding, "s")]) == {"w": finding if covered else None}
