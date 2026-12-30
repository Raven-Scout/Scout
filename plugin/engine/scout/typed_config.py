"""One typed view of the vault's ``scout-config.yaml``, built once per process (#943).

Before this module every caller read the merged config as a raw dict and supplied its own default and its own
idea of a good value, so one key could mean different things depending on where it was read. Here each key the
engine reads has exactly one entry in :data:`SCHEMA`: its type, its default, its range or choices, and the older
spellings still honoured. :func:`load` reads the vault's file once, checks it against the schema and hands back a
:class:`ScoutConfig` whose getters return values of the declared type: the vault's when it is good, the default
otherwise.

What is checked, and what happens:

* A key the schema doesn't know, or a value of the wrong type or out of range, is a :class:`Problem` naming the
  key and the file, and the default is used. Nothing here fails: an existing vault keeps working, and a hand edit
  never stops a run. Nothing is printed either: ``scoutctl doctor`` shows the problems. (A run's log is searched
  for rate-limit words after a failure, and setting names such as ``thresholds.rate_limit_warn_pct`` contain them.)
  A problem names the value's type, never the value, and shows a key with credentials masked.
* Keys older templates wrote that nothing reads any more (:data:`RETIRED`) are ignored without a problem.
* The file doubles as bootstrap state (version stamps, connectors, the schedule, the plan). Those sections are
  declared as open mappings: they must be mappings, and what is inside them is their writers' business.

The on-disk format is unchanged and the file is never written here.

The schema half of this module imports nothing heavy, so the pre-run budget gate and the heartbeat, which scan the
file line by line to keep pyyaml off their hot path (#74), take their keys, defaults and ranges from it too.
:func:`load` imports :mod:`scout.config` (and so pyyaml) only when called.

The packaged ``scout/defaults/scout-config.yaml`` documents these defaults for people; a test fails if it and the
schema disagree.
"""

from __future__ import annotations

import copy
import math
import os
import re
from collections.abc import Iterable, Mapping
from dataclasses import dataclass
from pathlib import Path
from typing import Final, Literal

Kind = Literal["int", "float", "bool", "str", "list", "mapping"]


@dataclass(frozen=True)
class Setting:
    """One key of ``scout-config.yaml``."""

    key: str
    """Dotted path from the top of the file, e.g. ``budget.window_hours``."""
    kind: Kind
    """``mapping`` is an open block: it must be a mapping, and its contents aren't checked here."""
    default: object
    doc: str
    low: float | None = None
    """Inclusive bounds, for ``int`` and ``float``."""
    high: float | None = None
    choices: tuple[str, ...] = ()
    """For ``str``: the only values accepted (case as written)."""
    nullable: bool = False
    """``None`` is a value of its own (``models.default`` unset), not "use the default"."""
    aliases: tuple[str, ...] = ()
    """Older spellings still honoured, in order of preference; the canonical key wins over all of them."""
    typed_reader: bool = False
    """Every reader takes it from :func:`load`, so a problem can say which value applies. A key still read by a line
    scanner or the raw dict keeps that reader's own handling of a bad value, which may differ: its problem says only
    what is wrong."""
    quoted: bool = False
    """A number written as text (``"2000"``), or a whole number as ``3.0``, counts as that number: these keys'
    readers took both before they read the typed view, and a vault that works must keep its limits."""

    def describe(self) -> str:
        """What a good value is, for a problem's message."""
        if self.kind == "int":
            what = "a whole number"
        elif self.kind == "float":
            what = "a number"
        elif self.kind == "bool":
            what = "true or false"
        elif self.kind == "str":
            what = "one of " + ", ".join(self.choices) if self.choices else "text"
        elif self.kind == "list":
            what = "a list"
        else:
            what = "a mapping"
        if self.low is not None and self.high is not None:
            what += f" from {_num(self.low)} to {_num(self.high)}"
        elif self.low is not None:
            what += f" of at least {_num(self.low)}"
        elif self.high is not None:
            what += f" of at most {_num(self.high)}"
        return what


def _num(x: float) -> str:
    return str(int(x)) if float(x).is_integer() else str(x)


def _s(
    key: str,
    kind: Kind,
    default: object,
    doc: str,
    *,
    low: float | None = None,
    high: float | None = None,
    choices: tuple[str, ...] = (),
    nullable: bool = False,
    aliases: tuple[str, ...] = (),
    typed_reader: bool = False,
    quoted: bool = False,
) -> Setting:
    return Setting(key, kind, default, doc, low, high, choices, nullable, aliases, typed_reader, quoted)


# ----- the schema ---------------------------------------------------------------------------------------------
#
# One entry per key the engine reads. Keep it in file order of scout/defaults/scout-config.yaml where the key is
# there. A section (``budget``) is implied by its keys; a section the engine reads but doesn't type key by key is a
# ``mapping`` entry.


