"""Connector health report — rolls up `.scout-logs/connector-calls-*.jsonl`
into `scout/records/connector-health.md` (layout v2; `knowledge-base/` on a vault that
hasn't moved) and fires alerts.

Direct port of ``~/Scout/scripts/connector-health-report.sh``. Rules preserved:
  - Mode-aware baseline: alert if connector was healthy on >=2 of last 3 prior
    same-mode runs (or >=1 of 1-2 if fewer same-mode runs exist).
  - Chronic-skip override: >=3 consecutive dark runs in a required mode -> alert.
  - Pattern #48 suppression: total_ok_ever == 0 -> don't alert (unwired).
  - Warning rule: >=3 calls + >50% errors (skipped if connector already CRITICAL).

Connector roster sourced from :mod:`scout.connectors` (Task 1) — replaces the
hardcoded CRITICAL / OPTIONAL / REQUIRED_IN / REMEDIATION dicts in the bash.

Note on timezone: the bash original hardcoded ``-4`` (EDT only); an earlier
port hardcoded ``America/New_York``. Timestamps now render in the CONFIGURED
zone (scout.config.resolve_timezone, #207) with the real ``%Z`` abbreviation.
"""

from __future__ import annotations

import collections
import contextlib
import json
import os
import subprocess
import time
from collections.abc import Iterable
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any
from zoneinfo import ZoneInfo

from scout import claude_ai_offer, connector_calls, layout, paths, safe_write
from scout.config import resolve_timezone
from scout.connectors import Capability, Connector, ConnectorRegistry, load_registry
from scout.events import Event, now_iso
from scout.health import read_outcomes
from scout.ids import new_ulid
from scout.plural import count
from scout.schedule import SlotType
from scout.sessions._atomic import atomic_write_text

# Set for the length of one run(): the zone is read from the config once,
# not once per rendered timestamp (11 config reads per report before #80).
_run_zone: ZoneInfo | None = None


def _zone() -> ZoneInfo:
    """Configured display/day-boundary zone (was hardcoded ET; #207)."""
    return _run_zone if _run_zone is not None else resolve_timezone()


DEFAULT_WINDOW_DAYS = 14
DEFAULT_RETAIN_DAYS = connector_calls.RETAIN_DAYS
# Per-file summary of the ledger under .scout-cache/ (#80); see load_records.
INDEX_FILENAME = "connector-calls-index.json"
INDEX_VERSION = 1
# A file modified this recently isn't summarised: on a coarse-timestamp
# filesystem a same-size rewrite in the same tick would keep its stat key.
_RACY_WINDOW_NS = 2_000_000_000
DEFAULT_MATRIX_DEPTH = 10
WARN_TOTAL_THRESHOLD = 3
WARN_ERR_RATIO = 0.5
HEALTHY_OK_THRESHOLD = 3
DARK_GAP_THRESHOLD = 3
# Pattern #54: if a connector logged a healthy run in ANY mode within this window,
# a 0-call (not 0-error) current run is "alive but unused this mode", not an outage.
CROSS_MODE_LIVENESS_WINDOW = timedelta(hours=4)

# The macOS app's alert contract. `connector-alerts.log` is for people; the app
# reads this file instead. See `render_alerts_state` for the format.
ALERTS_STATE_FILENAME = "connector-alerts.json"
ALERTS_STATE_SCHEMA_VERSION = 1


# ----- data structures -----------------------------------------------------


@dataclass(frozen=True)
class Alert:
    level: str  # "CRITICAL" | "WARNING"
    name: str  # display name
    reason: str
    connector_key: str
    err_sample: str

    def to_dict(self) -> dict[str, str]:
        return {
            "level": self.level,
            "name": self.name,
            "reason": self.reason,
            "connector_key": self.connector_key,
            "err_sample": self.err_sample,
        }


# ----- I/O layer -----------------------------------------------------------


def _default_now() -> datetime:
    """Module-level seam so tests can monkeypatch the clock."""
    return datetime.now(UTC)


_StatKey = list[int]


def _stat_key(st: os.stat_result) -> _StatKey:
    return [st.st_mtime_ns, st.st_ctime_ns, st.st_size, st.st_ino]


def _read_index(path: Path) -> dict[str, dict[str, Any]]:
    """The per-file index, or empty when it is missing, torn or from another version."""
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    if not isinstance(data, dict) or data.get("version") != INDEX_VERSION or not isinstance(data.get("files"), dict):
        return {}
    return data["files"]


def _write_index(path: Path, files: dict[str, dict[str, Any]]) -> None:
    """Replace the index atomically; a failure only costs the next run a re-read."""
    with contextlib.suppress(OSError):
        path.parent.mkdir(parents=True, exist_ok=True)
        safe_write.atomic_write_text(path, json.dumps({"version": INDEX_VERSION, "files": files}, sort_keys=True))


