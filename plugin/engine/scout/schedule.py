"""Schedule registry: vault-canonical schedule.yaml loader + slot semantics.

Schedule definition lives at `~/Scout/.scout-state/schedule.yaml`; the engine
ships defaults at `engine/scout/defaults/schedule.yaml` that `scoutctl schedule
init` copies on first run. The vault file is the single source of truth at
runtime.

Slot wall-clock times are interpreted in the system's current local timezone
by default (TZ-aware by construction — travel ET → CEST and the schedule moves
with you). Optional per-slot `tz: <iana-zone>` field pins a slot to a fixed
zone if needed.

See ~/scout-app/docs/superpowers/specs/2026-05-04-schedule-v2-design.md.
"""

from __future__ import annotations

import enum
from collections.abc import Iterator
from dataclasses import dataclass
from datetime import UTC, datetime, time, timedelta
from pathlib import Path
from typing import Any
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

import yaml

from scout.agent_runtimes.resolve import validate_runtime
from scout.errors import ConfigError
from scout.models import validate_model
from scout.yaml_safe import load_yaml, yaml_problem

# The only scripts a slot or a trigger may start (review of #642). schedule.yaml and triggers.yaml live in the
# vault's .scout-state/, and the tick runs the named file outside any run's sandbox, from launchd: a free-form
# runner would let a run's write to either file choose what runs unsandboxed next.
RUNNERS: tuple[str, ...] = ("run-scout.sh", "run-dreaming.sh", "run-research.sh", "run-respond.sh")


@dataclass(frozen=True)
class OneOffRun:
    """A kind of run a person can start that belongs to no schedule (``scoutctl schedule run-once``)."""

    mode: str  # the run's SCOUT_FORCE_MODE, a name no slot may take
    runner: str


# One run of each kind, started by hand, that is no schedule's own run: it restarts no slot's cooldown, moves no
# slot's next start and stands in for no scheduled run. The run ledger records it under its mode with trigger
# `manual`. The mode names its kind as its first word, as `dreaming-manual` does, so everything that reads a run's
# kind from its name (health's lanes, the run-commits lane, the agent-runtime limits) reads it right. The mode,
# not the clock, tells run-scout.sh's session a briefing from a consolidation (phases/core/00-run-modes.md).
ONE_OFF_RUNS: dict[str, OneOffRun] = {
    "briefing": OneOffRun("briefing-oneoff", "run-scout.sh"),
    "consolidation": OneOffRun("consolidation-oneoff", "run-scout.sh"),
    "dreaming": OneOffRun("dreaming-oneoff", "run-dreaming.sh"),
    "research": OneOffRun("research-oneoff", "run-research.sh"),
}
# A slot with one of these keys would make its own runs and the one-offs one run: refused when the schedule loads.
RESERVED_SLOT_KEYS: frozenset[str] = frozenset(run.mode for run in ONE_OFF_RUNS.values())
# Slots an earlier default schedule had. A vault seeded from it keeps them, and past runs carry their names.
RETIRED_DEFAULT_SLOTS: frozenset[str] = frozenset({"morning-consolidation"})


def check_runner(runner: object, where: str) -> str:
    """``runner`` when it names one of :data:`RUNNERS`, else ConfigError."""
    if not isinstance(runner, str) or runner.strip() not in RUNNERS:
        raise ConfigError(f"{where}: runner must be one of {', '.join(RUNNERS)}, got {runner!r}")
    return runner.strip()


class SlotType(enum.Enum):
    BRIEFING = "briefing"
    CONSOLIDATION = "consolidation"
    DREAMING = "dreaming"
    RESEARCH = "research"
    MANUAL = "manual"


class OnMissPolicy(enum.Enum):
    FIRE = "fire"
    SKIP = "skip"
    COLLAPSE = "collapse"


class SlotRuntime(enum.Enum):
    LOCAL = "local"
    # Reserved for a future plan (remote routine integration via Anthropic
    # routines API); not yet wired. Loader accepts; dispatcher rejects.
    REMOTE = "remote"


class SlotPriority(enum.IntEnum):
    """Priority order for single-fire-per-tick selection.

    Higher integer = fires first when multiple slots are eligible at the
    same tick. Hardcoded; not user-configurable. See design doc §4 step 6.
    """

    BRIEFING = 50
    CONSOLIDATION = 40
    DREAMING = 30
    RESEARCH = 20
    MANUAL = 10


_VALID_WEEKDAYS = {"Mon", "Tue", "Wed", "Thu", "Fri", "Sat", "Sun"}