_KB_LINT_BUDGETS: Final[list[dict[str, object]]] = [
    {"glob": "action-items/action-items-*.md", "bytes": 61440},
    {"glob": "action-items/topics.md", "bytes": None},
    {"glob": "action-items/topic-names.md", "bytes": None},
    {"glob": "action-items/dismissed.md", "bytes": None},
    {"glob": "action-items/backlog.md", "bytes": None},
    {"glob": "action-items/**", "bytes": 15360},
    {"glob": "knowledge-base/session-log.md", "bytes": None},
    {"glob": "knowledge-base/kg-audits/**", "bytes": None},
    {"glob": "knowledge-base/sources/**", "bytes": 8192},
    {"glob": "knowledge-base/*/sources/**", "bytes": 8192},
    {"glob": "knowledge-base/topics/**", "bytes": 10240},
    {"glob": "knowledge-base/*/topics/**", "bytes": 10240},
    {"glob": "knowledge-base/projects/**/archive/**", "bytes": None},
    {"glob": "knowledge-base/*/projects/**/archive/**", "bytes": None},
    {"glob": "knowledge-base/projects/*/knowledge/*-decisions*.md", "bytes": 51200},
    {"glob": "knowledge-base/*/projects/*/knowledge/*-decisions*.md", "bytes": 51200},
    {"glob": "knowledge-base/projects/*/knowledge/**", "bytes": 10240},
    {"glob": "knowledge-base/*/projects/*/knowledge/**", "bytes": 10240},
    {"glob": "knowledge-base/people/**", "bytes": 10240},
    {"glob": "knowledge-base/organizations/**", "bytes": 10240},
    {"glob": "knowledge-base/*/people/**", "bytes": 10240},
    {"glob": "knowledge-base/*/organizations/**", "bytes": 10240},
    {"glob": "knowledge-base/*/meetings/*/????-??-??*.md", "bytes": 51200},
    {"glob": "knowledge-base/ontology/**", "bytes": 10240},
    {"glob": "knowledge-base/personal/**", "bytes": 10240},
    {"glob": "knowledge-base/session-log/**", "bytes": 98304},
    {"glob": "knowledge-base/scout-mistake-audit/**", "bytes": 51200},
    {"glob": "knowledge-base/research-queue/**", "bytes": 51200},
    {"glob": "knowledge-base/review-queue/**", "bytes": 51200},
    {"glob": "knowledge-base/projects/*/decision-log/**", "bytes": 51200},
    {"glob": "knowledge-base/*/projects/*/decision-log/**", "bytes": 51200},
    {"glob": "knowledge-base/projects/*/nav-history/**", "bytes": 51200},
    {"glob": "knowledge-base/*/projects/*/nav-history/**", "bytes": 51200},
    {"glob": "knowledge-base/**", "bytes": 15360},
]
_KB_LINT_LOG_GLOBS: Final[list[str]] = [
    "knowledge-base/session-log.md",
    "knowledge-base/session-log/**",
    "knowledge-base/scout-mistake-audit.md",
    "knowledge-base/scout-mistake-audit/**",
    "knowledge-base/research-queue.md",
    "knowledge-base/research-queue/**",
    "knowledge-base/review-queue.md",
    "knowledge-base/review-queue/**",
    "knowledge-base/decisions-log.md",
    "knowledge-base/projects/*/knowledge/*-decisions*.md",
    "knowledge-base/*/projects/*/knowledge/*-decisions*.md",
    "knowledge-base/projects/*/decision-log.md",
    "knowledge-base/*/projects/*/decision-log.md",
    "knowledge-base/projects/*/decision-log/**",
    "knowledge-base/*/projects/*/decision-log/**",
    "knowledge-base/projects/*/nav-history.md",
    "knowledge-base/*/projects/*/nav-history.md",
    "knowledge-base/projects/*/nav-history/**",
    "knowledge-base/*/projects/*/nav-history/**",
    "knowledge-base/kg-audits/**",
    "knowledge-base/*/meetings/*/????-??-??*.md",
]
_KB_LINT_REPORT_EXCLUDE: Final[list[str]] = [
    "action-items/action-items-*.md",
    "knowledge-base/session-log.md",
    "action-items/topics.md",
    "action-items/topic-names.md",
    "action-items/dismissed.md",
    "knowledge-base/from-agents/**",
    "action-items/backlog.md",
]
_NARRATION_MARKERS: Final[list[dict[str, object]]] = [
    {"label": "Last verified", "pattern": "(?i)last verified"},
    {"label": "Finding N", "pattern": "\\bFinding \\d+"},
    {"label": "§N", "pattern": "§\\d+"},
    {"label": "masked time", "pattern": "\\b\\d{1,2}:\\dx\\b"},
    {
        "label": "session name",
        "pattern": "\\b(?:(?:morning|midday|afternoon|evening)-consolidation|(?:morning|weekend)-briefing"
        "|dreaming-(?:evening|nightly|weekend-morning))\\b",
    },
]
_REQUIRED_SECTIONS: Final[list[str]] = [
    "Where it stands",
    "What's next",
    "Key decisions",
    "Open questions",
    "People",
    "Go deeper",
    "History",
]


def _ints(
    section: str,
    doc: str,
    low: float | None,
    high: float | None,
    *,
    typed_reader: bool = False,
    quoted: bool = False,
    **defaults: int,
) -> tuple[Setting, ...]:
    """Several whole-number keys of one section that share a range and a kind of meaning."""
    return tuple(
        _s(f"{section}.{k}", "int", v, f"{doc}: {k}", low=low, high=high, typed_reader=typed_reader, quoted=quoted)
        for k, v in defaults.items()
    )


