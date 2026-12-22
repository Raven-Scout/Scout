"""One typed view of the vault's ``scout-config.yaml``, built once per process (#943).

Before this module every caller read the merged config as a raw dict and supplied its own default and its own
idea of a good value, so one key could mean different things depending on where it was read. Here each key the
engine reads has exactly one entry in :data:`SCHEMA`: its type, its default, its range or choices, and the older
spellings still honoured. :func:`load` reads the vault's file once, checks it against the schema and hands back a
:class:`ScoutConfig` whose getters return values of the declared type: the vault's when it is good, the default
otherwise.

What is checked, and what happens:

* A key the schema doesn't know, or a value of the wrong type or out of range, is a :class:`Problem` naming the
  key and the file. It is printed once per process to stderr (``scout-config: <file>: <key>: ...``), which a
  scheduled run's log keeps, and the default is used. Nothing here fails: an existing vault keeps working, and a
  hand edit never stops a run.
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
import os
import sys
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
    moved: bool = False
    """Its readers take it from this schema: :class:`ScoutConfig`, or a line scanner that applies the same checks.
    Until then its reader keeps its own fallback for a bad value, so a problem doesn't say which value applies."""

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
    moved: bool = False,
) -> Setting:
    return Setting(key, kind, default, doc, low, high, choices, nullable, aliases, moved)


_INF = float("inf")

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
    {"glob": "knowledge-base/topics/**", "bytes": 10240},
    {"glob": "knowledge-base/projects/**/archive/**", "bytes": None},
    {"glob": "knowledge-base/projects/*/knowledge/*-decisions*.md", "bytes": 51200},
    {"glob": "knowledge-base/projects/*/knowledge/**", "bytes": 10240},
    {"glob": "knowledge-base/people/**", "bytes": 10240},
    {"glob": "knowledge-base/ontology/**", "bytes": 10240},
    {"glob": "knowledge-base/personal/**", "bytes": 10240},
    {"glob": "knowledge-base/session-log/**", "bytes": 98304},
    {"glob": "knowledge-base/scout-mistake-audit/**", "bytes": 51200},
    {"glob": "knowledge-base/research-queue/**", "bytes": 51200},
    {"glob": "knowledge-base/review-queue/**", "bytes": 51200},
    {"glob": "knowledge-base/projects/*/decision-log/**", "bytes": 51200},
    {"glob": "knowledge-base/projects/*/nav-history/**", "bytes": 51200},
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
    "knowledge-base/projects/*/decision-log.md",
    "knowledge-base/projects/*/decision-log/**",
    "knowledge-base/projects/*/nav-history.md",
    "knowledge-base/projects/*/nav-history/**",
    "knowledge-base/kg-audits/**",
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