@dataclass(frozen=True)
class Slot:
    """One scheduled slot. Frozen — load_schedule rebuilds; never mutated."""

    key: str  # user-chosen kebab-case identifier
    type: SlotType  # fixed plugin vocabulary
    runner: str  # script name relative to vault root
    fires_at_local: str  # "HH:MM" 24-hour
    weekdays: tuple[str, ...]  # subset of _VALID_WEEKDAYS
    missed_window_hours: int
    on_miss: OnMissPolicy
    cooldown_minutes: int
    budget_usd: float | None = None  # optional; not load-bearing in v0.5
    tz: str | None = None  # optional IANA zone; absent → system local
    runtime: SlotRuntime = SlotRuntime.LOCAL
    model: str | None = None  # optional; absent → scout-config's models.default (scout.models)
    # Optional agent runtime (spec 2026-11-13 §8.7); absent → SCOUT_AGENT_RUNTIME / agent_runtimes.default /
    # claude-code (scout.agent_runtimes.resolve). Not `runtime`, which says where the slot runs.
    agent_runtime: str | None = None

    @property
    def priority(self) -> SlotPriority:
        """Map slot type to its priority for single-fire-per-tick selection."""
        return _PRIORITY_BY_TYPE[self.type]

    def target_today(self, *, now: datetime) -> datetime | None:
        """Return today's target datetime for this slot, or None if today's weekday is excluded.

        `now` must be tz-aware. Slot's tz override (or system local) is honored.
        """
        return self.target_on(now=now)

    def target_on(self, *, now: datetime, days_ago: int = 0) -> datetime | None:
        """The slot's target on the local day ``days_ago`` days before today, or None if that
        weekday is excluded. The same wall-clock time on that day, whatever the UTC offset was
        (``_on_the_clock`` says which moment that is on the days the clocks change).

        `now` must be tz-aware. Slot's tz override (or system local) is honored.
        """
        if now.tzinfo is None:
            raise ValueError("now must be timezone-aware")
        slot_tz = ZoneInfo(self.tz) if self.tz else now.tzinfo
        hh, mm = self.fires_at_local.split(":")
        local_today = now.astimezone(slot_tz)
        target = local_today.replace(hour=int(hh), minute=int(mm), second=0, microsecond=0)
        if days_ago:
            # Subtracting days from an aware datetime moves the wall clock, not elapsed time.
            target -= timedelta(days=days_ago)
        weekday_name = ["Mon", "Tue", "Wed", "Thu", "Fri", "Sat", "Sun"][target.weekday()]
        if weekday_name not in self.weekdays:
            return None
        return _on_the_clock(target)

    def closes(self, target: datetime) -> datetime:
        """When the missed window of a run due at ``target`` closes: ``missed_window_hours`` real hours after it, in
        UTC. Added to the local time it would be an hour off across a clock change."""
        return target.astimezone(UTC) + timedelta(hours=self.missed_window_hours)


def _on_the_clock(target: datetime) -> datetime:
    """The one real moment a slot's wall-clock ``target`` stands for on its day.

    Two days a year a wall-clock time is not one moment. When the clocks go back, 01:30 comes twice: the
    first is meant, so a slot doesn't fire again in the repeated hour. When they go forward, 02:30 never
    comes: the slot is due as long after the jump as it was into the missing hour (03:30), a time the clock
    does show, so a fire can be told to be for it. ``datetime.replace`` gives neither: it keeps ``now``'s
    ``fold``, and a time in the gap that the clock never reads.
    """
    return target.replace(fold=0).astimezone(UTC).astimezone(target.tzinfo)


_PRIORITY_BY_TYPE: dict[SlotType, SlotPriority] = {
    SlotType.BRIEFING: SlotPriority.BRIEFING,
    SlotType.CONSOLIDATION: SlotPriority.CONSOLIDATION,
    SlotType.DREAMING: SlotPriority.DREAMING,
    SlotType.RESEARCH: SlotPriority.RESEARCH,
    SlotType.MANUAL: SlotPriority.MANUAL,
}


class Schedule:
    """Indexed view over loaded slots. Use load_schedule() / load_default_schedule()."""

    def __init__(self, slots: dict[str, Slot]) -> None:
        self._slots = slots

    def __contains__(self, key: str) -> bool:
        return key in self._slots

    def __getitem__(self, key: str) -> Slot:
        return self._slots[key]

    def __iter__(self) -> Iterator[str]:
        return iter(self._slots)

    def keys(self):
        return self._slots.keys()

    def values(self):
        return self._slots.values()

    def items(self):
        return self._slots.items()

    def by_type(self, slot_type: SlotType) -> list[Slot]:
        return [s for s in self._slots.values() if s.type == slot_type]


def load_default_schedule() -> Schedule:
    """Load the plugin-shipped default schedule.

    Used by tests, `scoutctl schedule init` (to seed the vault), and
    fallback loaders when the vault file is absent.
    """
    return load_schedule(Path(__file__).parent / "defaults" / "schedule.yaml")


