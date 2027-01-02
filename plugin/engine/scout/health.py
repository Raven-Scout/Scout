"""Run health: one read-only evaluator for "is Scout actually running?" (design D1).

Every surface (``scoutctl health``, the doctor block, the app, push
notifications) asks this module instead of re-deriving the verdict. It reads the
on-disk run ledger (``.scout-logs/run-outcomes.jsonl``, written by
``run-outcome.sh``) and, when there is no ledger at all, the newest run log. It
never writes anything.
"""

from __future__ import annotations

import json
import os
import platform
import re
import subprocess
from bisect import bisect_right
from collections import Counter
from collections.abc import Collection, Mapping
from dataclasses import dataclass, replace
from datetime import UTC, datetime, time, timedelta, tzinfo
from itertools import takewhile
from pathlib import Path
from typing import Any

from scout import health_groups, run_state
from scout import pause as owner_pause
from scout import run_id as run_ids
from scout.config import config_load_problem, resolve_timezone
from scout.engine_checkout import WORKTREES_HINT, checkout_state
from scout.errors import ConfigError
from scout.health_groups import check_of, classify
from scout.plural import agree, count, last_runs_were_skipped, noun, the_last, were
from scout.schedule import OnMissPolicy, Schedule, SlotRuntime, SlotType, load_schedule
from scout.scripts.rate_limit_reset import LOG_TAIL_BYTES, reset_from_log
from scout.update_outcomes import UpdateOutcome
from scout.update_outcomes import read as read_updates

SEVERITY_ORDER = {"note": 0, "yellow": 1, "red": 2}
SKIP_OUTCOMES = frozenset(
    {
        "skipped_lock",
        "skipped_budget",
        "skipped_redundant",
        "skipped_lease",
        "skipped_gates",
        "skipped_sandbox",
        "skipped_runtime",
        # Not a skip, but no run yet either: the run lost its wait for the session lock and was queued
        # (scout.run_queue). The queued run writes its own row when it runs; a row that never gets one expired.
        "queued",
    }
)
# A run skipped because the gate probe found claude not loading Scout's hooks (spec 2026-11-13 §3.5).
GATES_SKIP = "skipped_gates"
# A run skipped because the write sandbox expected on this machine couldn't be set up (spec 2026-11-15 §8).
SANDBOX_SKIP = "skipped_sandbox"
BUDGET_SKIP = "skipped_budget"
# A run skipped because `scoutctl agent-runtime check` refused its agent runtime (spec 2026-11-13 §8.3).
RUNTIME_SKIP = "skipped_runtime"
# A vault linked to Agnes skips a run it can't take the Repository Writer Lease
# for (R2): failure_class lease_held (Agnes holds it) or lease_unavailable.
LEASE_SKIP = "skipped_lease"
LEASE_UNAVAILABLE_RED = 3

LEDGER_NAME = "run-outcomes.jsonl"
LOCK_SKIP_THRESHOLD = 3
LOCK_SKIP_WINDOW = timedelta(hours=24)
# How long a run whose protected files the integrity check had to put back keeps health red (spec 2026-11-15 §13):
# the restore fixed the vault, but the owner should look at what that run did.
INTEGRITY_WINDOW = timedelta(days=7)
# Runs that fail, succeed, then fail again never form a trailing streak, so
# runs.failing clears on every success between them. This many failed runs in
# the window, with a success after the first of them, is a pattern of its own.
RECURRING_FINDING_ID = "runs.recurring"
# Two days, not one: failures about twice a day can leave one inside any 24 h.
RECURRING_FAILURE_THRESHOLD = 3
RECURRING_FAILURE_WINDOW = timedelta(hours=48)
# A Claude usage limit that named its reset: runs wait for it (#424).
PAUSED_FINDING_ID = "runs.paused"
OWNER_PAUSED_FINDING_ID = "runs.paused_by_owner"  # scoutctl pause, not a usage limit
# A run that failed today whose schedule hasn't finished since (UI audit R1). The trailing streak
# (runs.failing) clears on any later success, so a failed morning briefing followed by a clean
# consolidation read "healthy" all day; this keeps it yellow until that schedule itself finishes.
FAILED_TODAY_FINDING_ID = "runs.failed_today"
# The newest run exited 0 in under a minute with nothing committed in its window. Exit 0 only says the session
# ended: one that stopped before doing its work (the v0.18.19 KB gate's took one denied Bash call to mean "Bash is
# off" and quit after 28 s) is green under every other finding. Every scheduled run commits its session-log row.
HOLLOW_FINDING_ID = "runs.hollow_ok"
HOLLOW_MAX_S = 60

# Runner log filename prefixes written under <vault>/.scout-logs/ by the cat-1b
# runners (run-scout.sh / run-dreaming.sh / run-research.sh / run-respond.sh).
_RUN_LOG_GLOBS = ("scout-*.log", "dreaming-*.log", "research-*.log", "respond-*.log")

# The Claude CLI's own auth-error phrasing, anchored at the start of a line, so a
# session that merely *writes about* a 401 or quotes one of these errors can't
# trip a detector. scout.run_failure judges a failed run by it. Shared verbatim, as a
# POSIX ERE, by templates/scripts/claude-with-retry.sh.tmpl (AUTH_PATTERNS) and
# templates/scripts/run-outcome.sh.tmpl (AUTH_RE), which fall back on it when the
# engine can't answer, so a rejected login still alerts; a test keeps the three equal.
# Written so Python's re (with MULTILINE) reads it the same way grep -E does.
CLI_AUTH_FAILURE_ERE = (
    "^(Failed to authenticate([.:]|$)"
    "|Invalid authentication credentials"
    "|API Error: 40[13]"
    "|OAuth (session|token)( has)? expired"
    "|Not logged in)"
)

# Rejected-Claude-credential signatures: the retry wrapper's own banner, or the
# CLI's raw error (pre-0.8.0 runners never wrote the banner).
_AUTH_FAILURE_RE = re.compile(r"=== Authentication failure \(HTTP 401/403\)|" + CLI_AUTH_FAILURE_ERE, re.MULTILINE)

# Cloudflare's bot-challenge page in front of the API. The CLI reports it as
# "Failed to authenticate. API Error: 403 Attention Required! | Cloudflare", which the
# auth pattern above matches, but no credential was rejected: telling the user to log in
# again would be wrong. Same string as scout.run_failure.EDGE_CHALLENGE_PATTERN.
_EDGE_CHALLENGE_RE = re.compile(r"API Error: 403 Attention Required! \| Cloudflare")

_AUTH_FIX = "Open Terminal and run: claude auth login (or scoutctl auth setup-token for unattended runs)"

# The line that names a failed run's error, per ledger failure class, best first (#445). Each is
# a narrower cut of scout.run_failure's class pattern (a test holds every pick to it), aimed at the
# CLI's own message rather than the runner's banners, which repeat or merely name the class.
#
# Each pattern must match at the START of a (stripped) line, in the shape Claude Code, git or the
# retry wrapper prints. The log also holds the session's own output, which can quote vault notes,
# so a line that merely mentions a limit or a lock is never quoted (C8 review: a model line
# "Drafting reply about <note>: …hit your monthly limit, resets in May" used to come out verbatim).
_ERR = r"(?:Error: )?"
_NET_CODES = r"(?:ENOTFOUND|ECONNRESET|ECONNREFUSED|ETIMEDOUT|ConnectionRefused|FailedToOpenSocket)"
_NET_STREAM = (
    r"(?:Stream idle timeout|Connection closed mid-response|(?:The )?socket connection was closed unexpectedly)"
)
FAILURE_LINE_RES: dict[str, tuple[re.Pattern[str], ...]] = {
    "oauth_expired": (re.compile(CLI_AUTH_FAILURE_ERE),),
    # The sign-in race (run_failure.AUTH_RACE_PATTERN), when Claude Code's sentence opens the line. That line
    # names the account's email, which failure_line() writes as <email>.
    "auth_race": (
        re.compile(
            _ERR + r"(?:(?:Claude Code )?couldn.{1,3}t verify your sign-in with Anthropic yet"
            r"|Claude Code .{0,80}?sign-in token was still being refreshed)"
        ),
    ),
    # An account or organization that may not use Claude Code (run_failure.NO_ACCESS_PATTERN).
    "no_access": (
        re.compile(
            r"(?:(?:API )?Error: )?(?:Your (?:account|organization) does not have access to Claude(?: Code)?"
            r"|Your organization has disabled Claude subscription access)"
            r"|Your account is on hold and can.{1,3}t (?:use|sign in to) Claude Code"
        ),
    ),
    # Claude Code's managed-settings gate (run_failure.ORG_SETTINGS_PATTERN). The line goes on to name the
    # organization, so failure_line() quotes only what is matched here (_MATCH_ONLY_CLASSES).
    "org_settings": (
        re.compile(
            _ERR + r"Claude Code (?:is still loading your organization.{1,3}s settings"
            r"|couldn.{1,3}t load your organization.{1,3}s settings"
            r"(?: \(timed out\)|: Anthropic (?:returned an error|asked it to retry shortly))"
            r"|couldn.{1,3}t reach Anthropic to load your organization.{1,3}s settings)"
        ),
    ),
    "network": (
        re.compile(
            r"(?:API Error: .{0,80}?(?:" + _NET_CODES + r"|socket hang up|Connection error|" + _NET_STREAM + r")"
            r"|" + _NET_STREAM + r"|socket hang up"
            # Bun's error object, one field per line: `code: "ConnectionRefused",`
            r'|code: "' + _NET_CODES + r'"'
            r"|" + _ERR + r"(?:getaddrinfo |connect |read )?" + _NET_CODES + r"\b"
            r"|API Error: (?:500 |Can.t reach the API server|Your computer went to sleep mid-response)"
            r"|(?:Failed to authenticate\. )?API Error: 403 Attention Required! \| Cloudflare)",
            re.IGNORECASE,
        ),
    ),
    "git_lock": (re.compile(r"(?:fatal|error): .{0,240}?\b(?:index|HEAD)\.lock\b"),),
    "rate_limited": (
        re.compile(
            _ERR + r"(?:You(?:'ve| have) (?:hit|reached) your\b.{0,40}?\blimit"
            r"|Claude (?:AI )?usage limit reached"
            # "5-hour limit reached ∙ resets 1am", "Opus weekly limit reached ∙ resets Mon"
            r"|(?:(?:\d+-hour|weekly|daily|session|Opus|Sonnet|Haiku)\s+){0,2}limit reached\s*[·∙•|-]\s*resets)",
            re.IGNORECASE,
        ),
        re.compile(r"(?:API )?Error: (?:429|529)\b|API Error: .{0,40}?(?:overloaded|too many requests)", re.IGNORECASE),
    ),
    # claude's cap message, or the engine's line when the retry wrapper withheld a retry (#561).
    "budget": (re.compile(_ERR + r"Exceeded USD budget|budget spent.{0,8}no retry", re.IGNORECASE),),
}
FAILURE_LINE_MAX = 300
# An address in a quoted error line (the sign-in race names the account) reaches the app and diagnostics
# bundles as <email>: it never helps read the error.
_EMAIL_RE = re.compile(r"[A-Za-z0-9._%+-]+@[A-Za-z0-9-]+(?:\.[A-Za-z0-9-]+)*\.[A-Za-z]{2,}")


def iso_z(dt: datetime) -> str:
    """Format ``dt`` as ``2026-10-11T08:00:00Z`` (UTC, seconds precision)."""
    return dt.astimezone(UTC).strftime("%Y-%m-%dT%H:%M:%SZ")


def _iso_or_none(dt: datetime | None) -> str | None:
    return iso_z(dt) if dt is not None else None


@dataclass(frozen=True)
class OutcomeRow:
    slot: str
    mode: str
    started_at: datetime
    finished_at: datetime
    exit_code: int
    failure_class: str
    outcome: str  # normalised: ok | failed | a SKIP_OUTCOMES member
    log: str | None
    commits_in_window: int | None
    newest_commit: str | None
    # When a `rate_limited` run's usage limit lifts, as the log named it (#407).
    resets_at: datetime | None = None
    # Whether the session ran in the write sandbox (Phase 1c): enforced | unavailable | off | conflict | failed;
    # None for rows from runners that predate it.
    sandbox: str | None = None
    # When sandbox is "off": "env" (SCOUT_RUN_SANDBOX) or "switch" (scoutctl sandbox off).
    sandbox_source: str | None = None
    # The post-run integrity check: clean | restored | unrestored | error | unchecked; None for older runners.
    integrity: str | None = None
    # Wall-clock length, and length in awake time (time the host slept doesn't count); None for older runners.
    duration_s: int | None = None
    awake_s: int | None = None
    # The agent runtime that ran the session (spec 2026-11-13 §8.2), e.g. "claude-code".
    agent_runtime: str | None = None
    # Why the run is on claude-code instead of the runtime it was set to: "resolve_failed"; None when it isn't.
    agent_runtime_fallback: str | None = None
    # Why the runtime was refused (skipped_runtime only): the check's code, or the runner's local_unresolved.
    runtime_refusal: str | None = None
    # Tool calls the runtime denied in this run (its events file, plan 2F.1): Scout's pre-tool gate and the runtime's
    # own permission engine together. None when there were none, and for Claude Code, which keeps no events file.
    denied_actions: int | None = None
    # The model the runner passed to the agent (scoutctl model resolve).
    model: str | None = None
    # Which runner wrote the row (scout | dreaming | research) and what started it
    # (schedule | heartbeat | manual | event: a connector-event trigger).
    runner: str | None = None
    trigger: str | None = None
    # How the run signed in to Claude: login | token (a stored long-lived token) | environment (the user's
    # CLAUDE_CODE_OAUTH_TOKEN); why it isn't the login, when the wrapper says (spec 2026-12-08 §6.1); and how many
    # claude.ai connector tools it was offered, and claude.ai servers still connecting or needing auth (counted
    # from its transcript). None for rows from older runners.
    sign_in: str | None = None
    sign_in_reason: str | None = None
    claude_ai_tools: int | None = None
    claude_ai_servers: int | None = None
    # Why the budget gate skipped the run (skipped_budget only, #919): a limit that lifts by itself (usage_limit,
    # rate_limit, recent_failure) or a cap the owner set (cost_cap, token_cap), or the owner's
    # pause (paused). None for rows from older runners.
    skip_reason: str | None = None
    # When a run the queue started (#936) first asked for the session lock: its `queued` row's start. None for a run
    # that was never queued, and for rows from older runners.
    queued_since: datetime | None = None
    # The pre-session hooks stopped at their time budget (#922; scout.run_start): the run went on with what they
    # left from earlier runs. Empty when none was, and for rows from older runners.
    hook_timeouts: tuple[str, ...] = ()
    # The run's id (SCOUT_RUN_ID, #941), which its events in run-events.jsonl carry too. None for older runners.
    run_id: str | None = None
    # The brain file the session was given, as it was just before it started: its SHA-256 and size in bytes; and the
    # plugin version (#930; scout.run_start.brain_stamp). None when no session started, and for older runners.
    brain_sha256: str | None = None
    brain_bytes: int | None = None
    plugin_version: str | None = None
    # Whether the retry wrapper resumed the run from its commits after an attempt died midway (#937), and how many
    # commits that attempt had made. False / None when it wasn't resumed, and for rows from older runners.
    resumed: bool = False
    resume_commits: int | None = None
    # The commits of a run that died partway (failure_class interrupted, #1181; scout.lost_runs, which wrote its row):
    # the next run of its slot continues from them. None for any other row, and when they couldn't be counted.
    lost_commits: int | None = None


@dataclass(frozen=True)
class Finding:
    id: str
    severity: str  # "yellow" | "red" | "note"
    since: datetime | None
    summary: str
    fix: str
    source: str  # "ledger" | "log" | "schedule" | "events" | "git" | "token" | "config" | "state"
    # A failed run's own error line, verbatim (#445): what Claude Code or git said, not the class.
    detail: str | None = None
    # Absolute path of that run's log, when it is still on disk.
    log: str | None = None
    # When a usage-limit pause lifts (runs.paused), or the owner's own (runs.paused_by_owner).
    until: datetime | None = None
    # A stable code for why, where clients word a finding by its cause rather than its kind; None for most.
    # ASLEEP_SKIP_CAUSE: a Skip schedule's run dropped because the Mac was asleep (slot.asleep_skipped, and a
    # slot.stale whose runs were dropped that way). VAULT_WORDS_CAUSE: an engine push refused because the branch
    # held words from the vault (the names or vault-content check), so clients may say so. agent_runtime.refused: the
    # newest refusal's code (agent_runtimes.check.REFUSAL_CODES, or the runner's local_unresolved).
    cause: str | None = None
    # Who has to act, and the fix as a verb the app turns into a button (scout.health_groups). A producer sets
    # them when its data decides; build_report fills in the rest from the table and sets severity to match.
    group: str | None = None
    action: dict[str, str | None] | None = None

    def to_dict(self) -> dict:
        return {
            "id": self.id,
            "check": check_of(self.id),
            "group": self.group,
            "action": self.action,
            "severity": self.severity,
            "since": _iso_or_none(self.since),
            "summary": self.summary,
            "fix": self.fix,
            "source": self.source,
            "detail": self.detail,
            "log": self.log,
            "until": _iso_or_none(self.until),
            "cause": self.cause,
        }


@dataclass(frozen=True)
class SlotStatus:
    key: str
    type: str
    # The newer of the slot's dispatch and its last session end, as
    # .scout-state/last-fire.json records it (schedule_tick folds the Stop
    # hook's session-end rows into it), so usually just before a run's finish.
    last_fire: datetime | None
    last_outcome: OutcomeRow | None

    def to_dict(self) -> dict:
        last = self.last_outcome
        return {
            "key": self.key,
            "type": self.type,
            "last_fire": _iso_or_none(self.last_fire),
            "last_outcome": None
            if last is None
            else {
                "outcome": last.outcome,
                "finished_at": iso_z(last.finished_at),
                "failure_class": last.failure_class,
            },
        }


@dataclass(frozen=True)
class RunHealth:
    severity: str  # "green" | "yellow" | "red"
    findings: tuple[Finding, ...]
    evaluated_at: datetime
    last_ok_at: datetime | None
    slots: tuple[SlotStatus, ...] = ()

    @property
    def exit_code(self) -> int:
        return {"green": 0, "yellow": 1, "red": 2}[self.severity]

    def to_dict(self) -> dict:
        return {
            "severity": self.severity,
            "evaluated_at": iso_z(self.evaluated_at),
            "last_ok_at": _iso_or_none(self.last_ok_at),
            "findings": [f.to_dict() for f in self.findings],
            "slots": [s.to_dict() for s in self.slots],
        }


def _opt_int(value: object) -> int | None:
    try:
        return None if value is None else int(value)  # type: ignore[call-overload]
    except (TypeError, ValueError):
        return None


def _opt_epoch(value: object) -> datetime | None:
    seconds = _opt_int(value)
    if seconds is None:
        return None
    try:
        return datetime.fromtimestamp(seconds, UTC)
    except (OverflowError, OSError, ValueError):
        return None


def _parse_row(obj: object) -> OutcomeRow | None:
    if not isinstance(obj, dict):
        return None
    slot = obj.get("slot") or obj.get("mode")
    if not slot:
        return None
    try:
        started = datetime.fromtimestamp(int(obj["started_at"]), UTC)
        finished = datetime.fromtimestamp(int(obj["finished_at"]), UTC)
        exit_code = int(obj["exit_code"])
    except (KeyError, TypeError, ValueError, OverflowError, OSError):
        return None
    outcome = _member(obj.get("outcome"), {"ok", "failed"} | SKIP_OUTCOMES)
    if outcome is None:
        outcome = "ok" if exit_code == 0 else "failed"
    log = obj.get("log")
    commit = obj.get("newest_commit")
    return OutcomeRow(
        slot=str(slot),
        mode=str(obj.get("mode") or slot),
        started_at=started,
        finished_at=finished,
        exit_code=exit_code,
        failure_class=_failure_class(obj.get("failure_class")),
        outcome=outcome,
        log=_log_name(log),
        commits_in_window=_opt_int(obj.get("commits_in_window")),
        newest_commit=_opt_token(commit, _COMMIT_RE),
        resets_at=_opt_epoch(obj.get("resets_at")),
        sandbox=str(obj["sandbox"]) if isinstance(obj.get("sandbox"), str) else None,
        sandbox_source=str(obj["sandbox_source"]) if isinstance(obj.get("sandbox_source"), str) else None,
        integrity=str(obj["integrity"]) if isinstance(obj.get("integrity"), str) else None,
        duration_s=_opt_nonneg(obj.get("duration_s")),
        awake_s=_opt_nonneg(obj.get("awake_s")),
        agent_runtime=_opt_token(obj.get("agent_runtime"), _RUNTIME_RE),
        agent_runtime_fallback=_member(obj.get("agent_runtime_fallback"), _RUNTIME_FALLBACKS),
        runtime_refusal=_opt_token(obj.get("runtime_refusal"), _FAILURE_CLASS_RE),
        denied_actions=_opt_nonneg(obj.get("denied_actions")) or None,
        model=_opt_token(obj.get("model"), _MODEL_RE),
        runner=_member(obj.get("runner"), _RUNNERS),
        trigger=_member(obj.get("trigger"), _TRIGGERS),
        queued_since=_opt_epoch(obj.get("queued_since")),
        run_id=_opt_token(obj.get("run_id"), run_ids.RUN_ID_RE),
        sign_in=_member(obj.get("sign_in"), _SIGN_INS),
        sign_in_reason=_opt_token(obj.get("sign_in_reason"), _FAILURE_CLASS_RE),
        claude_ai_tools=_opt_nonneg(obj.get("claude_ai_tools")),
        claude_ai_servers=_opt_nonneg(obj.get("claude_ai_servers")),
        skip_reason=_member(obj.get("skip_reason"), BUDGET_SKIP_REASONS),
        hook_timeouts=_hook_names(obj.get("hook_timeouts")),
        brain_sha256=_opt_token(obj.get("brain_sha256"), _SHA256_RE),
        brain_bytes=_opt_nonneg(obj.get("brain_bytes")),
        plugin_version=_opt_token(obj.get("plugin_version"), _VERSION_RE),
        resumed=obj.get("resumed") is True,
        resume_commits=_opt_nonneg(obj.get("resume_commits")) if obj.get("resumed") is True else None,
        lost_commits=_opt_nonneg(obj.get("lost_commits")),
    )


