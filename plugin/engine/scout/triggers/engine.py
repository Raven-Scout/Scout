"""Per-tick trigger evaluation — the v1 polling loop.

Called from ``schedule_tick`` every 5 minutes, before schedule evaluation::

    for each source with enabled triggers:        # one connector call each
        events = source.scan_since(now - lookback)
        for each (trigger, event):                # in-memory matching
            dedup.is_new? matcher.matches? cooldown? daily cap?
            → dispatcher.dispatch(...)

Tick cost is O(sources) connector calls + O(triggers × events) in-memory
match operations (spec §Event flow). Contract is at-least-once with dedup:
the scan window is a fixed lookback (default 60 min), and every event id
that fired is remembered in the dedup store, so re-scanned events can't
re-fire while a genuinely missed tick still gets a second chance.

Failure isolation: a bad triggers.yaml, a dark connector, or a crashing
action is recorded in the result (and the fire log / event stream) — it
never raises into the tick. What keeps failing is counted in
``.scout-cache/trigger-failures.json``, which run health reads
(``health.trigger_findings``): a tick has nobody to tell.
"""

from __future__ import annotations

import datetime as dt
import json
from collections.abc import Callable
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from scout import paths, safe_write
from scout.errors import ConfigError
from scout.redact import redact_secrets
from scout.triggers.config import Trigger, load_triggers, triggers_path
from scout.triggers.dedup import DedupStore
from scout.triggers.dispatcher import FireOutcome, dispatch, log_fire
from scout.triggers.matcher import matches
from scout.triggers.sources import TriggerSource, get_source

DEFAULT_LOOKBACK_MINUTES = 60
DEDUP_FILENAME = "trigger-fires.json"
FAILURES_FILENAME = "trigger-failures.json"
CONFIG = "triggers.yaml"  # the failures file's key for a triggers.yaml that doesn't load


@dataclass
class EvalResult:
    """Summary of one trigger-evaluation pass."""

    fired: list[FireOutcome] = field(default_factory=list)
    throttled: list[dict[str, Any]] = field(default_factory=list)
    skipped_sources: list[dict[str, str]] = field(default_factory=list)
    errors: list[dict[str, str]] = field(default_factory=list)
    triggers_evaluated: int = 0
    events_scanned: int = 0


def dedup_path(vault: Path) -> Path:
    return paths.cache_dir(vault) / DEDUP_FILENAME


def failures_path(vault: Path) -> Path:
    return paths.cache_dir(vault) / FAILURES_FILENAME


