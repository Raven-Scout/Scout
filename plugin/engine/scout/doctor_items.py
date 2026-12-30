"""The doctor's errors, warnings and notes as grouped items (health messages redesign, step 1).

``scoutctl bootstrap doctor --json`` keeps ``errors``, ``warnings`` and ``notes`` as they are and adds
``items``: one entry per line, each with the ``check`` it comes from, the user-facing ``group`` (see
:mod:`scout.health_groups`), that group's ``severity`` and an ``action`` the app can offer. The doctor's own
severity and exit code don't change (D2).

A line's check comes from one ordered table of ``(check, sources, pattern, group, action)``: the first
row whose source matches and whose pattern finds the text wins. Privacy-drift warnings are matched by their
triage kind first (their text names files). A line no row knows gets ``doctor.other`` and a group by where
it came from: an error is ``broken``, a warning ``fix``, a note ``fyi``.

Warnings come from the doctor's triage entries, reviewed ones included, so an item keeps its triage id,
files and review state. Errors and notes have no id of their own: theirs is ``error.``/``note.`` and the
first 12 hex digits of the text's sha256.
"""

from __future__ import annotations

import hashlib
import re
from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass
from typing import TYPE_CHECKING, Any

from scout import health_groups as hg

if TYPE_CHECKING:
    from scout.doctor_triage import TriageEntry

ERROR, WARNING, NOTE = "error", "warning", "note"
OTHER = "doctor.other"
_FALLBACK = {ERROR: (hg.BROKEN, hg.INVESTIGATE), WARNING: (hg.FIX, hg.INVESTIGATE), NOTE: (hg.FYI, None)}


@dataclass(frozen=True)
class Rule:
    check: str
    sources: frozenset[str]
    pattern: re.Pattern[str]
    group: str
    action: str | None = None
    # The action's target: a fixed string, or the pattern's first group when "\\1".
    target: str | None = None


def _rule(
    check: str, sources: str, pattern: str, group: str, action: str | None = None, target: str | None = None
) -> Rule:
    return Rule(check, frozenset(sources.split()), re.compile(pattern), group, action, target)


E, W, N, WN = ERROR, WARNING, NOTE, f"{WARNING} {NOTE}"