def _all_before(entry: dict[str, Any] | None, key: _StatKey, cutoff: datetime) -> bool:
    """True when the index proves every row of this unchanged file predates ``cutoff``."""
    if not isinstance(entry, dict) or entry.get("key") != key:
        return False
    newest = entry.get("max_ts")
    if newest is None:
        return True  # no row with a readable timestamp: the file contributes nothing
    try:
        return bool(datetime.fromisoformat(newest) < cutoff)
    except (TypeError, ValueError):
        return False


def load_records(
    log_dir: Path,
    *,
    window_days: int = DEFAULT_WINDOW_DAYS,
    now: datetime | None = None,
    index_path: Path | None = None,
) -> list[dict[str, Any]]:
    """Load JSONL records inside the rolling window, skipping interactive runs.

    Each returned record has an extra ``_ts`` key holding a ``datetime``.
    Malformed lines and unreadable files are silently skipped — same as bash.

    With ``index_path`` (#80), a small index remembers each file's newest row
    timestamp under the file's stat key (mtime, ctime, size, inode). A file
    whose key is unchanged and whose newest row is older than the cutoff is
    skipped without being opened: none of its rows could be returned. Any
    change to a file changes its key, so it is read again; a file's name is
    never trusted for its dates. The result is exactly what a full read gives.
    """
    n = now or _default_now()
    cutoff = n - timedelta(days=window_days)
    records: list[dict[str, Any]] = []
    log_dir = Path(log_dir)
    index = _read_index(index_path) if index_path is not None else {}
    seen: dict[str, dict[str, Any]] = {}
    for path in sorted(log_dir.glob(connector_calls.GLOB)):
        try:
            st = path.stat()
        except OSError:
            continue
        # Stat before the read: an append landing mid-read changes the key,
        # so the next run reads the file again.
        key = _stat_key(st)
        if _all_before(index.get(path.name), key, cutoff):
            seen[path.name] = index[path.name]
            continue
        newest: datetime | None = None
        try:
            with open(path, encoding="utf-8") as f:
                for line in f:
                    try:
                        r = json.loads(line)
                    except (ValueError, json.JSONDecodeError):
                        continue
                    try:
                        ts = datetime.fromisoformat(r["ts"].replace("Z", "+00:00"))
                    except (KeyError, ValueError, AttributeError):
                        continue
                    old = ts < cutoff
                    if newest is None or ts > newest:
                        newest = ts
                    if old:
                        continue
                    if r.get("mode", "interactive") in ("interactive", "unknown"):
                        continue
                    r["_ts"] = ts
                    records.append(r)
        except OSError:
            continue
        if time.time_ns() - st.st_mtime_ns > _RACY_WINDOW_NS:
            seen[path.name] = {"key": key, "max_ts": newest.isoformat() if newest else None}
    if index_path is not None and seen != index:
        _write_index(index_path, seen)
    return records


def cleanup_old_jsonl(
    log_dir: Path,
    *,
    retain_days: int = DEFAULT_RETAIN_DAYS,
    now: datetime | None = None,
) -> None:
    """Delete connector-calls-*.jsonl files older than ``retain_days``.

    Bash filename format: ``connector-calls-YYYY-MM-DD.jsonl``. Date is treated
    as UTC midnight to match bash semantics (``replace(tzinfo=UTC)``). The
    writers prune the same way on each day's first row (#66).
    """
    connector_calls.prune(Path(log_dir), retain_days=retain_days, now=now or _default_now())


# ----- aggregation ---------------------------------------------------------


SessionList = list[tuple[str, list[dict[str, Any]]]]
StatsMap = dict[str, dict[str, dict[str, int]]]


def group_by_session(records: list[dict[str, Any]]) -> SessionList:
    """Group records by session_id, sorted by min(_ts) ascending.

    Bash behavior preserved: a session's ordering key is the FIRST timestamp.
    """
    sessions: dict[str, list[dict[str, Any]]] = collections.defaultdict(list)
    for r in records:
        sessions[r.get("session_id", "unknown")].append(r)
    return sorted(sessions.items(), key=lambda kv: min(r["_ts"] for r in kv[1]))


def compute_stats(session_list: SessionList, alertable_keys: Iterable[str]) -> StatsMap:
    """stats[connector_key][session_id] = {"ok": N, "err": M}."""
    keys = set(alertable_keys)
    stats: StatsMap = {c: collections.defaultdict(lambda: {"ok": 0, "err": 0}) for c in keys}
    for sid, recs in session_list:
        for r in recs:
            c = r.get("connector")
            if c not in keys:
                continue
            bucket = "err" if r.get("error") else "ok"
            stats[c][sid][bucket] += 1
    return stats