# The pre-session hooks a row can name (scout.run_start.HOOK_NAMES; run-outcome.sh checks the same list).
_HOOKS = ("kb_pre_filter", "pre_session_data", "cc_session_cache", "materialize_daily_file")


def _hook_names(value: object) -> tuple[str, ...]:
    if not isinstance(value, list):
        return ()
    return tuple(h for h in _HOOKS if h in {v for v in value if isinstance(v, str)})


def _member(value: object, allowed: Collection[str]) -> str | None:
    """*value* when it is one of the *allowed* strings, else None. A hand-edited row can hold a list
    or an object where a string belongs: ``in`` a set would raise on it, and fail every reader."""
    return value if isinstance(value, str) and value in allowed else None


# The same shapes run-outcome.sh writes, so a hand-edited row can't carry free text into a client.
_RUNTIME_RE = re.compile(r"[a-z0-9][a-z0-9-]{0,40}")
_RUNTIME_FALLBACKS = ("resolve_failed",)
# What run health says for a refusal code (agent_runtimes.check.REFUSAL_CODES). A code without words here gets the
# finding's general sentence.
_REFUSAL_WHY = {
    "endpoint_unavailable": "the model server on this machine wasn't answering, or its settings are wrong",
    "local_settings_conflict": "a Claude Code settings file names another model or server, or couldn't be read",
    "model_not_local": "the model server on this machine didn't confirm that it runs the model itself",
    "local_target_changed": "a setting names another local model or server than the one you agreed to",
    "provider_not_consented": "you haven't agreed to its model provider for this vault",
    "local_unresolved": "it is set to a model on this machine, or may be, and Scout couldn't read that setting",
    "sandbox_not_enforced": "the run wasn't inside Scout's write sandbox",
}
_MODEL_RE = re.compile(r"[a-z0-9][a-z0-9._:\-]{0,80}")
_RUNNERS = frozenset({"scout", "dreaming", "research", "respond"})
_TRIGGERS = frozenset({"schedule", "heartbeat", "manual", "event"})
_SIGN_INS = frozenset({"login", "token", "environment"})
# The reasons a budget skip records (budget_check's codes, and the runner's token_cap).
BUDGET_CHECK_FAILED = "check_failed"  # the check crashed or never started: it decided nothing
BUDGET_SKIP_REASONS = frozenset(
    {"usage_limit", "rate_limit", "recent_failure", "cost_cap", "token_cap", "paused", BUDGET_CHECK_FAILED}
)
# A failure class is a snake_case code; a run log is a bare file name under .scout-logs/; a commit is hex.
_FAILURE_CLASS_RE = re.compile(r"[a-z][a-z0-9_]{0,63}")
_LOG_NAME_RE = re.compile(r"[A-Za-z0-9][A-Za-z0-9._-]{0,120}\.log")
_COMMIT_RE = re.compile(r"[0-9a-f]{7,40}")
_SHA256_RE = re.compile(r"[0-9a-f]{64}")
_VERSION_RE = re.compile(r"[0-9][0-9A-Za-z.+-]{0,40}")


# A failure class that isn't a code (a forged or hand-edited row): never free text, and never a class the code acts
# on. run_ledger's and diagnostics' own allow-lists both read it as odd (null / "<other>").
OTHER_FAILURE_CLASS = "<other>"


def _failure_class(value: object) -> str:
    """The row's failure class; "" when it has none, ``OTHER_FAILURE_CLASS`` when it isn't a code."""
    if value is None or value == "":
        return ""
    return value if isinstance(value, str) and _FAILURE_CLASS_RE.fullmatch(value) else OTHER_FAILURE_CLASS


def _log_name(value: object) -> str | None:
    """The row's run log as a bare file name under .scout-logs/ (the runner writes its basename), or None."""
    if not isinstance(value, str) or not value:
        return None
    return _opt_token(Path(value).name, _LOG_NAME_RE)


def _opt_nonneg(value: object) -> int | None:
    n = _opt_int(value) if not isinstance(value, bool) else None
    return n if n is not None and n >= 0 else None


def _opt_token(value: object, pattern: re.Pattern[str]) -> str | None:
    return value if isinstance(value, str) and pattern.fullmatch(value) else None


def read_outcomes(vault: Path) -> list[OutcomeRow]:
    """Read the run ledger in file order, skipping malformed rows."""
    path = vault / ".scout-logs" / LEDGER_NAME
    try:
        text = path.read_text(encoding="utf-8", errors="replace")
    except OSError:
        return []
    rows: list[OutcomeRow] = []
    for line in text.splitlines():
        line = line.strip()
        if not line:
            continue
        try:
            obj = json.loads(line)
        except ValueError:
            continue
        row = _parse_row(obj)
        if row is not None:
            rows.append(row)
    return rows


def _tail_text(path: Path, *, max_bytes: int = 65536) -> str:
    """Return the trailing ``max_bytes`` of ``path`` decoded as UTF-8 ("" on error)."""
    try:
        with path.open("rb") as f:
            size = path.stat().st_size
            if size > max_bytes:
                f.seek(-max_bytes, os.SEEK_END)
            data = f.read()
    except OSError:
        return ""
    return data.decode("utf-8", errors="replace")


# Classes whose line carries a name after the error itself (the organization's): only the match is quoted.
_MATCH_ONLY_CLASSES = frozenset({"no_access", "org_settings"})


def failure_line(log: Path, failure_class: str) -> str | None:
    """The newest line in ``log``'s tail that names its ``failure_class`` error, or None.

    Patterns are tried best first and must open the line; runner banners (``=== … ===``)
    never count, so the line is the CLI's own words, never the session's prose. Read over
    the same tail run-outcome.sh classifies.
    """
    patterns = FAILURE_LINE_RES.get(failure_class, ())
    if not patterns:
        return None
    lines = [ln.strip() for ln in _tail_text(log, max_bytes=LOG_TAIL_BYTES).splitlines()]
    lines = [ln for ln in lines if ln and not ln.startswith("===")]
    for pattern in patterns:
        # match(), not search(): the error shape must open the line (see FAILURE_LINE_RES).
        hit = next((ln for ln in reversed(lines) if pattern.match(ln)), None)
        if hit:
            if failure_class in _MATCH_ONLY_CLASSES and (m := pattern.match(hit)):
                hit = m.group(0)
            hit = _EMAIL_RE.sub("<email>", _home_relative(hit))
            return hit if len(hit) <= FAILURE_LINE_MAX else hit[: FAILURE_LINE_MAX - 1] + "…"
    return None


def _home_relative(text: str) -> str:
    """``text`` with the user's home directory written as ``~`` (a git lock error names the vault's path)."""
    try:
        home = str(Path.home())
    except RuntimeError:
        return text
    return text.replace(home + "/", "~/") if home and home != "/" else text


def _run_log(vault: Path, row: OutcomeRow) -> Path | None:
    """``row``'s log under .scout-logs/, when it is still on disk."""
    if not row.log:
        return None
    path = vault / ".scout-logs" / row.log
    return path if path.is_file() else None


def with_log_reset(rows: list[OutcomeRow], vault: Path) -> list[OutcomeRow]:
    """Fill each agent runtime's newest failure's missing usage-limit reset from its log (#445).

    Runners before #407 recorded no ``resets_at``; their logs still name it. The
    reset is read against the run's own end, so a bare "resets 2pm" is that run's 2pm.
    """
    filled: dict[int, OutcomeRow] = {}
    for runtime in {row_runtime(r) for r in rows}:
        failed = _runtime_failures(rows, runtime)
        newest = failed[-1] if failed else None
        if newest is None or newest.failure_class != "rate_limited" or newest.resets_at is not None:
            continue
        log = _run_log(vault, newest)
        if (reset := reset_from_log(log, now=newest.finished_at) if log else None) is not None:
            filled[id(newest)] = replace(newest, resets_at=reset)
    return [filled.get(id(r), r) for r in rows]


def _log_auth_finding(vault: Path) -> Finding | None:
    """Fallback for vaults without a ledger: did the newest run log end on a 401/403?"""
    logs_dir = vault / ".scout-logs"
    if not logs_dir.is_dir():
        return None
    candidates: list[Path] = []
    for pat in _RUN_LOG_GLOBS:
        candidates.extend(logs_dir.glob(pat))
    if not candidates:
        return None
    try:
        latest = max(candidates, key=lambda p: p.stat().st_mtime)
    except OSError:
        return None
    # The challenge line is the CLI's auth wording too; drop it, so a real 401 on a retry still counts.
    tail = "\n".join(ln for ln in _tail_text(latest).splitlines() if not _EDGE_CHALLENGE_RE.search(ln))
    if not _AUTH_FAILURE_RE.search(tail):
        return None
    return Finding(
        id="auth.expired",
        severity="red",
        since=None,
        summary=(
            "Scout can't run: your Claude login expired. "
            f"The newest run log ({latest.name}) ended on an authentication failure."
        ),
        fix=_AUTH_FIX,
        source="log",
        detail=failure_line(latest, "oauth_expired"),
        log=str(latest),
    )


def _last_ok_at(rows: list[OutcomeRow]) -> datetime | None:
    oks = [r.finished_at for r in rows if r.outcome == "ok"]
    return max(oks) if oks else None


def _trailing_failures(rows: list[OutcomeRow]) -> list[OutcomeRow]:
    """The failed runs since the newest non-skip run that wasn't a failure, oldest first."""
    failed: list[OutcomeRow] = []
    for r in reversed(rows):
        if r.outcome in SKIP_OUTCOMES:
            continue
        if r.outcome != "failed":
            break
        failed.append(r)
    return failed[::-1]


# A row that names no runtime is from a runner that only knew Claude Code (budget_check.row_runtime).
CLAUDE_RUNTIME = "claude-code"


def row_runtime(row: OutcomeRow) -> str:
    """The agent runtime a run used."""
    return row.agent_runtime or CLAUDE_RUNTIME


def _runtime_failures(rows: list[OutcomeRow], runtime: str) -> list[OutcomeRow]:
    """:func:`_trailing_failures` of the runs on ``runtime`` alone."""
    return _trailing_failures([r for r in rows if row_runtime(r) == runtime])


def signs_in_to_claude(row: OutcomeRow) -> bool:
    """Whether the run signed in to Claude, so how it ended says something about that login. A row that names no
    runtime is from a runner that only knew Claude Code."""
    from scout.agent_runtimes import registry

    return row.agent_runtime is None or row.agent_runtime in registry.ANTHROPIC_RUNTIMES


def _claude_scheduled(vault: Path) -> bool:
    """Whether a slot this machine runs is set to Claude. True when the settings can't be read."""
    from scout.agent_runtimes import registry
    from scout.agent_runtimes.resolve import default_runtime

    loaded = _load_schedule(vault)
    if loaded is None:
        return True
    slots = [s for s in loaded[0].values() if s.type is not SlotType.MANUAL and s.runtime is SlotRuntime.LOCAL]
    try:
        return not slots or any(
            (s.agent_runtime or default_runtime(vault).runtime) in registry.ANTHROPIC_RUNTIMES for s in slots
        )
    except Exception:  # noqa: BLE001 - run health never breaks on a setting it can't read
        return True


def _login_failures(rows: list[OutcomeRow], *, vault: Path) -> list[OutcomeRow]:
    """The failed runs behind an ended Claude login, oldest first: the Claude runs since the last one that worked,
    when the newest was a rejected login; else [].

    A run on another agent runtime signs in to something else, or to nothing, so it neither ends this streak nor
    counts in it. On a vault whose slots have all moved off Claude no run would ever end it, so there it stands only
    until any run succeeds, as :func:`_trailing_failures` has it.
    """
    failed = _trailing_failures([r for r in rows if signs_in_to_claude(r)])
    if not failed or failed[-1].failure_class != "oauth_expired":
        return []
    if failed[-1] not in _trailing_failures(rows) and not _claude_scheduled(vault):
        return []
    return failed


@dataclass(frozen=True)
class UsagePause:
    """A usage limit in force: the runtime's newest failure named a reset still ahead (#424)."""

    began: datetime  # the first run of the trailing streak that failed on the limit
    lifts: datetime
    failed_runs: int  # trailing runs that failed on the limit


def usage_pause(rows: list[OutcomeRow], *, now: datetime, runtime: str = CLAUDE_RUNTIME) -> UsagePause | None:
    """The pause a usage limit puts on the runs of ``runtime`` at ``now``, or None.

    A limit belongs to one provider, so only that runtime's runs are read, as the budget check does
    (``budget_check.decide``): a run on another one neither ends the pause nor is held by it.

    Every earlier run that failed on the limit (a reset not yet parsed, #424) is
    part of the same pause; a different failure before them is not.
    """
    failed = _runtime_failures(rows, runtime)
    newest = failed[-1] if failed else None
    if newest is None or newest.failure_class != "rate_limited" or not newest.resets_at or newest.resets_at <= now:
        return None
    on_limit = list(takewhile(lambda r: r.failure_class == "rate_limited", reversed(failed)))
    return UsagePause(began=on_limit[-1].finished_at, lifts=newest.resets_at, failed_runs=len(on_limit))


def _paused_failures(rows: list[OutcomeRow], *, now: datetime) -> list[OutcomeRow]:
    """The failed Claude runs behind a Claude usage limit still in force, oldest first; else []. ``runs.paused``
    speaks for all of them, so no other finding counts them."""
    return _runtime_failures(rows, CLAUDE_RUNTIME) if usage_pause(rows, now=now) else []


def limit_owner(runtime: str) -> str:
    """Whose usage limit it is, in words."""
    from scout.agent_runtimes import registry

    if runtime == CLAUDE_RUNTIME:
        return "Claude"
    try:
        return registry.get(runtime).display_name
    except KeyError:
        return runtime


def _pause_finding(pause: UsagePause, newest: OutcomeRow, *, rows: list[OutcomeRow], vault: Path) -> Finding:
    """runs.paused for the limit ``newest`` failed on.

    It lifts on its own, and the budget gate holds that runtime's slots until then (#424): one pause that says when,
    however many slots failed on the limit first, rather than a red streak that sends anyone to the doctor.
    """
    runtime = row_runtime(newest)
    owner = limit_owner(runtime)
    others_ran = any(
        row_runtime(r) != runtime and r.outcome not in SKIP_OUTCOMES and r.finished_at > pause.began for r in rows
    )
    on = f" on {owner}" if others_ran or runtime != CLAUDE_RUNTIME else ""
    log = _run_log(vault, newest)
    return Finding(
        id=PAUSED_FINDING_ID,
        severity="yellow",
        since=_last_ok_at([r for r in rows if row_runtime(r) == runtime]),
        summary=(
            f"{owner} usage limit — runs{on} paused until {iso_z(pause.lifts)}. "
            f"{the_last(pause.failed_runs, f'scheduled run{on}', f'scheduled runs{on}')} failed on the limit."
        ),
        fix="Nothing to fix: the first scheduled run after the reset picks up.",
        source="ledger",
        detail=failure_line(log, newest.failure_class) if log else None,
        log=str(log) if log else None,
        until=pause.lifts,
    )


def _window_text(row: OutcomeRow) -> str:
    """What landed in *row*'s window, as measured (#237), or nothing when unmeasured.

    A window is observable and authorship is not (a hand commit, or a concurrent
    one, can land in it), so this never says "by this run". A failed run that
    committed before it died is not a run that "produced nothing".
    """
    if row.commits_in_window is None:
        return ""
    if row.commits_in_window == 0:
        return " No commits in that run's window."
    newest = f" (newest {row.newest_commit})" if row.newest_commit else ""
    return f" {count(row.commits_in_window, 'commit')} in that run's window{newest}."


# The sign-in race (failure_class auth_race): the login is fine, and the retry wrapper already retried it.
_AUTH_RACE_FIX = (
    "Claude Code's sign-in was busy: another Claude Code process was refreshing it when these runs started, "
    "and the login itself is fine. It usually clears by itself, and the retry wrapper retries it after a "
    "short wait (SCOUT_RETRY_MAX attempts in all). If it keeps happening, move those slots away from times "
    "you usually have Claude Code open, or store a long-lived token for scheduled runs: scoutctl auth setup-token"
)

# Claude Code's managed-settings gate (failure_class org_settings): no session started, nothing was spent.
_ORG_SETTINGS_FIX = (
    "Claude Code hadn't finished loading your organization's managed settings when these runs started, and the "
    "organization requires them before a session can start. No session ran and nothing was spent. It usually "
    "clears in seconds, and the retry wrapper retries it after a short wait (SCOUT_RETRY_MAX attempts in all). "
    "If it keeps happening, check that this computer can reach api.anthropic.com, then run "
    "claude -p hello in Terminal: it prints the same message while the settings can't be loaded"
)
# `agent-runtime exec` stopped an attempt that started no session (failure_class start_timeout).
_START_TIMEOUT_FIX = (
    "Claude Code wrote no session transcript within the session-start wait (300 s of awake time by default), "
    "so each attempt was stopped and retried. This stop is on because the runner's environment has "
    "SCOUT_SESSION_START_ACTION=stop. Run claude -p hello in Terminal to see what it waits on (sign-in, your "
    "organization's settings, the network), and read the newest run log. If the stopped runs were working, "
    "remove that variable, or turn the watch off: budget.per_runtime.claude-code.session_start_seconds: off "
    "in scout-config.yaml"
)
# The runner died before it could finish (failure_class interrupted; scout.lost_runs wrote its row).
_INTERRUPTED_FIX = (
    "These runs were cut off partway: the computer restarted or lost power, or something ended Scout. Scout tries "
    "such a run once more by itself while it is still due: from the commits it had made, or from the start when it "
    "had made none. If it keeps happening, check why the computer restarts while Scout is running"
)
# Failure classes where nothing needs repair, most because no session started: a streak of only these stays yellow
# until it has cost as many runs as a recurring failure does, and its fix says what happened.
_SELF_CLEARING_FIX = {
    "auth_race": _AUTH_RACE_FIX,
    "org_settings": _ORG_SETTINGS_FIX,
    "start_timeout": _START_TIMEOUT_FIX,
    "interrupted": _INTERRUPTED_FIX,
}

# Scout's engine didn't answer when the run failed (failure_class engine_unreachable), so nothing could say why, or
# whether another try would help.
_ENGINE_UNREACHABLE_FIX = (
    "Scout's engine (scoutctl) didn't answer when the run failed, so Scout couldn't tell why it failed or whether "
    "to try again. Run scoutctl bootstrap doctor, and update or reinstall Scout if that fails too. The run's log says "
    "what Claude Code printed"
)

# Claude refused the account itself (failure_class no_access): no run can work until its plan or its owner changes that.
_NO_ACCESS_FIX = (
    "Claude says this account can't use Claude Code, which Scout runs on. Sign in again with an account that has a "
    "paid Claude plan: open Terminal and run claude auth login. If the account belongs to a company, ask whoever "
    "manages its Claude plan to allow Claude Code. If Claude says the account is on hold, see https://claude.ai/restricted"
)

# What runs.failed_today says first for these classes, whose log can't: the engine or the runner was gone.
_NAMED_FIX = {"engine_unreachable": _ENGINE_UNREACHABLE_FIX, "interrupted": _INTERRUPTED_FIX}

_RECURRING_FIX = {
    "no_access": _NO_ACCESS_FIX,
    "engine_unreachable": _ENGINE_UNREACHABLE_FIX,
    "budget": (
        "These runs reached the per-session cap (claude --max-budget-usd, set by connectors.inputs.max_budget "
        "in scout-config.yaml). Compare what the runs cost with that cap, then raise it or move those slots "
        "to a cheaper model (the slot's model: in .scout-state/schedule.yaml)."
    ),
    **_SELF_CLEARING_FIX,
}


def _recurring_rows(rows: list[OutcomeRow], *, now: datetime) -> list[OutcomeRow]:
    """The failed runs runs.recurring counts, oldest first; [] when they make no pattern."""
    cutoff = now - RECURRING_FAILURE_WINDOW
    recent = [r for r in rows if r.outcome not in SKIP_OUTCOMES and r.finished_at >= cutoff]
    oks = [r.finished_at for r in recent if r.outcome == "ok"]
    if not oks:
        return []
    settled = [r for r in recent if r.finished_at <= max(oks)]
    failed = [r for r in settled if r.outcome == "failed"]
    if len(failed) < RECURRING_FAILURE_THRESHOLD:
        return []
    first, last = failed[0].finished_at, failed[-1].finished_at
    if not any(r.outcome == "ok" and first < r.finished_at < last for r in settled):
        return []  # one streak that has ended: nothing recurs
    return failed