# Ordered: the first match wins, so narrower rows come before the broader ones they overlap.
RULES: tuple[Rule, ...] = (
    # -- errors: Scout can't run (spec Appendix A.2) ------------------------------------------------------------
    _rule(
        "install.vault_missing", E, r"^vault (?:path is not a directory|directory missing)", hg.BROKEN, hg.REPAIR_ENGINE
    ),
    _rule("install.schedule", E, r"^(?:missing schedule\.yaml|schedule\.yaml invalid)", hg.BROKEN, hg.INVESTIGATE),
    _rule(
        "install.config",
        E,
        r"^(?:missing scout-config\.yaml|scout-config\.yaml(?: invalid|: plugin\.version_at))",
        hg.BROKEN,
        hg.INVESTIGATE,
    ),
    _rule("install.core_file", E, r"^cat-1 file", hg.BROKEN, hg.REPAIR_ENGINE),
    _rule(
        "install.jobs",
        E,
        r"^(?:plist references|crontab references|cron: |launchd: |scoutctl resolves into ~/)",
        hg.BROKEN,
        hg.REPAIR_ENGINE,
    ),
    _rule("install.claude_bin", E, r"^run-scout\.sh: CLAUDE_BIN", hg.BROKEN, hg.INVESTIGATE),
    _rule(
        "install.runtime_missing",
        f"{E} {W}",
        r"isn't installed, or isn't on the PATH|can't read its version|^could not look for the \S+ CLI",
        hg.BROKEN,
        hg.INVESTIGATE,
    ),
    # -- warnings (Appendix A.3) --------------------------------------------------------------------------------
    _rule("install.brain_missing", W, r"^brain file missing", hg.FIX, hg.UPDATE_SCOUT),
    # Its fix re-runs the vault upgrade, which starts the history once git is there.
    _rule("install.vault_history", W, r"^the Scout folder keeps no history", hg.FIX, hg.REPAIR_ENGINE),
    _rule("install.snapshot", W, r"^snapshot missing", hg.FIX, hg.UPDATE_SCOUT),
    _rule(
        "install.sidecar",
        W,
        r"\.proposed-merge pending|has conflict markers|was removed without `scoutctl bootstrap resolve"
        r"|^unresolved merge conflict in",
        hg.WAITING,
        hg.MERGE_WITH_CLAUDE,
    ),
    _rule("install.runner_backup", W, r"^runner backup present", hg.FYI),
    _rule(
        "install.drift_conflict", W, r"^vault edit to .* conflicts with a plugin update", hg.WAITING, hg.REVIEW_DRIFT
    ),
    _rule("brain.drift", W, r"^\S+\.md: \S+ of it \(.*\) was edited in place", hg.FIX, hg.INVESTIGATE),
    _rule("brain.overlay_pending", W, r"^phases\.local/\S+/ has rules .* doesn't carry yet", hg.FIX, hg.INVESTIGATE),
    _rule("brain.overlay_uncommitted", W, r"phases\.local/ paths? not committed", hg.FIX, hg.INVESTIGATE),
    _rule("brain.overlay_refused", W, r" — it is left out of \S+\.md$", hg.FIX, hg.INVESTIGATE),
    _rule("install.scout_tz", W, r"^(?:scout/)?scripts/scout-tz\.sh", hg.FIX, hg.UPDATE_SCOUT),
    _rule("install.undo_leftovers", W, r"leftover undo temp file", hg.FIX, hg.INVESTIGATE),
    _rule(
        "install.engine_pointer",
        W,
        r"engine pointer|^scoutctl shim at|^~/\.local/bin/scoutctl runs|ProgramArguments empty"
        r"|^could not parse .*install-plist",
        hg.FIX,
        hg.REPAIR_ENGINE,
    ),
    _rule("install.job_check_skipped", W, r"skipped job registration check", hg.FYI),
    _rule(
        "config.connectors_custom",
        W,
        r"^connectors\.custom\.yaml: |restricts its tools|\(skipped until fixed\)$",
        hg.FIX,
        hg.INVESTIGATE,
    ),
    _rule("config.wrap_channels", W, r"change notify\.wrap_channels", hg.FIX, hg.INVESTIGATE),
    _rule("config.vault_maintenance", W, r"^scout-config\.yaml: vault_maintenance: ", hg.FIX, hg.INVESTIGATE),
    _rule(
        "config.heartbeat",
        W,
        r"^scout-config\.yaml: .*(?:, using the default |: unknown key, ignored)",
        hg.FIX,
        hg.INVESTIGATE,
    ),
    _rule("limits.ignored", W, r"budget\.per_runtime\.", hg.WAITING, hg.INVESTIGATE),
    _rule(
        "action_items.size",
        W,
        r"^action items: .* past its hard limit",
        hg.FIX,
        hg.RUN_MAINTENANCE,
        "action_items_fit",
    ),
    _rule("action_items.duplicates", W, r"^action items: .* open twice", hg.WAITING, hg.INVESTIGATE),
    _rule("kb_lint.unreadable", W, r"^kb-lint: the kb_lint config can't be read", hg.FIX, hg.INVESTIGATE),
    _rule("kb_lint.exclude", W, r"^kb-lint: .*report_exclude_globs", hg.FIX, hg.INVESTIGATE),
    _rule("kb_lint.budget", W, r"^kb-lint: ", hg.FIX, hg.INVESTIGATE),
    _rule(
        "lab.unverified_comments",
        W,
        r"unverified owner-attributed comment|record of the owner's comments can't be trusted",
        hg.WAITING,
        hg.INVESTIGATE,
    ),
    _rule("lab.migration", W, r"Lab migration", hg.FIX, hg.INVESTIGATE),
    _rule(
        "vault.git_store",
        W,
        r"git has stopped packing|the vault's git store|loose objects|worktree records point at folders"
        r"|^\S+ holds more than ",
        hg.FIX,
        hg.RUN_MAINTENANCE,
        "vault",
    ),
    _rule(
        "scan.failed",
        W,
        r"^could not check (?:vault drift|scout-config\.yaml run limits)|^privacy: could not check",
        hg.FIX,
        hg.CHECK_AGAIN,
    ),
    _rule("privacy.unchecked", W, r"^privacy: .*made while the privacy check could not run", hg.BROKEN, hg.INVESTIGATE),
    _rule("privacy.blocked", W, r"^privacy: .* in the last 7 days", hg.GUARDED),
    _rule("privacy.repo_sync_cache", W, r"^repo sync: ", hg.FIX, hg.INVESTIGATE),
    _rule("logs.size", W, r"^\.scout-(?:logs|state)/\S+ is past .*, the log size threshold: ", hg.FIX, hg.INVESTIGATE),
    _rule("logs.size_capped", N, r"^\.scout-(?:logs|state)/\S+ is past .*, the log size threshold: ", hg.FYI),
    _rule("logs.tracker_span", W, r"^\.scout-logs/usage-tracker\.jsonl and its older copy keep less than ", hg.FIX),
    _rule("logs.config", N, r"^scout-config\.yaml: logs\.max_mb: ", hg.FYI),
    _rule("limits.usage_future_rows", W, r"usage-tracker\.jsonl has .* dated in the future", hg.FIX, hg.INVESTIGATE),
    _rule("gates.probe", W, r"^gate probe failed", hg.BROKEN, hg.INVESTIGATE),
    _rule("gates.shell_snapshot", W, r"^Claude Code's shell snapshot", hg.FIX, hg.UPDATE_SCOUT),
    _rule(
        "sandbox.status",
        W,
        r"Scheduled runs are skipped until `scoutctl sandbox status`",
        hg.BROKEN,
        hg.OPEN_SETTINGS,
        "run_protection",
    ),
    _rule(
        "sandbox.status",
        W,
        r"^run sandbox|without the write sandbox|Scheduled runs go ahead under Claude Code's sandbox",
        hg.FIX,
        hg.OPEN_SETTINGS,
        "run_protection",
    ),
    _rule("delegate.tracked_copies", W, r"^delegate inboxes: .* committed", hg.FIX, hg.INVESTIGATE),
    _rule("delegate.sync", W, r"^delegate mirror (\S+?): ", hg.FIX, hg.SYNC_DELEGATE, "\\1"),
    # An inbox's pull: Investigate, since Sync now is the mirror's sync and pulls nothing in.
    _rule("delegate.inbox", W, r"^delegate inbox \S+?: ", hg.FIX, hg.INVESTIGATE),
    _rule("delegate.sync", W, r"^delegate (?:mirrors|inboxes): ", hg.FIX, hg.INVESTIGATE),
    _rule("runs.timeout", W, r"^slot \S+: .*(?:run timeout|above)", hg.WAITING, hg.INVESTIGATE),
    _rule(
        "runtime.setup",
        W,
        r"isn't signed in for scheduled runs|run template isn't as Scout writes it|in a HOME of its own"
        r"|; until then its runs are skipped\.$",
        hg.FIX,
        hg.INVESTIGATE,
    ),
    _rule("auth.token_expiry", W, r"^the long-lived Claude token scheduled runs use", hg.FIX, hg.SIGN_IN),
    _rule("auth.wrapper_predates_token", W, r"claude-with-retry\.sh predates", hg.FIX, hg.UPDATE_SCOUT),
    _rule("process.stale_sign_in", W, r"^a scoutctl sign-in has been waiting", hg.FIX, hg.INVESTIGATE),
    # -- notes (Appendix A.4): status lines the Settings cards show, and fyi items ------------------------------
    _rule(
        "status.sandbox",
        N,
        r"^run sandbox: |^this shell has |write sandbox turned off|turn it back on with `scoutctl sandbox on`$",
        hg.FYI,
    ),
    _rule("status.gate_probe", N, r"^gate probe passed", hg.FYI),
    _rule("status.brokers", N, r"^run broker(?:s:| queue:)", hg.FYI),
    _rule("status.sign_in", N, r"^Scheduled runs use |^The last scheduled run \(", hg.FYI),
    _rule(
        "status.delegate",
        N,
        r"^delegate (?:mirror|inbox)e?s? ?\S*: (?:last synced|never synced|last pulled|never pulled|checked outside)",
        hg.FYI,
    ),
    _rule("install.vault_edits", N, r"vault edits that upgrades keep", hg.FYI, hg.REVIEW_DRIFT),
    _rule("install.parked", N, r"^an upgrade replaced .* parked", hg.FYI, hg.REVIEW_DRIFT),
    _rule("kb.interactive", N, r"^kb: .* for an interactive rebuild", hg.FYI, hg.INVESTIGATE),
    _rule("kb.search_rg", N, r"^kb search: no rg", hg.FIX, hg.INVESTIGATE),
    _rule("mcp.engine_version", WN, r"^the MCP server|^MCP server:", hg.FIX, hg.INVESTIGATE),
    _rule("kb.fact_check", N, r"^kb: the dreaming fact-check", hg.FYI),
    _rule("runs.timeout_readiness", N, r"no awake length|^could not compare run lengths|^run timeout off; ", hg.FYI),
    _rule(
        "process.long_running",
        N,
        r"^long-running scoutctl process|^a claude setup-token has been waiting|^couldn't list running processes",
        hg.FYI,
    ),
    _rule("status.brain_drift", N, r"^brain drift \(share of each brain file|^could not measure brain drift", hg.FYI),
    _rule("health.unavailable", N, r"^run health could not be evaluated", hg.BROKEN, hg.INVESTIGATE),
)