def _current_slot_type(mode: str, *, data_dir: Path | None = None) -> SlotType:
    """Look up ``mode`` (a slot key) in the active schedule and return its SlotType.

    Falls back to the plugin-shipped default schedule if the vault file is
    absent (e.g. on a fresh install or in a test fixture). Returns
    ``SlotType.MANUAL`` for unrecognized slot keys — manual is intentionally
    excluded from any connector's ``required_in_types``, so an unknown mode
    never accidentally fires a chronic-skip alert.

    Lazy imports (``scout.schedule``) keep this side-effect-free at module
    import time and avoid any circular-import surprises.
    """
    from scout.schedule import load_default_schedule, load_schedule

    target = data_dir if data_dir is not None else paths.data_dir()
    vault_schedule = paths.state_dir(target) / "schedule.yaml"
    try:
        sched = load_schedule(vault_schedule) if vault_schedule.exists() else load_default_schedule()
    except Exception:
        # Defensive: a malformed vault schedule should not crash the health
        # report. Fall back to defaults.
        sched = load_default_schedule()
    if mode in sched:
        return sched[mode].type
    return SlotType.MANUAL


def _alertable_registry(registry: ConnectorRegistry) -> dict[str, Connector]:
    """Connectors that can be alerting subjects.

    Outbound-only connectors (e.g. ``notify:telegram``) are excluded — outbound
    failures don't fail a run. Anything with ``inbound`` or ``meta`` capability
    counts.
    """
    out: dict[str, Connector] = {}
    for key, c in registry.items():
        caps = set(c.capabilities)
        if Capability.INBOUND in caps or Capability.META in caps:
            out[key] = c
    return out


# ----- alert rules ---------------------------------------------------------


def _ok_count(stats: StatsMap, c: str, sid: str) -> int:
    return stats[c][sid]["ok"]


def _err_count(stats: StatsMap, c: str, sid: str) -> int:
    return stats[c][sid]["err"]


def dark_runs(stats: StatsMap, c: str, session_list: SessionList) -> int:
    """Consecutive runs (including current) with 0 OK calls."""
    n = 0
    for sid, _ in reversed(session_list):
        if stats[c][sid]["ok"] == 0:
            n += 1
        else:
            break
    return n


def total_ok_ever(
    stats: StatsMap,
    c: str,
    prior_sessions: SessionList,
    current_sid: str,
) -> int:
    return sum(stats[c][sid]["ok"] for sid, _ in prior_sessions) + stats[c][current_sid]["ok"]


def last_healthy_ts(
    stats: StatsMap,
    c: str,
    prior_sessions: SessionList,
    sessions_by_id: dict[str, list[dict[str, Any]]],
    threshold: int = HEALTHY_OK_THRESHOLD,
) -> datetime | None:
    """Most recent prior run with >= threshold OK calls; else None."""
    for sid, _ in reversed(prior_sessions):
        if stats[c][sid]["ok"] >= threshold:
            return sessions_by_id[sid][0]["_ts"]
    return None


def mode_baseline(
    stats: StatsMap,
    c: str,
    prior_sessions: SessionList,
    mode: str,
    sessions_by_id: dict[str, list[dict[str, Any]]],
    n: int = 3,
) -> tuple[int, int]:
    """Return (samples, healthy) for the last n prior runs of ``mode``.

    Healthy = ok_count >= 3.
    """
    same = [sid for sid, _ in prior_sessions if sessions_by_id[sid][0].get("mode") == mode][-n:]
    healthy = sum(1 for sid in same if stats[c][sid]["ok"] >= HEALTHY_OK_THRESHOLD)
    return len(same), healthy


def recent_error_sample(records: list[dict[str, Any]], c: str, limit: int = 140) -> str:
    """Most recent non-empty error snippet for ``c`` (truncated)."""
    for r in reversed(records):
        if r.get("connector") != c or not r.get("error"):
            continue
        snippet = r.get("err") or ""
        if snippet:
            return snippet[:limit]
    return ""


def fmt_ts(ts: datetime | None) -> str:
    if not ts:
        return "never"
    return ts.astimezone(_zone()).strftime("%b %-d %H:%M %Z")