SCHEMA: Final[tuple[Setting, ...]] = (
    _s("schema_version", "int", 1, "the file's schema version (written by setup; nothing branches on it yet)"),
    # --- who the vault belongs to. user.timezone: empty follows the computer's zone (scout.config.resolve_timezone)
    _s("user.email", "str", "", "the owner's email address"),
    _s("user.github_username", "str", "", "the owner's GitHub login (also connectors.inputs.github_username)"),
    _s("user.slack_user_id", "str", "", "the owner's Slack member id (also connectors.inputs.user_slack_id)"),
    _s("user.timezone", "str", "", "IANA zone for Scout's day boundary; empty follows the host", aliases=("timezone",)),
    _s("user.company", "str", "", "the owner's company"),
    _s("user.display_name", "str", "", "how Scout names the owner"),
    _s("user.name", "str", "", "the owner's name as setup stamped it"),
    # --- budget: what `scoutctl budget check` enforces before every scheduled run. Read by its line scanner
    # (scout.scripts.budget_check); the aliases are the plan:/thresholds: and flat spellings of older vaults.
    _s(
        "budget.daily_usd",
        "float",
        50.0,
        "USD a day the scheduled runs may spend; 0 spends nothing",
        low=0,
        aliases=("plan.daily_budget_estimate_usd", "daily_budget_estimate_usd"),
    ),
    _s(
        "budget.window_hours",
        "int",
        5,
        "hours in the rolling window the budget is counted over",
        low=1,
        aliases=("plan.rate_limit_window_hours", "rate_limit_window_hours"),
    ),
    _s(
        "budget.skip_at_pct",
        "float",
        80.0,
        "percent of the window's share of the budget at which runs are skipped",
        low=0,
        high=100,
        aliases=("thresholds.skip_threshold_pct", "skip_threshold_pct"),
    ),
    _s(
        "budget.failure_backoff_minutes",
        "int",
        60,
        "minutes runs wait after a failed run (twice that after a rate limit)",
        low=0,
        aliases=("thresholds.failure_backoff_minutes", "failure_backoff_minutes"),
    ),
    _s(
        "budget.per_runtime",
        "mapping",
        {},
        "per agent runtime id: run_timeout_minutes, max_tokens_per_day, session_start_seconds (agent_runtimes.limits)",
        typed_reader=True,
    ),
    # --- documented, read by no code yet
    _s("thresholds.rate_limit_warn_pct", "int", 80, "documented only: no code reads it", low=0, high=100),
    _s("thresholds.rate_limit_block_pct", "int", 95, "documented only: no code reads it", low=0, high=100),
    _s("thresholds.connector_staleness_hours", "int", 24, "documented only: no code reads it", low=0),
    _s("features.tui", "bool", True, "documented only: no code reads it"),
    _s("features.connector_health", "bool", True, "documented only: no code reads it"),
    _s("features.dreaming", "bool", True, "documented only: no code reads it"),
    # --- the heartbeat's extra runs (scout.scripts.heartbeat, a line scanner; the flat spellings are older vaults')
    _s(
        "heartbeat.min_gap_minutes",
        "int",
        120,
        "minutes since any session before the heartbeat launches one",
        low=0,
        high=10080,
        aliases=("min_gap_minutes",),
    ),
    _s(
        "heartbeat.off_peak_min_gap_minutes",
        "int",
        240,
        "the same floor inside the off-peak window",
        low=0,
        high=10080,
        aliases=("off_peak_min_gap_minutes",),
    ),
    _s(
        "heartbeat.dreaming_signal_hours",
        "int",
        4,
        "hours since the last dreaming run that count as work for one",
        low=1,
        high=720,
        aliases=("dreaming_signal_hours",),
    ),
    _s(
        "heartbeat.research_min_gap_hours",
        "int",
        24,
        "hours between heartbeat-launched research runs",
        low=0,
        high=720,
        aliases=("research_min_gap_hours",),
    ),
    _s(
        "heartbeat.dirty_tree_triggers",
        "bool",
        True,
        "whether uncommitted vault edits count as work",
        aliases=("dirty_tree_triggers",),
    ),
    _s(
        "off_peak.start",
        "int",
        23,
        "hour the off-peak window starts",
        low=0,
        high=24,
        aliases=("off_peak_start",),
    ),
    _s("off_peak.end", "int", 6, "hour the off-peak window ends", low=0, high=24, aliases=("off_peak_end",)),
    # --- updates and upkeep
    _s("auto_update.enabled", "bool", False, "install stable releases on their own (scout.scripts.self_update_run)"),
    _s("auto_update.channel", "str", "stable", "the release channel; only stable is installed"),
    _s("auto_update.soak_hours", "float", 24.0, "hours a release must have been out before it is installed", low=0),
    _s("vault_maintenance.enabled", "bool", True, "weekly `git gc --auto` of the vault (scout.vault_maintenance)"),
    _s("vault_maintenance.interval_days", "int", 7, "days between good maintenance runs", low=1, high=365),
    # --- Scout's own logs (scout.log_retention, a line scanner)
    _s("logs.max_mb", "int", 4, "MB each capped log under .scout-logs may reach", low=1, high=7),
    # --- which model and agent CLI runs use (scout.models, scout.agent_runtimes.resolve); unset means built in
    _s(
        "models.default",
        "str",
        None,
        "Claude model for runs without their own: opus, sonnet, haiku or an id",
        nullable=True,
    ),
    _s(
        "agent_runtimes.default",
        "str",
        None,
        "agent CLI for runs without their own; unset is claude-code",
        nullable=True,
    ),
    # --- the pre-session hooks' time budgets, in seconds (scout.run_start.HOOKS)
    _s(
        "run_start.hook_timeouts_s.kb_pre_filter",
        "int",
        120,
        "seconds the KB pre-filter hook may take",
        low=1,
        high=3600,
        typed_reader=True,
    ),
    _s(
        "run_start.hook_timeouts_s.pre_session_data",
        "int",
        180,
        "seconds the pre-session data hook may take",
        low=1,
        high=3600,
        typed_reader=True,
    ),
    _s(
        "run_start.hook_timeouts_s.cc_session_cache",
        "int",
        180,
        "seconds the session-cache hook may take",
        low=1,
        high=3600,
        typed_reader=True,
    ),
    _s(
        "run_start.hook_timeouts_s.materialize_daily_file",
        "int",
        60,
        "seconds making today's action-items file may take",
        low=1,
        high=3600,
        typed_reader=True,
    ),
    # --- /scout-plan's day planning (scout.planning.settings, which also checks times and the grid)
    _s("planning.work_start", "str", "09:00", "when the working day starts, HH:MM"),
    _s("planning.work_end", "str", "17:00", "when it ends, HH:MM"),
    _s("planning.increment_minutes", "int", 15, "the planning grid: 5, 10, 15, 20, 30 or 60"),
    _s("planning.capacity_pct", "int", 65, "percent of free time that may be planned", low=10, high=100),
    _s("planning.buffer", "float", 1.25, "estimate multiplier for known work", low=1, high=3),
    _s("planning.new_work_buffer", "float", 1.5, "estimate multiplier for new work", low=1, high=3),
    _s("planning.deep_block_minutes", "int", 90, "a deep-work block", low=15, high=240),
    _s("planning.batch_block_minutes", "int", 45, "a batch block", low=15, high=240),
    _s("planning.meeting_gap_minutes", "int", 15, "the gap kept around meetings", low=0, high=60),
    _s("planning.calibration_min_samples", "int", 5, "samples before estimates are calibrated", low=1, high=100),
    _s("planning.calibration_window", "int", 20, "samples calibration looks at", low=1, high=500),
    _s("planning.calibration_min_factor", "float", 0.75, "the least calibration factor", low=0.25, high=1),
    _s("planning.calibration_max_factor", "float", 2.5, "the greatest calibration factor", low=1, high=5),
    _s("planning.event_title_prefix", "str", "[Scout]", "what planned calendar events' titles start with"),
    _s(
        "planning.event_visibility",
        "str",
        "private",
        "planned events' visibility",
        choices=("private", "default", "public"),
    ),
    _s("planning.event_availability", "str", "busy", "planned events' availability", choices=("busy", "free")),
    # --- the agent-session index (scout.sessions.settings)
    *_ints(
        "agent_sessions",
        "agent-session index",
        0,
        None,
        typed_reader=True,
        quoted=True,
        stale_after_days=3,
        running_window_seconds=120,
        pr_refresh_minutes=10,
        pr_fetch_cap=25,
        transcript_window_days=14,
        done_visible_hours=24,
        render_max_per_bucket=15,
    ),
    _s("agent_sessions.use_gh", "bool", True, "agent-session index: ask gh about pull requests", typed_reader=True),
    _s(
        "agent_sessions.desktop_support_dir",
        "str",
        None,
        "agent-session index: the desktop app's folder",
        nullable=True,
        typed_reader=True,
    ),
    _s(
        "agent_sessions.claude_home",
        "str",
        None,
        "agent-session index: Claude Code's home folder",
        nullable=True,
        typed_reader=True,
    ),
    # --- the daily action-items file's shape (scout.action_items.budget)
    _s(
        "action_items.fit",
        "str",
        "report",
        "what `action-items fit` does: report or apply",
        choices=("report", "apply"),
    ),
    *_ints("action_items", "action items", 0, None, backlog_due_days=14, recently_completed_days=3),
    *_ints(
        "action_items.budget",
        "the daily file's size budget",
        0,
        None,
        target_bytes=51200,
        target_open=80,
        hard_bytes=61440,
        hard_open=100,
        prose_sub_bullets=1,
    ),
    # --- the Lab (scout.lab; target_threads, max_proposals_per_run and stale_runs are read by the research phase).
    # A bad experiment_* value refuses the plan (scout.lab.experiments) instead of taking the default.
    *_ints("lab", "the Lab", 0, None, target_threads=5, max_proposals_per_run=2, stale_runs=6),
    *_ints("lab", "the Lab", 0, None, typed_reader=True, quoted=True, max_open_proposals=10),
    _s(
        "lab.experiment_notice_hours",
        "float",
        6.0,
        "the Lab: default notice before an experiment runs",
        low=0,
        quoted=True,
    ),
    _s(
        "lab.experiment_cost_cap_usd",
        "float",
        1.0,
        "the Lab: default model-call cost cap of an experiment",
        low=0,
        quoted=True,
    ),
    # --- KB lint (scout.kb.lint_config, which also checks each rule)
    _s(
        "kb_lint.mode",
        "str",
        "report",
        "report logs findings; block refuses the commit",
        choices=("report", "block"),
        typed_reader=True,
    ),
    _s(
        "kb_lint.path_modes",
        "list",
        [],
        "mode per path: the first matching {glob, mode, …} rule decides",
        typed_reader=True,
    ),
    _s(
        "kb_lint.max_line_chars",
        "int",
        1500,
        "the longest line outside strict files",
        low=1,
        typed_reader=True,
        quoted=True,
    ),
    _s(
        "kb_lint.max_line_chars_strict",
        "int",
        500,
        "the longest line in strict files",
        low=1,
        typed_reader=True,
        quoted=True,
    ),
    _s(
        "kb_lint.exclude_globs",
        "list",
        [
            "action-items/archive/**",
            "**/extracted/**",
            "knowledge-base/projects/**/archive/**",
            "knowledge-base/*/projects/**/archive/**",
        ],
        "paths lint skips",
        typed_reader=True,
    ),
    _s(
        "kb_lint.strict_line_globs",
        "list",
        ["action-items/action-items-*.md", "knowledge-base/session-log/**"],
        "paths held to max_line_chars_strict",
        typed_reader=True,
    ),
    _s(
        "kb_lint.topic_globs",
        "list",
        [
            "knowledge-base/topics/**",
            "knowledge-base/*/topics/**",
            "knowledge-base/projects/*/knowledge/**",
            "knowledge-base/*/projects/*/knowledge/**",
        ],
        "topic notes",
        typed_reader=True,
    ),
    _s(
        "kb_lint.report_exclude_globs",
        "list",
        _KB_LINT_REPORT_EXCLUDE,
        "files `kb lint --report` never ranks",
        typed_reader=True,
    ),
    _s("kb_lint.log_globs", "list", _KB_LINT_LOG_GLOBS, "log files, which some rules exclude", typed_reader=True),
    _s(
        "kb_lint.budgets",
        "list",
        _KB_LINT_BUDGETS,
        "size budgets: the first matching {glob, bytes} wins",
        typed_reader=True,
    ),
    _s(
        "kb_budgets",
        "mapping",
        {},
        "the vault's own size budgets, {glob: bytes}, checked before kb_lint.budgets",
        typed_reader=True,
    ),
    # --- the KB structure check (scout.kb.structure)
    _s("kb_structure.projects_dir", "str", "knowledge-base/projects", "where project folders live", typed_reader=True),
    _s(
        "kb_structure.skip_projects",
        "list",
        ["archived"],
        "folders under projects_dir that aren't projects",
        typed_reader=True,
    ),
    _s(
        "kb_structure.allowed_dirs",
        "list",
        ["knowledge", "documents", "research", "archive"],
        "subfolders a project folder may hold",
        typed_reader=True,
    ),
    _s(
        "kb_structure.page_target_bytes",
        "int",
        8192,
        "a front page's target size",
        low=1,
        typed_reader=True,
        quoted=True,
    ),
    _s("kb_structure.page_budget_bytes", "int", 15360, "a front page's budget", low=1, typed_reader=True, quoted=True),
    _s(
        "kb_structure.stale_days",
        "int",
        3,
        "days after as_of a folder's later commits make its page stale",
        low=0,
        typed_reader=True,
        quoted=True,
    ),
    _s(
        "kb_structure.linked_dirs",
        "list",
        ["knowledge-base/sources", "knowledge-base/topics"],
        "notes there that link to a project count toward its staleness",
        typed_reader=True,
    ),
    _s(
        "kb_structure.nightly_max_bytes",
        "int",
        12288,
        "the largest front page the nightly pass rebuilds",
        low=1,
        typed_reader=True,
        quoted=True,
    ),
    _s(
        "kb_structure.required_sections", "list", _REQUIRED_SECTIONS, "sections every front page has", typed_reader=True
    ),
    _s(
        "kb_structure.max_bullet_chars",
        "int",
        300,
        "the longest entry in a bullet section",
        low=1,
        typed_reader=True,
        quoted=True,
    ),
    _s(
        "kb_structure.max_bullets",
        "int",
        6,
        "the most entries in a bullet section",
        low=1,
        typed_reader=True,
        quoted=True,
    ),
    _s(
        "kb_structure.bullet_sections",
        "list",
        ["Where it stands"],
        "sections held to the bullet limits",
        typed_reader=True,
    ),
    _s(
        "kb_structure.narration_markers",
        "list",
        _NARRATION_MARKERS,
        "run narration a page body mustn't carry",
        typed_reader=True,
    ),
    # --- the KB backend and graph context (scout.kb.backend, scout.scripts.session_context_kb)
    _s("kb.precompute_graph_context", "bool", False, "precompute graph context for session start"),
    # --- notifications (scout.scripts.phase_assembly, scout.health_notify)
    _s(
        "notify.wrap_channels",
        "list",
        None,
        "channels a run's wrap-up goes to; unset is every enabled one",
        nullable=True,
    ),
    _s("notify.command", "str", None, "a command run with each health notification", nullable=True),
    # --- bootstrap state: written by setup and bootstrap, read back by them and the doctor
    _s("platform", "str", "macos", "the platform setup ran on"),
    _s("plugin", "mapping", {}, "version stamps: version_at_last_setup, version_at_last_update, applied_migrations"),
    _s("instance", "mapping", {}, "the instance's name and name_lower"),
    _s("spaces", "list", [], "the space registry (layout v2), read and checked by scout.config.parse_spaces"),
    _s("instance_name", "str", "", "a probe vault's instance name (agent_runtimes.gate_probe, hook_probe)"),
    _s("connectors.enabled", "list", [], "the connectors the runs may use"),
    _s("privacy.local_only_add", "list", [], "more paths that never leave this computer (scout.kb.privacy)"),
    _s("schedule", "mapping", {}, "an older vault's schedule block (the schedule lives in .scout-state/schedule.yaml)"),
)