# Privacy-drift warnings by their triage kind: their text names files, so the kind is what is stable.
_KIND_RULES: dict[str, tuple[str, str, str | None]] = {
    "privacy.script-raw-kb-read": ("privacy.script-raw-kb-read", hg.WAITING, hg.INVESTIGATE),
    "privacy.script-raw-kb-read.internal": ("privacy.script-raw-kb-read.internal", hg.FYI, None),
    "privacy.runner-no-reader": ("privacy.runner_no_reader", hg.FIX, hg.INVESTIGATE),
}


def classify_line(text: str, source: str, kind: str | None = None) -> tuple[str, str, dict[str, str | None] | None]:
    """``(check, group, action)`` for one doctor line from *source* (error, warning or note)."""
    if kind in _KIND_RULES:
        check, group, act = _KIND_RULES[kind]
        return check, group, hg.action(act) if act else None
    for rule in RULES:
        if source not in rule.sources:
            continue
        m = rule.pattern.search(text)
        if m is None:
            continue
        target = m.group(1) if rule.target == "\\1" else rule.target
        return rule.check, rule.group, hg.action(rule.action, target) if rule.action else None
    group, act = _FALLBACK[source]
    return OTHER, group, hg.action(act) if act else None


def _text_id(prefix: str, text: str) -> str:
    return f"{prefix}.{hashlib.sha256(text.encode('utf-8')).hexdigest()[:12]}"