def compute_critical_alerts(
    stats: StatsMap,
    session_list: SessionList,
    sessions_by_id: dict[str, list[dict[str, Any]]],
    alertable: dict[str, Connector],
    records: list[dict[str, Any]],
    *,
    data_dir: Path | None = None,
) -> list[Alert]:
    """Mode-aware critical-connector rule + chronic-skip override + Pattern #48."""
    alerts: list[Alert] = []
    if not session_list:
        return alerts
    current_sid = session_list[-1][0]
    current_mode = sessions_by_id[current_sid][0].get("mode", "unknown")
    prior_sessions = session_list[:-1]

    # Plan 5: connectors are required by SLOT TYPE, not slot key. Resolve the
    # current run's slot type once via the schedule (vault → defaults).
    current_slot_type = _current_slot_type(current_mode, data_dir=data_dir)

    for c, connector in alertable.items():
        curr_ok = _ok_count(stats, c, current_sid)
        if curr_ok != 0:
            continue
        curr_err = _err_count(stats, c, current_sid)
        gap = dark_runs(stats, c, session_list)
        samples, healthy = mode_baseline(stats, c, prior_sessions, current_mode, sessions_by_id, n=3)
        if samples >= 3:
            should_alert = healthy >= 2
        elif samples >= 1:
            should_alert = healthy >= 1
        else:
            should_alert = False

        mode_required = connector.required_in_type(current_slot_type)
        chronic = gap >= DARK_GAP_THRESHOLD and mode_required

        # A connector that was never ATTEMPTED this run produced no evidence about its
        # health. `curr_ok == 0 and curr_err == 0` means unexercised: the PostToolUse
        # hook logs every call, so no row at all means no call was made. That is a
        # property of the run (a short run, one that didn't need the connector), and
        # `mode_baseline` can't tell it from an outage: it asks "do prior runs of this
        # mode usually call it?", which is a statement about runs, not the connector.
        #
        # So an unexercised connector only reaches CRITICAL through the chronic-skip
        # backstop: >=3 consecutive dark runs in a slot type that REQUIRES it. That
        # costs up to two runs of detection latency for a connector that dies
        # silently, and removes a false CRITICAL on every run that simply didn't
        # call a healthy connector.
        if curr_err == 0:
            should_alert = chronic
        elif chronic:
            # Chronic-skip override: dark for >=3 runs in a slot type that requires
            # this connector.
            should_alert = True

        if not should_alert:
            continue

        # Pattern #48: never-wired connectors don't get OUTAGE alerts.
        if total_ok_ever(stats, c, prior_sessions, current_sid) == 0:
            continue

        last_ok = last_healthy_ts(stats, c, prior_sessions, sessions_by_id, HEALTHY_OK_THRESHOLD)

        # Pattern #54: cross-mode liveness. If this run made no error calls (the
        # connector simply wasn't exercised in this mode) AND the connector was
        # healthy in ANY mode within the liveness window, it's alive — not an
        # outage. Suppress the false CRITICAL. Error calls this run still alert.
        current_ts = sessions_by_id[current_sid][0]["_ts"]
        if curr_err == 0 and last_ok is not None and current_ts - last_ok <= CROSS_MODE_LIVENESS_WINDOW:
            continue

        # Say which kind of zero this is. "0 successful calls" reads as "it was
        # called and failed"; when curr_err is also 0 nothing was called at all, and
        # the alert rests on the run gap rather than on any observed failure.
        observed = (
            f"{count(curr_err, 'failed call')} in `{current_mode}` run"
            if curr_err
            else (
                f"NOT CALLED in `{current_mode}` run (no successes, no errors — "
                f"alerting on the {gap}-run gap, not on an observed failure)"
            )
        )
        reason = (
            f"{observed}; "
            f"{healthy}/{samples} prior `{current_mode}` runs were healthy; "
            f"dark for {count(gap, 'run')} total; last healthy {fmt_ts(last_ok)}"
        )
        alerts.append(
            Alert(
                level="CRITICAL",
                name=connector.display_name,
                reason=reason,
                connector_key=c,
                err_sample=recent_error_sample(records, c),
            )
        )
    return alerts


def compute_warning_alerts(
    stats: StatsMap,
    current_sid: str,
    alertable: dict[str, Connector],
    records: list[dict[str, Any]],
    critical_keys: set[str],
) -> list[Alert]:
    alerts: list[Alert] = []
    for c, connector in alertable.items():
        if c in critical_keys:
            continue
        ok = _ok_count(stats, c, current_sid)
        err = _err_count(stats, c, current_sid)
        total = ok + err
        if total >= WARN_TOTAL_THRESHOLD and err / total > WARN_ERR_RATIO:
            alerts.append(
                Alert(
                    level="WARNING",
                    name=connector.display_name,
                    reason=f"{err}/{total} calls errored this run ({int(err / total * 100)}%)",
                    connector_key=c,
                    err_sample=recent_error_sample(records, c),
                )
            )
    return alerts


# ----- rendering -----------------------------------------------------------


def _compact_mode(mode: str) -> str:
    return (
        mode.replace("consolidation-", "c-").replace("morning-briefing", "morning").replace("weekend-briefing", "wknd")
    )


def _matrix_cell(stats: StatsMap, c: str, sid: str) -> str:
    s = stats[c][sid]
    total = s["ok"] + s["err"]
    if total == 0:
        return "·"
    if s["ok"] == 0:
        return "❌"
    if total >= WARN_TOTAL_THRESHOLD and s["err"] / total > WARN_ERR_RATIO:
        return f"⚠️ {s['ok']}/{total}"
    return f"✅ {s['ok']}"


_HELD_BACK = {
    claude_ai_offer.UNAVAILABLE: "the newest run signed in with your Claude login but was offered none of them.",
    claude_ai_offer.OFF_BY_TOKEN: "scheduled runs sign in with a long-lived token, which gets none of them.",
}


def hold_back_claude_ai(alerts: list[Alert], loss: claude_ai_offer.ConnectorLoss | None) -> list[Alert]:
    """``alerts`` without the claude.ai connectors' own while the newest run was offered none of them."""
    if loss is None:
        return alerts
    return [a for a in alerts if not a.connector_key.startswith(claude_ai_offer.CONNECTOR_KEY_PREFIX)]