def recurring_failures(
    rows: list[OutcomeRow], *, vault: Path, now: datetime, still_failing: str | None = None
) -> Finding | None:
    """Failed runs in the last 48 h with a success between them, which the trailing streak can't show.

    A vault whose runs fail about twice a day reads green after every success
    under runs.failing alone. This names how many failed, of how many ran, and
    the failure classes, so the pattern stays visible between failures.

    Only runs up to the last success count: a trailing streak is reported by
    runs.failing, auth.expired or runs.paused, and counting it here would add a
    doctor fix next to a pause, or advice for an older class next to a login
    that has expired. A single streak that has already ended isn't a pattern
    either, so a success must fall between the first and last failure counted.

    ``still_failing`` names this pattern's slots that failed again today and haven't
    finished since; they are said here, not in a second finding (runs.failed_today).
    """
    failed = _recurring_rows(rows, now=now)
    if not failed:
        return None
    cutoff = now - RECURRING_FAILURE_WINDOW
    last_ok = max(r.finished_at for r in rows if r.outcome == "ok" and r.finished_at >= cutoff)
    settled = [r for r in rows if r.outcome not in SKIP_OUTCOMES and cutoff <= r.finished_at <= last_ok]
    first = failed[0].finished_at
    classes = Counter(r.failure_class for r in failed).most_common()
    class_text = ", ".join(f"{klass} ×{n}" for klass, n in classes)
    slots = ", ".join(sorted({r.slot for r in failed}))
    newest = failed[-1]
    log = _run_log(vault, newest)
    log_hint = f": .scout-logs/{newest.log}" if newest.log else ""
    summary = (
        f"{len(failed)} of the last {len(settled)} scheduled runs failed in the past 48 h, "
        f"with successes in between ({class_text}). Failed slots: {slots}."
    )
    if still_failing:
        summary += f" Still failing today, with no finished run since: {still_failing}."
    return Finding(
        id=RECURRING_FINDING_ID,
        severity="yellow",
        since=first,
        summary=summary,
        fix=_RECURRING_FIX.get(
            classes[0][0], f"Run scoutctl bootstrap doctor and read the newest failed log{log_hint}"
        ),
        source="ledger",
        detail=failure_line(log, newest.failure_class) if log else None,
        log=str(log) if log else None,
        # Failures that were all the usage limit lift by themselves.
        group=health_groups.FYI if all(k == "rate_limited" for k, _ in classes) else None,
    )


@dataclass(frozen=True)
class OpenFailure:
    """One slot's failures today since it last finished a run (runs.failed_today)."""

    first: OutcomeRow
    newest: OutcomeRow

    @property
    def slot(self) -> str:
        return self.newest.slot


def open_failures_today(
    rows: list[OutcomeRow], *, vault: Path, now: datetime, tz: tzinfo | None = None
) -> tuple[list[OpenFailure], tzinfo]:
    """Each scheduled slot that failed today and hasn't finished a run since, oldest first, and
    the vault's zone.

    "Today" is the vault's day (``user.timezone``, else the host's zone), the same day the usage
    summary counts. A scheduled slot recovers when it next finishes a run: a success of another
    slot doesn't count, which is the case the trailing streak misses. A schedule someone started
    with Run now (``fire-now``: trigger ``manual``, the schedule's slot) is still that schedule's
    run, so its failure waits for that slot's next run too. A run no schedule runs (a slot the
    schedule doesn't name: a hand-started ``manual`` or ``dreaming-manual`` run, a trigger's
    skill) has no next scheduled run, so any later finished run clears it; one that nothing has followed is in
    the trailing streak, which runs.failing, auth.expired or runs.paused already report, so this
    never names one. Skips clear nothing.
    """
    zone = tz or resolve_timezone(vault)
    day_start = datetime.combine(now.astimezone(zone).date(), time(0), tzinfo=zone)
    loaded = _load_schedule(vault)

    def is_scheduled(r: OutcomeRow) -> bool:
        # The slot decides, not the trigger: fire-now records `manual` for a real schedule.
        # Without a readable schedule, only a hand-run trigger is known not to be one.
        if loaded is None:
            return r.trigger != "manual"
        return r.slot in loaded[0]

    in_streak = {r.slot for r in _trailing_failures(rows)}
    # auth.expired already reports a slot whose newest failure is the ended Claude login, and runs.paused one whose
    # newest failure is in the paused streak.
    said = set(_login_failures(rows, vault=vault)) | set(_paused_failures(rows, now=now))
    open_: dict[str, list[OutcomeRow]] = {}
    for r in sorted(rows, key=lambda r: r.finished_at):
        if r.outcome == "ok":
            open_.pop(r.slot, None)
            for slot in [s for s, failed in open_.items() if not is_scheduled(failed[-1])]:
                del open_[slot]
        elif r.outcome == "failed" and r.finished_at >= day_start and r.slot not in in_streak:
            open_.setdefault(r.slot, []).append(r)
    found = [OpenFailure(first=f[0], newest=f[-1]) for f in open_.values() if f[-1] not in said]
    return sorted(found, key=lambda o: o.newest.finished_at), zone


def describe_open_failures(found: list[OpenFailure], zone: tzinfo) -> str:
    """``morning-briefing (at 08:00, unknown), …``: each slot with its newest failure's time and class."""

    def one(o: OpenFailure) -> str:
        r = o.newest
        klass = f", {r.failure_class}" if r.failure_class and r.failure_class != "ok" else ""
        return f"{r.slot} (at {r.finished_at.astimezone(zone):%H:%M}{klass})"

    return ", ".join(one(o) for o in found)


def failed_today_finding(
    found: list[OpenFailure], *, rows: list[OutcomeRow], vault: Path, zone: tzinfo
) -> Finding | None:
    """runs.failed_today for ``found`` (UI audit R1), or None when nothing is open.

    The newest failure speaks for each slot (its time and class); ``since`` is the first one.
    """
    if not found:
        return None
    named = describe_open_failures(found, zone)
    if len(found) == 1:
        summary = f"{named} failed today and hasn't finished a run since."
    else:
        summary = f"{len(found)} schedules failed today and haven't finished a run since: {named}."
    first = min(o.first.finished_at for o in found)
    if any(r.outcome == "ok" and r.finished_at > first for r in rows):
        summary += " Other scheduled runs have finished since."
    newest = found[-1].newest
    log = _run_log(vault, newest)
    log_hint = f" (.scout-logs/{newest.log})" if newest.log else ""
    return Finding(
        id=FAILED_TODAY_FINDING_ID,
        severity="yellow",
        since=first,
        summary=summary,
        fix=(
            (f"{_NAMED_FIX[newest.failure_class]}. " if newest.failure_class in _NAMED_FIX else "")
            + f"Read the failed run's log{log_hint}. This clears when "
            f"{'that schedule' if len(found) == 1 else 'each schedule'} next finishes a run, or run it again now."
        ),
        source="ledger",
        detail=failure_line(log, newest.failure_class) if log else None,
        log=str(log) if log else None,
    )


def failed_today(rows: list[OutcomeRow], *, vault: Path, now: datetime, tz: tzinfo | None = None) -> Finding | None:
    """runs.failed_today on its own, without folding into runs.recurring (see ledger_findings)."""
    found, zone = open_failures_today(rows, vault=vault, now=now, tz=tz)
    return failed_today_finding(found, rows=rows, vault=vault, zone=zone)


def hollow_ok(rows: list[OutcomeRow], *, vault: Path) -> Finding | None:
    """runs.hollow_ok: the newest run (skips aside) exited ok in under :data:`HOLLOW_MAX_S` with zero commits.

    Only a measured window counts: a row whose commits or length weren't measured (an older runner, no git)
    says nothing. It clears when the next run finishes with a commit, fails, or takes longer.
    """
    newest = next((r for r in reversed(rows) if r.outcome not in SKIP_OUTCOMES), None)
    if newest is None or newest.outcome != "ok" or newest.commits_in_window != 0:
        return None
    if newest.duration_s is None or newest.duration_s >= HOLLOW_MAX_S:
        return None
    log = _run_log(vault, newest)
    log_hint = f" (.scout-logs/{newest.log})" if newest.log else ""
    return Finding(
        id=HOLLOW_FINDING_ID,
        severity="yellow",
        since=newest.finished_at,
        summary=(
            f"The last run ({newest.slot}) ended ok after {newest.duration_s} s with no commits in its window: "
            "it probably stopped before doing its work."
        ),
        fix=(
            f"Read the end of its log{log_hint}: a session that stops early says why, e.g. a denied tool call it "
            "took to mean the run can't go on. This clears when the next run commits."
        ),
        source="ledger",
        log=str(log) if log else None,
    )


def _auth_finding(failed: list[OutcomeRow], *, last_ok: datetime | None, vault: Path, lead: str) -> Finding:
    """auth.expired for ``failed``, oldest first. :func:`token_findings` rewords "your Claude login expired"."""
    newest = failed[-1]
    log = _run_log(vault, newest)
    when = iso_z(last_ok) if last_ok else "never"
    return Finding(
        id="auth.expired",
        severity="red",
        since=last_ok,
        summary=(
            f"{lead}: your Claude login expired. {count(len(failed), 'failed run')} since the last success ({when})."
        ),
        fix=_AUTH_FIX,
        source="ledger",
        detail=failure_line(log, newest.failure_class) if log else None,
        log=str(log) if log else None,
    )


def ledger_findings(rows: list[OutcomeRow], *, vault: Path, now: datetime) -> list[Finding]:
    """Findings derived from the ledger (or the newest log when there is no ledger)."""
    if not rows:
        auth = _log_auth_finding(vault)
        return [auth] if auth else []

    findings: list[Finding] = []
    # The Claude login is judged by the runs that sign in to it: a run on another agent runtime that worked, or that
    # failed for a reason of its own, says nothing about it. What the other runs did is reported beside it.
    login = _login_failures(rows, vault=vault)
    # So is a Claude usage limit: it holds the runs on Claude until it lifts, whatever the others do meanwhile.
    paused = _paused_failures(rows, now=now)
    said = {*login, *paused}
    rest = [r for r in rows if r not in said]
    if login:
        others_ran = any(r.outcome == "ok" and r.finished_at > login[0].finished_at for r in rest)
        findings.append(
            _auth_finding(
                login,
                last_ok=_last_ok_at([r for r in rows if signs_in_to_claude(r)]),
                vault=vault,
                lead="Scout's runs on Claude can't start" if others_ran else "Scout can't run",
            )
        )
    last_ok = _last_ok_at(rows)
    failed = _trailing_failures(rest)
    streak = len(failed)
    if paused and (pause := usage_pause(rows, now=now)) is not None:
        findings.append(_pause_finding(pause, paused[-1], rows=rows, vault=vault))

    if streak:
        newest = failed[-1]
        log = _run_log(vault, newest)
        detail = failure_line(log, newest.failure_class) if log else None
        log_path = str(log) if log else None
        if newest.failure_class == "oauth_expired":
            # Another runtime's run that printed Claude's rejected-login line (run_failure._judge_other_runtime).
            if not login:
                findings.append(_auth_finding(failed, last_ok=last_ok, vault=vault, lead="Scout can't run"))
        elif other := usage_pause(rest, now=now, runtime=row_runtime(newest)):
            # Another runtime's own limit, said while it is the newest thing to go wrong. One finding per id: beside
            # a Claude pause it is a second sentence.
            limit = _pause_finding(other, newest, rows=rows, vault=vault)
            if paused:
                findings[-1] = replace(findings[-1], summary=f"{findings[-1].summary} {limit.summary}")
            else:
                findings.append(limit)
        else:
            log_hint = f": .scout-logs/{newest.log}" if newest.log else ""
            # A streak of sign-in races, of runs that never got a session or were cut off (_SELF_CLEARING_FIX), only:
            # nothing to repair, so it stays yellow until it has cost as many runs as a recurring failure does, and says
            # what it is rather than sending anyone to the doctor.
            races = all(r.failure_class in _SELF_CLEARING_FIX for r in failed)
            # Only usage limits, and the newest has lifted: the gate is open and the next run may pass, so yellow too
            # until as many runs were lost.
            lifted = newest.resets_at is not None and all(r.failure_class == "rate_limited" for r in failed)
            red_at = RECURRING_FAILURE_THRESHOLD if races or lifted else 2
            findings.append(
                Finding(
                    id="runs.failing",
                    severity="red" if streak >= red_at else "yellow",
                    since=last_ok,
                    summary=(
                        f"{the_last(streak, 'scheduled run')} failed ({newest.failure_class})." + _window_text(newest)
                    ),
                    fix=(
                        _SELF_CLEARING_FIX[newest.failure_class]
                        if races
                        else _NO_ACCESS_FIX
                        if newest.failure_class == "no_access"
                        else f"{_ENGINE_UNREACHABLE_FIX}{log_hint}"
                        if newest.failure_class == "engine_unreachable"
                        else f"Run scoutctl bootstrap doctor and read the newest log{log_hint}"
                    ),
                    source="ledger",
                    detail=detail,
                    log=log_path,
                )
            )

    # One finding per slot: a slot runs.recurring names that failed again today is said there.
    today, zone = open_failures_today(rows, vault=vault, now=now)
    recurring_slots = {r.slot for r in _recurring_rows(rest, now=now)}
    folded = [o for o in today if o.slot in recurring_slots]
    recurring = recurring_failures(
        rest, vault=vault, now=now, still_failing=describe_open_failures(folded, zone) if folded else None
    )
    if recurring is not None:
        findings.append(recurring)
        today = [o for o in today if o.slot not in recurring_slots]
    failed_today_ = failed_today_finding(today, rows=rows, vault=vault, zone=zone)
    if failed_today_ is not None:
        findings.append(failed_today_)
    hollow = hollow_ok(rows, vault=vault)
    if hollow is not None:
        findings.append(hollow)

    cutoff = now - LOCK_SKIP_WINDOW
    findings.extend(lease_findings(rows, vault=vault, cutoff=cutoff))
    findings.extend(gates_findings(rows, vault=vault))
    findings.extend(runtime_findings(rows, vault=vault))
    findings.extend(hook_timeout_findings(rows, vault=vault))
    findings.extend(budget_check_findings(rows, vault=vault))
    findings.extend(sandbox_findings(rows, vault=vault))
    findings.extend(integrity_findings(rows, vault=vault, now=now))
    findings.extend(broker_findings(rows, vault=vault))
    findings.extend(unbrokered_attribution_findings(vault=vault, now=now))
    findings.extend(shallow_vault_findings(vault=vault))
    # A lost wait is queued now (#936): a wedged holder shows as `queued` rows, then `skipped_lock` when they expire.
    # One run, one count. A queued run that expired leaves a `queued` and a `skipped_lock` row, and one the queue
    # started that lost the lock again a second `queued` row under a new run id; all of them name when the run first
    # asked for the lock (`queued_since`, else the row's start), which is how they are told apart from other runs.
    waited = [r for r in rows if r.outcome in ("skipped_lock", "queued") and r.finished_at >= cutoff]
    lock_skips = list({(r.slot, r.queued_since or r.started_at): r for r in waited}.values())
    if len(lock_skips) >= LOCK_SKIP_THRESHOLD:
        findings.append(
            Finding(
                id="lock.skips",
                severity="yellow",
                since=None,
                summary=(
                    f"{len(lock_skips)} runs waited out the vault lock in the last 24 h (queued or skipped) because "
                    "another session held it."
                ),
                fix="A long-running session is holding the vault lock; check .scout-logs/ for a run that took hours.",
                source="ledger",
            )
        )
    return findings


def _trailing_lease_unavailable(rows: list[OutcomeRow]) -> list[OutcomeRow]:
    """The newest run-or-lease-skip rows that skipped as lease_unavailable, oldest first.

    Lock, budget and redundancy skips are passed over: they say nothing about
    whether Agnes answers. Any run, or a lease_held skip, ends the streak.
    """
    streak: list[OutcomeRow] = []
    for r in reversed(rows):
        if r.outcome in SKIP_OUTCOMES and r.outcome != LEASE_SKIP:
            continue
        if r.outcome != LEASE_SKIP or r.failure_class != "lease_unavailable":
            break
        streak.append(r)
    return streak[::-1]


def _trailing_gates_skips(rows: list[OutcomeRow]) -> list[OutcomeRow]:
    """The newest gate-probe skips, oldest first, passing over other skips; any run ends the streak."""
    streak: list[OutcomeRow] = []
    for r in reversed(rows):
        if r.outcome in SKIP_OUTCOMES and r.outcome != GATES_SKIP:
            continue
        if r.outcome != GATES_SKIP:
            break
        streak.append(r)
    return streak[::-1]


# Why the gate probe refused to run (failure_class of a gates_unsafe_* skip): (the cause, what to do).
_UNSAFE_ADVICE = {
    "gates_unsafe_endpoint": (
        "a Claude setting names an endpoint the check can't keep on this machine",
        "Run `scoutctl gates probe` to see which setting, and remove or rename it in your Claude settings' env, "
        "or run Scout where the check's network sandbox is available (macOS).",
    ),
    "gates_unsafe_launcher": (
        "the `claude` the runners call is a launcher script (a mise, asdf or similar shim) the check can't see "
        "through, so it can't turn off every provider",
        "Point Scout at the real claude binary: set connectors.inputs.claude_bin in scout-config.yaml to it "
        "(for mise: `mise which claude`), then run /scout-update; or run Scout where the check's network "
        "sandbox is available (macOS).",
    ),
    "": (
        "the check couldn't be kept on this machine",
        "Run `scoutctl gates probe` to see why.",
    ),
}


def gates_findings(rows: list[OutcomeRow], *, vault: Path) -> list[Finding]:
    """Runs skipped because claude didn't load Scout's privacy hooks (spec 2026-11-13 §3.5)."""
    streak = _trailing_gates_skips(rows)
    if not streak:
        return []
    log = _run_log(vault, streak[-1])
    if streak[-1].failure_class.startswith("gates_unsafe"):
        cause, fix = _UNSAFE_ADVICE.get(streak[-1].failure_class, _UNSAFE_ADVICE[""])
        return [
            Finding(
                id="gates.probe_unsafe",
                severity="red",
                since=streak[0].finished_at,
                summary=(
                    f"{last_runs_were_skipped(len(streak))}: Scout couldn't check its privacy hooks "
                    f"safely, because {cause}."
                ),
                fix=f"{fix} Runs resume on their own once `scoutctl gates probe` passes.",
                source="ledger",
                log=str(log) if log else None,
            )
        ]
    return [
        Finding(
            id="gates.not_loaded",
            severity="red",
            since=streak[0].finished_at,
            summary=(
                f"{last_runs_were_skipped(len(streak))}: the claude the runners use didn't load "
                "Scout's privacy hooks (for example in bare mode), so no run may read the vault."
            ),
            fix=(
                "Run `scoutctl gates probe` to see why. Update Scout (a newer plugin may know this Claude Code "
                "version), or pin Claude Code to the last version whose probe passed. Runs resume on their own "
                "once the probe passes."
            ),
            source="ledger",
            log=str(log) if log else None,
        )
    ]


def hook_timeout_findings(rows: list[OutcomeRow], *, vault: Path) -> list[Finding]:
    """Slots whose newest run stopped a pre-session hook at its time budget (#922): ``run.hook_timeout``.

    The run went on with what the hook left from earlier runs, so this is for information: one slow start on a
    busy machine clears by itself with the slot's next run. A hook that keeps timing out is worth a look."""
    newest: dict[str, OutcomeRow] = {}
    for r in rows:
        if r.outcome not in SKIP_OUTCOMES:  # a skipped run starts no hook, so it says nothing either way
            newest[r.slot] = r
    hit = sorted((r for r in newest.values() if r.hook_timeouts), key=lambda r: r.finished_at)
    if not hit:
        return []
    hooks = ", ".join(h for h in _HOOKS if any(h in r.hook_timeouts for r in hit))
    slots = ", ".join(sorted({r.slot for r in hit}))
    which = f"slot {slots}'s last run" if len(hit) == 1 else f"the last run of slots {slots}"
    log = _run_log(vault, hit[-1])
    return [
        Finding(
            id="run.hook_timeout",
            severity="note",
            since=hit[0].finished_at,
            summary=(
                f"{which[0].upper()}{which[1:]} stopped a pre-session hook ({hooks}) that ran past its time budget, "
                "and went ahead with what that hook left from earlier runs."
            ),
            fix=(
                "Nothing, if it was once on a busy machine. If it keeps happening, look at the hook's lines in the "
                "run log, or give it more time: run_start.hook_timeouts_s.<hook> in scout-config.yaml (seconds)."
            ),
            source="ledger",
            log=str(log) if log else None,
        )
    ]


def runtime_findings(rows: list[OutcomeRow], *, vault: Path) -> list[Finding]:
    """Runs skipped because their agent runtime was refused (spec 2026-11-13 §8.3 rule 5: agent_runtime.refused),
    slots whose newest run fell back to claude-code (agent_runtime.fallback), and slots whose newest run had tool
    calls denied (agent_runtime.denied_calls)."""
    return [
        *_refused_runtime(rows, vault=vault),
        *_fallback_runtime(rows, vault=vault),
        *_denied_calls(rows, vault=vault),
    ]


def _denied_calls(rows: list[OutcomeRow], *, vault: Path) -> list[Finding]:
    """Slots whose newest run had tool calls denied (plan 2F.1). A run going on after a denial is how the gates are
    meant to work, so this is yellow: it says a phase may have missed something, not that anything leaked. Only
    rows that name a runtime count, as for the fallback."""
    newest: dict[str, OutcomeRow] = {}
    for r in rows:
        if r.agent_runtime is not None:
            newest[r.slot] = r
    denied = sorted((r for r in newest.values() if r.denied_actions), key=lambda r: r.finished_at)
    if not denied:
        return []
    total = sum(r.denied_actions or 0 for r in denied)
    slots = ", ".join(sorted({r.slot for r in denied}))
    which = f"Slot {slots}'s last run" if len(denied) == 1 else f"The last run of slots {slots}"
    log = _run_log(vault, denied[-1])
    check = " or ".join(f"`scoutctl agent-runtime check --slot {slot}`" for slot in sorted({r.slot for r in denied}))
    return [
        Finding(
            id="agent_runtime.denied_calls",
            severity="yellow",
            since=denied[0].finished_at,
            summary=(
                f"{which} had {count(total, 'tool call')} denied, by Scout's privacy gate or the agent runtime's "
                "own permissions. The run carried on without them, so it may have missed something."
            ),
            fix=(
                "Look in the run's log for the denied calls. If a phase keeps needing something the gate refuses, "
                f"run {check}; if the denials kept private files private, there is nothing to do."
            ),
            source="ledger",
            log=str(log) if log else None,
        )
    ]