# Sections whose other children belong to someone else: only the keys above are checked in them.
#   plan, thresholds  an older vault's budget block (the aliases above) and other plan state
#   connectors        inputs.*: bootstrap's and the connectors' own
#   privacy           the privacy policy, read and checked by scout.kb.privacy
#   kb                kb.backend is a name or {kind: name} (scout.kb.backend checks it)
#   agent_runtimes    agent_runtimes.<runtime id>.model, for each registered runtime
OPEN_SECTIONS: Final[frozenset[str]] = frozenset(
    {"plan", "thresholds", "connectors", "privacy", "kb", "agent_runtimes"}
)

# Keys older config templates wrote (up to plugin/v0.14.0) that nothing reads any more. A vault made then still has
# them; they're no problem of the owner's, so they're ignored without a word, with everything under them.
RETIRED: Final[frozenset[str]] = frozenset(
    {"user.slack_id", "scout_dir", "github_repos", "sessions", "connector_policy"}
)

BY_KEY: Final[dict[str, Setting]] = {s.key: s for s in SCHEMA}
_BY_ANY_KEY: Final[dict[str, Setting]] = {k: s for s in SCHEMA for k in (s.key, *s.aliases)}
SECTIONS: Final[frozenset[str]] = frozenset(
    {".".join(parts[:i]) for k in _BY_ANY_KEY for parts in [k.split(".")] for i in range(1, len(parts))} | OPEN_SECTIONS
)


