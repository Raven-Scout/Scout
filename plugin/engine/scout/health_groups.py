"""Who has to act on a Health item, and what the fix is (spec 2026-12-12, health messages).

Every run-health finding and every doctor line belongs to one of five groups. The group says who has
to act, not how loud the engine's check is:

- ``broken``: Scout isn't doing its job, or a safety guarantee may have failed. The only red.
- ``waiting``: something only the owner can decide, which won't clear by itself.
- ``fix``: upkeep with a known fix; today's runs are fine.
- ``guarded``: a safety check stopped something and nothing got out.
- ``fyi``: clears by itself, or is a status line.

A finding's severity follows from its group (``severity_for``), so ``red`` keeps one meaning for the
notifier, the menu bar and ``scoutctl health``'s exit code. The ``action`` is a verb the app turns
into a button. The app never runs a command it is sent: it maps a kind it knows to a screen it has.
"""

from __future__ import annotations

from dataclasses import replace
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from scout.health import Finding

BROKEN = "broken"
WAITING = "waiting"
FIX = "fix"
GUARDED = "guarded"
FYI = "fyi"
GROUPS = (BROKEN, WAITING, FIX, GUARDED, FYI)
# Bumped by a release that moves findings between groups: the notifier's first sweep under a new version doesn't
# announce "recovered" for a red that is still reported, only no longer red (scout.health_notify.plan).
GROUPS_VERSION = 1

_SEVERITY = {BROKEN: "red", WAITING: "yellow", FIX: "yellow", GUARDED: "note", FYI: "note"}

# Action kinds (spec §4.3). Targets name what the action is about: a slot, a delegate, a branch, a file,
# a Settings card or a maintenance job.
REVIEW_INBOX = "review_inbox"
REVIEW_ENGINE_BRANCH = "review_engine_branch"
SIGN_IN = "sign_in"
UPDATE_SCOUT = "update_scout"
REVIEW_DRIFT = "review_drift"
MERGE_WITH_CLAUDE = "merge_with_claude"
EDIT_SCHEDULE = "edit_schedule"
REPAIR_ENGINE = "repair_engine"
RUN_MAINTENANCE = "run_maintenance"
SYNC_DELEGATE = "sync_delegate"
OPEN_SETTINGS = "open_settings"
CHECK_AGAIN = "check_again"
INVESTIGATE = "investigate"


def severity_for(group: str) -> str:
    """The red/yellow/note a group stands for; an unknown group reads as yellow, never hidden."""
    return _SEVERITY.get(group, "yellow")


def check_of(finding_id: str) -> str:
    """The stable family of an id: ``slot.stale:morning-briefing`` is ``slot.stale``."""
    return finding_id.split(":", 1)[0]


def action(kind: str, target: str | None = None) -> dict[str, str | None]:
    return {"kind": kind, "target": target}


def _target(finding_id: str) -> str | None:
    """What an id names after its colon (a slot, a delegate key), if anything."""
    _, sep, rest = finding_id.partition(":")
    return rest if sep and rest else None