def _ints(section: str, doc: str, low: float | None, high: float | None, **defaults: int) -> tuple[Setting, ...]:
    """Several whole-number keys of one section that share a range and a kind of meaning."""
    return tuple(_s(f"{section}.{k}", "int", v, f"{doc}: {k}", low=low, high=high) for k, v in defaults.items())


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
        moved=True,
    ),
    _s(
        "budget.window_hours",
        "int",
        5,
        "hours in the rolling window the budget is counted over",
        low=1,
        aliases=("plan.rate_limit_window_hours", "rate_limit_window_hours"),
        moved=True,
    ),
    _s(
        "budget.skip_at_pct",
        "float",
        80.0,
        "percent of the window's share of the budget at which runs are skipped",
        low=0,
        high=100,
        aliases=("thresholds.skip_threshold_pct", "skip_threshold_pct"),
        moved=True,
    ),
    _s(
        "budget.failure_backoff_minutes",
        "int",
        60,
        "minutes runs wait after a failed run (twice that after a rate limit)",
        low=0,
        aliases=("thresholds.failure_backoff_minutes", "failure_backoff_minutes"),
        moved=True,
    ),
    _s(
        "budget.per_runtime",
        "mapping",
        {},
        "per agent runtime id: run_timeout_minutes, max_tokens_per_day, session_start_seconds (agent_runtimes.limits)",
        moved=True,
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
        moved=True,
    ),
    _s(
        "heartbeat.off_peak_min_gap_minutes",
        "int",
        240,
        "the same floor inside the off-peak window",
        low=0,
        high=10080,
        aliases=("off_peak_min_gap_minutes",),
        moved=True,
    ),
    _s(
        "heartbeat.dreaming_signal_hours",
        "int",
        4,
        "hours since the last dreaming run that count as work for one",
        low=1,
        high=720,
        aliases=("dreaming_signal_hours",),
        moved=True,
    ),
    _s(
        "heartbeat.research_min_gap_hours",
        "int",
        24,
        "hours between heartbeat-launched research runs",
        low=0,
        high=720,
        aliases=("research_min_gap_hours",),
        moved=True,
    ),
    _s(
        "heartbeat.dirty_tree_triggers",
        "bool",
        True,
        "whether uncommitted vault edits count as work",
        aliases=("dirty_tree_triggers",),
        moved=True,
    ),
    _s(
        "off_peak.start",
        "int",
        23,
        "hour the off-peak window starts",
        low=0,
        high=24,
        aliases=("off_peak_start",),
        moved=True,
    ),
    _s(
        "off_peak.end", "int", 6, "hour the off-peak window ends", low=0, high=24, aliases=("off_peak_end",), moved=True
    ),
    # --- updates and upkeep
    _s("auto_update.enabled", "bool", False, "install stable releases on their own (scout.scripts.self_update_run)"),
    _s("auto_update.channel", "str", "stable", "the release channel; only stable is installed"),
    _s("auto_update.soak_hours", "float", 24.0, "hours a release must have been out before it is installed", low=0),
    _s("vault_maintenance.enabled", "bool", True, "weekly `git gc --auto` of the vault (scout.vault_maintenance)"),
    _s("vault_maintenance.interval_days", "int", 7, "days between good maintenance runs", low=1, high=365),
    # --- Scout's own logs (scout.log_retention, a line scanner)
    _s("logs.max_mb", "int", 4, "MB each capped log under .scout-logs may reach", low=1, high=7, moved=True),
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
        moved=True,
    ),
    _s(
        "run_start.hook_timeouts_s.pre_session_data",
        "int",
        180,
        "seconds the pre-session data hook may take",
        low=1,
        high=3600,
        moved=True,
    ),
    _s(
        "run_start.hook_timeouts_s.cc_session_cache",
        "int",
        180,
        "seconds the session-cache hook may take",
        low=1,
        high=3600,
        moved=True,
    ),
    _s(
        "run_start.hook_timeouts_s.materialize_daily_file",
        "int",
        60,
        "seconds making today's action-items file may take",
        low=1,
        high=3600,
        moved=True,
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
        stale_after_days=3,
        running_window_seconds=120,
        pr_refresh_minutes=10,
        pr_fetch_cap=25,
        transcript_window_days=14,
        done_visible_hours=24,
        render_max_per_bucket=15,
    ),
    _s("agent_sessions.use_gh", "bool", True, "agent-session index: ask gh about pull requests"),
    _s(
        "agent_sessions.desktop_support_dir",
        "str",
        None,
        "agent-session index: the desktop app's folder",
        nullable=True,
    ),
    _s("agent_sessions.claude_home", "str", None, "agent-session index: Claude Code's home folder", nullable=True),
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
    # --- the Lab (scout.lab; target_threads, max_proposals_per_run and stale_runs are read by the research phase)
    *_ints("lab", "the Lab", 0, None, target_threads=5, max_proposals_per_run=2, max_open_proposals=10, stale_runs=6),
    _s("lab.experiment_notice_hours", "float", 6.0, "the Lab: default notice before an experiment runs", low=0),
    _s("lab.experiment_cost_cap_usd", "float", 1.0, "the Lab: default model-call cost cap of an experiment", low=0),
    # --- KB lint (scout.kb.lint_config, which also checks each rule)
    _s("kb_lint.mode", "str", "report", "report logs findings; block refuses the commit", choices=("report", "block")),
    _s("kb_lint.path_modes", "list", [], "mode per path: the first matching {glob, mode, …} rule decides"),
    _s("kb_lint.max_line_chars", "int", 1500, "the longest line outside strict files", low=1),
    _s("kb_lint.max_line_chars_strict", "int", 500, "the longest line in strict files", low=1),
    _s(
        "kb_lint.exclude_globs",
        "list",
        ["action-items/archive/**", "**/extracted/**", "knowledge-base/projects/**/archive/**"],
        "paths lint skips",
    ),
    _s(
        "kb_lint.strict_line_globs",
        "list",
        ["action-items/action-items-*.md", "knowledge-base/session-log/**"],
        "paths held to max_line_chars_strict",
    ),
    _s(
        "kb_lint.topic_globs",
        "list",
        ["knowledge-base/topics/**", "knowledge-base/projects/*/knowledge/**"],
        "topic notes",
    ),
    _s("kb_lint.report_exclude_globs", "list", _KB_LINT_REPORT_EXCLUDE, "files `kb lint --report` never ranks"),
    _s("kb_lint.log_globs", "list", _KB_LINT_LOG_GLOBS, "log files, which some rules exclude"),
    _s("kb_lint.budgets", "list", _KB_LINT_BUDGETS, "size budgets: the first matching {glob, bytes} wins"),
    _s("kb_budgets", "mapping", {}, "the vault's own size budgets, {glob: bytes}, checked before kb_lint.budgets"),
    # --- the KB structure check (scout.kb.structure)
    _s("kb_structure.projects_dir", "str", "knowledge-base/projects", "where project folders live"),
    _s("kb_structure.skip_projects", "list", ["archived"], "folders under projects_dir that aren't projects"),
    _s(
        "kb_structure.allowed_dirs",
        "list",
        ["knowledge", "documents", "research", "archive"],
        "subfolders a project folder may hold",
    ),
    _s("kb_structure.page_target_bytes", "int", 8192, "a front page's target size", low=1),
    _s("kb_structure.page_budget_bytes", "int", 15360, "a front page's budget", low=1),
    _s("kb_structure.stale_days", "int", 3, "days after as_of a folder's later commits make its page stale", low=0),
    _s(
        "kb_structure.linked_dirs",
        "list",
        ["knowledge-base/sources", "knowledge-base/topics"],
        "notes there that link to a project count toward its staleness",
    ),
    _s("kb_structure.nightly_max_bytes", "int", 12288, "the largest front page the nightly pass rebuilds", low=1),
    _s("kb_structure.required_sections", "list", _REQUIRED_SECTIONS, "sections every front page has"),
    _s("kb_structure.max_bullet_chars", "int", 300, "the longest entry in a bullet section", low=1),
    _s("kb_structure.max_bullets", "int", 6, "the most entries in a bullet section", low=1),
    _s("kb_structure.bullet_sections", "list", ["Where it stands"], "sections held to the bullet limits"),
    _s("kb_structure.narration_markers", "list", _NARRATION_MARKERS, "run narration a page body mustn't carry"),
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
    _s("instance_name", "str", "", "a probe vault's instance name (agent_runtimes.gate_probe, hook_probe)"),
    _s("schedule", "mapping", {}, "an older vault's schedule block (the schedule lives in .scout-state/schedule.yaml)"),
)