def load_schedule(
    canonical_path: Path,
    *,
    overlay: Path | None = None,
) -> Schedule:
    """Load a schedule.yaml. Optionally layer an overlay file on top.

    The overlay is shallow-merged into each slot key (matches Plan 4's
    connectors overlay pattern). Validation runs after the merge.
    """
    seed = _load_yaml(canonical_path)
    version = seed.get("schema_version", 1)
    if version != 1:
        raise ConfigError(f"schedule.yaml at {canonical_path} has schema_version {version}; engine supports 1")
    merged: dict[str, Any] = _slot_entries(seed, canonical_path)
    if overlay is not None and overlay.exists():
        ov = _load_yaml(overlay)
        ov_version = ov.get("schema_version", 1)
        if ov_version != 1:
            raise ConfigError(f"schedule.yaml at {overlay} has schema_version {ov_version}; engine supports 1")
        for key, override in _slot_entries(ov, overlay).items():
            if key in merged:
                merged[key] = {**merged[key], **override}
            else:
                merged[key] = dict(override)
    slots: dict[str, Slot] = {}
    for key, raw in merged.items():
        slots[key] = _build_slot(key, raw)
    return Schedule(slots)


def schedule_load_problem(path: Path) -> str | None:
    """Why the schedule at ``path`` doesn't load, or None when it does (or isn't there: the defaults run then).

    While it doesn't, no schedule starts. For a message: one line without ``path``, and for a YAML error its cause
    and line only, since those can quote what they choked on.
    """
    if not path.exists():
        return None
    try:
        load_schedule(path)
    except ConfigError as e:
        if isinstance(e.__cause__, yaml.YAMLError):
            return yaml_problem(e.__cause__, path.read_text(encoding="utf-8", errors="replace"))
        text = str(e).replace(f"schedule yaml at {path}", "it").replace(f"schedule.yaml at {path}", "it")
        return " ".join(text.split())[:200]
    except OSError as e:
        return type(e).__name__
    return None


def _load_yaml(path: Path) -> dict[str, Any]:
    try:
        with path.open("r", encoding="utf-8") as f:
            data = load_yaml(f)
    except FileNotFoundError as e:
        raise ConfigError(f"schedule yaml at {path} not found") from e
    except yaml.YAMLError as e:
        raise ConfigError(f"schedule yaml at {path} is malformed: {e}") from e
    if not isinstance(data, dict):
        raise ConfigError(f"schedule yaml at {path} is not a mapping")
    return data


def _slot_entries(data: dict[str, Any], path: Path) -> dict[str, dict[str, Any]]:
    """The file's ``slots`` block (absent or empty → {}); a wrong shape is a ConfigError."""
    slots = data.get("slots")
    if slots is None:
        return {}
    if not isinstance(slots, dict):
        raise ConfigError(f"schedule yaml at {path}: slots must be a mapping of slot key to slot")
    for key, raw in slots.items():
        if not isinstance(raw, dict):
            raise ConfigError(f"schedule yaml at {path}: slot {key} must be a mapping, got {type(raw).__name__}")
    return dict(slots)