def render_health_md(
    *,
    now: datetime,
    session_list: SessionList,
    sessions_by_id: dict[str, list[dict[str, Any]]],
    stats: StatsMap,
    registry: ConnectorRegistry,
    alertable: dict[str, Connector],
    alerts: list[Alert],
    records: list[dict[str, Any]],
    lint_overrides: int | None = None,
    cap_markers: list[dict[str, Any]] | None = None,
    held_back: str | None = None,
) -> str:
    recent = session_list[-DEFAULT_MATRIX_DEPTH:]
    recent_ids = [sid for sid, _ in recent]

    lines: list[str] = [
        "# Connector Health",
        "",
        "Parent: [[knowledge-base]]",
        "",
        f"**Last updated:** {now.astimezone(_zone()).strftime('%Y-%m-%d %H:%M %Z')}",
        f"**Window:** last 14 days, scheduled scout runs only (`{len(recent)}` of `{len(session_list)}` shown).",
        *([f"**KB lint overrides (14d):** {lint_overrides}"] if lint_overrides is not None else []),
        *[
            f"**⚠️ Call log capped:** the {m['_ts'].astimezone(_zone()).strftime('%Y-%m-%d')} log hit its daily "
            f"size cap at {m['_ts'].astimezone(_zone()).strftime('%H:%M %Z')}; calls after that were not logged, "
            "so that day's counts are low."
            for m in cap_markers or []
        ],
        *([f"**claude.ai connectors not alerted:** {held_back} See `scoutctl health`."] if held_back else []),
        "",
    ]

    if alerts:
        lines += ["## 🔴 Active Alerts", ""]
        for a in alerts:
            icon = "🔴" if a.level == "CRITICAL" else "⚠️"
            connector = registry[a.connector_key] if a.connector_key in registry else None
            detail = (
                connector.remediation.detail
                if connector and connector.remediation.detail
                else "Check the connector status manually and restore it."
            )
            lines.append(f"### {icon} {a.name} — {a.level}")
            lines.append(a.reason)
            lines.append("")
            if a.err_sample:
                lines.append(f"**Last error logged:** `{a.err_sample}`")
                lines.append("")
            lines.append(f"**How to fix:** {detail}")
            lines.append("")
        lines.append("---")
        lines.append("")

    lines += [
        "## Status (last 10 scheduled runs)",
        "",
        "`✅ N` = N successful calls · `⚠️ ok/tot` = errors >50% · `❌` = 0 calls this run · `·` = no attempts",
        "",
    ]

    headers: list[str] = []
    for sid in recent_ids:
        ts = sessions_by_id[sid][0]["_ts"].astimezone(_zone())
        mode = sessions_by_id[sid][0].get("mode", "?")
        headers.append(f"{ts.strftime('%m-%d %H%M')}<br/>{_compact_mode(mode)}")

    lines.append("| Connector | " + " | ".join(headers) + " | 7d OK rate |")
    lines.append("|---|" + "---|" * (len(recent_ids) + 1))

    seven_cutoff = now - timedelta(days=7)
    ok7: collections.Counter[str] = collections.Counter()
    err7: collections.Counter[str] = collections.Counter()
    for r in records:
        c = r.get("connector")
        if c not in alertable or r["_ts"] < seven_cutoff:
            continue
        if r.get("error"):
            err7[c] += 1
        else:
            ok7[c] += 1

    for c, connector in alertable.items():
        cells = [_matrix_cell(stats, c, sid) for sid in recent_ids]
        total7 = ok7[c] + err7[c]
        rate = f"{int(ok7[c] / total7 * 100)}% ({ok7[c]}/{total7})" if total7 else "—"
        lines.append(f"| {connector.display_name} | " + " | ".join(cells) + f" | {rate} |")

    lines += [
        "",
        "## How this works",
        "",
        "- Every tool call in a scheduled scout run is logged by `hooks/connector-log.sh` "
        "(PostToolUse hook) to `.scout-logs/connector-calls-YYYY-MM-DD.jsonl`.",
        "- After each run, `scoutctl connector-health-report` rolls up the last 14 days, "
        "rewrites this file in place, and fires alerts on degradation.",
        "- Interactive Claude Code sessions in ~/Scout are not logged (the hook short-circuits "
        "when `SCOUT_MODE` is unset).",
        "",
        "### Alert rules",
        "- **Critical connector (mode-aware):** 0 successful calls and ≥1 failed call in this "
        "run when ≥2 of the 3 prior runs OF THE SAME MODE were healthy (≥3 successful calls "
        "each). If fewer than 3 prior same-mode runs exist, ≥1 healthy same-mode run is enough "
        "to trigger. If zero prior same-mode runs exist, no baseline → no alert.",
        "- **Chronic-skip override:** any connector dark across ≥3 consecutive scheduled runs "
        "fires an alert in modes where it's required by `connectors.yaml`. This is the only way "
        "a connector that was NOT CALLED this run (no successes, no errors) can alert.",
        "- **Pattern #48:** if a connector has never logged a successful call across the entire "
        "window, the alert is suppressed (it's unwired, not broken: run `/scout-connect` to wire it up).",
        "- **Pattern #54:** if a connector was healthy in any mode within the last 4h and the "
        "current run had 0 error calls, the CRITICAL is suppressed (alive but unused this mode).",
        "- **Warning:** any connector with ≥3 calls this run and >50% errors.",
        "- **No claude.ai connectors:** while the newest run was offered none (a long-lived token never "
        "gets them, counted from its transcript), the claude.ai connectors raise no alerts of their own: "
        "`scoutctl health` raises one finding for the cause.",
        "",
        "Alerts are written to `.scout-logs/connector-alerts.log` and surfaced as a macOS "
        "notification. Raw call records live in `.scout-logs/connector-calls-*.jsonl` for 30 days.",
    ]
    return "\n".join(lines) + "\n"