def int_default(key: str) -> int:
    """``key``'s default, for code that holds it as a constant (a line scanner, a dataclass default)."""
    value = BY_KEY[key].default
    assert isinstance(value, int) and not isinstance(value, bool), key
    return value


def float_default(key: str) -> float:
    value = BY_KEY[key].default
    assert isinstance(value, float), key
    return value


def bool_default(key: str) -> bool:
    value = BY_KEY[key].default
    assert isinstance(value, bool), key
    return value


# ----- problems -----------------------------------------------------------------------------------------------


@dataclass(frozen=True)
class Problem:
    """Something wrong with one key of one file. Never quotes a value from the file, only its type; ``key`` is
    shown as :func:`_shown_key` makes it safe."""

    file: str
    key: str
    message: str
    setting: str = ""
    """The canonical key of the :class:`Setting` whose value is wrong; empty for an unknown key, a section that
    isn't a mapping, or the file itself."""

    def __str__(self) -> str:
        return f"{self.file}: {self.key}: {self.message}"

    @property
    def default_in_use(self) -> bool:
        """The value is wrong and every reader of its key takes the default instead (:attr:`Setting.typed_reader`)."""
        return bool(self.setting) and BY_KEY[self.setting].typed_reader


def _type_name(value: object) -> str:
    """What ``value`` is, never what it says: a number in the file can be a phone number or an id."""
    if value is None:
        return "nothing"
    if isinstance(value, bool):
        return "true or false"
    if isinstance(value, int):
        return "a whole number"
    if isinstance(value, float):
        return "a number"
    if isinstance(value, str):
        return "text"
    if isinstance(value, list):
        return "a list"
    if isinstance(value, dict):
        return "a mapping"
    return type(value).__name__