# Sections whose other children belong to someone else: only the keys above are checked in them.
#   plan, thresholds  an older vault's budget block (the aliases above) and other plan state
#   connectors        enabled, inputs.*: bootstrap's and the connectors' own
#   privacy           the privacy policy, read and checked by scout.kb.privacy
#   kb                kb.backend is a name or {kind: name} (scout.kb.backend checks it)
#   agent_runtimes    agent_runtimes.<runtime id>.model, for each registered runtime
OPEN_SECTIONS: Final[frozenset[str]] = frozenset(
    {"plan", "thresholds", "connectors", "privacy", "kb", "agent_runtimes"}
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
    """Something wrong with one key of one file. Never quotes text from the file: only its type, or a number."""

    file: str
    key: str
    message: str

    def __str__(self) -> str:
        return f"{self.file}: {self.key}: {self.message}"


def _type_name(value: object) -> str:
    if value is None:
        return "nothing"
    if isinstance(value, bool):
        return f"{str(value).lower()} (a boolean)"
    if isinstance(value, int | float):
        return f"{_num(value)} (a number)"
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


def check_value(setting: Setting, value: object) -> tuple[object, str]:
    """``(value, "")`` when ``value`` is good for ``setting`` (ints widened to float for a float key), else
    ``(None, why)``. ``None`` is good only for a nullable key."""
    if value is None:
        return (None, "") if setting.nullable else (None, "is empty")
    kind = setting.kind
    good: object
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
        good = float(value) if kind == "float" else value
        number = float(value)
        if (setting.low is not None and number < setting.low) or (setting.high is not None and number > setting.high):
            return None, f"want {setting.describe()}, got {_num(number)}"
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


_TRUE_WORDS: Final = frozenset({"true", "yes", "on"})
_FALSE_WORDS: Final = frozenset({"false", "no", "off"})


def parse_text(setting: Setting, raw: str) -> tuple[object, str]:
    """:func:`check_value` for a value scanned off a line as text (the budget gate's and the heartbeat's
    scanners): a number or a true/false word, then the same checks."""
    word = raw.strip()
    if setting.kind == "bool":
        if word.lower() in _TRUE_WORDS | _FALSE_WORDS:
            return word.lower() in _TRUE_WORDS, ""
        return None, f"want {setting.describe()}"
    if setting.kind == "int":
        try:
            return check_value(setting, int(word))
        except ValueError:
            return None, f"want {setting.describe()}"
    if setting.kind == "float":
        try:
            number = float(word)
        except ValueError:
            return None, f"want {setting.describe()}"
        if number != number or number in (_INF, -_INF):  # nan and inf are not settings
            return None, f"want {setting.describe()}"
        return check_value(setting, number)
    return check_value(setting, word)


# ----- the typed view -----------------------------------------------------------------------------------------


class UnknownSettingError(KeyError):
    """Code asked for a key :data:`SCHEMA` doesn't define: add it there (one type, one default)."""


class ScoutConfig:
    """The vault's settings, each of its declared type. Build it with :func:`load`; never mutate what it gives."""

    def __init__(
        self, file: str, values: Mapping[str, object], set_by_vault: Iterable[str], problems: Iterable[Problem]
    ):
        self.file = file
        self._values = dict(values)
        self._set = frozenset(set_by_vault)
        self.problems: tuple[Problem, ...] = tuple(problems)

    def _get(self, key: str, *kinds: Kind) -> object:
        setting = BY_KEY.get(key)
        if setting is None:
            raise UnknownSettingError(key)
        if setting.kind not in kinds:
            raise TypeError(f"{key} is a {setting.kind} setting, not {' or '.join(kinds)}")
        return self._values[key]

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
        value = self._get(key, "int")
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
        value = self._get(key, "str")
        assert value is None or isinstance(value, str)
        return value

    def get_list(self, key: str) -> list[object]:
        value = self._get(key, "list")
        assert isinstance(value, list)
        return copy.deepcopy(value)

    def get_mapping(self, key: str) -> dict[str, object]:
        value = self._get(key, "mapping")
        assert isinstance(value, dict)
        return copy.deepcopy(value)


def build(layer: Mapping[str, object], file: str) -> ScoutConfig:
    """Check ``layer`` (the vault's file as a mapping) against the schema; every key gets a typed value."""
    problems: list[Problem] = []
    found: dict[str, object] = {}  # canonical or alias key -> the good value written there

    def walk(node: Mapping[str, object], prefix: str) -> None:
        for raw_key, value in node.items():
            if not isinstance(raw_key, str):  # YAML allows `1: x` or `true: x`; the typing doesn't say so
                problems.append(Problem(file, f"{prefix}{raw_key!r}", "a key must be text; ignored"))
                continue
            key = f"{prefix}{raw_key}"
            setting = _BY_ANY_KEY.get(key)
            if setting is not None:
                if value is None and not setting.nullable:
                    continue  # `key:` with nothing after it: unset
                good, why = check_value(setting, value)
                if why:
                    applies = (
                        f"using {_shown_default(setting)}" if setting.moved else "its reader applies its own fallback"
                    )
                    problems.append(Problem(file, key, f"{why}; {applies}"))
                else:
                    found[key] = good
            elif key in SECTIONS:
                if value is None:
                    continue  # an empty section
                if isinstance(value, dict):
                    walk(value, f"{key}.")
                else:
                    problems.append(Problem(file, key, f"want a mapping, got {_type_name(value)}; using the defaults"))
            elif prefix.rstrip(".") not in OPEN_SECTIONS:
                problems.append(Problem(file, key, "unknown key; ignored"))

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
# isn't cached (scout.config's racy-clean rule), so a rewrite in a long-lived process is always seen.
_CACHE: dict[tuple[str, object, tuple[str, str]], ScoutConfig] = {}
_CACHE_MAX: Final = 16
# Each problem is printed once per process, however often the file is built (a racily new file is built each time).
_WARNED: set[str] = set()


def clear_cache() -> None:
    """Forget every built config and every warning given (tests). A changed file never needs this."""
    _CACHE.clear()
    _WARNED.clear()


def load(data_dir: Path | None = None, *, warn: bool = True) -> ScoutConfig:
    """The vault's settings, built once per process (per version of the file). Never raises.

    ``warn``: print each problem to stderr the first time this version of the file is built. A caller that shows
    the problems itself (the doctor) passes False.
    """
    from scout import config as raw_config
    from scout import paths

    path = paths.config_path(data_dir)
    env = (os.environ.get("SCOUT_USER_EMAIL", ""), os.environ.get("SCOUT_USER_TIMEZONE", ""))
    stat = raw_config.stable_stat_key(path)
    cache_key = (str(path), stat, env)
    if stat is not None and (hit := _CACHE.get(cache_key)) is not None:
        return hit
    cfg = build(raw_config.vault_layer(data_dir), str(path))
    if warn:
        for problem in cfg.problems:
            if (line := f"scout-config: {problem}") not in _WARNED:
                _WARNED.add(line)
                print(line, file=sys.stderr)
    if stat is not None:
        _CACHE[cache_key] = cfg
        for oldest in list(_CACHE)[:-_CACHE_MAX]:
            _CACHE.pop(oldest, None)
    return cfg