def render_pending_alerts_md(
    alerts: list[Alert],
    *,
    current_mode: str,
    now: datetime,
    registry: ConnectorRegistry,
) -> str:
    lines = [
        f"🔴 **Connector alerts** (from scout run `{current_mode}` at "
        f"{now.astimezone(_zone()).strftime('%b %-d %H:%M %Z')}):"
    ]
    for a in alerts:
        icon = "🔴" if a.level == "CRITICAL" else "⚠️"
        connector = registry[a.connector_key] if a.connector_key in registry else None
        first_fix = (
            connector.remediation.first_fix
            if connector and connector.remediation.first_fix
            else "Check the connector manually."
        )
        lines.append(f"• {icon} *{a.name}* — {a.reason}")
        lines.append(f"   ↳ *Try first:* {first_fix}")
        if a.err_sample:
            lines.append(f"   ↳ *Last error:* `{a.err_sample}`")
    lines.append(f"_Full matrix + detailed remediation: `{layout.V2['connector_health']}`._")
    return "\n".join(lines) + "\n"


def _iso_z(t: datetime) -> str:
    return t.astimezone(UTC).replace(microsecond=0).isoformat().replace("+00:00", "Z")


def _is_iso(value: object) -> bool:
    if not isinstance(value, str):
        return False
    try:
        datetime.fromisoformat(value.replace("Z", "+00:00"))
    except ValueError:
        return False
    return True


def read_prior_alerts(path: Path) -> list[dict[str, str]]:
    """The alert entries of the previous run's alert state, validated.

    A missing, unreadable, or foreign-schema file reads as "no prior alerts",
    and an entry missing a key, level or timestamp is dropped: its alert then
    starts a fresh streak. That costs at most one re-shown (already acked)
    banner, never a hidden one.
    """
    try:
        doc = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return []
    if not isinstance(doc, dict) or doc.get("schema_version") != ALERTS_STATE_SCHEMA_VERSION:
        return []
    alerts = doc.get("alerts")
    out: list[dict[str, str]] = []
    for a in alerts if isinstance(alerts, list) else []:
        if not isinstance(a, dict):
            continue
        key, level = a.get("connector_key"), a.get("level")
        if not (isinstance(key, str) and key and level in ("CRITICAL", "WARNING")):
            continue
        if not (_is_iso(a.get("ts")) and _is_iso(a.get("first_seen"))):
            continue
        name, reason = a.get("name"), a.get("reason")
        out.append(
            {
                "connector_key": key,
                "level": str(level),
                "name": name if isinstance(name, str) else key,
                "reason": reason if isinstance(reason, str) else "",
                "ts": str(a["ts"]),
                "first_seen": str(a["first_seen"]),
            }
        )
    return out