def _build_slot(key: str, raw: dict[str, Any]) -> Slot:
    if key in RESERVED_SLOT_KEYS:
        raise ConfigError(
            f"slot {key}: that name is kept for the one-off runs `scoutctl schedule run-once` starts; rename the slot"
        )
    try:
        slot_type = SlotType(raw["type"])
        weekdays_raw = raw.get("weekdays", [])
        if not weekdays_raw:
            raise ConfigError(f"slot {key}: weekdays must be a non-empty list")
        for wd in weekdays_raw:
            if wd not in _VALID_WEEKDAYS:
                raise ConfigError(f"slot {key}: invalid weekday {wd!r}; must be one of {sorted(_VALID_WEEKDAYS)}")
        fires_at = raw.get("fires_at_local", "")
        if isinstance(fires_at, int):
            # YAML reads a bare 14:30 as the base-60 number 870 (08:00 stays text). Converting it back would guess:
            # a mistyped 1430 is a number too.
            raise ConfigError(f"slot {key}: fires_at_local needs quotes, like '14:30' (YAML reads it as {fires_at})")
        fires_at_raw = str(fires_at)
        try:
            hh, mm = fires_at_raw.split(":")
            time(int(hh), int(mm))  # validate via stdlib
        except (ValueError, AttributeError) as e:
            raise ConfigError(f"slot {key}: fires_at_local {fires_at_raw!r} is not HH:MM 24-hour") from e
        # Normalize to zero-padded HH:MM so "7:5" is stored as "07:05".
        fires_at_raw = f"{int(hh):02d}:{int(mm):02d}"
        on_miss = OnMissPolicy(raw["on_miss"])
        tz = raw.get("tz")
        if tz is not None:
            try:
                ZoneInfo(tz)
            except ZoneInfoNotFoundError as e:
                raise ConfigError(f"slot {key}: unknown tz {tz!r}") from e
        runner = check_runner(raw["runner"], f"slot {key}")
        mw = int(raw["missed_window_hours"])
        if mw <= 0:
            raise ConfigError(f"slot {key}: missed_window_hours must be > 0, got {mw}")
        cd = int(raw["cooldown_minutes"])
        if cd < 0:
            raise ConfigError(f"slot {key}: cooldown_minutes must be >= 0, got {cd}")
        runtime_raw = raw.get("runtime", "local")
        try:
            runtime = SlotRuntime(runtime_raw)
        except ValueError as e:
            raise ConfigError(
                f"slot {key!r}: runtime {runtime_raw!r} is not one of {[r.value for r in SlotRuntime]}"
            ) from e
        agent_runtime_raw = raw.get("agent_runtime")
        agent_runtime = (
            None if agent_runtime_raw is None else validate_runtime(agent_runtime_raw, where=f"slot {key!r}")
        )
        # A slot's model must fit the slot's own runtime; without one, Claude Code's rule (as before).
        model_raw = raw.get("model")
        model = (
            None
            if model_raw is None
            else validate_model(model_raw, where=f"slot {key!r}", runtime=agent_runtime or "claude-code")
        )
        return Slot(
            key=key,
            type=slot_type,
            runner=runner,
            fires_at_local=fires_at_raw,
            weekdays=tuple(weekdays_raw),
            missed_window_hours=mw,
            on_miss=on_miss,
            cooldown_minutes=cd,
            budget_usd=raw.get("budget_usd"),
            tz=tz,
            runtime=runtime,
            model=model,
            agent_runtime=agent_runtime,
        )
    except (KeyError, ValueError, TypeError) as e:
        raise ConfigError(f"slot {key}: malformed entry: {e}") from e


_WEEKDAY_NAMES = ["Mon", "Tue", "Wed", "Thu", "Fri", "Sat", "Sun"]


def next_fire_per_slot(
    schedule: Schedule,
    *,
    now: datetime,
    window_hours: float = 24.0,
) -> list[tuple[str, datetime]]:
    """Return each slot's NEXT fire, if it falls within the window.

    **At most one entry per slot**, whatever the window: a slot that fires
    Mon/Wed/Fri, asked with a 7-day window on Monday morning, yields Monday's
    fire only, not Wednesday's or Friday's. The result is "which slots fire
    soon, and when first", not every fire in the window. Callers rely on
    this: ``scoutctl schedule list-upcoming --json`` emits one row per slot,
    which the app's Control Center strip reads, and self-update only asks
    whether any slot is due. (Named ``next_fires`` until #67.)

    For each slot, finds the soonest fire time strictly in the future; the
    slot is included only if that fire is at or before ``now + window_hours``.
    Results are sorted chronologically. Looks at most 8 days ahead, so a
    window longer than that never adds anything. Does NOT consult the
    tracker — this is pure forward-looking schema math.

    A time the clocks skip or repeat that day is the same moment the tick
    fires at (``_on_the_clock``).

    Args:
        schedule: The loaded Schedule to scan.
        now: Timezone-aware datetime representing the current moment.
        window_hours: How many hours ahead to look (default 24).

    Returns:
        List of (slot_key, fire_datetime) tuples, sorted by fire_datetime,
        with each slot_key appearing at most once.
    """
    if now.tzinfo is None:
        raise ValueError("now must be timezone-aware")

    cutoff = now + timedelta(hours=window_hours)
    results: list[tuple[str, datetime]] = []

    for key, slot in schedule.items():
        slot_tz = ZoneInfo(slot.tz) if slot.tz else now.tzinfo
        hh, mm = slot.fires_at_local.split(":")
        hour = int(hh)
        minute = int(mm)

        for day_offset in range(8):
            candidate_day = (now + timedelta(days=day_offset)).astimezone(slot_tz)
            weekday_name = _WEEKDAY_NAMES[candidate_day.weekday()]
            if weekday_name not in slot.weekdays:
                continue
            # Build the target datetime on that calendar day in the slot's tz
            target = _on_the_clock(candidate_day.replace(hour=hour, minute=minute, second=0, microsecond=0))
            if target <= now:
                continue
            # Found the next eligible fire for this slot
            if target <= cutoff:
                results.append((key, target))
            break  # whether inside or outside window, this slot is done

    results.sort(key=lambda x: x[1])
    return results