# check -> (group, action kind). A pair of groups means "by the producer's severity": red takes the
# first, anything else the second. None as the kind is no button.
_Rule = tuple[str | tuple[str, str], str | None]
_TABLE: dict[str, _Rule] = {
    # Sign-in.
    "auth.expired": (BROKEN, SIGN_IN),
    "connectors.unavailable": (BROKEN, SIGN_IN),
    "auth.login_ending": ((BROKEN, WAITING), SIGN_IN),
    "connectors.off_by_token": (WAITING, SIGN_IN),
    "auth.token_expiring": (WAITING, SIGN_IN),
    "auth.token_unreadable": (FIX, OPEN_SETTINGS),
    # Runs failing, paused or skipped.
    "runs.failing": ((BROKEN, FIX), INVESTIGATE),
    "runs.paused": (FYI, None),
    "runs.paused_by_owner": (FYI, None),
    "runs.pause_unreadable": (BROKEN, None),
    "runs.failed_today": (FYI, INVESTIGATE),
    "runs.recurring": (FIX, INVESTIGATE),
    "runs.hollow_ok": (FIX, INVESTIGATE),
    "runs.budget_check_failed": (BROKEN, INVESTIGATE),
    "lock.skips": (FIX, INVESTIGATE),
    "lease.unavailable": ((BROKEN, FYI), CHECK_AGAIN),
    "lease.held": (FYI, None),
    "session.no_progress": (FYI, None),
    # Safety: gates, runtimes, the sandbox, integrity and the brokers.
    "gates.probe_unsafe": (BROKEN, INVESTIGATE),
    "gates.not_loaded": (BROKEN, INVESTIGATE),
    "agent_runtime.refused": (BROKEN, INVESTIGATE),
    "agent_runtime.signed_out": (BROKEN, INVESTIGATE),
    "agent_runtime.fallback": (FIX, INVESTIGATE),
    "agent_runtime.denied_calls": (GUARDED, INVESTIGATE),
    "sandbox.failed": (BROKEN, OPEN_SETTINGS),
    "runs.unsandboxed": (FIX, OPEN_SETTINGS),
    "runs.sandbox_env_off": (FIX, OPEN_SETTINGS),
    "run.integrity_restored": (WAITING, INVESTIGATE),
    "run.integrity_unchecked": (FIX, INVESTIGATE),
    "run.hook_timeout": (FYI, INVESTIGATE),
    "runs.broker_unavailable": (FIX, UPDATE_SCOUT),
    "broker.queue_unsafe": (BROKEN, INVESTIGATE),
    "broker.queue_failed": (WAITING, INVESTIGATE),
    "runs.refused_calls": (GUARDED, None),
    "config.unreadable": (BROKEN, INVESTIGATE),
    # The changes map and the KB.
    "changes.unbrokered_attribution": (FIX, UPDATE_SCOUT),
    "changes.shallow_vault": (FIX, INVESTIGATE),
    "vault.merge_unfinished": (BROKEN, INVESTIGATE),
    "vault.git_damaged": (BROKEN, INVESTIGATE),
    "kb.interpreter_edits": (FYI, None),
    # Brain files grown in place rather than assembled (#929): runs work; moving the rules to keep into
    # phases.local/ is the fix, and Claude can sort them.
    "brain.drift": (FIX, INVESTIGATE),
    # Scout's own code.
    "engine.review_pending": (WAITING, REVIEW_ENGINE_BRANCH),
    "engine.push_refused": (GUARDED, None),
    "engine.push_credential": (WAITING, INVESTIGATE),
    "engine.push_failed": (FIX, CHECK_AGAIN),
    "engine.clones": (FYI, None),
    "engine.dirty": (WAITING, INVESTIGATE),
    "engine.off_release": (WAITING, INVESTIGATE),
    # Delegates.
    "delegate.inbox_waiting": (WAITING, REVIEW_INBOX),
    # Sync now is the mirror's sync, which pulls nothing in: an inbox gets Investigate until an inbox sync exists.
    "delegate.inbox_failed": (FIX, INVESTIGATE),
    "delegate.inbox_stalled": (FIX, INVESTIGATE),
    "delegate.sync_failed": (FIX, SYNC_DELEGATE),
    "delegate.sync_stalled": (FIX, SYNC_DELEGATE),
    "delegate.inbox_untaken": (FIX, INVESTIGATE),
    "delegate.inbox_state": (FIX, INVESTIGATE),
    "delegate.inbox_batches": (FIX, INVESTIGATE),
    "delegate.inbox_stray": (FIX, INVESTIGATE),
    "delegate.state_unverified": (FIX, INVESTIGATE),
    "delegate.state_unreadable": (FIX, INVESTIGATE),
    # The automatic copy to Agnes (scout.repo_autocopy).
    "auto_copy.stopped": (FIX, INVESTIGATE),
    "auto_copy.quiet": (FIX, INVESTIGATE),
    # Research from Agnes (scout.repo_research).
    "research_pull.stopped": (FIX, INVESTIGATE),
    "research_pull.unreachable": (FIX, INVESTIGATE),
    "research_pull.git_not_hidden": (FIX, INVESTIGATE),
    # The schedule.
    "slot.stale": ((BROKEN, FIX), CHECK_AGAIN),
    "slot.never_fired": ((BROKEN, FIX), CHECK_AGAIN),
    "slot.start_failed": (BROKEN, INVESTIGATE),
    "slot.fired_silent": (FYI, None),
    "slot.asleep_skipped": (FYI, EDIT_SCHEDULE),
    "triggers.failing": (FIX, INVESTIGATE),
    "scheduler.stalled": (BROKEN, REPAIR_ENGINE),
    "lane.dark": (BROKEN, INVESTIGATE),
    "lane.silent": (BROKEN, INVESTIGATE),
    "schedule.unreadable": (BROKEN, INVESTIGATE),
    # Updates.
    "update.failed": (BROKEN, UPDATE_SCOUT),
    "update.held": (WAITING, INVESTIGATE),
    "update.sidecars": (WAITING, MERGE_WITH_CLAUDE),
    "update.behind": (FIX, UPDATE_SCOUT),
    "update.last": (FYI, None),
}

# Settings cards an open_settings action opens, by check.
_SETTINGS_TARGET = {
    "auth.token_unreadable": "sign_in",
    "sandbox.failed": "run_protection",
    "runs.unsandboxed": "run_protection",
    "runs.sandbox_env_off": "run_protection",
}

# Actions whose target is the id's own suffix (a slot or a delegate key).
_SUFFIX_TARGET = {EDIT_SCHEDULE, SYNC_DELEGATE, REVIEW_INBOX}

# An id the table doesn't know keeps a group from its severity, and is never folded away when yellow.
_UNKNOWN = {"red": BROKEN, "yellow": WAITING, "note": FYI}


def _default(f: Finding) -> tuple[str, dict[str, str | None] | None]:
    check = check_of(f.id)
    rule = _TABLE.get(check)
    if rule is None:
        return _UNKNOWN.get(f.severity, WAITING), action(INVESTIGATE)
    groups, kind = rule
    if isinstance(groups, tuple):
        group = groups[0] if f.severity == "red" else groups[1]
        if group == BROKEN and kind == CHECK_AGAIN:
            # Every schedule stale is the scheduler, not one slot; a lease refused 3+ times won't pass on a retry.
            kind = REPAIR_ENGINE if check.startswith("slot.") else INVESTIGATE
    else:
        group = groups
    if kind is None:
        return group, None
    target = _SETTINGS_TARGET.get(check) if kind == OPEN_SETTINGS else None
    if kind in _SUFFIX_TARGET:
        target = _target(f.id)
    return group, action(kind, target)


def classify(f: Finding) -> Finding:
    """``f`` with its group and action filled in where the producer left them, and its severity the group's.

    A producer sets ``group`` (and ``action``) itself when the data decides it: which check refused a push,
    whether a script carries a vault edit. The table covers everything else."""
    group, act = _default(f)
    group = f.group or group
    act = f.action if f.group or f.action is not None else act
    return replace(f, group=group, action=act, severity=severity_for(group))