def _fallback_runtime(rows: list[OutcomeRow], *, vault: Path) -> list[Finding]:
    """Slots whose newest run is on claude-code because the runner couldn't resolve the runtime set for them
    (#652 S7). Before this, only the run's log said so. Only rows that name a runtime count: a run skipped
    before the runner resolved one says nothing either way."""
    newest: dict[str, OutcomeRow] = {}
    for r in rows:
        if r.agent_runtime is not None:
            newest[r.slot] = r
    fell = sorted((r for r in newest.values() if r.agent_runtime_fallback), key=lambda r: r.finished_at)
    if not fell:
        return []
    slots = ", ".join(sorted({r.slot for r in fell}))
    which = f"slot {slots}'s last run" if len(fell) == 1 else f"the last run of slots {slots}"
    log = _run_log(vault, fell[-1])
    return [
        Finding(
            id="agent_runtime.fallback",
            severity="yellow",
            since=fell[0].finished_at,
            summary=(
                f"{which[0].upper()}{which[1:]} ran on Claude Code, because Scout couldn't work out the agent "
                "runtime set for it (an id it doesn't know, or a settings file it couldn't read)."
            ),
            fix=(
                "Run `scoutctl agent-runtime resolve --slot <slot>` to see the error. Then fix the slot's "
                "`agent_runtime:` in .scout-state/schedule.yaml, `agent_runtimes.default` in scout-config.yaml, "
                "or SCOUT_AGENT_RUNTIME."
            ),
            source="ledger",
            log=str(log) if log else None,
        )
    ]


def _refused_runtime(rows: list[OutcomeRow], *, vault: Path) -> list[Finding]:
    streak: list[OutcomeRow] = []
    for r in reversed(rows):
        if r.outcome in SKIP_OUTCOMES and r.outcome != RUNTIME_SKIP:
            continue
        if r.outcome != RUNTIME_SKIP:
            break
        streak.append(r)
    if not streak:
        return []
    streak.reverse()
    log = _run_log(vault, streak[-1])
    refusal = streak[-1].runtime_refusal
    why = _REFUSAL_WHY.get(refusal or "")
    general = (
        f"last time, {why}"
        if why
        else "its privacy gates aren't proven, its provider isn't consented, or the check couldn't run"
    )
    return [
        Finding(
            id="agent_runtime.refused",
            severity="red",
            since=streak[0].finished_at,
            summary=(
                f"{last_runs_were_skipped(len(streak))}: Scout refused the agent runtime "
                f"{'it was' if len(streak) == 1 else 'they were'} set to use here ({general}). Scout never "
                "runs a refused slot on another runtime."
            ),
            fix=(
                "Run `scoutctl agent-runtime check --slot <slot>` to see why. Fix that, or set the slot back to "
                "claude-code (`agent_runtime:` in .scout-state/schedule.yaml, or SCOUT_AGENT_RUNTIME)."
            ),
            source="ledger",
            log=str(log) if log else None,
            cause=refusal,
        )
    ]


def _trailing_sandbox_skips(rows: list[OutcomeRow]) -> list[OutcomeRow]:
    """The newest write-sandbox skips, oldest first, passing over other skips; any run ends the streak."""
    streak: list[OutcomeRow] = []
    for r in reversed(rows):
        if r.outcome in SKIP_OUTCOMES and r.outcome != SANDBOX_SKIP:
            continue
        if r.outcome != SANDBOX_SKIP:
            break
        streak.append(r)
    return streak[::-1]


def budget_check_findings(rows: list[OutcomeRow], *, vault: Path) -> list[Finding]:
    """Runs skipped because the budget check itself failed, not because it said no. Any other budget skip, or a run,
    means the check works again."""
    streak: list[OutcomeRow] = []
    for r in reversed(rows):
        if r.outcome == BUDGET_SKIP and r.skip_reason == BUDGET_CHECK_FAILED:
            streak.append(r)
        elif r.outcome == BUDGET_SKIP or r.outcome not in SKIP_OUTCOMES:
            break
    if not streak:
        return []
    log = _run_log(vault, streak[0])
    return [
        Finding(
            id="runs.budget_check_failed",
            severity="red",
            since=streak[-1].finished_at,
            summary=(
                f"{last_runs_were_skipped(len(streak))}: the check that keeps runs within your budget didn't work, "
                "and Scout runs nothing it couldn't check."
            ),
            fix=(
                "Run `scoutctl budget check --verbose` to see the error; the run log has it too. If scoutctl itself "
                "is missing or broken: `scoutctl bootstrap doctor`, or /scout-update."
            ),
            source="ledger",
            log=str(log) if log else None,
        )
    ]


# Why the newest run went without the write sandbox: (severity, what happened, what to do).
_UNSANDBOXED = {
    "unavailable": (
        "yellow",
        "Scout's OS write sandbox wasn't available on this machine, so only the hook gates kept it from changing what "
        "decides whether they run",
        "`scoutctl sandbox status` says why. On Linux the sandbox is a trial and off until you turn it on: install "
        "bubblewrap, then `scoutctl sandbox linux-view on`. On macOS, check that /usr/bin/sandbox-exec exists.",
    ),
    "conflict": (
        "yellow",
        "Claude Code's own Bash sandbox is on in your Claude settings (sandbox.enabled), and Scout's write sandbox "
        "can't run around it, so the run had Claude's sandbox only",
        "Turn off sandbox.enabled in the Claude settings the runs use if you want Scout's write sandbox instead; "
        "`scoutctl sandbox status` says which applies.",
    ),
}
# "off" isn't here: the owner turned it off on purpose, and the doctor says so (bootstrap_doctor._check_run_sandbox).


def sandbox_findings(rows: list[OutcomeRow], *, vault: Path) -> list[Finding]:
    """Runs skipped because the write sandbox couldn't be set up, or run without it (spec 2026-11-15 §8)."""
    streak = _trailing_sandbox_skips(rows)
    if streak:
        log = _run_log(vault, streak[-1])
        return [
            Finding(
                id="sandbox.failed",
                severity="red",
                since=streak[0].finished_at,
                summary=(
                    f"{last_runs_were_skipped(len(streak))}: the write sandbox that keeps a run from "
                    "switching off Scout's gates couldn't be set up on this machine."
                ),
                fix=(
                    "Run `scoutctl sandbox status` to see why; the run log has the same line. Runs resume on their "
                    "own once it says enforced. To run without it meanwhile: `scoutctl sandbox off`."
                ),
                source="ledger",
                log=str(log) if log else None,
            )
        ]
    last = next((r for r in reversed(rows) if r.outcome not in SKIP_OUTCOMES), None)
    if last is not None and last.sandbox == "off" and last.sandbox_source == "env":
        return [
            Finding(
                id="runs.sandbox_env_off",
                severity="note",
                since=last.finished_at,
                summary=(
                    "The last scheduled run ran without Scout's write sandbox: SCOUT_RUN_SANDBOX=off was set in the "
                    "environment the scheduler started it with. That switch is meant for tests and the eval harness."
                ),
                fix=(
                    "Remove SCOUT_RUN_SANDBOX from the environment your scheduled runs start with (the LaunchAgent "
                    "or crontab, or the shell that starts the tick). `scoutctl sandbox off` is the owner's switch."
                ),
                source="ledger",
            )
        ]
    if last is None or last.sandbox not in _UNSANDBOXED:
        return []
    severity, what, fix = _UNSANDBOXED[last.sandbox]
    return [
        Finding(
            id="runs.unsandboxed",
            severity=severity,
            since=last.finished_at,
            summary=f"The last scheduled run ran without Scout's write sandbox: {what}.",
            fix=fix,
            source="ledger",
            log=None,
        )
    ]


def integrity_findings(rows: list[OutcomeRow], *, vault: Path, now: datetime) -> list[Finding]:
    """A run whose protected tracked files the post-run integrity check put back, or couldn't (spec 2026-11-15 §13)."""
    recent = [r for r in rows if r.integrity in ("restored", "unrestored") and r.finished_at >= now - INTEGRITY_WINDOW]
    if recent:
        newest = recent[-1]
        log = _run_log(vault, newest)
        # Any run in the window whose change is still there keeps it broken, not only the newest (spec §7 Q2).
        still = any(r.integrity == "unrestored" for r in recent)
        return [
            Finding(
                id="run.integrity_restored",
                severity="red",
                since=recent[0].finished_at,
                summary=(
                    f"{count(len(recent), 'scheduled run')} in the last {INTEGRITY_WINDOW.days} days changed a "
                    "protected file (a runner script, agent settings or Scout's schedule) in git. Scout put it "
                    "back in a new commit"
                    + (
                        " where it could, but the change is still there on a branch another session has checked out "
                        "(Scout leaves that branch alone so it never rewrites it under that session), a tag or the "
                        "stash."
                        if still
                        else "."
                    )
                ),
                fix=(
                    "Read that run's log (the `integrity check:` lines name the files and the restoring commit) and "
                    "its session, to see what made it change them."
                    + (
                        " Then, for each `still holds the change` line: for a branch checked out in a worktree, in "
                        "that worktree run `git log -p -n 5 <branch> -- <file>` to find the commit and `git revert` "
                        "it if nobody approved it. `git reset --hard` or `git stash` there keeps the bad file, "
                        "because the change is committed. For a tag, delete it; for the stash, drop the entry."
                        if still
                        else ""
                    )
                ),
                source="ledger",
                log=str(log) if log else None,
                # Put back: look at what the run did. Still there: a guarantee didn't hold.
                group=health_groups.BROKEN if still else health_groups.WAITING,
                action=health_groups.action(health_groups.INVESTIGATE),
            )
        ]
    last = next((r for r in reversed(rows) if r.outcome not in SKIP_OUTCOMES), None)
    if last is not None and last.integrity == "error":
        log = _run_log(vault, last)
        return [
            Finding(
                id="run.integrity_unchecked",
                severity="yellow",
                since=last.finished_at,
                summary="The post-run integrity check couldn't run after the last scheduled run.",
                fix="The run log's `integrity check:` line says why; `git status` in the vault shows its state.",
                source="ledger",
                log=str(log) if log else None,
            )
        ]
    return []


def shallow_vault_findings(*, vault: Path) -> list[Finding]:
    """A shallow vault (a `git clone --depth` checkout): the changes map's and integrity check's history walks
    ignore `.git/shallow` so a run can't hide commits with it, and on a shallow vault those walks fail. Say so,
    rather than let attribution stop quietly. A planted `.git/shallow` only makes this show, never hides anything."""
    try:
        proc = subprocess.run(
            ["git", "-C", str(vault), "rev-parse", "--is-shallow-repository"],
            capture_output=True, text=True, check=False, timeout=10,
        )  # fmt: skip
    except (OSError, subprocess.SubprocessError):
        return []
    if proc.returncode != 0 or proc.stdout.strip() != "true":
        return []
    return [
        Finding(
            id="changes.shallow_vault",
            severity="yellow",
            since=None,
            summary=(
                "This vault is a shallow git clone, so the changes map can't walk its history: it can't work out "
                "which commits were Scout's runs', and those changes aren't tested or offered for undo."
            ),
            fix="In the vault, run `git fetch --unshallow` (or clone it again without --depth).",
            source="git",
        )
    ]


# While git holds one of these, it refuses to commit some of the vault's files and not others, which is the only
# kind of commit a run makes. A rebase or a revert in progress lets it.
_UNFINISHED = {"MERGE_HEAD": "merge", "CHERRY_PICK_HEAD": "cherry-pick"}
UNFINISHED_AFTER = timedelta(hours=1)  # until then the owner may be in the middle of it


def unfinished_merge_findings(*, vault: Path, now: datetime) -> list[Finding]:
    """A merge or cherry-pick someone started in the vault and left: every run's commit fails until it is finished.
    Scout never finishes or undoes it: which side of a conflict to keep is the owner's choice, and undoing it can
    drop what runs wrote since."""
    try:
        proc = subprocess.run(
            ["git", "-C", str(vault), "rev-parse", "--absolute-git-dir"],
            capture_output=True, text=True, check=False, timeout=10, env=_git_env(),
        )  # fmt: skip
    except (OSError, subprocess.SubprocessError):
        return []
    if proc.returncode != 0:
        return []
    for name, what in _UNFINISHED.items():
        try:
            began = datetime.fromtimestamp((Path(proc.stdout.strip()) / name).lstat().st_mtime, UTC)
        except OSError:
            continue
        if now - began < UNFINISHED_AFTER:
            continue
        return [
            Finding(
                id="vault.merge_unfinished",
                severity="red",
                since=began,
                summary=f"A git {what} in the vault was started and never finished, so no run can commit its work.",
                fix=(
                    "In the vault, run `git status`, settle the files it lists as unmerged, `git add` them, then "
                    f"`git commit`. Don't use `git {what} --abort` before you have checked for uncommitted notes: "
                    "it can drop what runs wrote since."
                ),
                source="git",
            )
        ]
    return []


def damaged_git_findings(*, vault: Path) -> list[Finding]:
    """The vault's git can't read its newest commit, its branch or its index, which a power cut or a full disk can
    leave empty: every later run starts and is paid for, but none of its commits succeeds. Nothing is lost by that
    (the notes are plain files), and Scout repairs nothing: what to put back is for the owner to decide."""
    if not (vault / ".git").exists():
        return []

    def git(*args: str) -> subprocess.CompletedProcess[str]:
        return subprocess.run(
            ["git", "-C", str(vault), *args],
            capture_output=True, text=True, errors="replace", check=False, timeout=10, env=_git_env(),
        )  # fmt: skip

    try:
        found = git("rev-parse", "--absolute-git-dir")
        if found.returncode != 0:
            # Git refusing the folder for another reason (whose it is, its settings) is no damage.
            what = "its .git folder" if "not a git repository" in found.stderr else None
        elif git("rev-parse", "--quiet", "--verify", "HEAD^{tree}").returncode != 0:
            # A repository with no commit yet has a branch to make it on and nothing that HEAD names.
            unborn = (
                git("symbolic-ref", "--quiet", "HEAD").returncode == 0
                and git("rev-parse", "--quiet", "--verify", "HEAD").returncode != 0
            )
            what = None if unborn else "its newest commit"
        else:
            # One path is enough: git reads the whole index for it.
            what = "its index" if git("ls-files", "--", ":(top,literal).git").returncode != 0 else None
    except (OSError, subprocess.SubprocessError):
        return []
    if what is None:
        return []
    return [
        Finding(
            id="vault.git_damaged",
            severity="red",
            since=None,
            summary=(
                f"Git can't read {what} in the vault, so no run can commit its work. The notes themselves are "
                "still there."
            ),
            fix=(
                "First copy the whole vault folder somewhere safe. Then run `git status` and `git fsck` in the vault "
                "to see what is damaged; `.git/logs/HEAD` lists the commits before it. Don't delete `.git`: it holds "
                "the vault's history."
            ),
            source="git",
        )
    ]


TRIGGER_FAILING_TICKS = 12  # an hour of ticks; counted, not timed, so a night asleep isn't an hour of failing


def trigger_findings(*, vault: Path) -> list[Finding]:
    """Event triggers that have gone nowhere for an hour of ticks: their triggers.yaml doesn't load, or a connector
    they listen to can't be read (its key expired, no network). The tick carries on without them and has nobody to
    tell. Names the source, never the error's own text, which can hold local paths."""
    if not (vault / ".scout-state" / "triggers.yaml").exists():
        return []
    from scout.triggers import engine as triggers_engine

    findings = []
    for key, failed in sorted(triggers_engine.read_failures(vault).items()):
        if failed["ticks"] < TRIGGER_FAILING_TICKS:
            continue
        why = (
            "their file, .scout-state/triggers.yaml, has a mistake"
            if key == triggers_engine.CONFIG
            else f"Scout can't check {key}"
        )
        findings.append(
            Finding(
                id=f"triggers.failing:{key}",
                severity="yellow",
                since=_parse_ts(failed.get("since")),
                summary=f"Event triggers aren't firing: {why}.",
                fix=(
                    f".scout-cache/{triggers_engine.FAILURES_FILENAME} says why. `scoutctl trigger validate` checks "
                    "the file; an expired key has to be replaced."
                ),
                source="state",
            )
        )
    return findings


BRAIN_DRIFT_FINDING_ID = "brain.drift"


def brain_drift_findings(*, vault: Path) -> list[Finding]:
    """Brain files whose runs follow mostly rules edited into the file itself rather than assembled from the
    plugin's phases and the vault's ``phases.local/`` (#929): at or above ``brain_overlay.DRIFT_WARN_SHARE`` of
    their bytes. Those rules are ones no eval tests. Yellow, never red: runs still work."""
    from scout.scripts import brain_overlay

    try:
        report = brain_overlay.brain_drift(vault)
    except (OSError, UnicodeDecodeError):
        return []
    drifted = [d for d in report if d.warns]
    if not drifted:
        return []
    figures = ", ".join(f"{d.name} {d.percent()}" for d in drifted)
    return [
        Finding(
            id=BRAIN_DRIFT_FINDING_ID,
            severity="yellow",
            since=None,
            summary=(
                f"Runs follow rules edited into the brain file itself rather than assembled from Scout's tested "
                f"phases or this vault's local rules ({figures} of the file), so evals don't test them."
            ),
            fix=(
                "Run `scoutctl phases drift`, move the rules to keep into phases.local/<KIND>/*.md and run "
                "`scoutctl phases apply-local`; offer general fixes upstream with `scoutctl phases backport`."
            ),
            source="state",
        )
    ]


def unbrokered_attribution_findings(*, vault: Path, now: datetime) -> list[Finding]:
    """Runs in the last week whose commits the changes map had to work out from git, without the run broker's exact
    record (scout.changes.run_commits): best effort, not sound against a run that rewrites the vault's git dir.
    A run whose broker was on but couldn't name a commit (usually an old git-safe-commit.sh) is told apart."""
    from scout.changes import run_commits

    rows = run_commits.unbrokered_since(vault, now - INTEGRITY_WINDOW)
    if not rows:
        return []
    days = INTEGRITY_WINDOW.days
    gap = [ts for ts, why in rows if why == "broker-gap"]
    if len(gap) == len(rows):
        summary = (
            f"{count(len(gap), 'run')} in the last {days} days had the commit broker on, but it couldn't name every "
            "commit it made, so the changes map worked out which commits were Scout's from git instead (best "
            "effort). Automatic rollback never acts on those."
        )
        fix = "Run /scout-update: an old scripts/git-safe-commit.sh doesn't name the commits it makes."
        if kept_vault_edit(vault, SAFE_COMMIT_SCRIPT):
            # Upgrades keep a vault's own edit, so /scout-update alone never brings this script up to date.
            fix = (
                f"{SAFE_COMMIT_SCRIPT} carries this vault's own edit, which upgrades keep, so /scout-update "
                "alone doesn't update it. Compare it with the plugin's version: scoutctl bootstrap drift --diff"
            )
            group, act = health_groups.FIX, health_groups.action(health_groups.REVIEW_DRIFT, SAFE_COMMIT_SCRIPT)
        else:
            group, act = health_groups.FIX, health_groups.action(health_groups.UPDATE_SCOUT)
    else:
        summary = (
            f"{count(len(rows), 'run')} in the last {days} days committed without the commit broker, so the "
            "changes map worked out which commits were Scout's from git. A run that can write the git dir can "
            "hide its own commits there, so those runs' changes may not all be tested, and automatic rollback "
            "never acts on them."
        )
        fix = (
            "See `runs.broker_unavailable` (or why the sandbox was off) for why the broker didn't run; "
            "/scout-update brings an old git-safe-commit.sh up to date."
        )
        # A run that could write the git dir may have hidden commits: a guarantee may not have held.
        group, act = health_groups.WAITING, health_groups.action(health_groups.INVESTIGATE)
    return [
        Finding(
            id="changes.unbrokered_attribution",
            severity="yellow",
            since=rows[0][0],
            summary=summary,
            fix=fix,
            source="state",
            group=group,
            action=act,
        )
    ]


SAFE_COMMIT_SCRIPT = "scripts/git-safe-commit.sh"


def kept_vault_edit(vault: Path, rel: str) -> bool:
    """Whether the vault's copy of a plugin-managed file differs from what the plugin last wrote: the drift scan's
    "edited", for one file (scout.scripts.vault_drift), which upgrades keep rather than overwrite."""
    from scout.scripts.vault_drift import SNAPSHOT_DIR

    snap_path, live_path = vault / SNAPSHOT_DIR / rel, vault / rel
    # Regular files only: a FIFO (or a device) there would hang the read, and health with it.
    if not (snap_path.is_file() and live_path.is_file()):
        return False
    try:
        return live_path.read_bytes() != snap_path.read_bytes()
    except OSError:
        return False