def read_failures(vault: Path) -> dict[str, dict[str, Any]]:
    """{source, or ``triggers.yaml``: ``{"ticks", "since", "reason"}``} for what failed on the latest tick; {} when
    nothing did or the file can't be read."""
    try:
        loaded = json.loads(failures_path(vault).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    if not isinstance(loaded, dict):
        return {}
    return {k: v for k, v in loaded.items() if isinstance(v, dict) and isinstance(v.get("ticks"), int)}


def _count_failures(vault: Path, result: EvalResult, now: dt.datetime) -> None:
    """Count, in the failures file, the ticks in a row each source (or triggers.yaml) has failed. Never raises."""
    failing = {s["source"]: s["reason"] for s in result.skipped_sources}
    for e in result.errors:
        failing.setdefault(CONFIG if "config" in e else e["source"], e.get("config") or e["error"])
    before = read_failures(vault)
    if not failing and not before:
        return
    at = now.astimezone(dt.UTC).strftime("%Y-%m-%dT%H:%M:%SZ")
    state = {
        key: {
            "ticks": before.get(key, {}).get("ticks", 0) + 1,
            "since": before.get(key, {}).get("since", at),
            "reason": redact_secrets(reason),
        }
        for key, reason in failing.items()
    }
    try:
        failures_path(vault).parent.mkdir(parents=True, exist_ok=True)
        safe_write.atomic_write_text(failures_path(vault), json.dumps(state, indent=1))
    except OSError:
        pass  # the disk is full, which run health says by itself


def evaluate(
    *,
    vault: Path,
    now: dt.datetime | None = None,
    sources: dict[str, TriggerSource] | None = None,
    send_telegram: Callable[..., Any] | None = None,
    spawn: Callable[[list[str], dict[str, str]], int] | None = None,
    emit_event: Callable[..., Any] | None = None,
    lookback_minutes: int = DEFAULT_LOOKBACK_MINUTES,
    installed_skills: set[str] | None = None,
) -> EvalResult:
    """Evaluate all enabled triggers once. Never raises.

    ``sources`` / ``send_telegram`` / ``spawn`` / ``emit_event`` are seams for
    tests and for the tick (which passes its own event emitter). ``emit_event``
    is called with ``kind=`` / ``source=`` / ``payload=`` keywords.
    """
    result = EvalResult()
    now = now or dt.datetime.now(tz=dt.UTC)
    _evaluate(
        result,
        vault=vault,
        now=now,
        sources=sources,
        send_telegram=send_telegram,
        spawn=spawn,
        emit=emit_event or (lambda **kw: None),
        lookback_minutes=lookback_minutes,
        installed_skills=installed_skills,
    )
    _count_failures(vault, result, now)
    return result


def _evaluate(
    result: EvalResult,
    *,
    vault: Path,
    now: dt.datetime,
    sources: dict[str, TriggerSource] | None,
    send_telegram: Callable[..., Any] | None,
    spawn: Callable[[list[str], dict[str, str]], int] | None,
    emit: Callable[..., Any],
    lookback_minutes: int,
    installed_skills: set[str] | None,
) -> None:
    """:func:`evaluate`'s work, noting in ``result`` what fired and what failed."""

    config_path = triggers_path(vault)
    if not config_path.exists():
        return

    try:
        triggers = load_triggers(config_path, installed_skills=installed_skills)
    except ConfigError as e:
        result.errors.append({"config": str(e)})
        return

    enabled = [t for t in triggers if t.enabled]
    result.triggers_evaluated = len(enabled)
    if not enabled:
        return

    by_source: dict[str, list[Trigger]] = {}
    for trigger in enabled:
        by_source.setdefault(trigger.source, []).append(trigger)

    dedup = DedupStore(dedup_path(vault))
    log_dir = paths.logs_dir(vault)
    since_iso = (now - dt.timedelta(minutes=lookback_minutes)).astimezone(dt.UTC).strftime("%Y-%m-%dT%H:%M:%SZ")

    for source_name, source_triggers in by_source.items():
        try:
            source = sources[source_name] if sources is not None else get_source(source_name, vault=vault)
            healthy, reason = source.health_check()
        except Exception as e:  # noqa: BLE001 — a config it can't read must not stop the other sources
            result.errors.append({"source": source_name, "error": f"unavailable: {redact_secrets(str(e))}"})
            continue
        if not healthy:
            result.skipped_sources.append({"source": source_name, "reason": reason})
            continue

        try:
            events = source.scan_since(since_iso)
        except Exception as e:  # noqa: BLE001 — one dark connector must not blind the rest
            result.errors.append({"source": source_name, "error": f"{type(e).__name__}: {redact_secrets(str(e))}"})
            continue
        result.events_scanned += len(events)

        for trigger in source_triggers:
            for event in events:
                if not dedup.is_new(trigger.id, event.source_event_id):
                    continue
                if not matches(trigger.match, event):
                    continue
                if dedup.in_cooldown(trigger.id, trigger.cooldown_seconds, now):
                    continue
                if dedup.fires_today(trigger.id, now) >= trigger.daily_fire_cap:
                    _throttle(trigger, dedup, result, now, emit, send_telegram)
                    break  # paused until midnight ET; skip remaining events

                if not dedup.can_save():
                    result.errors.append({"source": source_name, "error": f"{DEDUP_FILENAME} can't be written"})
                    return  # nothing that fires now could be remembered: leave every event for a later tick

                outcome = dispatch(trigger, event, vault=vault, send_telegram=send_telegram, spawn=spawn)
                dedup.record_fire(trigger.id, event.source_event_id, now)
                log_fire(log_dir, outcome, extra={"source": source_name, "match_type": event.match_type})
                emit(
                    kind="trigger.fired",
                    source=f"trigger:{trigger.id}",
                    payload={
                        "trigger_id": trigger.id,
                        "source": source_name,
                        "event_id": event.source_event_id,
                        "match_type": event.match_type,
                        "action": trigger.action.kind.value,
                        "status": outcome.status,
                        **_spawned(outcome),
                    },
                )
                result.fired.append(outcome)
                # Optional post-dispatch hook (the telegram source marks its snapshot
                # dispatched); a failing hook is recorded, never raised into the tick.
                hook = getattr(source, "on_fired", None)
                if callable(hook):
                    try:
                        hook(event, outcome)
                    except Exception as e:  # noqa: BLE001
                        result.errors.append(
                            {"source": source_name, "error": f"on_fired: {type(e).__name__}: {redact_secrets(str(e))}"}
                        )


def _spawned(outcome: FireOutcome) -> dict[str, Any]:
    """The runner a run_skill fire started, as the tick's ``slot.fired`` names one (``pid_spawned``, ``runner``,
    and the run's ``mode``), or nothing. ``scoutctl schedule run-once`` reads it to refuse while that runner
    has not taken the session lock yet (schedule_tick._starting_run)."""
    detail = outcome.detail
    if outcome.status != "ok" or not isinstance(detail.get("pid"), int):
        return {}
    return {"pid_spawned": detail["pid"], "runner": str(detail.get("runner", "")), "mode": str(detail.get("skill", ""))}


def _throttle(
    trigger: Trigger,
    dedup: DedupStore,
    result: EvalResult,
    now: dt.datetime,
    emit: Callable[..., Any],
    send_telegram: Callable[..., Any] | None,
) -> None:
    """Record a daily-cap hit; self-throttling notice fires once per ET day."""
    result.throttled.append({"trigger_id": trigger.id, "reason": f"daily_fire_cap {trigger.daily_fire_cap} reached"})
    if dedup.cap_notified_today(trigger.id, now):
        return
    dedup.mark_cap_notified(trigger.id, now)
    emit(
        kind="trigger.throttled",
        source=f"trigger:{trigger.id}",
        payload={"trigger_id": trigger.id, "daily_fire_cap": trigger.daily_fire_cap},
    )
    body = (
        f"trigger `{trigger.id}` hit its daily cap "
        f"({trigger.daily_fire_cap}/{trigger.daily_fire_cap} today); pausing until midnight ET."
    )
    try:
        if send_telegram is not None:
            send_telegram(tier="info", body=body)
        else:
            from scout.triggers.actions.notify import _default_send_telegram

            _default_send_telegram(tier="info", body=body)
    except Exception:  # noqa: BLE001 — the notice is best-effort
        pass