def render_alerts_state(
    alerts: list[Alert],
    *,
    now: datetime,
    current_mode: str,
    prior: list[dict[str, str]],
    uncalled: set[str],
) -> str:
    """The alert state the macOS app reads: `.scout-logs/connector-alerts.json`.

    Rewritten in full on every run. It holds the alerts the latest run raised,
    plus each prior alert on a connector the latest run did not call
    (`uncalled`: no successes, no errors), carried over unchanged, `ts`
    included. A run that never called a connector has no evidence the
    connector recovered, and since #477 such a run doesn't raise the alert
    either, so dropping it would reset the alert's streak (and lose the
    user's ack) every time a run skips the connector. `"alerts": []` once
    every alert is cleared::

        {
          "schema_version": 1,
          "generated_at": "2026-04-22T12:30:00Z",   # UTC, whole seconds
          "mode": "morning-briefing",               # the run that raised them
          "alerts": [
            {
              "connector_key": "mcp:claude_ai_Google_Drive",  # registry key
              "level": "CRITICAL",                            # or "WARNING"
              "name": "Google Drive",                         # display name
              "reason": "...",                                # same text as the .log line
              "ts": "2026-04-22T12:30:00Z",                   # the run that last raised it
              "first_seen": "2026-04-22T08:00:00Z"            # start of the streak
            }
          ]
        }

    `first_seen` is the `ts` of the run that started the alert's streak. A
    streak of `(connector_key, level)` lasts until a run CALLS the connector
    without raising that alert: `first_seen` carries over through runs that
    raise it again and through runs that skip the connector, and resets only
    after such a clearing run. The app keys its acknowledgements on
    `connector_key|level|first_seen`, so acking an alert hides it for the rest
    of its streak, not the next one.

    The contract fixture is `tests/fixtures/contract/connector-alerts.json`.
    """
    ts = _iso_z(now)
    raised = {(a.connector_key, a.level) for a in alerts}
    first_seen = {(p["connector_key"], p["level"]): p["first_seen"] for p in prior}
    entries = [
        {
            "connector_key": a.connector_key,
            "level": a.level,
            "name": a.name,
            "reason": a.reason,
            "ts": ts,
            "first_seen": first_seen.get((a.connector_key, a.level), ts),
        }
        for a in alerts
    ]
    entries += [p for p in prior if p["connector_key"] in uncalled and (p["connector_key"], p["level"]) not in raised]
    doc = {
        "schema_version": ALERTS_STATE_SCHEMA_VERSION,
        "generated_at": ts,
        "mode": current_mode,
        "alerts": entries,
    }
    return json.dumps(doc, indent=2, sort_keys=True, ensure_ascii=False) + "\n"


def fire_macos_notification(alerts: list[Alert]) -> None:
    """Best-effort `osascript display notification` — swallow all exceptions."""
    if not alerts:
        return
    summary = "; ".join(a.name for a in alerts[:3])
    if len(alerts) > 3:
        summary += f" (+{len(alerts) - 3} more)"
    # Pass the title and body as argv to an `on run argv` handler and read the
    # script from stdin. Connector names and reasons come from user-controlled
    # YAML and the JSONL log; interpolating them into the AppleScript *source*
    # (the old `display notification "{body}"`) allowed a name containing
    # quotes/backslashes/newlines to break the script or inject arbitrary
    # AppleScript. As argv they are pure data — never parsed as code. (#51)
    script = (
        'on run argv\n    display notification (item 2 of argv) with title (item 1 of argv) sound name "Basso"\nend run'
    )
    try:
        subprocess.run(
            ["osascript", "-", "Scout: connector degradation", summary],
            input=script,
            text=True,
            check=False,
            timeout=5,
        )
    except Exception:
        pass


# ----- top-level entry -----------------------------------------------------


def _lint_override_count(log_dir: Path, now: datetime) -> int:
    from scout.kb.lint import override_count

    return override_count(log_dir, days=DEFAULT_WINDOW_DAYS, now=now)


def run(
    *,
    data_dir: Path | None = None,
    now: datetime | None = None,
    cleanup: bool = False,
) -> Event | None:
    """Roll up the last 14 days; render the health doc; fire alerts.

    Returns an Event describing the outcome, or None when no scheduled-run
    records exist (matching bash's silent-exit-zero on first run).
    """
    global _run_zone
    _run_zone = resolve_timezone()
    try:
        return _run(data_dir=data_dir, now=now, cleanup=cleanup)
    finally:
        _run_zone = None