def broker_findings(rows: list[OutcomeRow], *, vault: Path) -> list[Finding]:
    """The newest sandboxed run had no broker, or a queued request couldn't be applied (spec 2026-11-16 §6)."""
    from scout.sandbox import broker

    findings: list[Finding] = []
    last = next((r for r in reversed(rows) if r.outcome not in SKIP_OUTCOMES), None)
    status = broker.read_status(vault)
    at = status.get("at") if status is not None else None
    fresh = isinstance(at, int) and last is not None and at >= last.started_at.timestamp() - 60  # this run's own
    if (
        last is not None
        and last.sandbox == "enforced"
        and fresh
        and status is not None
        and status["status"] == "unavailable"
    ):
        fix = (
            "If the reason names an old git-safe-commit.sh, run /scout-update. Otherwise read the run log's "
            "`broker:` lines; the next run tries again on its own."
        )
        group: str | None = None
        act: dict[str, str | None] | None = None
        if kept_vault_edit(vault, SAFE_COMMIT_SCRIPT):
            # As for unbrokered commits: upgrades keep the vault's own edit, so /scout-update alone can't fix it.
            fix = (
                f"{SAFE_COMMIT_SCRIPT} carries this vault's own edit, which upgrades keep, so /scout-update alone "
                "doesn't update it. Compare it with the plugin's version: scoutctl bootstrap drift --diff"
            )
            group, act = health_groups.FIX, health_groups.action(health_groups.REVIEW_DRIFT, SAFE_COMMIT_SCRIPT)
        findings.append(
            Finding(
                id="runs.broker_unavailable",
                severity="yellow",
                since=last.finished_at,
                summary=(
                    "The last scheduled run ran without its commit and Telegram broker, so its sandbox still let it "
                    "write the vault's git dir and read the Telegram token: "
                    f"{status.get('reason') or 'no reason given'}."
                ),
                fix=fix,
                source="state",
                group=group,
                action=act,
            )
        )
    problem = broker.queue_problem(vault)
    if problem is not None:
        findings.append(
            Finding(
                id="broker.queue_unsafe",
                severity="red",
                since=None,
                summary=(
                    "The run brokers' queue (.scout-state/broker-queue/) holds something other than plain folders "
                    f"({problem}), so queued commits and Telegram messages aren't applied. Scout doesn't make that."
                ),
                fix=(
                    "Look at .scout-state/broker-queue/ and replace what isn't a plain folder; then read the newest "
                    "run's session to see what made it."
                ),
                source="state",
            )
        )
    failed = broker.failed_entries(vault)
    if failed:
        findings.append(
            Finding(
                id="broker.queue_failed",
                severity="yellow",
                since=None,
                summary=(
                    f"{count(len(failed), 'commit or Telegram request')} a run queued couldn't be applied after the "
                    "session (refused, older than 24 h, or out of retries)."
                ),
                fix=(
                    "Look in .scout-state/broker-queue/failed/: commit the paths yourself or delete the entry. The "
                    "event log's broker.queue_failed rows say why each one failed."
                ),
                source="state",
            )
        )
    return findings


def lease_findings(rows: list[OutcomeRow], *, vault: Path, cutoff: datetime) -> list[Finding]:
    """Runs a linked vault skipped over the Repository Writer Lease (Agnes R2)."""
    findings: list[Finding] = []
    streak = _trailing_lease_unavailable(rows)
    if streak:
        log = _run_log(vault, streak[-1])
        findings.append(
            Finding(
                id="lease.unavailable",
                severity="red" if len(streak) >= LEASE_UNAVAILABLE_RED else "yellow",
                since=streak[0].finished_at,
                summary=(
                    f"{last_runs_were_skipped(len(streak))}: Agnes couldn't grant the repository "
                    "writer lease, so Scout didn't write the vault."
                ),
                fix=(
                    "Check the network and the Agnes login: scoutctl repo lease status. Runs resume on their own "
                    "once Agnes answers; scoutctl repo unlink returns to lease-free runs."
                ),
                source="ledger",
                log=str(log) if log else None,
            )
        )
    held = [r for r in rows if r.outcome == LEASE_SKIP and r.failure_class == "lease_held" and r.finished_at >= cutoff]
    if held:
        slots = ", ".join(sorted({r.slot for r in held}))
        findings.append(
            Finding(
                id="lease.held",
                severity="note",
                since=None,
                summary=(
                    f"{count(len(held), 'run')} skipped in the last 24 h because Agnes held the repository writer "
                    f"lease (an Agnes-hosted run): {slots}."
                ),
                fix="Nothing to fix if Agnes runs that work. To stop the overlap, give each slot one place to run.",
                source="ledger",
            )
        )
    return findings


# A scheduled run's python (or other interpreter) program that edits a KB note: the read gate is to record it as
# a `kb_read_gate.kb_edit` event (once per command, {"mode", "targets", "non_kb_targets"}, no paths) and allow it while
# DENY_INTERPRETER_KB_EDITS is off (follow-up to #824). `scoutctl kb edit` replaces it; this finding counts the
# records per run, so the owner can see when runs have stopped and the switch can go on.
KB_EDIT_EVENT = "kb_read_gate.kb_edit"
KB_EDIT_RUNS = 10  # the runs counted
KB_EDIT_QUIET = timedelta(days=14)  # how long the line stays once the runs have stopped


def _event_rows(vault: Path, kind: str, *, since: datetime, source: str | None = None) -> list[tuple[datetime, object]]:
    """When each ``kind`` record at or after ``since`` was written, and its payload, oldest first (event logs, by
    file date). With ``source``, only the records that source wrote."""
    first = since.astimezone(UTC).date().isoformat()
    found: list[tuple[datetime, object]] = []
    for path in sorted((vault / ".scout-logs").glob("schedule-events-*.jsonl"), key=lambda p: p.name):
        if path.name[len("schedule-events-") : -len(".jsonl")] < first:
            continue
        try:
            text = path.read_text(encoding="utf-8", errors="replace")
        except OSError:  # pragma: no cover - unreadable log
            continue
        for line in text.splitlines():
            if kind not in line:
                continue
            try:
                obj = json.loads(line)
            except ValueError:
                continue
            ts = _parse_ts(obj.get("ts")) if isinstance(obj, dict) else None
            if ts is None or ts < since or obj.get("kind") != kind:
                continue
            if source is None or obj.get("source") == source:
                found.append((ts, obj.get("payload")))
    return sorted(found, key=lambda row: row[0])


def kb_edit_times(vault: Path, *, since: datetime) -> list[datetime]:
    """When each `kb_edit` record at or after ``since`` was written, oldest first."""
    return [ts for ts, _ in _event_rows(vault, KB_EDIT_EVENT, since=since)]


def kb_edit_findings(rows: list[OutcomeRow], *, vault: Path, now: datetime) -> list[Finding]:
    """A note while runs' interpreter KB edits are recorded and not denied: how many in each of the last runs."""
    times = kb_edit_times(vault, since=now - KB_EDIT_QUIET)
    if not times:
        return []
    from scout.hooks import kb_read_gate

    if getattr(kb_read_gate, "DENY_INTERPRETER_KB_EDITS", False):
        return []  # denied now: there is nothing left to watch
    ran = [r for r in rows if r.outcome not in SKIP_OUTCOMES][-KB_EDIT_RUNS:]
    per_run = [sum(1 for t in times if r.started_at <= t <= r.finished_at) for r in ran]
    total = sum(per_run)
    fix = (
        "Nothing to do: these edits are recorded, not refused. Runs are told to use `scoutctl kb edit`; once they "
        "make none, Scout's read gate can refuse them (DENY_INTERPRETER_KB_EDITS)."
    )
    runs = "the last run" if len(ran) == 1 else f"the last {count(len(ran), 'run')}"
    if not ran:
        summary = (
            f"Scheduled runs edited KB notes with interpreter scripts {count(len(times), 'time')} in "
            f"{KB_EDIT_QUIET.days} days."
        )
    elif total:
        summary = (
            f"Scheduled runs still edit KB notes with interpreter scripts: {count(total, 'edit')} in {runs} "
            f"({sum(1 for n in per_run if n)} with any; per run, newest last: {', '.join(map(str, per_run))})."
        )
    else:
        summary = (
            f"No interpreter KB edits in {runs}; the last was {_age(now - times[-1])} ago. "
            "Runs have moved to `scoutctl kb edit`."
        )
    return [
        Finding(id="kb.interpreter_edits", severity="note", since=times[-1], summary=summary, fix=fix, source="events")
    ]


# A call in a scheduled run that the gate refused because it skips or redirects the commit hooks, or for another of
# the gate's own rules (#618): {"form", "mode"}. The form can quote a word of the command, so only its kind is shown.
REFUSED_EVENT = "kb_read_gate.hook_skip"
REFUSED_WINDOW = timedelta(days=7)


def refused_call_findings(*, vault: Path, now: datetime) -> list[Finding]:
    """A note while the last week holds refused calls: how many, by fixed kind (scout.kb.refusal_kinds)."""
    rows = _event_rows(vault, REFUSED_EVENT, since=now - REFUSED_WINDOW)
    if not rows:
        return []
    from scout.kb import refusal_kinds

    seen = Counter(
        refusal_kinds.kind_of(payload.get("form") if isinstance(payload, dict) else None) for _, payload in rows
    )
    kinds = ", ".join(f"{kind} {seen[kind]}" for kind in refusal_kinds.KINDS if seen[kind])
    return [
        Finding(
            id="runs.refused_calls",
            severity="note",
            since=rows[-1][0],
            summary=(
                f"Scout's gate refused {count(len(rows), 'call')} by scheduled runs in the last {REFUSED_WINDOW.days} "
                f"days, by what they would have touched or used: {kinds}."
            ),
            fix="Nothing to fix: none of these calls ran, and the run was told what to do instead.",
            source="events",
        )
    ]


# The run broker's engine pushes (scout.sandbox.engine_push). A run never reaches Scout's repository: the broker
# stages a checked branch for the owner, who promotes it. Each attempt is an `engine_push` row in the broker's own
# log (the run can't edit it, unlike .scout-logs), and each staged branch has a review record there.


def engine_push_findings(*, home: Path | None, now: datetime) -> list[Finding]:
    """Branches waiting for the owner's review, and refused or failed stages in the last week."""
    from scout.sandbox import engine_push

    env = {"HOME": str(home or Path.home())}
    findings: list[Finding] = []
    pending = [r for r in engine_push.reviews(env) if r.get("status") == "pending"]
    if pending:
        findings.append(
            Finding(
                id="engine.review_pending",
                severity="yellow",
                since=_parse_ts(pending[0].get("at")),
                summary=(
                    f"{count(len(pending), 'engine branch', 'engine branches')} a run made "
                    f"{'waits' if len(pending) == 1 else 'wait'} for your review: "
                    + ", ".join(
                        f"{r['branch']} ({count(int(r.get('commits', 0)), 'commit')}, "
                        f"+{(r.get('diffstat') or {}).get('insertions', 0)} lines)"
                        for r in pending
                    )
                    + ". Nothing reaches Scout's repository until you promote it."
                ),
                fix=(
                    "`scoutctl engine promote <name>` shows the branch and how to read its diff; read it, then run "
                    "it again with --yes to push it and open the draft PR. `scoutctl engine discard <name>` drops it."
                ),
                source="state",
                action=health_groups.action(
                    health_groups.REVIEW_ENGINE_BRANCH, str(pending[0].get("name") or "") or None
                ),
            )
        )
    days = INTEGRITY_WINDOW.days
    rows = engine_push.read_events(env, since=now - INTEGRITY_WINDOW)
    refused = [r for r in rows if r.get("status") == "refused"]
    # A credential in a branch is worth a look even though it was stopped; the other refusals are the checks
    # doing their job, and a failure is the push not working (spec 2026-12-12 §4.4).
    credential = [r for r in refused if r.get("check") == engine_push.CHECK_SECRETS]
    stopped = [r for r in refused if r.get("check") != engine_push.CHECK_SECRETS]
    failed = [r for r in rows if r.get("status") == "failed"]
    for finding_id, subset, verb in (
        ("engine.push_refused", stopped, "refused"),
        ("engine.push_credential", credential, "refused"),
        ("engine.push_failed", failed, "failed"),
    ):
        if subset:
            findings.append(_engine_push_finding(finding_id, subset, verb=verb, days=days))
    return findings


# Refusals from one schedule in a week that make "stopped" a pattern worth a look (spec §7 decision 1).
PUSH_REPEAT_AT = 3
# The repeat bucket of push events that name no schedule (older engines, a push the owner asked for).
PUSH_UNKNOWN_SLOT = "unknown"


def _engine_push_finding(finding_id: str, rows: list[dict], *, verb: str, days: int) -> Finding:
    from scout.sandbox import engine_push

    by_check = engine_push.describe(rows)
    checks = ", ".join(f"{k} {n}" for k, n in sorted(by_check.items()))
    words = finding_id != "engine.push_failed" and any(
        by_check.get(c, 0) for c in (engine_push.CHECK_VAULT, engine_push.CHECK_NAMES, engine_push.CHECK_SECRETS)
    )
    # The names or vault-content check refused: the branch held the vault's own words (a secret is a credential).
    vault_words = finding_id != "engine.push_failed" and any(
        by_check.get(c, 0) for c in (engine_push.CHECK_VAULT, engine_push.CHECK_NAMES)
    )
    group: str | None = None
    act: dict[str, str | None] | None = None
    repeat = ""
    if finding_id == "engine.push_refused":
        # Repeats count by schedule (the event's slot), never by the broker's per-run id. Events that name no
        # slot (older engines, the owner's own pushes) share one bucket, so they still add up: fail toward
        # Waiting, never toward hidden.
        per_slot = Counter(str(r.get("slot") or "") or PUSH_UNKNOWN_SLOT for r in rows)
        slot, n = per_slot.most_common(1)[0]
        if n >= PUSH_REPEAT_AT:
            group, act = health_groups.WAITING, health_groups.action(health_groups.INVESTIGATE)
            who = "Runs Scout couldn't tie to a schedule" if slot == PUSH_UNKNOWN_SLOT else f"The {slot} schedule"
            repeat = f" {who} asked {n} times: a run that keeps trying this is worth a look."
        else:
            group = health_groups.GUARDED
    return Finding(
        id=finding_id,
        severity="red" if words else "yellow",
        since=rows[-1]["ts"],
        summary=(
            f"{count(len(rows), 'engine push', 'engine pushes')} a run asked for in the last {days} days "
            f"{'was' if len(rows) == 1 else 'were'} {verb} (by check: {checks})."
            + (
                " A vault_content, names or secrets refusal means the branch held the vault's words or a credential."
                if words
                else ""
            )
            + repeat
        ),
        fix=(
            "The run's clone stays under ~/.scout-worktrees/<name>, and its wrap names it; nothing of it was "
            "staged or sent. Read its commits with `scoutctl engine inspect <name>`, which reads a copy the "
            "broker makes. Never run git in the clone itself: the run wrote its config, so git there can run "
            "the run's commands as you. The broker's engine-push/events.jsonl holds each attempt's counts."
        ),
        source="state",
        cause=VAULT_WORDS_CAUSE if vault_words else None,
        group=group,
        action=act,
    )


def engine_clone_findings(*, home: Path | None, now: datetime) -> list[Finding]:
    """The clones the run broker made and hasn't pruned: their count and size, from its own log (never a walk of
    ~/.scout-worktrees), and how many the prune rules would remove now."""
    from scout.sandbox import engine_prune

    env = {"HOME": str(home or Path.home())}
    s = engine_prune.summary(env, now=now)
    if not s.count:
        return []
    mb = round(s.bytes / (1 << 20))
    due = (
        f" {count(s.prunable, 'is', 'are')} due to be pruned ({round(s.prunable_bytes / (1 << 20))} MB)."
        if s.prunable
        else ""
    )
    return [
        Finding(
            id="engine.clones",
            severity="note",
            since=s.oldest,
            summary=(
                f"Runs' engine clones in ~/.scout-worktrees: {count(s.count, 'clone')}, about {mb} MB as made." + due
            ),
            fix=(
                "Each run's broker prunes, as it starts, the clones whose branch was promoted or discarded, and "
                "those with nothing staged after the owner's engine_push.prune_after_days (7 by default). "
                "`scoutctl engine prune` lists them, `--yes` removes them now. A clone whose branch waits for review "
                "is kept."
            ),
            source="state",
            group=health_groups.FIX if s.prunable else health_groups.FYI,
            action=health_groups.action(health_groups.RUN_MAINTENANCE, "engine_clones") if s.prunable else None,
        )
    ]


def build_report(
    findings: list[Finding],
    *,
    now: datetime,
    last_ok_at: datetime | None,
    slots: tuple[SlotStatus, ...] = (),
) -> RunHealth:
    """Group each finding (scout.health_groups), sort them (red, yellow, note; then id) and derive the overall
    severity."""
    ordered = tuple(sorted((classify(f) for f in findings), key=lambda f: (-SEVERITY_ORDER[f.severity], f.id)))
    worst = max((SEVERITY_ORDER[f.severity] for f in ordered), default=0)
    severity = "red" if worst == 2 else "yellow" if worst == 1 else "green"
    return RunHealth(severity=severity, findings=ordered, evaluated_at=now, last_ok_at=last_ok_at, slots=slots)


_WEEKDAYS = ("mon", "tue", "wed", "thu", "fri", "sat", "sun")
TICK_STALL = timedelta(hours=2)
FIRE_MATCH_SLACK = timedelta(seconds=120)
_MIN_SANE_EPOCH = 1_000_000_000
_STALE_FIX = "Check that the Mac was awake and the schedule-tick job is loaded: scoutctl bootstrap doctor"
_ASLEEP_FIX = "Nothing to fix. To have it run when the Mac wakes instead, set the schedule to Run late."
_ASLEEP_STALE_FIX = "Keep the Mac awake at this schedule's time, or set the schedule to Run late."
# Runners record their lock and budget skips (#401), so a fire with no row is a
# run killed before it could record, or a vault whose runners predate that.
_SILENT_FIX = (
    "The run was killed or ended before recording an outcome; see .scout-logs/failures.log. "
    "If this vault's runners predate skip recording, run /scout-update"
)
_STALLED_FIX = (
    "Reinstall the scheduler job: scoutctl schedule install-plist --force (macOS) "
    "or scoutctl schedule install-cron (Linux)"
)


# A tick that couldn't start a slot's runner logs this and tries again on the next, until the slot's missed window
# closes. No run starts, so no ledger row says so.
START_FAILED_EVENT = "slot.fire_failed"
# The tick's reason for a slot dropped for a later one of its type, then that slot's key (schedule_tick's own is
# COLLAPSED_INTO).
COLLAPSED_PREFIX = "collapsed-into="
_TICK_SOURCE = "cli:schedule_tick"  # Run now logs the same event under its own source, and tells the person there
START_FAILED_LOOKBACK = timedelta(days=8)  # a weekly slot's gap, and a day
_START_FAILED_FIX = (
    "Check the vault with: scoutctl bootstrap doctor. /scout-update puts back a runner script that is missing "
    "or can't be run"
)
_REMOTE_FIX = "Set it to runtime: local in .scout-state/schedule.yaml, or remove the schedule"


def longest_gap_hours(weekdays: tuple[str, ...]) -> int:
    """24 x the longest run of days between scheduled weekdays (daily 24, one day 168)."""
    days = sorted({_WEEKDAYS.index(d[:3].lower()) for d in weekdays if d[:3].lower() in _WEEKDAYS})
    if not days:
        return 24
    if len(days) == 1:
        return 168
    return 24 * max([b - a for a, b in zip(days, days[1:], strict=False)] + [days[0] + 7 - days[-1]])


def _parse_ts(value: object) -> datetime | None:
    if not isinstance(value, str):
        return None
    try:
        dt = datetime.fromisoformat(value.replace("Z", "+00:00"))
    except ValueError:
        return None
    return dt if dt.tzinfo else dt.replace(tzinfo=UTC)