def _shown_default(setting: Setting) -> str:
    d = setting.default
    if d is None:
        return "unset"
    if isinstance(d, bool):
        return str(d).lower()
    if isinstance(d, int | float):
        return _num(d)
    if isinstance(d, str):
        return f'"{d}"' if d else "empty"
    return "the default"


THE_FILE: Final = "(the file)"
"""The ``key`` of a problem with the whole file."""

# Why a key was ignored, when the key itself is the owner's text (any name can be a key): a report meant to be
# shared shows these with the key replaced (scout.diagnostics).
UNKNOWN_KEY: Final = "unknown key; ignored"
DOTTED_KEY: Final = "unknown key (a key can't contain a dot); ignored"
NOT_TEXT_KEY: Final = "a key must be text; ignored"
KEY_IS_OWNERS_TEXT: Final = (UNKNOWN_KEY, DOTTED_KEY, NOT_TEXT_KEY)

_MAX_KEY_SHOWN: Final = 80
_TOKEN_SHAPES: Final = (
    (re.compile(r"\b(gh[pousr]_|github_pat_)[A-Za-z0-9_]{10,}"), r"\1<redacted>"),
    (re.compile(r"\bsk-ant-[A-Za-z0-9_-]{8,}"), "sk-ant-<redacted>"),
)
_NUMBER_SEGMENT: Final = re.compile(r"(?<![^.])[+-]?\d[\d_]*(?![^.])")  # a dotted segment that is a number


def _shown_key(key: str) -> str:
    """``key`` as a problem may show it: credentials masked (scout.redact's shapes, GitHub and Anthropic tokens),
    a number used as a key (a phone number, an id) masked, control characters escaped (a newline in a key can't
    start a line of its own), and at most :data:`_MAX_KEY_SHOWN` characters."""
    from scout.redact import redact_secrets

    masked = redact_secrets(key)
    for shape, replacement in _TOKEN_SHAPES:
        masked = shape.sub(replacement, masked)
    masked = _NUMBER_SEGMENT.sub("<a number>", masked)
    shown = "".join(c if c.isprintable() else c.encode("unicode_escape").decode("ascii") for c in masked)
    return shown if len(shown) <= _MAX_KEY_SHOWN else shown[: _MAX_KEY_SHOWN - 1] + "…"


def _as_number(kind: Kind, value: object) -> object:
    """``value`` as the number it spells (:attr:`Setting.quoted`), or as it is when it spells none."""
    if isinstance(value, str):
        try:
            return int(value) if kind == "int" else float(value)
        except ValueError:
            return value
    return int(value) if kind == "int" and isinstance(value, float) and value.is_integer() else value