def _item(
    *,
    item_id: str,
    text: str,
    source: str,
    kind: str | None = None,
    items: Sequence[str] = (),
    review: dict[str, Any] | None = None,
) -> dict[str, Any]:
    check, group, act = classify_line(text, source, kind)
    return {
        "id": item_id,
        "check": check,
        "group": group,
        "severity": hg.severity_for(group),
        "action": act,
        "text": text,
        "items": list(items),
        "source": source,
        "review": review,
    }


@dataclass(frozen=True)
class Overlap:
    """A doctor line that run health also reports (spec 2026-12-12 §4.6.1): a line of ``check`` whose text
    matches ``line`` is the same condition as a run-health finding of one of ``covers``; when ``keyed``, only a
    finding about the same delegate (the key the line names)."""

    check: str
    line: re.Pattern[str]
    covers: tuple[str, ...]
    keyed: bool = False


# The line's own key, and the key a run-health delegate finding names ("Delegate mirror <key> failed ...").
def _line(kind: str, condition: str) -> re.Pattern[str]:
    """A delegate line of one condition (``delegate mirror <key>: the last sync failed ...``); group 1 is the key."""
    return re.compile(rf"^delegate {kind} (\S+?): {condition}")


_FINDING_KEY = re.compile(r"^Delegate (?:mirror|inbox) (\S+?)(?::|\s)")