def read_last_fires(vault: Path) -> dict[str, datetime]:
    """``.scout-state/last-fire.json`` -> {slot key: last fire time}; {} on any error."""
    try:
        data = json.loads((vault / ".scout-state" / "last-fire.json").read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    raw = data.get("last_fire") if isinstance(data, dict) else None
    if not isinstance(raw, dict):
        return {}
    fires: dict[str, datetime] = {}
    for key, value in raw.items():
        ts = _parse_ts(value)
        if ts is not None:
            fires[str(key)] = ts
    return fires


def last_tick_completed(vault: Path) -> datetime | None:
    """Newest ``schedule.tick.completed`` event time in the two newest event logs."""
    files = sorted((vault / ".scout-logs").glob("schedule-events-*.jsonl"), key=lambda p: p.name)[-2:]
    newest: datetime | None = None
    for path in files:
        try:
            text = path.read_text(encoding="utf-8", errors="replace")
        except OSError:  # pragma: no cover - unreadable log
            continue
        for line in text.splitlines():
            try:
                obj = json.loads(line)
            except ValueError:
                continue
            if not isinstance(obj, dict) or obj.get("kind") != "schedule.tick.completed":
                continue
            ts = _parse_ts(obj.get("ts"))
            if ts is not None and (newest is None or ts > newest):
                newest = ts
    return newest


# The tick's reason for a run of an `on_miss: skip` schedule it dropped because the Mac was asleep or off at
# the run's time (schedule_tick.ASLEEP_REASON). Recorded as a slot.skipped event, never as a ledger row: no
# run started.
ASLEEP_SKIP_REASON = "mac-asleep"
# The finding cause (Finding.cause) clients key their wording on, so a reworded summary never changes it.
ASLEEP_SKIP_CAUSE = "asleep_skip"
VAULT_WORDS_CAUSE = "vault_words"
# How many daily event logs to look back through for those skips (a slot goes stale after two of its gaps).
ASLEEP_SKIP_LOGS = 8
# A dropped run is listed for this long after it was dropped.
ASLEEP_SKIP_NOTE_WINDOW = timedelta(hours=24)


@dataclass(frozen=True)
class AsleepSkip:
    at: datetime  # when the tick dropped it
    target: datetime | None  # the run's scheduled time


def read_asleep_skips(vault: Path, *, logs: int = ASLEEP_SKIP_LOGS) -> dict[str, AsleepSkip]:
    """{slot key: its newest run dropped because the Mac was asleep}, from the newest ``logs`` event logs."""
    files = sorted((vault / ".scout-logs").glob("schedule-events-*.jsonl"), key=lambda p: p.name)[-logs:]
    newest: dict[str, AsleepSkip] = {}
    for path in files:
        try:
            text = path.read_text(encoding="utf-8", errors="replace")
        except OSError:  # pragma: no cover - unreadable log
            continue
        for line in text.splitlines():
            if ASLEEP_SKIP_REASON not in line:
                continue
            try:
                obj = json.loads(line)
            except ValueError:
                continue
            if not isinstance(obj, dict) or obj.get("kind") != "slot.skipped":
                continue
            payload = obj.get("payload")
            if not isinstance(payload, dict) or payload.get("reason") != ASLEEP_SKIP_REASON:
                continue
            key, ts = payload.get("slot_key"), _parse_ts(obj.get("ts"))
            if not isinstance(key, str) or ts is None:
                continue
            if key not in newest or ts > newest[key].at:
                newest[key] = AsleepSkip(at=ts, target=_parse_ts(payload.get("target_local")))
    return newest


# Repository-selecting variables an outer git process (a hook, a worktree
# shell) may export; inherited, they would point git at some other repo.
_GIT_ENV_DROP = frozenset(
    {"GIT_DIR", "GIT_WORK_TREE", "GIT_INDEX_FILE", "GIT_CEILING_DIRECTORIES", "GIT_COMMON_DIR", "GIT_PREFIX"}
)


def _git_env() -> dict[str, str]:
    return {k: v for k, v in os.environ.items() if k not in _GIT_ENV_DROP}


def vault_birth(vault: Path) -> datetime | None:
    """Root-commit time when the vault itself is a git repo, else scout-config.yaml mtime, else None."""
    env = _git_env()
    try:
        top = subprocess.run(
            ["git", "-C", str(vault), "rev-parse", "--show-toplevel"],
            capture_output=True,
            text=True,
            timeout=10,
            check=False,
            env=env,
        )
        if top.returncode == 0 and os.path.samefile(top.stdout.strip(), vault):
            log = subprocess.run(
                ["git", "-C", str(vault), "log", "--max-parents=0", "--format=%ct", "HEAD"],
                capture_output=True,
                text=True,
                timeout=10,
                check=False,
                env=env,
            )
            stamps = [int(x) for x in log.stdout.split() if x.isdigit()] if log.returncode == 0 else []
            if stamps:
                return datetime.fromtimestamp(min(stamps), UTC)
    except (OSError, subprocess.SubprocessError):
        pass
    try:
        return datetime.fromtimestamp((vault / "scout-config.yaml").stat().st_mtime, UTC)
    except OSError:
        return None


_CRON_BLOCK_BEGIN = "# >>> scout-managed >>>"
_CRON_BLOCK_END = "# <<< scout-managed <<<"


def _cron_has_tick() -> bool:
    try:
        proc = subprocess.run(["crontab", "-l"], capture_output=True, text=True, check=False, timeout=5)
    except (OSError, subprocess.SubprocessError):
        return False
    if proc.returncode != 0:
        return False
    in_block = False
    for line in proc.stdout.splitlines():
        stripped = line.strip()
        if stripped == _CRON_BLOCK_BEGIN:
            in_block = True
        elif stripped == _CRON_BLOCK_END:
            in_block = False
        elif in_block and "scoutctl schedule tick" in line:
            return True
    return False


def tick_job_installed(home: Path | None = None) -> bool:
    """Is the schedule-tick job installed on THIS host (launchd agent / managed cron line)?

    A vault synced from another Mac, or set up with ``--no-jobs``, never ticks
    here, and that is not a stalled scheduler.
    """
    system = platform.system()
    if system == "Darwin":
        base = home if home is not None else Path.home()
        return (base / "Library" / "LaunchAgents" / "com.scout.schedule-tick.plist").exists()
    if system == "Linux":
        return _cron_has_tick()
    return False


def _age(delta: timedelta) -> str:
    hours = int(delta.total_seconds() // 3600)
    return f"{hours // 24} d" if hours >= 72 else f"{hours} h"


def _load_schedule(vault: Path) -> tuple[Schedule, datetime] | None:
    """The vault's schedule and its file's mtime; None when absent or malformed."""
    schedule_path = vault / ".scout-state" / "schedule.yaml"
    try:
        schedule = load_schedule(schedule_path)
        return schedule, datetime.fromtimestamp(schedule_path.stat().st_mtime, UTC)
    except (ConfigError, OSError):
        return None


def delegate_state_unchecked(env: Mapping[str, str] | None = None) -> bool:
    """Whether the delegate state can't be checked here: a scheduled run (#517's rule) that can't read the state's
    signing key (the run's sandbox denies ~/.scout-secrets). Such a check would report every signed state as
    forged on every run; the owner's terminal, the doctor and the app check it instead."""
    from scout.delegate_mirror import STATE_KEY, secrets_dir
    from scout.kb.reader import is_scheduled

    if not is_scheduled(os.environ if env is None else env):
        return False
    try:
        (secrets_dir() / STATE_KEY).read_bytes()
    except FileNotFoundError:
        return False  # gone, not hidden: that is reported, wherever the check runs
    except OSError:
        return True  # denied (the run's sandbox): this place can't check it
    return False


_WAITING_KINDS = {
    "observation": "observation",
    "comment": "comment",
    "op": "task change",
    "note_edit": "note edit",
    "document": "document",
}


def _waiting_words(box: Mapping[str, Any]) -> str:
    """What waits in one inbox for the owner, the oldest over a week: how much, of which kinds, how much of it one
    bulk accept could take, and what already expired. Counts only."""
    n = box["review"]
    words = f"{count(n, 'proposal')} {agree(n, 'waits', 'wait')} for your review, the oldest for over a week"
    kinds = [count(k, _WAITING_KINDS[kind]) for kind, k in (box.get("kinds") or {}).items() if kind in _WAITING_KINDS]
    if kinds:
        words += f" ({', '.join(kinds)})"
    ready = min(box.get("bulk_ready") or 0, 50)  # delegate_batches.MAX_ITEMS
    if ready > 1:
        words += f"; {ready} can be accepted together"
    if box.get("expired"):
        words += f"; {box['expired']} expired unread"
    return words


def _stray_findings(vault: Path, now: datetime) -> list[Finding]:
    """A commit that says it accepted a proposal, which Scout's own record of that accept doesn't match."""
    from scout.delegate_records import load, recent_strays
    from scout.repo_sync import RepoSyncError

    try:
        strays = recent_strays(load(vault), now)
    except RepoSyncError as e:
        return [
            Finding(
                id="delegate.inbox_batches",
                severity="yellow",
                since=None,
                summary=f"The record of your bulk reviews can't be trusted ({e.code}), so no agent's proposal can be "
                "accepted",
                fix="Move .scout-state/delegate-inbox/batches.json aside. What each batch did is in the signed inbox "
                "state too, so batches can still be undone",
                source="state",
            )
        ]
    if not strays:
        return []
    commits = ", ".join(sorted({s["commit"][:12] for s in strays}))
    return [
        Finding(
            id="delegate.inbox_stray",
            severity="yellow",
            since=None,
            summary=f"{count(len(strays), 'commit')} {agree(len(strays), 'says', 'say')} you accepted an agent's "
            f"proposal, but {agree(len(strays), 'does', 'do')}n't match Scout's record of it: {commits}",
            fix="Look at each with: git show <commit>. Nothing was recorded as accepted because of it",
            source="state",
        )
    ]


def delegate_inbox_findings(
    vault: Path, *, now: datetime | None = None, env: Mapping[str, str] | None = None
) -> list[Finding]:
    """Yellow for a delegate inbox whose last pull failed, that no pull has reached for a day, whose copies
    folder holds files no pull took (#550 V4b1), or whose proposals have waited a week for review (V4b2).
    Nothing for a vault with no inbox, nor in a run that can't read the state's key
    (:func:`delegate_state_unchecked`)."""
    if not (vault / ".scout-state" / "delegate-inbox" / "state.json").exists() or delegate_state_unchecked(env):
        return []
    from scout.delegate_inbox_sync import summary
    from scout.repo_sync import RepoSyncError

    try:
        inboxes = summary(vault, now=now)
    except RepoSyncError as e:
        return [
            Finding(
                id="delegate.inbox_state",
                severity="yellow",
                since=None,
                summary=f"The delegate inbox state can't be trusted ({e.code}), so no agent's proposals are taken "
                "or applied",
                fix="Check it from a terminal with: scoutctl bootstrap doctor. Don't move or delete "
                ".scout-state/delegate-inbox/: its signed records are what inbox revert needs, and if the state key "
                "(~/.scout-secrets/delegate-mirrors/state.key) went missing, restore it from a backup",
                source="state",
            )
        ]
    now = now or datetime.now(UTC)
    found = _stray_findings(vault, now)
    for key, box in inboxes.items():
        if box["last_error"]:
            found.append(
                Finding(
                    id="delegate.inbox_failed",
                    severity="yellow",
                    since=None,
                    summary=f"Delegate inbox {key}: the last pull failed ({box['last_error']}); its agent's "
                    "proposals wait",
                    fix=f"See why with: scoutctl inbox pull {key}",
                    source="state",
                )
            )
            continue
        pulled = _parse_ts(box["last_pull"]) or _parse_ts(box["linked_at"])
        if pulled is not None and now - pulled > timedelta(days=1):
            found.append(
                Finding(
                    id="delegate.inbox_stalled",
                    severity="yellow",
                    since=pulled,
                    summary=f"Delegate inbox {key} hasn't been pulled for over a day; is the schedule tick running?",
                    fix="Pull now with: scoutctl inbox sync (and check scoutctl bootstrap doctor)",
                    source="state",
                )
            )
        reviewed = _parse_ts(box.get("oldest_review"))
        if box.get("review") and reviewed is not None and now - reviewed > timedelta(days=7):
            found.append(
                Finding(
                    id="delegate.inbox_waiting",
                    severity="yellow",
                    since=reviewed,
                    summary=f"Delegate inbox {key}: {_waiting_words(box)}",
                    fix="Look at them in the app (Settings, Agent copies, Review), or with: scoutctl inbox review",
                    source="state",
                )
            )
        if box["untaken"]:
            found.append(
                Finding(
                    id="delegate.inbox_untaken",
                    severity="yellow",
                    since=None,
                    summary=f"Delegate inbox {key}: {count(box['untaken'], 'file')} in .scout-inbox/agents/{key}/ "
                    f"{were(box['untaken'])} never taken by a pull (something else put them there); they are ignored",
                    fix=f"Look at them, then delete them: .scout-inbox/agents/{key}/",
                    source="state",
                )
            )
    return found


def research_pull_findings(vault: Path, *, now: datetime | None = None) -> list[Finding]:
    """Yellow when git would print agents' research notes to a run (the vault's history holds some and the line that
    hides them is missing), at once when a research pull stopped, and when none has reached Agnes for a day, a
    day of pulls that only waited included (:mod:`scout.repo_research`). Only the first for a vault that never
    turned pulling on."""
    from scout import repo_research as rr
    from scout.kb import agent_git

    found = []
    if not agent_git.is_hidden(vault) and rr.history_holds_notes(vault):
        found.append(
            Finding(
                id="research_pull.git_not_hidden",
                severity="yellow",
                since=None,
                summary="Git would print agents' research notes to a scheduled run: the vault's history holds some, "
                "and .git/info/attributes lacks the line that hides them, so runs' whole-patch git show and diff "
                "are refused",
                fix="Run scoutctl repo pull-research: it adds the line, or says what stops it (the schedule tick "
                "tries every five minutes)",
                source="git",
            )
        )
    state = rr.load(vault)
    if state["enabled"] is not True:
        return found
    if state["stopped"]:
        found.append(
            Finding(
                id="research_pull.stopped",
                severity="yellow",
                since=_parse_ts(state["stopped_at"]),
                summary="Research pulls from Agnes stopped: "
                + rr.stopped_summary(str(state["stopped"]), int(state["waiting"] or 0)),
                fix=rr.stopped_fix(str(state["stopped"]), state["last_error"]),
                source="state",
            )
        )
        return found
    reached = [t for t in (_parse_ts(state["last_ok"]), _parse_ts(state["enabled_at"])) if t is not None]
    now = now or datetime.now(UTC)
    if reached and now - max(reached) > timedelta(days=1):
        if state["skipped"]:
            why = f": every pull since then waited ({rr.skipped_summary(str(state['skipped']))})"
        elif state["last_error"]:
            why = f" ({state['last_error']})"
        else:
            why = ": no pull has finished"
        found.append(
            Finding(
                id="research_pull.unreachable",
                severity="yellow",
                since=max(reached),
                summary=f"Research hasn't been pulled from Agnes for over a day{why}",
                fix="See why with: scoutctl repo pull-research (the schedule tick's attempts go to "
                ".scout-logs/research-pull.log; check scoutctl bootstrap doctor too)",
                source="state",
            )
        )
    return found


def auto_copy_findings(vault: Path, *, now: datetime | None = None) -> list[Finding]:
    """Yellow at once when the automatic copy to Agnes stopped for something the owner has to settle, and when none
    has gone through for a day (:mod:`scout.repo_autocopy`). Nothing for a vault that never turned it on."""
    from scout import repo_autocopy as rac
    from scout.repo_sync import RepoSyncError

    if rac.load(vault)["enabled"] is not True:
        return []
    try:
        copying = rac.status(vault, now=now)
    except RepoSyncError:
        return []  # the link state can't be read: the doctor's own check names it
    if copying.state not in ("stopped", "quiet"):
        return []
    return [
        Finding(
            id=f"auto_copy.{copying.state}",
            severity="yellow",
            since=_parse_ts(copying.since),
            summary=copying.line,
            fix=copying.fix or "",
            source="state",
        )
    ]


def delegate_findings(
    vault: Path, *, now: datetime | None = None, env: Mapping[str, str] | None = None
) -> list[Finding]:
    """Yellow for a delegate mirror whose last sync failed, or that is behind and no sync has tried for an hour
    (#550 V2c): its agent reads an older copy until one works.

    Nothing for a vault that links no delegate. A failed sync is never a run failure;
    this is where it shows. "No sync tried" covers what records nothing itself: a tick
    that stopped, a sync that couldn't start, or one that died before it began.
    """
    if not (vault / ".scout-state" / "delegate-mirrors.json").exists() or delegate_state_unchecked(env):
        return []  # nothing to check, or a run that can't read the signing key: checked outside runs
    from scout.delegate_mirror import load_links
    from scout.repo_sync import RepoSyncError

    try:
        links = load_links(vault)
    except RepoSyncError as e:
        if e.code == "state_unverified":
            return [
                Finding(
                    id="delegate.state_unverified",
                    severity="yellow",
                    since=None,
                    summary="The delegate mirror state's signature doesn't match (it wasn't written by Scout on "
                    "this computer, or the signing key is gone), so no agent's mirror syncs",
                    fix="Check each link and sign it again with: scoutctl delegate trust-state",
                    source="state",
                )
            ]
        return [
            Finding(
                id="delegate.state_unreadable",
                severity="yellow",
                since=None,
                summary="The delegate mirror state (.scout-state/delegate-mirrors.json) can't be read, or wasn't "
                "written by Scout on this computer, so no agent's mirror syncs",
                fix="Fix or delete that file, then link each delegate again with: scoutctl delegate link",
                source="config",
            )
        ]
    from scout.delegate_mirror import needs_sync

    now = now or datetime.now(UTC)
    behind = set(needs_sync(vault, {k: v for k, v in links.items() if v.last_error is None}, now=now))
    found = []
    for key, link in sorted(links.items()):
        if link.last_error is not None:
            code = link.last_error.get("code", "unknown")
            found.append(
                Finding(
                    id="delegate.sync_failed",
                    severity="yellow",
                    since=_parse_ts(link.last_error.get("first_at") or link.last_error.get("at")),
                    summary=f"Delegate mirror {key} failed to sync ({code}); its agent still reads the copy from "
                    f"{link.last_sync or 'when it was linked'}",
                    fix=f"Retry now with: scoutctl delegate sync {key} (a manual sync skips the backoff)",
                    source="state",
                    action=health_groups.action(health_groups.SYNC_DELEGATE, key),  # Sync now, for this mirror
                )
            )
            continue
        tried = _parse_ts(link.last_attempt) or _parse_ts(link.last_sync) or _parse_ts(link.linked_at)
        if key in behind and (tried is None or now - tried > timedelta(hours=1)):
            found.append(
                Finding(
                    id="delegate.sync_stalled",
                    severity="yellow",
                    since=tried,
                    summary=f"Delegate mirror {key} is behind the vault and no sync has tried for over an hour; "
                    "is the schedule tick running?",
                    fix="Sync now with: scoutctl delegate sync --all (and check scoutctl bootstrap doctor)",
                    source="state",
                    action=health_groups.action(health_groups.SYNC_DELEGATE, key),
                )
            )
    return found


def runtime_auth_findings(vault: Path) -> list[Finding]:
    """Red while slots resolve to a runtime whose runs start in a HOME of their own (``run_home``) and that home
    isn't signed in (plan 2C.4, A3): each of their runs is refused (``signed_out``). From the schedule and the
    sign-in the doctor or ``agent-runtime install --check`` last recorded (``auth_cache.cached``): health starts
    nothing, and says nothing while there is no fresh record. Never a token or an account name. Claude Code's
    sign-in is :func:`token_findings`'s. Unreadable runtime settings are ``agent_runtime.fallback``'s and the
    doctor's, so they are nothing here."""
    from scout.agent_runtimes import auth_cache, registry, run_home
    from scout.agent_runtimes.resolve import default_runtime, slot_runtimes

    try:
        fallback = default_runtime(vault).runtime
        used: dict[str, list[str]] = {}
        for key, rid in sorted(slot_runtimes(vault).items()):
            used.setdefault(rid or fallback, []).append(key)
    except Exception:  # noqa: BLE001 - run health never breaks on a setting it can't read
        return []
    found: list[Finding] = []
    for rid, slots in sorted(used.items()):
        if not run_home.uses_run_home(rid):
            continue
        try:
            adapter = registry.get(rid)
            if adapter.locate(None) is None:
                continue  # not installed: the runs are refused, agent_runtime.refused says so
            auth = auth_cache.cached(rid)
        except Exception:  # noqa: BLE001
            continue
        if auth is None or auth.signed_in is not False:
            continue
        name = adapter.display_name
        which = f"slot {slots[0]}" if len(slots) == 1 else f"slots {', '.join(slots)}"
        found.append(
            Finding(
                id="agent_runtime.signed_out",
                severity="red",
                since=None,
                summary=(
                    f"{name} isn't signed in for scheduled runs, so the runs of {which} on it are refused. Each run "
                    f"starts in a HOME of its own, cloned from Scout's {name} template; signing in to your own {name} "
                    "doesn't reach it."
                ),
                fix=(
                    f"{how[0].upper()}{how[1:]}."
                    if (how := run_home.SIGN_IN.get(rid))
                    else f"In a terminal, run `scoutctl agent-runtime signin {rid}`, sign in in the browser, then "
                    f"quit {name}. Or set {which} back to claude-code (`agent_runtime:` in .scout-state/schedule.yaml, "
                    "or agent_runtimes.default in scout-config.yaml)."
                ),
                source="config",
            )
        )
    return found


def config_findings(vault: Path) -> list[Finding]:
    """Red while scout-config.yaml doesn't load: runs fall back to the defaults, and their commits may be refused."""
    problem = config_load_problem(vault)
    if problem is None:
        return _privacy_config_findings(vault)
    return [
        Finding(
            id="config.unreadable",
            severity="red",
            since=None,
            summary=f"scout-config.yaml doesn't load ({problem}), so runs use the default settings "
            "and their commits may be refused",
            fix="Fix that line in scout-config.yaml, then check it with: scoutctl bootstrap doctor",
            source="config",
        )
    ]


def _privacy_config_findings(vault: Path) -> list[Finding]:
    """The same finding while the file loads but its ``privacy:`` settings can't be used in full (a YAML merge key)."""
    from scout.kb.privacy import privacy_config_problem

    problem = privacy_config_problem(vault)
    if problem is None:
        return []
    return [
        Finding(
            id="config.unreadable",
            severity="red",
            since=None,
            summary=f"scout-config.yaml's privacy settings can't be read in full ({problem}), so scheduled runs' "
            "commits, sync and sharing are refused",
            fix="Fix that line in scout-config.yaml, then check it with: scoutctl bootstrap doctor",
            source="config",
        )
    ]


def schedule_findings(
    vault: Path, rows: list[OutcomeRow], *, now: datetime
) -> tuple[list[Finding], tuple[SlotStatus, ...]]:
    """Slot, fire and scheduler-liveness findings, plus per-slot status."""
    return _schedule_findings(vault, _load_schedule(vault), rows, read_last_fires(vault), now=now)


def _live_session_slot(vault: Path, fires: dict[str, datetime]) -> str | None:
    """The slot of the session holding the vault lock, or None if none is live.

    Every scheduled run reads run health while it holds the lock (#467), so the
    lock alone can't defer every slot. The tick stamps a fire at dispatch,
    before its runner takes the lock, and a slot dispatched while the lock is
    held records a skip row. So the holder is the slot with the newest fire at
    or before the lock's mtime.
    """
    lock = run_state.session_lock(vault)
    if not run_state.lock_held(vault):
        return None
    try:
        taken = datetime.fromtimestamp(lock.stat().st_mtime, tz=UTC)
    except OSError:
        return None
    before = {k: t for k, t in fires.items() if t <= taken + FIRE_MATCH_SLACK}
    return max(before, key=lambda k: before[k]) if before else None


def _schedule_unreadable(vault: Path) -> list[Finding]:
    """Red while schedule.yaml is there and doesn't load: every tick fails on it, so no schedule starts, and no slot
    can be judged to say so."""
    from scout.schedule import schedule_load_problem

    problem = schedule_load_problem(vault / ".scout-state" / "schedule.yaml")
    if problem is None:
        return []
    return [
        Finding(
            id="schedule.unreadable",
            severity="red",
            since=None,
            summary=f"schedule.yaml doesn't load ({problem}), so no scheduled run starts",
            fix="Fix that in .scout-state/schedule.yaml, then check it with: scoutctl schedule validate",
            source="schedule",
        )
    ]


def _schedule_findings(
    vault: Path,
    loaded: tuple[Schedule, datetime] | None,
    rows: list[OutcomeRow],
    fires: dict[str, datetime],
    *,
    now: datetime,
) -> tuple[list[Finding], tuple[SlotStatus, ...]]:
    statuses: list[SlotStatus] = []
    if loaded is None:
        return _schedule_unreadable(vault), ()
    schedule, schedule_mtime = loaded

    birth = vault_birth(vault)
    # run-outcome.sh records started_at 0 for a run whose start it couldn't read.
    first_row = min((r.started_at for r in rows if r.started_at.timestamp() >= _MIN_SANE_EPOCH), default=None)
    ref = max(birth, schedule_mtime) if birth is not None else None
    # A run longer than its missed window has no ledger row until it ends.
    live_slot = _live_session_slot(vault, fires)
    slot_findings: list[Finding] = []
    stale: list[Finding] = []
    never_fired = 0
    judged = 0
    asleep = read_asleep_skips(vault) if any(s.on_miss is OnMissPolicy.SKIP for s in schedule.values()) else {}
    start_failures = _start_failures(vault, now=now)
    pauses = owner_pause.read(vault)

    def unpaused(since: datetime) -> timedelta:
        """How long ago ``since`` was, without the time the owner had Scout paused: nothing was due then."""
        return now - since - owner_pause.paused_time(pauses, since, now)

    stood_in = _stood_in_for(vault, schedule, fires, now=now)
    for slot in schedule.values():
        failed = start_failures.get(slot.key)
        # Until it starts, or its next turn has come and gone without another failure.
        if (
            failed is not None
            and (slot.key not in fires or fires[slot.key] < failed[0])
            and now - failed[0] <= timedelta(hours=longest_gap_hours(slot.weekdays) + slot.missed_window_hours)
            and not _start_repaired(vault, slot.runner, slot.runtime, *failed, schedule_mtime=schedule_mtime)
        ):
            slot_findings.append(_start_failed_finding(slot.key, slot.runner, slot.runtime, *failed))
        if slot.type is SlotType.MANUAL or slot.runtime is not SlotRuntime.LOCAL:
            continue
        judged += 1
        key = slot.key
        gap = longest_gap_hours(slot.weekdays)
        mw = slot.missed_window_hours
        fire = fires.get(key)
        mine = [r for r in rows if r.slot == key]
        statuses.append(
            SlotStatus(key=key, type=slot.type.value, last_fire=fire, last_outcome=mine[-1] if mine else None)
        )
        skip = asleep.get(key)
        if skip is not None and fire is not None and skip.at <= fire:
            skip = None  # the slot has run since
        if skip is not None and now - skip.at <= ASLEEP_SKIP_NOTE_WINDOW:
            slot_findings.append(_asleep_skip_finding(key, skip))
        # Dropped on purpose for a later one of its type that did fire: not missed, however long it goes on.
        if key in stood_in and unpaused(stood_in[key]) <= timedelta(hours=2 * gap + mw):
            overdue = False
        elif fire is None:
            overdue = ref is not None and unpaused(ref) > timedelta(hours=gap + mw)
        else:
            overdue = unpaused(fire) > timedelta(hours=2 * gap + mw)
        if fire is None:
            if overdue:
                never_fired += 1
                slot_findings.append(
                    Finding(
                        id=f"slot.never_fired:{key}",
                        severity="yellow",
                        since=None,
                        summary=f"{key} has never fired.",
                        fix=_STALE_FIX,
                        source="schedule",
                    )
                )
            continue
        if overdue:
            stale.append(
                Finding(
                    id=f"slot.stale:{key}",
                    severity="yellow",
                    since=fire,
                    summary=f"{key} last fired {_age(now - fire)} ago."
                    + (
                        " Its runs since were skipped: the Mac was asleep or off at their time, and it is set to Skip."
                        if skip is not None
                        else ""
                    ),
                    fix=_ASLEEP_STALE_FIX if skip is not None else _STALE_FIX,
                    source="schedule",
                    cause=ASLEEP_SKIP_CAUSE if skip is not None else None,
                    # Skipped while asleep, as the schedule is set: nothing broke; Run late is in its editor.
                    group=health_groups.FYI if skip is not None else None,
                    action=health_groups.action(health_groups.EDIT_SCHEDULE, key) if skip is not None else None,
                )
            )
        # last-fire.json holds the dispatch or, usually, the session end (a
        # second or two before finished_at); a row that ended at or after the
        # fire (less the slack) covers either.
        if (
            key != live_slot
            and first_row is not None
            and fire > first_row
            and now - fire >= timedelta(hours=mw)
            and not any(r.finished_at >= fire - FIRE_MATCH_SLACK for r in mine)
        ):
            slot_findings.append(
                Finding(
                    id=f"slot.fired_silent:{key}",
                    severity="yellow",
                    since=fire,
                    summary=f"{key} fired at {iso_z(fire)} but no run outcome was recorded.",
                    fix=_SILENT_FIX,
                    source="ledger",
                )
            )
    # Every judged slot not running (stale or never fired), at least one stale: red.
    if stale and len(stale) + never_fired == judged:
        stale = [replace(f, severity="red", group=None, action=None) for f in stale]
    stalled = _scheduler_stalled(vault, now=now, ref=ref) if judged else None
    return ([stalled] if stalled else []) + slot_findings + stale, tuple(statuses)


def _stood_in_for(vault: Path, schedule: Schedule, fires: dict[str, datetime], *, now: datetime) -> dict[str, datetime]:
    """Each collapse slot's newest target the tick dropped for a later slot of its type, when that slot did fire
    since. A slot that was dropped for one that never ran was missed, and stays so."""
    slots = [s for s in schedule.values() if s.on_miss is OnMissPolicy.COLLAPSE]
    if not slots:
        return {}
    lookback = max(2 * longest_gap_hours(s.weekdays) + s.missed_window_hours for s in slots)
    found: dict[str, datetime] = {}
    for _, payload in _event_rows(vault, "slot.skipped", since=now - timedelta(hours=lookback), source=_TICK_SOURCE):
        if not isinstance(payload, dict) or not isinstance(reason := payload.get("reason"), str):
            continue
        key, target = payload.get("slot_key"), _parse_ts(payload.get("target_local"))
        fired = fires.get(reason.removeprefix(COLLAPSED_PREFIX)) if reason.startswith(COLLAPSED_PREFIX) else None
        if isinstance(key, str) and target is not None and fired is not None and fired >= target:
            found[key] = max(target, found.get(key, target))
    return found


def _start_failures(vault: Path, *, now: datetime) -> dict[str, tuple[datetime, str]]:
    """Each slot's newest failed start on a tick, and its error."""
    found: dict[str, tuple[datetime, str]] = {}
    for ts, payload in _event_rows(vault, START_FAILED_EVENT, since=now - START_FAILED_LOOKBACK, source=_TICK_SOURCE):
        if isinstance(payload, dict) and isinstance(key := payload.get("slot_key"), str):
            found[key] = (ts, str(payload.get("error") or ""))
    return found


def _start_repaired(
    vault: Path, runner: str, runtime: SlotRuntime, at: datetime, error: str, *, schedule_mtime: datetime
) -> bool:
    """Whether what kept a slot from starting was put right after the failure at ``at``, so a weekly slot isn't
    red for days after the fix. A wrong guess is short: the next tick that can't start it says so again."""
    if runtime is SlotRuntime.REMOTE:
        return False
    kind = error.split(":", 1)[0]
    if kind == "ConfigError":
        return schedule_mtime > at
    if kind not in ("FileNotFoundError", "PermissionError"):
        return False
    script = vault / runner
    try:
        changed = datetime.fromtimestamp(script.stat().st_ctime, tz=UTC)
    except OSError:
        return False
    # Newer than the failure as well: a script whose interpreter is missing fails the same way and looks fine here.
    return script.is_file() and os.access(script, os.X_OK) and max(changed, schedule_mtime) > at


def _start_failed_finding(key: str, runner: str, runtime: SlotRuntime, at: datetime, error: str) -> Finding:
    """Red: the scheduler is due to start this slot and can't. Names the cause, never the error's own text, which
    holds local paths."""
    kind = error.split(":", 1)[0]
    fix = _START_FAILED_FIX
    if runtime is SlotRuntime.REMOTE:
        why, fix = "it is set to runtime: remote, which Scout can't start yet", _REMOTE_FIX
    elif kind == "FileNotFoundError":
        why = f"{runner} is missing"
    elif kind == "PermissionError":
        why = f"{runner} can't be run (its permissions)"
    elif kind == "UnrecordedSpawn":
        why, fix = (
            "its start couldn't be written down",
            "Check that the disk isn't full and that .scout-logs/usage-tracker.jsonl is yours to write "
            "(`ls -l`; after a sudo command it can belong to root), then: scoutctl bootstrap doctor",
        )
    else:
        why = "its settings were refused" if kind == "ConfigError" else "the system refused to run it"
    return Finding(
        id=f"slot.start_failed:{key}",
        severity="red",
        since=at,
        summary=f"{key} could not start: {why}.",
        fix=fix,
        source="events",
    )


def _asleep_skip_finding(key: str, skip: AsleepSkip) -> Finding:
    """A note: a run of a Skip schedule was dropped because the Mac was asleep or off at its time.

    A note, not a warning: it is what Skip is for. It says so, so the run doesn't read as failed or missing.
    """
    when = f" at {iso_z(skip.target)}" if skip.target is not None else ""
    return Finding(
        id=f"slot.asleep_skipped:{key}",
        severity="note",
        since=skip.at,
        summary=f"{key} did not run{when}: the Mac was asleep or off then, and the schedule is set to Skip.",
        fix=_ASLEEP_FIX,
        source="events",
        cause=ASLEEP_SKIP_CAUSE,
    )


def _scheduler_stalled(vault: Path, *, now: datetime, ref: datetime | None) -> Finding | None:
    """Liveness of the tick itself (#199); only asked when some local slot is judged."""
    tick = last_tick_completed(vault)
    if tick is not None:
        if now - tick <= TICK_STALL:
            return None
        return Finding(
            id="scheduler.stalled",
            severity="red",
            since=tick,
            summary=f"The scheduler has not completed a tick since {iso_z(tick)}.",
            fix=_STALLED_FIX,
            source="events",
        )
    if ref is None or now - ref <= TICK_STALL or not tick_job_installed():
        return None
    return Finding(
        id="scheduler.stalled",
        severity="red",
        since=None,
        summary="The scheduler has never recorded a tick.",
        fix=_STALLED_FIX,
        source="events",
    )


# (warn, dark) days without committed output. Deliberately generous: these mean
# "the lane is broken", not "a quiet night".
LANE_BUDGETS_DAYS = {
    "briefing": (2, 4),
    "consolidation": (2, 4),
    "dreaming": (3, 7),
    "research": (3, 7),
}
DEFAULT_BUDGET = (3, 7)
RECENT_FIRE_DAYS = 1.5  # fired this recently but nothing committed: firing but silent
COMMIT_SCAN = 4000
_LANE_AUTH_RE = re.compile(
    r"OAuth session expired|OAuth token (has )?expired|Failed to authenticate"
    r"|Invalid authentication credentials|API Error: 40[13]",
    re.IGNORECASE,
)
_LANE_DARK_FIX = "Read the newest run log under .scout-logs/ and run: scoutctl bootstrap doctor"
_LANE_SILENT_FIX = (
    "The scheduler is firing this lane and it commits nothing. Check the newest run log: "
    "an expired login, the budget check, or a held lock are the usual causes."
)


def lane_budgets(lane: str, weekdays: tuple[str, ...]) -> tuple[int, int]:
    """(warn, dark) days, widened so a lane's own schedule gaps never read as an outage."""
    warn, dark = LANE_BUDGETS_DAYS.get(lane, DEFAULT_BUDGET)
    gap = longest_gap_hours(weekdays) // 24
    return max(warn, gap), max(dark, gap + 1)


def recent_commits(vault: Path, limit: int = COMMIT_SCAN) -> list[tuple[datetime, str]]:
    """(commit time, subject) for the vault's newest ``limit`` commits; [] without git or a repo.

    Only a repo rooted at the vault counts: a vault nested inside some other
    repository must not be judged by that repository's history.
    """
    env = _git_env()
    try:
        top = subprocess.run(
            ["git", "-C", str(vault), "rev-parse", "--show-toplevel"],
            capture_output=True,
            text=True,
            timeout=10,
            check=False,
            env=env,
        )
        if top.returncode != 0 or not os.path.samefile(top.stdout.strip(), vault):
            return []
        raw = subprocess.run(
            ["git", "-C", str(vault), "log", "-n", str(limit), "--format=%ct%x1f%s"],
            capture_output=True,
            text=True,
            check=True,
            timeout=60,
            env=env,
        ).stdout
    except (OSError, subprocess.SubprocessError):
        return []
    out: list[tuple[datetime, str]] = []
    for line in raw.splitlines():
        epoch, sep, subject = line.partition("\x1f")
        if sep and epoch.isdigit():
            out.append((datetime.fromtimestamp(int(epoch), UTC), subject))
    return out


# A runner log's name: ``<stem>-YYYY-MM-DD_HH-MM.log`` for the run that claimed
# the minute (and every log from before unique names), or
# ``<stem>-YYYY-MM-DD_HH-MM-SS-PID.log`` for a later run in the same minute.
_RUN_LOG_TAIL = r"-(\d{4}-\d{2}-\d{2}_\d{2}-\d{2})(?:-(\d{2})-(\d+))?\.log"
_ANY_RUN_LOG_RE = re.compile(r"[a-z]+" + _RUN_LOG_TAIL)


def run_log_pattern(stem: str) -> re.Pattern[str]:
    """Matches a runner's log names, in both forms, for runner stem ``stem``."""
    return re.compile(re.escape(stem) + _RUN_LOG_TAIL)


def run_log_sort_key(name: str) -> tuple[str, int, int, str]:
    """Orders runner log names by start: minute, then second, then PID.

    Plain text order puts ``…_09-03-25-4242.log`` before ``…_09-03.log`` and a
    short PID after a long one. The minute-named log of a minute sorts first:
    the run that claimed it was that minute's first. Names in neither form sort
    before all others, by text.
    """
    m = _ANY_RUN_LOG_RE.fullmatch(name)
    if m is None:
        return ("", -1, -1, name)
    return (m.group(1), int(m.group(2) or 0), int(m.group(3) or 0), name)


def newest_log_outcome(vault: Path, runner: str | None, ledger_logs: list[str], *, shared: bool) -> str | None:
    """Why a lane's newest run produced nothing, read from its runner log.

    The logs the ledger recorded for the lane are always its own. A runner's
    other logs (``<stem>-YYYY-MM-DD_HH-MM.log`` or, for a later run in the same
    minute, ``<stem>-YYYY-MM-DD_HH-MM-SS-PID.log``; including runs that stopped
    before the ledger step) count only when no other lane uses the same runner:
    run-scout.sh serves both briefing and consolidation and its log names do not
    say which one ran.
    """
    log_dir = vault / ".scout-logs"
    names = {name for name in ledger_logs if (log_dir / name).is_file()}
    m = re.fullmatch(r"run-(.+)\.sh", runner or "")
    if m and not shared:
        pattern = run_log_pattern(m.group(1))
        names |= {p.name for p in log_dir.glob("*.log") if pattern.fullmatch(p.name)}
    if not names:
        return None
    name = max(names, key=run_log_sort_key)
    try:
        text = (log_dir / name).read_text(encoding="utf-8", errors="replace")
    except OSError:
        return None
    if "Budget check: skipping" in text:
        return f"{name}: budget-skip"
    if _LANE_AUTH_RE.search(text):
        return f"{name}: AUTH FAILURE"
    if re.search(r"Another .* session running", text):
        return f"{name}: lock-skip"
    code = re.search(r"exit code: (\d+)", text)
    if code:
        return f"{name}: exit {code.group(1)}"
    return f"{name}: no completion line"


def _days(now: datetime, then: datetime | None) -> float | None:
    return (now - then).total_seconds() / 86400 if then else None


def _days_text(days: float) -> str:
    n = int(days)
    return f"{n} day{'' if n == 1 else 's'}"


def _merged(spans: list[tuple[datetime, datetime]]) -> list[tuple[datetime, datetime]]:
    """``spans`` (both ends included) sorted, with those that overlap or touch joined; one that ends before it
    starts holds no moment and is left out. What :func:`_inside` searches: the ledger keeps every run ever made,
    so asking each span about each commit took seconds after a few years."""
    out: list[tuple[datetime, datetime]] = []
    for start, end in sorted(span for span in spans if span[0] <= span[1]):
        if out and start <= out[-1][1]:
            out[-1] = (out[-1][0], max(out[-1][1], end))
        else:
            out.append((start, end))
    return out


def _inside(when: datetime, merged: list[tuple[datetime, datetime]]) -> bool:
    """Whether ``when`` is in one of the spans :func:`_merged` gave."""
    i = bisect_right(merged, when, key=lambda span: span[0])
    return i > 0 and when <= merged[i - 1][1]


def lane_findings(
    vault: Path,
    schedule: Schedule | None,
    rows: list[OutcomeRow],
    fires: dict[str, datetime],
    *,
    now: datetime,
    commits: list[tuple[datetime, str]] | None = None,
    paused_since: Mapping[str, datetime] | None = None,
) -> list[Finding]:
    """Does each session type (lane) still produce commits? (port of session-lane-liveness.py)

    A lane is every slot of one type, ``manual`` excluded, judged by committed
    output rather than last-fire (which advances even when a run dies at the
    door). With no commit history to read (``commits`` empty, or git absent when
    ``commits`` is None) nothing can be judged, so no lane is reported.

    Verdicts, as the script's: OK and DEGRADED (inside the dark budget) and NO DATA
    YET raise nothing; DARK is ``lane.dark:<type>``, red; FIRING-BUT-SILENT (past
    the dark budget, yet fired within ``RECENT_FIRE_DAYS``) is ``lane.silent:<type>``,
    also red: a broken lane that still fires, which the script exited 3 on and
    pushed. Both ids share one notifier key (``lane:<type>``), so a lane flapping
    between them is one outage.

    ``paused_since`` maps each slot a usage limit still holds to when that limit
    began (:func:`_paused_slots`). A lane whose slots are all held, and that was
    inside its dark budget then, has gone quiet only because its runs are paused,
    which ``runs.paused`` already says, so it is not reported (#424). A lane that
    was already dark is, and so is one with a slot that could still run.
    """
    if schedule is None:
        return []
    if commits is None:
        commits = recent_commits(vault)
    if not commits:
        return []

    lanes: dict[str, list[str]] = {}
    for slot in schedule.values():
        if slot.type is not SlotType.MANUAL:
            lanes.setdefault(slot.type.value, []).append(slot.key)

    def lane_of_slot(slot: str) -> str | None:
        if slot in schedule:
            lane = schedule[slot].type.value
            return lane if lane in lanes else None
        prefix = slot.split("-", 1)[0]  # an unscheduled run such as "dreaming-manual"
        return prefix if prefix in lanes else None

    windows: dict[str, list[tuple[datetime, datetime]]] = {lane: [] for lane in lanes}
    ledger_logs: dict[str, list[str]] = {lane: [] for lane in lanes}
    for row in rows:
        lane = lane_of_slot(row.slot)
        if lane:
            # run-outcome.sh records started_at 0 for a run whose start it
            # couldn't read; that row's window would span 1970..now.
            if row.started_at.timestamp() >= _MIN_SANE_EPOCH:
                windows[lane].append((row.started_at, row.finished_at))
            if row.log:
                ledger_logs[lane].append(row.log)

    covered = {lane: _merged(spans) for lane, spans in windows.items()}
    output: dict[str, datetime] = {}
    for when, subject in commits:
        words = subject.split()
        named = words[0].rstrip(":").lower() if words else ""
        # A subject that names a lane is authoritative; only an unnamed commit is
        # credited to whichever lane's run it landed in.
        if named in lanes:
            owners = {named}
        else:
            owners = {lane for lane, spans in covered.items() if _inside(when, spans)}
        for lane in owners:
            if lane not in output or when > output[lane]:
                output[lane] = when

    findings: list[Finding] = []
    pauses = owner_pause.read(vault)
    for lane in sorted(lanes):
        slots = lanes[lane]
        weekdays = tuple(d for key in slots for d in schedule[key].weekdays)
        warn, dark = lane_budgets(lane, weekdays)
        commit_dt = output.get(lane)
        fire_dt = max((fires[k] for k in slots if k in fires), default=None)
        commit_age, fire_age = _days(now, commit_dt), _days(now, fire_dt)
        first = min((s for s, _ in windows[lane]), default=None)
        observed = _days(now, first)
        # Judged without the time the owner had Scout paused; the summary still says the whole time.
        if observed is not None and first is not None:
            observed -= owner_pause.paused_time(pauses, first, now) / timedelta(days=1)
        quiet = commit_age
        if quiet is not None and commit_dt is not None:
            quiet -= owner_pause.paused_time(pauses, commit_dt, now) / timedelta(days=1)

        if quiet is not None and quiet < dark:
            continue  # OK, or DEGRADED (inside the dark budget): not worth a finding
        if commit_age is None and (observed is None or observed < dark):
            continue  # NO DATA YET: not observed for the lane's whole dark budget
        if paused_since and commit_dt is not None and all(k in paused_since for k in slots):
            if (min(paused_since[k] for k in slots) - commit_dt).days < dark:
                continue  # inside its budget when the usage limit paused its runs
        silent = fire_age is not None and fire_age < RECENT_FIRE_DAYS
        summary = (
            f"{lane} has produced no commits in {_days_text(commit_age)}"
            if commit_age is not None
            else f"{lane} has no commits on record"
        )
        runner = schedule[slots[0]].runner
        shared = any(schedule[k].runner == runner for other in lanes if other != lane for k in lanes[other])
        newest = newest_log_outcome(vault, runner, ledger_logs[lane], shared=shared)
        if newest:
            summary += f"; newest run log: {newest}"
        findings.append(
            Finding(
                id=f"lane.{'silent' if silent else 'dark'}:{lane}",
                severity="red",
                since=commit_dt,
                summary=summary,
                fix=_LANE_SILENT_FIX if silent else _LANE_DARK_FIX,
                source="git",
            )
        )
    return findings


UPDATE_DEFER_HOLD = timedelta(hours=72)
UPDATE_BEHIND_NOTE = timedelta(days=14)
_UPDATE_SOURCE = "update ledger"
_PRE_SWITCH_STEPS = frozenset({"check", "fetch", "venv"})


def _newer(target: str | None, installed: str) -> bool:
    from scout.scripts.self_update import _semver_tuple

    if not target:
        return False
    try:
        return _semver_tuple(target) > _semver_tuple(installed)
    except ValueError:
        return False


def _trailing(rows: list[UpdateOutcome], result: str) -> list[UpdateOutcome]:
    run: list[UpdateOutcome] = []
    for row in reversed(rows):
        if row.result != result:
            break
        run.append(row)
    return run[::-1]


def _update_words(row: UpdateOutcome) -> str:
    """The newest attempt in a few words, for ``update.last`` (and the app's "Updates" row)."""
    target = row.target or "a new version"
    return {
        "up_to_date": f"up to date ({row.target or row.from_version})",
        "applied": f"updated to {target}",
        "applied_with_sidecars": f"updated to {target}, with files to merge",
        "waiting_release": f"{target} is not published yet, or is still settling",
        "deferred": f"put off: {row.detail}",
        "held": f"on hold: {row.detail}",
        "failed": f"the update to {target} failed at the {row.step} step",
    }[row.result]


def owner_pause_findings(vault: Path, *, now: datetime) -> list[Finding]:
    """A note while the owner has Scout paused, so a quiet week explains itself. A pause file that can't be read
    also holds every run, and that one is the owner's to put right."""
    paused = owner_pause.active(vault, now)
    if paused is None:
        return []
    if not paused.readable:
        return [
            Finding(
                id="runs.pause_unreadable",
                severity="red",
                since=paused.since,
                summary="Scout is paused: its pause file (.scout-state/pause.json) can't be read, so no run starts.",
                fix="Run scoutctl resume to start runs again, or scoutctl pause to stay paused.",
                source="schedule",
            )
        ]
    until = f"until {iso_z(paused.until)}" if paused.until is not None else "until you resume it"
    return [
        Finding(
            id=OWNER_PAUSED_FINDING_ID,
            severity="note",
            since=paused.since,
            summary=f"You paused Scout: no run starts {until}.",
            fix="Nothing to fix. To start runs again now: scoutctl resume",
            source="schedule",
            until=paused.until,
        )
    ]


def update_findings(vault: Path, rows: list[UpdateOutcome], *, now: datetime) -> list[Finding]:
    """``update.*`` findings from the headless-update ledger (spec §4.2, #360)."""
    if not rows:
        return []
    newest = rows[-1]
    log_hint = f" (log: .scout-logs/{newest.log})" if newest.log else ""
    findings: list[Finding] = []
    if newest.result == "failed":
        engine = (
            "the current engine still runs" if newest.step in _PRE_SWITCH_STEPS else "the vault may be partly upgraded"
        )
        findings.append(
            Finding(
                id="update.failed",
                severity="red",
                since=_trailing(rows, "failed")[0].at,
                summary=f"Scout's update to {newest.target or 'a new version'} failed at the {newest.step} step; "
                f"{engine}. {newest.detail}".strip(),
                fix=f"Run: scoutctl bootstrap upgrade{log_hint}",
                source=_UPDATE_SOURCE,
            )
        )
    elif newest.result == "held":
        findings.append(
            Finding(
                id="update.held",
                severity="yellow",
                since=newest.at,
                summary=f"Scout's update to {newest.target or 'a new version'} is on hold: {newest.detail}".strip(),
                fix=f"Run: scoutctl bootstrap doctor{log_hint}",
                source=_UPDATE_SOURCE,
            )
        )
    elif newest.result == "deferred":
        first = _trailing(rows, "deferred")[0]
        if now - first.at > UPDATE_DEFER_HOLD:
            findings.append(
                Finding(
                    id="update.held",
                    severity="yellow",
                    since=first.at,
                    summary=f"Scout's update to {newest.target or 'a new version'} has been put off for "
                    f"{_age(now - first.at)}: {newest.detail}".strip(),
                    fix=f"Run: scoutctl self-update run{log_hint}",
                    source=_UPDATE_SOURCE,
                )
            )
    if newest.sidecars:
        from scout.scripts.brain_merge import pending_brain_sidecars

        pending = [s for s in newest.sidecars if s in set(pending_brain_sidecars(vault))]
        if pending:
            findings.append(
                Finding(
                    id="update.sidecars",
                    severity="yellow",
                    since=newest.at,
                    summary=f"The update to {newest.target} left files to merge by hand: {', '.join(pending)}. "
                    "Scout keeps running on the current versions.",
                    fix="Run: scoutctl bootstrap drift, then scoutctl bootstrap resolve",
                    source=_UPDATE_SOURCE,
                )
            )
    if newest.result != "not_eligible":
        findings.append(
            Finding(
                id="update.last",
                severity="note",
                since=newest.at,
                summary=f"Updates automatically. Last checked {_age(now - newest.at)} ago: {_update_words(newest)}.",
                fix="Run: scoutctl self-update run --dry-run",
                source=_UPDATE_SOURCE,
            )
        )
    if _newer(newest.target, newest.from_version):
        if newest.result == "not_eligible" and newest.managed_by in ("dev", "unknown"):
            findings.append(
                Finding(
                    id="update.behind",
                    severity="note",
                    since=newest.at,
                    summary=f"This engine ({newest.managed_by}, {newest.from_version}) is behind the latest "
                    f"release {newest.target}; Scout does not update it automatically.",
                    fix="Update the checkout yourself, then run: scoutctl bootstrap upgrade",
                    source=_UPDATE_SOURCE,
                    # A checkout its owner updates by hand: no button can do it, so it is news, not a fix.
                    group=health_groups.FYI,
                    action=None,
                )
            )
        elif (
            newest.result != "not_eligible"
            and newest.release_published_at is not None
            and now - newest.release_published_at > UPDATE_BEHIND_NOTE
        ):
            findings.append(
                Finding(
                    id="update.behind",
                    severity="note",
                    since=newest.release_published_at,
                    summary=f"Scout {newest.target} was released {_age(now - newest.release_published_at)} ago; "
                    f"this engine is still on {newest.from_version}.",
                    fix="Run: scoutctl self-update run",
                    source=_UPDATE_SOURCE,
                )
            )
    return findings


_TOKEN_FIX = "Open Terminal and run: scoutctl auth setup-token"


# How the per-connector alerts' one cause is fixed (spec 2026-12-08 §7). Before runs choose their sign-in
# (``scoutctl auth prepare-run``, P1), a stored token outranks the login, so signing in alone doesn't move runs.
_CONNECTORS_TOKEN_FIX = "Sign in to Claude again so runs get your connectors{ends}."
_CONNECTORS_TOKEN_FIX_PRE_P1 = (
    _CONNECTORS_TOKEN_FIX + " Runs keep using the stored token until you remove it with scoutctl auth clear; "
    "after that they have no fallback if the sign-in lapses."
)
_CONNECTORS_ENV_FIX = "Remove CLAUDE_CODE_OAUTH_TOKEN from the scheduler's environment so runs use your Claude login"
# Signing in again is the Mac app's "Sign in to Claude again", or `scoutctl auth login` without the app (#956):
# both renew the login and record its new end date, which `claude auth login` alone doesn't.
_SIGN_IN_AGAIN = 'choose "Sign in to Claude again" in the Scout app, or run: scoutctl auth login'
_CONNECTORS_UNAVAILABLE_FIX = f"Check your connectors at claude.ai (Settings > Connectors), then {_SIGN_IN_AGAIN}"
LOGIN_ENDING_AHEAD = timedelta(days=5)
_LOGIN_FIX = _SIGN_IN_AGAIN[0].upper() + _SIGN_IN_AGAIN[1:]


def _login_ends_at(home: Path | None) -> datetime | None:
    """When the Claude login's sign-in ends, from the owner's login record (never the CLI). None without one.

    The record and its reader belong to the re-login work (``claude_auth.read_login_record(home=None) ->
    LoginRecord | None``, spec 2026-12-08 sign-in-again §4.3); until that lands there is no reader, and
    nothing here warns. The seam is by name, so a different name, signature or ``method`` value would
    also stay silent: ``test_the_login_record_seam_matches_the_reader`` writes a record the reader's way
    and fails once the reader exists and disagrees.
    """
    from scout import claude_auth

    reader = getattr(claude_auth, "read_login_record", None)
    if reader is None:
        return None
    try:
        record = reader(home=home)
    except Exception:  # noqa: BLE001 - another card's reader: a failure is "no record", never a crash in health
        return None
    ends = getattr(record, "ends_at", None) if getattr(record, "method", None) == "claude.ai" else None
    return ends if isinstance(ends, datetime) and ends.tzinfo is not None else None


def _day(dt: datetime, zone: tzinfo) -> str:
    return f"{dt.astimezone(zone):%Y-%m-%d}"


def connector_findings(
    rows: list[OutcomeRow], *, vault: Path, home: Path | None, now: datetime, tz: tzinfo | None = None
) -> list[Finding]:
    """``connectors.unavailable``, ``connectors.off_by_token`` and ``auth.login_ending`` (spec 2026-12-08 §7).

    One finding for a run that got no claude.ai connector, from what its ledger row measured
    (``scout.claude_ai_offer.connector_loss``); the connector report holds back the per-connector alerts
    while either holds. ``auth.login_ending`` warns before the Claude login's sign-in ends, unless runs
    are on the token, whose finding names the date already.
    """
    from scout import claude_ai_offer

    zone = tz or resolve_timezone(vault)
    ends = _login_ends_at(home)
    on = f" (your sign-in ends on {_day(ends, zone)})" if ends else ""
    loss = claude_ai_offer.connector_loss(rows, vault=vault, now=now)
    found: list[Finding] = []
    if loss is not None and loss.kind == claude_ai_offer.UNAVAILABLE:
        found.append(
            Finding(
                id=claude_ai_offer.UNAVAILABLE,
                severity="red",
                since=loss.row.finished_at,
                summary=(
                    f"The last {loss.row.slot} run signed in with your Claude login but was offered none of your "
                    "claude.ai connectors (Granola, Slack, Gmail…)."
                ),
                fix=_CONNECTORS_UNAVAILABLE_FIX,
                source="ledger",
            )
        )
    elif loss is not None:
        env = loss.row.sign_in == "environment"
        prepared = loss.row.sign_in_reason is not None  # only `auth prepare-run` (P1) names a reason
        fix = _CONNECTORS_TOKEN_FIX if prepared else _CONNECTORS_TOKEN_FIX_PRE_P1
        found.append(
            Finding(
                id=claude_ai_offer.OFF_BY_TOKEN,
                severity="yellow",
                since=loss.row.finished_at,
                summary=(
                    "Scheduled runs sign in with a long-lived token"
                    + (" (CLAUDE_CODE_OAUTH_TOKEN in their environment)" if env else "")
                    + ", so they get none of your claude.ai connectors (Granola, Slack, Gmail…)."
                ),
                fix=_CONNECTORS_ENV_FIX if env else fix.format(ends=on),
                source="ledger",
            )
        )
    if ends is not None and (loss is None or loss.kind != claude_ai_offer.OFF_BY_TOKEN):
        today, last = now.astimezone(zone).date(), ends.astimezone(zone).date()
        if today >= last or ends - now <= LOGIN_ENDING_AHEAD:
            verb = "ended" if ends <= now else "ends"
            found.append(
                Finding(
                    id="auth.login_ending",
                    severity="red" if today >= last else "yellow",
                    since=None,
                    summary=f"Your Claude sign-in for runs {verb} on {_day(ends, zone)}.",
                    fix=_LOGIN_FIX,
                    source="token",
                )
            )
    return found


def token_findings(found: list[Finding], *, vault: Path, home: Path | None, now: datetime) -> list[Finding]:
    """Adjust for a stored long-lived token (#267, run-health P6).

    The token overrides the login, so a rejection names the token's fix, not
    `claude auth login`. A token inside its last 30 days, or past them, is yellow:
    it lasts a year and nothing else says when that is. So is a last run that
    couldn't read the stored token (a locked Keychain) and fell back to the login.
    """
    from scout import claude_auth

    last = claude_auth.last_sign_in(vault)
    if last is not None and last.token_unreadable:
        found = [
            *found,
            Finding(
                id="auth.token_unreadable",
                severity="yellow",
                since=last.at,
                summary=(
                    "The last scheduled run couldn't read the stored long-lived Claude token (is the "
                    "Keychain locked?) and used your interactive login, which expires."
                ),
                fix="Check it with: scoutctl auth status (keep the login Keychain unlocked while runs fire)",
                source="token",
            ),
        ]
    st = claude_auth.status(claude_auth.default_store(home=home), now=now)
    if st.mode != "token":
        return found
    out = []
    for f in found:
        if f.id == "auth.expired":
            summary = f.summary.replace("your Claude login expired", "your stored Claude token was rejected")
            f = replace(f, summary=summary, fix=f"{_TOKEN_FIX} (or scoutctl auth clear to use your Claude login)")
        out.append(f)
    expiry = st.expiry_text()
    if st.expiring and expiry:
        out.append(
            Finding(
                id="auth.token_expiring",
                severity="yellow",
                since=None,
                summary=f"The long-lived Claude token scheduled runs use {expiry}.",
                fix=_TOKEN_FIX,
                source="token",
            )
        )
    return out


def engine_findings(*, home: Path | None) -> list[Finding]:
    """A dev-managed engine checkout that scheduled runs would execute unreviewed.

    A dev engine is an editable install, so its working tree is what the next scheduled run
    executes, and a checkout off main or a release tag blocks the upgrade. Scheduled runs once
    branched and edited that checkout directly; engine edits belong in a clone under
    ~/.scout-worktrees/ (phases/core/git-setup.md). Other managers own their engine trees.
    """
    from scout.scripts.engine_pointer import read_pointer

    pointer = read_pointer(home=home or Path.home())
    if pointer is None or pointer.managed_by != "dev":
        return []
    st = checkout_state(Path(pointer.engine_root))
    if st is None:
        return []
    found = []
    if st.changes:
        named = st.changes[0] if len(st.changes) == 1 else f"e.g. {st.changes[0]}"
        it = "it runs" if len(st.changes) == 1 else "they run"
        blocks = "blocks" if len(st.changes) == 1 else "block"
        found.append(
            Finding(
                id="engine.dirty",
                severity="yellow",
                since=None,
                summary=(
                    f"The engine checkout scheduled runs use ({st.root}) has {len(st.changes)} uncommitted "
                    f"{noun(len(st.changes), 'change')} ({named}): {it} in every scheduled run, unreviewed, "
                    f"and {blocks} upgrades."
                ),
                fix=(
                    f"Save the work as a branch or PR from a clone under {WORKTREES_HINT}, then in Terminal: "
                    f"git -C {st.root} status (and restore each file)"
                ),
                source="git",
            )
        )
    if st.off_release:
        where = f"branch {st.branch}" if st.branch else "a detached HEAD"
        found.append(
            Finding(
                id="engine.off_release",
                severity="yellow",
                since=None,
                summary=(
                    f"The engine checkout scheduled runs use ({st.root}) is on {where}, not main or a release "
                    f"tag, so upgrades can't move it."
                ),
                fix=(
                    f"Push any work on it from a clone under {WORKTREES_HINT}, then in Terminal: "
                    f"git -C {st.root} switch main"
                ),
                source="git",
            )
        )
    return found


def progress_findings(vault: Path, *, now: datetime, env: Mapping[str, str] | None = None) -> list[Finding]:
    """``session.no_progress``: the live lock holder's watcher saw no progress past the reaper's ceiling.

    The same line and the same ceiling (``SCOUT_LOCK_MAX_AGE_SECS``, awake time)
    the lock reaper reads (``scout.run_progress``), so health calls a session
    stuck exactly when the next run would reap it, and a run whose log only the
    lease keepalive writes is not mistaken for one that works. Nothing without
    a fresh line: no watcher (an older runner), a dead one, or no live holder.

    The ceiling is ``SCOUT_LOCK_MAX_AGE_SECS`` from *this* process's environment
    (default 7200 s). The reaper reads it from the runner's, i.e. the launchd
    job's: set it in both places, or health and the reaper disagree on when.
    """
    from scout import run_progress

    lock = vault / ".scout-logs" / run_progress.LOCK_NAME
    beat = run_progress.read_fresh(run_progress.heartbeat_path(vault), now=now.timestamp())
    if beat is None or not run_state.lock_held(vault) or run_progress.lock_pid(lock) != beat.runner_pid:
        return []
    ceiling = run_progress.env_secs(
        run_progress.MAX_AGE_SECS_ENV,
        run_progress.DEFAULT_MAX_AGE_SECS,
        os.environ if env is None else env,
        allow_zero=True,
    )
    if beat.stalled_s <= ceiling:
        return []
    return [
        Finding(
            id="session.no_progress",
            severity="yellow",
            since=datetime.fromtimestamp(beat.progress_at, UTC),
            summary=(
                f"The run holding the vault lock (PID {beat.runner_pid}) has made no progress for "
                f"{beat.stalled_s // 60} min of awake time: its agent burns no CPU and starts no tools."
            ),
            fix=(
                "The next scheduled run reaps it. To end it now, stop that PID's process group; its log is " + beat.log
            ),
            source="state",
            log=beat.log,
        )
    ]


def _paused_slots(
    schedule: Schedule | None, rows: list[OutcomeRow], *, vault: Path, now: datetime
) -> dict[str, datetime]:
    """Each scheduled slot whose agent runtime a usage limit holds now, with when that pause began. A slot whose
    runtime can't be told counts as Claude's, which is what its runner falls back to."""
    from scout.agent_runtimes.resolve import default_runtime

    began = {
        runtime: pause.began
        for runtime in {row_runtime(r) for r in rows}
        if (pause := usage_pause(rows, now=now, runtime=runtime)) is not None
    }
    if schedule is None or not began:
        return {}
    try:
        fallback = default_runtime(vault).runtime
    except Exception:  # noqa: BLE001 - run health never breaks on a setting it can't read
        fallback = CLAUDE_RUNTIME
    runtimes = {key: slot.agent_runtime or fallback for key, slot in schedule.items()}
    return {key: began[runtime] for key, runtime in runtimes.items() if runtime in began}


def evaluate(vault: Path, *, now: datetime | None = None, home: Path | None = None) -> RunHealth:
    """``home`` locates the stored Claude token and the engine pointer (default: the real home)."""
    now = now or datetime.now(UTC)
    rows = with_log_reset(read_outcomes(vault), vault)
    found = token_findings(ledger_findings(rows, vault=vault, now=now), vault=vault, home=home, now=now)
    found += connector_findings(rows, vault=vault, home=home, now=now)
    found += progress_findings(vault, now=now)
    loaded = _load_schedule(vault)
    fires = read_last_fires(vault)
    sched, slots = _schedule_findings(vault, loaded, rows, fires, now=now)
    schedule = loaded[0] if loaded else None
    held = _paused_slots(schedule, rows, vault=vault, now=now)
    lanes = lane_findings(vault, schedule, rows, fires, now=now, paused_since=held)
    updates = update_findings(vault, read_updates(vault), now=now)
    engine = engine_findings(home=home)
    config = config_findings(vault) + runtime_auth_findings(vault) + brain_drift_findings(vault=vault)
    delegates = delegate_findings(vault) + delegate_inbox_findings(vault) + research_pull_findings(vault)
    delegates += auto_copy_findings(vault)
    edits = kb_edit_findings(rows, vault=vault, now=now)
    edits += unfinished_merge_findings(vault=vault, now=now) + damaged_git_findings(vault=vault)
    edits += trigger_findings(vault=vault)
    refused = refused_call_findings(vault=vault, now=now)
    pushes = engine_push_findings(home=home, now=now) + engine_clone_findings(home=home, now=now)
    return build_report(
        found
        + owner_pause_findings(vault, now=now)
        + sched
        + lanes
        + updates
        + engine
        + config
        + delegates
        + edits
        + refused
        + pushes,
        now=now,
        last_ok_at=_last_ok_at(rows),
        slots=slots,
    )