def check_value(setting: Setting, value: object) -> tuple[object, str]:
    """``(value, "")`` when ``value`` is good for ``setting`` (ints widened to float for a float key), else
    ``(None, why)``. ``None`` is good only for a nullable key. ``why`` names the value's type, never the value."""
    if value is None:
        return (None, "") if setting.nullable else (None, "is empty")
    kind = setting.kind
    if setting.quoted:
        value = _as_number(kind, value)
    good: int | float
    if kind == "bool":
        if not isinstance(value, bool):
            return None, f"want {setting.describe()}, got {_type_name(value)}"
        return value, ""
    if kind in ("int", "float"):
        if (
            isinstance(value, bool)
            or not isinstance(value, int | float)
            or (kind == "int" and isinstance(value, float))
        ):
            return None, f"want {setting.describe()}, got {_type_name(value)}"
        if kind == "float":
            try:
                good = float(value)
            except OverflowError:  # a whole number of hundreds of digits
                return None, f"want {setting.describe()}, got a number too large to use"
            if not math.isfinite(good):
                return None, f"want {setting.describe()}, got a number that isn't finite"
        else:
            good = value  # compared with the bounds as a whole number: int and float compare exactly, at any size
        if (setting.low is not None and good < setting.low) or (setting.high is not None and good > setting.high):
            return None, f"want {setting.describe()}, got a number outside that range"
        return good, ""
    if kind == "str":
        if not isinstance(value, str):
            return None, f"want {setting.describe()}, got {_type_name(value)}"
        if setting.choices and value not in setting.choices:
            return None, f"want {setting.describe()}, got another value"
        return value, ""
    if kind == "list":
        if not isinstance(value, list):
            return None, f"want a list, got {_type_name(value)}"
        return value, ""
    if not isinstance(value, dict):
        return None, f"want a mapping, got {_type_name(value)}"
    return value, ""


# ----- the typed view -----------------------------------------------------------------------------------------


class UnknownSettingError(KeyError):
    """Code asked for a key :data:`SCHEMA` doesn't define: add it there (one type, one default)."""


class ScoutConfig:
    """The vault's settings, each of its declared type. Build it with :func:`load`; never mutate what it gives."""

    def __init__(
        self,
        file: str,
        values: Mapping[str, object],
        set_by_vault: Iterable[str],
        problems: Iterable[Problem],
    ):
        self.file = file
        self._values = dict(values)
        self._set = frozenset(set_by_vault)
        self._all_problems = tuple(problems)
        self.problems: tuple[Problem, ...] = _bounded(self._all_problems, file)
        """At most :data:`MAX_PROBLEMS`, for showing. A reader looking for its own uses :meth:`problems_in`."""

    def problems_in(self, *keys: str) -> tuple[Problem, ...]:
        """Every problem of these keys and what is under them (``kb_lint``, ``lab.max_open_proposals``), however
        many the file has: a reader that acts on one can't miss it because the list was cut."""
        return tuple(p for p in self._all_problems if any(p.key == k or p.key.startswith(f"{k}.") for k in keys))

    def _get(self, key: str, kind: Kind, *, optional: bool = False) -> object:
        setting = BY_KEY.get(key)
        if setting is None:
            raise UnknownSettingError(key)
        if setting.kind != kind:
            raise TypeError(f"{key} is a {setting.kind} setting, not {kind}")
        if setting.nullable and not optional:
            raise TypeError(f"{key} can be unset: read it with get_optional_{kind}")
        return self._values[key]

    def is_wrong(self, key: str) -> bool:
        """Whether the vault has something at ``key`` (or an alias of a setting), or at a section above it, that can't
        be used. Ask this when the default must not pass for what the owner wrote: :attr:`problems` is cut, and
        :meth:`problems_in` doesn't look at the sections above. (A key of the schema is shown as it is written, and no
        other key is shown like one: :func:`_shown_key`.)"""
        if key not in _BY_ANY_KEY:
            raise UnknownSettingError(key)
        parts = key.split(".")
        here = {".".join(parts[:n]) for n in range(1, len(parts) + 1)}
        return any(problem.key in here for problem in self._all_problems)

    def from_vault(self, key: str) -> bool:
        """Whether the vault (or a ``SCOUT_USER_*`` variable) gave ``key`` a good value."""
        if key not in BY_KEY:
            raise UnknownSettingError(key)
        return key in self._set

    def get_int(self, key: str) -> int:
        value = self._get(key, "int")
        assert isinstance(value, int)
        return value

    def get_optional_int(self, key: str) -> int | None:
        value = self._get(key, "int", optional=True)
        assert value is None or isinstance(value, int)
        return value

    def get_float(self, key: str) -> float:
        value = self._get(key, "float")
        assert isinstance(value, float)
        return value

    def get_bool(self, key: str) -> bool:
        value = self._get(key, "bool")
        assert isinstance(value, bool)
        return value

    def get_str(self, key: str) -> str:
        value = self._get(key, "str")
        assert isinstance(value, str)
        return value

    def get_optional_str(self, key: str) -> str | None:
        value = self._get(key, "str", optional=True)
        assert value is None or isinstance(value, str)
        return value

    def get_list(self, key: str) -> list[object]:
        value = self._get(key, "list")
        assert isinstance(value, list)
        return copy.deepcopy(value)

    def get_optional_list(self, key: str) -> list[object] | None:
        value = self._get(key, "list", optional=True)
        assert value is None or isinstance(value, list)
        return copy.deepcopy(value)

    def get_mapping(self, key: str) -> dict[str, object]:
        value = self._get(key, "mapping")
        assert isinstance(value, dict)
        return copy.deepcopy(value)