OVERLAPS: tuple[Overlap, ...] = (
    Overlap("gates.probe", re.compile(r"^gate probe failed"), ("gates.probe_unsafe", "gates.not_loaded")),
    # A delegate's line, condition by condition, for the same delegate only. A mirror push that didn't finish
    # has no run-health finding of its own, so nothing covers it.
    Overlap("delegate.sync", _line("mirror", "the last sync failed"), ("delegate.sync_failed",), keyed=True),
    Overlap("delegate.sync", _line("mirror", "behind HEAD"), ("delegate.sync_stalled",), keyed=True),
    Overlap("delegate.inbox", _line("inbox", "the last pull failed"), ("delegate.inbox_failed",), keyed=True),
    Overlap("delegate.inbox", _line("inbox", "not pulled for over a day"), ("delegate.inbox_stalled",), keyed=True),
    Overlap(
        "delegate.inbox", _line("inbox", r"\d+ files? in its copies folder"), ("delegate.inbox_untaken",), keyed=True
    ),
    Overlap("auth.token_expiry", re.compile(r"^the long-lived Claude token"), ("auth.token_expiring",)),
    # The sandbox's lines are told apart by their words: a conflict or a check that couldn't run is its own item.
    Overlap(
        "sandbox.status", re.compile(r"Scheduled runs are skipped until `scoutctl sandbox status`"), ("sandbox.failed",)
    ),
    Overlap(
        "sandbox.status",
        re.compile(r"^the last scheduled run ran without the write sandbox"),
        ("runs.sandbox_env_off",),
    ),
    Overlap("brain.drift", re.compile(r"^\S+\.md: \S+ of it \(.*\) was edited in place"), ("brain.drift",)),
    # Only the pending sidecar is update.sidecars; conflict markers or a removed file are the doctor's alone.
    Overlap("install.sidecar", re.compile(r"\.proposed-merge pending"), ("update.sidecars",)),
)


def covered_by(item: Mapping[str, Any], run_health: Iterable[tuple[str, str]]) -> str | None:
    """The run-health check that already reports *item*'s condition, given each finding's (check, summary)."""
    for o in OVERLAPS:
        if o.check != item["check"] or not (m := o.line.search(item["text"])):
            continue
        for check, summary in run_health:
            if check not in o.covers:
                continue
            if o.keyed and not ((k := _FINDING_KEY.match(summary)) and k.group(1) == m.group(1)):
                continue
            return check
    return None


def build_items(
    errors: Iterable[str],
    notes: Iterable[str],
    triage: Iterable[TriageEntry],
    *,
    run_health: Iterable[tuple[str, str]] = (),
) -> list[dict[str, Any]]:
    """Every doctor line as an item: errors, then warnings (from *triage*, reviewed ones too), then notes. A line
    that a run-health finding (*run_health*: each finding's check and summary) already reports keeps its item,
    with ``covered_by`` that finding's check, so a client shows the condition once (:data:`OVERLAPS`); older
    clients, which don't know the key, still show the line."""
    seen: dict[str, int] = {}

    def unique(item_id: str) -> str:  # the same text twice keeps ids unique, as the triage does
        seen[item_id] = seen.get(item_id, 0) + 1
        return item_id if seen[item_id] == 1 else f"{item_id}#{seen[item_id]}"

    out = [_item(item_id=unique(_text_id(ERROR, t)), text=t, source=ERROR) for t in errors]
    for e in triage:
        review = {"reviewable": e.reviewable, "fingerprint": e.fingerprint, "reviewed_at": e.reviewed_at}
        out.append(_item(item_id=e.id, text=e.summary, source=WARNING, kind=e.kind, items=e.items, review=review))
    out.extend(_item(item_id=unique(_text_id(NOTE, t)), text=t, source=NOTE) for t in notes)
    findings = list(run_health)
    for i in out:
        i["covered_by"] = covered_by(i, findings)
    return out