def _run(*, data_dir: Path | None, now: datetime | None, cleanup: bool) -> Event | None:
    n = now or _default_now()
    target_data = data_dir if data_dir is not None else paths.data_dir()
    log_dir = paths.logs_dir(target_data)
    out_path = target_data / layout.for_vault(target_data)["connector_health"]
    alerts_path = log_dir / "connector-alerts.log"
    alerts_state_path = log_dir / ALERTS_STATE_FILENAME
    pending_path = paths.cache_dir(target_data) / "connector-alerts-pending.md"

    log_dir.mkdir(parents=True, exist_ok=True)

    if cleanup:
        cleanup_old_jsonl(log_dir, retain_days=DEFAULT_RETAIN_DAYS, now=n)

    registry = load_registry(data_dir=target_data)
    alertable = _alertable_registry(registry)

    records = load_records(
        log_dir,
        window_days=DEFAULT_WINDOW_DAYS,
        now=n,
        index_path=paths.cache_dir(target_data) / INDEX_FILENAME,
    )
    # A capped day's marker (#66) is a notice, not a call: keep it out of the
    # sessions and counts, and show it on the page.
    cap_markers = [r for r in records if r.get("connector") == connector_calls.CAP_CONNECTOR]
    if cap_markers:
        records = [r for r in records if r.get("connector") != connector_calls.CAP_CONNECTOR]
    if not records:
        return None

    sessions_by_id: dict[str, list[dict[str, Any]]] = collections.defaultdict(list)
    for r in records:
        sessions_by_id[r.get("session_id", "unknown")].append(r)

    session_list = group_by_session(records)
    if not session_list:
        return None

    stats = compute_stats(session_list, alertable.keys())

    current_sid = session_list[-1][0]
    current_mode = sessions_by_id[current_sid][0].get("mode", "unknown")

    critical_alerts = compute_critical_alerts(
        stats, session_list, dict(sessions_by_id), alertable, records, data_dir=target_data
    )
    critical_keys = {a.connector_key for a in critical_alerts}
    warning_alerts = compute_warning_alerts(stats, current_sid, alertable, records, critical_keys)
    alerts = critical_alerts + warning_alerts
    # One cause, one message (spec 2026-12-08 §7): a run offered no claude.ai connector would otherwise
    # raise one alert per claude.ai connector and send the user to reconnect connectors that are fine.
    loss = claude_ai_offer.connector_loss(read_outcomes(target_data), vault=target_data, now=n)
    alerts = hold_back_claude_ai(alerts, loss)

    # Render connector-health.md.
    out_path.parent.mkdir(parents=True, exist_ok=True)
    safe_write.atomic_write_text(
        out_path,
        render_health_md(
            now=n,
            session_list=session_list,
            sessions_by_id=dict(sessions_by_id),
            stats=stats,
            registry=registry,
            alertable=alertable,
            alerts=alerts,
            records=records,
            lint_overrides=_lint_override_count(log_dir, n),
            cap_markers=cap_markers,
            held_back=_HELD_BACK.get(loss.kind) if loss else None,
        ),
    )

    # The app's alert state: every run rewrites it, so an alert a run clears
    # leaves the app's banner, and a persisting alert keeps first_seen.
    uncalled = {c for c in alertable if _ok_count(stats, c, current_sid) + _err_count(stats, c, current_sid) == 0}
    if loss is not None:
        # Their earlier alerts end too, rather than carry over while the cause stands.
        uncalled = {c for c in uncalled if not c.startswith(claude_ai_offer.CONNECTOR_KEY_PREFIX)}
    try:
        atomic_write_text(
            alerts_state_path,
            render_alerts_state(
                alerts,
                now=n,
                current_mode=current_mode,
                prior=read_prior_alerts(alerts_state_path),
                uncalled=uncalled,
            ),
        )
    except OSError:
        # A state we can't rewrite must not keep showing alerts this run may
        # have cleared. Losing first_seen (a re-shown acked alert) is the
        # lesser harm.
        with contextlib.suppress(OSError):
            alerts_state_path.unlink(missing_ok=True)

    pending_path.parent.mkdir(parents=True, exist_ok=True)
    if alerts:
        ts_str = n.astimezone(_zone()).strftime("%Y-%m-%d %H:%M:%S %Z")
        try:
            with safe_write.open_append(alerts_path) as f:
                for a in alerts:
                    f.write(f"{ts_str} [{a.level}] run={current_mode} {a.name}: {a.reason}\n")
        except OSError:
            pass

        try:
            safe_write.atomic_write_text(
                pending_path,
                render_pending_alerts_md(alerts, current_mode=current_mode, now=n, registry=registry),
            )
        except OSError:
            pass

        fire_macos_notification(alerts)
    else:
        # Clear stale pending file so the next run doesn't re-announce.
        try:
            pending_path.unlink()
        except FileNotFoundError:
            pass
        except OSError:
            pass

    return Event(
        id=new_ulid(),
        ts=now_iso(),
        kind="connector_health.report.generated",
        source="script:connector_health_report",
        payload={
            "sessions_in_window": len(session_list),
            "current_sid": current_sid,
            "current_mode": current_mode,
            "alerts": [a.to_dict() for a in alerts],
            **({"log_capped_at": [m["ts"] for m in cap_markers]} if cap_markers else {}),
        },
    )


def main(argv: list[str] | None = None) -> int:
    """CLI entry point. Mirrors the bash script's exit semantics.

    - 0 on success or no-records short-circuit.
    - 1 on a fatal error (rare).

    The runners append this output to the run log. When there is nothing to
    roll up but an older connector-health.md exists, that file was not
    rewritten and still shows whatever alerts it last held, so say so.
    """
    try:
        event = run(cleanup=True)
        if event is None:
            surface = paths.data_dir() / layout.for_vault(paths.data_dir())["connector_health"]
            if surface.exists():
                print(
                    f"connector-health: no scheduled-run records in the last {DEFAULT_WINDOW_DAYS} days; "
                    "connector-health.md was NOT rewritten and may show stale alerts"
                )
            else:
                print("connector-health: no scheduled-run records yet")
            return 0
        n_alerts = len(event.payload.get("alerts", []))
        n_sessions = event.payload.get("sessions_in_window", 0)
        print(f"connector-health: {count(n_sessions, 'session')} in window, {count(n_alerts, 'alert')}")
        return 0
    except Exception as e:  # pragma: no cover — defensive
        print(f"connector-health: fatal error: {type(e).__name__}: {e}")
        return 1