# A file of thousands of bad keys gives this many problems, then one saying how many more there were.
MAX_PROBLEMS: Final = 50


def _bounded(problems: tuple[Problem, ...], file: str) -> tuple[Problem, ...]:
    if len(problems) <= MAX_PROBLEMS:
        return problems
    # The ones about keys read through load() first: the run log names a bad hook budget however long the list.
    first = sorted(problems, key=lambda p: not p.default_in_use)[: MAX_PROBLEMS - 1]
    more = len(problems) - len(first)
    return (*first, Problem(file, "…", f"and {more} more problems not listed"))


def build(layer: Mapping[str, object], file: str, *, read_problems: Iterable[Problem] = ()) -> ScoutConfig:
    """Check ``layer`` (the vault's file as a mapping) against the schema; every key gets a typed value.

    Never raises: a value that can't be checked is a problem of its own key, and every other key keeps its value.
    ``read_problems``: what went wrong reading the file, listed first.
    """
    problems: list[Problem] = list(read_problems)
    found: dict[str, object] = {}  # canonical or alias key -> the good value written there

    def problem(key: str, message: str, setting: str = "") -> None:
        problems.append(Problem(file, _shown_key(key), message, setting))

    def walk(node: Mapping[str, object], prefix: str) -> None:
        parent = prefix.rstrip(".")
        for raw_key, value in node.items():
            if not isinstance(raw_key, str):  # YAML allows `1: x` or `true: x`; the typing doesn't say so
                problem(f"{prefix}{raw_key!r}", NOT_TEXT_KEY)
                continue
            key = f"{prefix}{raw_key}"
            if key in RETIRED:
                continue
            if "." in raw_key:  # `a.b: 1` at the top is a key named "a.b", never the nested a: {b: 1}
                if parent not in OPEN_SECTIONS:
                    problem(key, DOTTED_KEY)
                continue
            setting = _BY_ANY_KEY.get(key)
            if setting is not None:
                if value is None and not setting.nullable:
                    continue  # `key:` with nothing after it: unset
                try:
                    good, why = check_value(setting, value)
                except Exception as e:  # noqa: BLE001 - one odd value must never cost the other keys theirs
                    good, why = None, f"couldn't check this value ({type(e).__name__})"
                if why:
                    applies = (
                        f"using {_shown_default(setting)}"
                        if setting.typed_reader
                        else "its reader applies its own fallback"
                    )
                    problem(key, f"{why}; {applies}", setting.key)
                else:
                    found[key] = good
            elif key in SECTIONS:
                if value is None:
                    continue  # an empty section
                if isinstance(value, dict):
                    walk(value, f"{key}.")
                else:
                    problem(key, f"want a mapping, got {_type_name(value)}; using the defaults")
            elif parent not in OPEN_SECTIONS:
                problem(key, UNKNOWN_KEY)

    walk(layer, "")
    values: dict[str, object] = {}
    set_by_vault: list[str] = []
    for setting in SCHEMA:
        for key in (setting.key, *setting.aliases):
            if key in found:
                values[setting.key] = found[key]
                set_by_vault.append(setting.key)
                break
        else:
            values[setting.key] = copy.deepcopy(setting.default)
    return ScoutConfig(file, values, set_by_vault, problems)


# ----- one per process ------------------------------------------------------------------------------------------

# Keyed by the file's path, its stat key and the SCOUT_USER_* overrides; a file changed within the last two seconds
# isn't cached (scout.config's racy-clean rule), so a rewrite in a long-lived process is always seen. Nor is a file
# that couldn't be read: the next load tries again.
_CACHE: dict[tuple[str, object, tuple[str, str]], ScoutConfig] = {}
_CACHE_MAX: Final = 16


def clear_cache() -> None:
    """Forget every built config (tests). A changed file never needs this."""
    _CACHE.clear()


def load(data_dir: Path | None = None) -> ScoutConfig:
    """The vault's settings, built once per process (per version of the file). Never raises, and prints nothing:
    the problems are on the result, for the doctor to show. (A run's log is read for rate-limit words, and some
    setting names contain them.)"""
    from scout import config as raw_config
    from scout import paths

    path = paths.config_path(data_dir)
    env = (os.environ.get("SCOUT_USER_EMAIL", ""), os.environ.get("SCOUT_USER_TIMEZONE", ""))
    stat = raw_config.stable_stat_key(path)  # before the read: a write after it is a new stat key next time
    cache_key = (str(path), stat, env)
    if stat is not None and (hit := _CACHE.get(cache_key)) is not None:
        return hit
    errors: list[str] = []
    try:
        layer = raw_config.vault_layer(data_dir, errors=errors)
    except Exception as e:  # noqa: BLE001 - never raises
        layer, errors = {}, [type(e).__name__]
    read_problems = [Problem(str(path), THE_FILE, f"can't be read ({why}); using the defaults") for why in errors]
    cfg = build(layer, str(path), read_problems=read_problems)
    if stat is not None and not errors:
        _CACHE[cache_key] = cfg
        for oldest in list(_CACHE)[:-_CACHE_MAX]:
            _CACHE.pop(oldest, None)
    return cfg
