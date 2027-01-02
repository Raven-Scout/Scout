"""Pre-run budget check — decides whether a Scout session should proceed.

Port of ``~/Scout/scripts/budget-check.sh``. Same exit-code semantics:
  - 0 = proceed (budget available)
  - 1 = skip (budget exhausted or near limit)
  - 2 = backoff (recent rate-limit event or recent failure)

Per #74, the bash version shells out to ``python3 -c`` five+ times for trivial
JSON / datetime arithmetic, paying ~150-300 ms of interpreter startup each.
Folding the logic into a single ``scoutctl budget check`` invocation means
one cold start per session-launch instead of five.

The check is intentionally tolerant of malformed config / tracker rows:
unparseable rows are silently skipped (same as the bash original).
"""

from __future__ import annotations

import contextlib
import io
import sys
from collections.abc import Iterable
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

from scout import paths, pause
from scout.config_text import read_config_text
from scout.scripts._config_scan import scan_overrides
from scout.typed_config import BY_KEY, float_default, int_default

# Each knob's scout-config.yaml key, default, range and older spellings are scout.typed_config.SCHEMA's (#943);
# this module keeps its own line scanner so pyyaml stays off the pre-run gate (#74). Field name -> schema key.
_SETTINGS = {
    "daily_budget_usd": BY_KEY["budget.daily_usd"],
    "window_hours": BY_KEY["budget.window_hours"],
    "skip_threshold_pct": BY_KEY["budget.skip_at_pct"],
    "failure_backoff_min": BY_KEY["budget.failure_backoff_minutes"],
}


_CASTER: dict[str, Any] = {"int": int, "float": float}

DEFAULT_WINDOW_HOURS = int_default("budget.window_hours")
DEFAULT_DAILY_BUDGET_USD = float_default("budget.daily_usd")
DEFAULT_SKIP_THRESHOLD_PCT = float_default("budget.skip_at_pct")
DEFAULT_FAILURE_BACKOFF_MIN = int_default("budget.failure_backoff_minutes")

EXIT_PROCEED = 0
EXIT_SKIP_OVER_BUDGET = 1
EXIT_BACKOFF = 2

# Why the check said no, as `--verbose` prints it (``[budget-check] skip_reason: <code>``). The runner records it
# in the skip's ledger row (``skip_reason``), so the scheduler can offer the slot again after a limit that lifts by
# itself (USAGE_LIMIT, RATE_LIMIT, RECENT_FAILURE) and never after a cap the owner set (COST_CAP; the agent
# runtime's daily token ceiling is the runner's ``token_cap``).
USAGE_LIMIT = "usage_limit"  # a usage limit that named its reset: backs off until then
RATE_LIMIT = "rate_limit"  # a rate limit with no reset named: backs off for twice the failure backoff
RECENT_FAILURE = "recent_failure"  # the last run failed: backs off for the failure backoff
COST_CAP = "cost_cap"  # the rolling window's spend is at the skip threshold
# The owner paused Scout (scout.pause). Not a budget matter, but this is the one check every runner makes after its
# wait for the lock, so it is where a run that started before the pause stops. Its slot is offered again after it.
PAUSED = "paused"


@dataclass(frozen=True)
class BudgetConfig:
    daily_budget_usd: float = DEFAULT_DAILY_BUDGET_USD
    window_hours: int = DEFAULT_WINDOW_HOURS
    skip_threshold_pct: float = DEFAULT_SKIP_THRESHOLD_PCT
    failure_backoff_min: int = DEFAULT_FAILURE_BACKOFF_MIN

    @property
    def window_budget_usd(self) -> float:
        return round(self.daily_budget_usd * self.window_hours / 24, 2)

    @property
    def skip_threshold_usd(self) -> float:
        return round(self.window_budget_usd * self.skip_threshold_pct / 100, 2)


# Ranges a knob must fall in to be usable. These went live for the first time
# when the loader was repointed at the vault's scout-config.yaml, so a value
# that makes the governor nonsensical must be refused rather than enforced:
# `rate_limit_window_hours: 0` — a plausible spelling of "no window" — yields a
# $0 window budget and a $0 skip threshold, which silently skips every session
# from then on, and a negative value yields a negative budget. Out-of-range
# values fall back to the default with a warning instead.
# From the schema: daily_usd may be 0 (a real choice: spend nothing); window_hours at least 1 (a 0-hour rolling
# window is not a window); skip_at_pct 0 to 100; failure_backoff_minutes at least 0.
CONFIG_BOUNDS: dict[str, tuple[float, float]] = {
    field_name: (
        float("-inf") if s.low is None else _CASTER[s.kind](s.low),
        float("inf") if s.high is None else _CASTER[s.kind](s.high),
    )
    for field_name, s in _SETTINGS.items()
}


@dataclass(frozen=True)
class BudgetDecision:
    exit_code: int
    reason: str  # human-readable explanation for --verbose / event logs
    code: str = ""  # why it said no (USAGE_LIMIT, RATE_LIMIT, RECENT_FAILURE, COST_CAP); "" when it proceeds

    @property
    def should_proceed(self) -> bool:
        return self.exit_code == EXIT_PROCEED


# Lightweight YAML reader for the four flat scalar keys this script needs.
# Avoids importing pyyaml on the hot path — and the bash version uses grep+awk
# for parity reasons. Anything more structured falls through to the default.
# The parents these keys live under in scout-config.yaml. Matching on
# (section, key) rather than on the bare key keeps an unrelated subtree from
# setting the budget: scout-config.yaml doubles as bootstrap state written by
# several producers, so a bare-key scan would let any `daily_budget_estimate_usd`
# anywhere in the file win — and, being last-wins, let a stale duplicate quietly
# override the live one.
def _spellings(*, canonical: bool, nested: bool) -> dict[Any, tuple[str, Any]]:
    """The scanner's key map for one kind of spelling: ``(section, key)`` or ``key`` -> ``(field, caster)``."""
    out: dict[Any, tuple[str, Any]] = {}
    for field_name, s in _SETTINGS.items():
        for spelling in (s.key,) if canonical else s.aliases:
            parts = tuple(spelling.split("."))
            if (len(parts) == 2) == nested:
                out[parts if nested else parts[0]] = (field_name, _CASTER[s.kind])
    return out


_LEGACY_NESTED_KEYS = _spellings(canonical=False, nested=True)  # plan:/thresholds: blocks
# Flat top-level spellings — back-compat with hand-made override files.
_LEGACY_FLAT_KEYS = _spellings(canonical=False, nested=False)
# The canonical shape: one `budget:` block holding all four knobs, written by
# `scoutctl budget set`. Takes precedence over the legacy spellings above — see
# load_config_with_source for why that precedence needs two scanner passes
# rather than one merged map.
_CANONICAL_NESTED_KEYS = _spellings(canonical=True, nested=True)

_CASTERS = {field: caster for field, caster in _LEGACY_FLAT_KEYS.values()}

# Which key shape supplied the values, reported by load_config_with_source so
# `budget show` and the app can tell a configured vault from one silently
# running on the engine's constants.
SOURCE_VAULT = "vault"
SOURCE_LEGACY = "legacy"
SOURCE_DEFAULTS = "defaults"


def _coerce(raw: dict[str, str]) -> dict[str, Any]:
    """Cast scanned strings to their field types, dropping anything unusable.

    Out-of-range values fall back to the default with a warning rather than
    being enforced: `window_hours: 0` — a plausible spelling of "no window" —
    yields a $0 window budget and a $0 skip threshold, which would silently skip
    every session from then on.
    """
    out: dict[str, Any] = {}
    for field_name, raw_value in raw.items():
        try:
            value = _CASTERS[field_name](raw_value)
        except (TypeError, ValueError):
            continue
        low, high = CONFIG_BOUNDS[field_name]
        if not (low <= value <= high):
            print(
                f"[budget-check] ignoring {field_name}={value}: outside the usable range "
                f"[{low}, {high}] — using the default",
                file=sys.stderr,
            )
            continue
        out[field_name] = value
    return out


def load_config_with_source(config_path: Path) -> tuple[BudgetConfig, str]:
    """Parse the budget knobs from scout-config.yaml, reporting their provenance.

    The canonical `budget:` block wins over the legacy `plan:`/`thresholds:`
    spellings. That precedence needs TWO scanner passes: scan_overrides is
    last-wins within a single pass, so handing it one merged key map would let
    whichever block appears later in the file win — making the result depend on
    line order rather than on which spelling is canonical.

    Missing file or unparseable rows fall back to defaults — matches the bash
    `grep ... | awk` pattern which silently no-ops on missing keys. A value
    outside :data:`CONFIG_BOUNDS` falls back to its default with a warning.
    """
    if not config_path.exists():
        return BudgetConfig(), SOURCE_DEFAULTS
    try:
        text = read_config_text(config_path)
    except OSError:
        return BudgetConfig(), SOURCE_DEFAULTS

    return config_from_text(text)


def unusable_settings(text: str) -> dict[str, str]:
    """``{field: key as written}`` for each knob that is in the file with a value the gate can't use, so its default is
    in force. For the doctor: the gate itself says nothing of a value that is no number."""
    legacy_raw = scan_overrides(
        text,
        flat_keys={k: v[0] for k, v in _LEGACY_FLAT_KEYS.items()},
        nested_keys={k: v[0] for k, v in _LEGACY_NESTED_KEYS.items()},
    )
    canonical_raw = scan_overrides(text, nested_keys={k: v[0] for k, v in _CANONICAL_NESTED_KEYS.items()})
    with contextlib.redirect_stderr(io.StringIO()):  # an out-of-range value's own warning: the caller reports it
        usable = {**_coerce(legacy_raw), **_coerce(canonical_raw)}
    keys = {field_name: s.key for field_name, s in _SETTINGS.items()}
    return {f: keys[f] for f in {**legacy_raw, **canonical_raw} if f not in usable}


def config_from_text(text: str) -> tuple[BudgetConfig, str]:
    """:func:`load_config_with_source` for text already read: what the gate makes of it."""
    legacy = _coerce(
        scan_overrides(
            text,
            flat_keys={k: v[0] for k, v in _LEGACY_FLAT_KEYS.items()},
            nested_keys={k: v[0] for k, v in _LEGACY_NESTED_KEYS.items()},
        )
    )
    canonical = _coerce(
        scan_overrides(
            text,
            nested_keys={k: v[0] for k, v in _CANONICAL_NESTED_KEYS.items()},
        )
    )

    if canonical:
        source = SOURCE_VAULT
    elif legacy:
        source = SOURCE_LEGACY
    else:
        source = SOURCE_DEFAULTS
    return BudgetConfig(**{**legacy, **canonical}), source


def load_config(config_path: Path) -> BudgetConfig:
    """The four scalar knobs from scout-config.yaml. See load_config_with_source."""
    return load_config_with_source(config_path)[0]


def iter_tracker_rows(tracker_path: Path) -> Iterable[dict]:
    """The tracker's rows in the order they were written, ``usage-tracker.1.jsonl`` first; malformed lines
    skipped silently.

    Every row of both files, and the caller checks each row's time. The tracker is bounded
    (``scout.log_retention``: at most about twice ``logs.max_mb``, within the read budget), so the whole of it is
    cheap to read, and nothing a run or a clock jump appends can make a reader stop short: a reader that stopped
    at the first old rows from the end would let backdated rows hide the window from the budget gate (#939 review).
    """
    from scout import jsonl_log

    return jsonl_log.since(tracker_path, None)


def _parse_ts(value: object) -> datetime | None:
    if not isinstance(value, str) or not value:
        return None
    try:
        return datetime.fromisoformat(value.replace("Z", "+00:00"))
    except ValueError:
        return None


def row_ts(row: dict) -> datetime | None:
    """A tracker row's ``ts`` as an aware datetime (UTC when it has no offset), or None."""
    ts = _parse_ts(row.get("ts"))
    if ts is not None and ts.tzinfo is None:
        ts = ts.replace(tzinfo=UTC)
    return ts


def _session_id(row: dict) -> str | None:
    sid = row.get("session_id")
    return sid if isinstance(sid, str) and sid else None


def _spent(row: dict) -> float:
    """The row's spend in dollars; 0 when it isn't an amount. NaN and a negative count as 0 too: in a sum, NaN makes
    every comparison with the limit false and a negative hides real spend, so either would switch the limit off."""
    try:
        spent = float(row.get("budget_spent", 0) or 0)
    except (OverflowError, TypeError, ValueError):
        return 0.0
    return spent if spent > 0 else 0.0


@dataclass(frozen=True)
class _MeasuredRun:
    start: datetime
    end: datetime
    sessions: frozenset[str] | None  # None: a runner row from before rows listed them


def _measured_runs(rows: list[tuple[datetime, dict]]) -> list[_MeasuredRun]:
    """Each run whose runner row was priced from its transcripts (scout.scripts.run_cost)."""
    runs: list[_MeasuredRun] = []
    for ts, row in rows:
        if row.get("source") != "runner" or row.get("cost_source") != "transcript":
            continue
        started = _parse_ts(row.get("run_started"))
        if started is None:
            continue
        if started.tzinfo is None:
            started = started.replace(tzinfo=UTC)
        listed = row.get("sessions")
        sessions = frozenset(s for s in listed if isinstance(s, str)) if isinstance(listed, list) else None
        runs.append(_MeasuredRun(started, ts, sessions))
    return runs


def window_cost_of_rows(rows: list[tuple[datetime, dict]]) -> float:
    """Sum ``budget_spent`` over the window's rows, counting each session once.

    - A runner row priced from the transcripts (``cost_source: "transcript"``) is
      what its run cost, every attempt included. It lists the ``sessions`` it
      measured, and any other row for one of them is left out. A ``source:
      "session"`` row with no id written during that run (or during an older
      runner row's run, which lists none) is left out too: it is the session's
      own report of the same spend, $0 or a guess.
    - Otherwise rows that share a ``session_id`` are one session's running total
      reported more than once (#560): a ``session`` row written twice, an
      ``attempt`` row from claude-with-retry.sh. They count as their largest.
      ``session-tokens`` rows are deltas of that total, so they are summed, and a
      session with both kinds counts the larger figure: a $0 ``session`` row must
      not erase what the deltas measured.
    - Rows with no ``session_id`` each count, as before.
    """
    runs = _measured_runs(rows)
    claimed: set[str] = set()
    for run in runs:
        claimed |= run.sessions or set()
    total = 0.0
    largest: dict[str, float] = {}
    deltas: dict[str, float] = {}
    for ts, row in rows:
        source = row.get("source")
        sid = _session_id(row) if source != "runner" else None
        if sid is not None and sid in claimed:
            continue
        if source == "session" and any(
            run.start <= ts <= run.end and (sid is None or run.sessions is None) for run in runs
        ):
            continue
        spent = _spent(row)
        if sid is None:
            total += spent
        elif source == "session-tokens":
            deltas[sid] = deltas.get(sid, 0.0) + spent
        else:
            largest[sid] = max(largest.get(sid, 0.0), spent)
    for sid in largest.keys() | deltas.keys():
        total += max(largest.get(sid, 0.0), deltas.get(sid, 0.0))
    return total


def window_cost(tracker_path: Path, config: BudgetConfig, *, now: datetime | None = None) -> float:
    """What the rows in the window ending *now* cost, as :func:`decide` counts it."""
    window_start = (now or datetime.now(UTC)) - timedelta(hours=config.window_hours)
    rows = []
    for row in iter_tracker_rows(tracker_path):
        ts = row_ts(row)
        if ts is not None and ts >= window_start:
            rows.append((ts, row))
    return window_cost_of_rows(rows)


# How far back the tracker has to reach for :func:`decide` to see a usage limit whose named reset is still ahead: a
# weekly limit lifts at most seven days after the row that named it. The doctor says when the kept rows are shorter
# (``scout.log_retention``).
LIMIT_LOOKBACK = timedelta(days=8)

# A row without ``agent_runtime`` is Claude Code's: every row written before the key existed (run_cost.runtime_keys).
DEFAULT_RUNTIME = "claude-code"


def row_runtime(row: dict) -> str:
    """The agent runtime a tracker row is about: its ``agent_runtime``, else Claude Code."""
    runtime = row.get("agent_runtime")
    return runtime if isinstance(runtime, str) and runtime else DEFAULT_RUNTIME


def decide(
    tracker_path: Path,
    config: BudgetConfig,
    *,
    now: datetime | None = None,
    runtime: str | None = None,
) -> BudgetDecision:
    """Return the budget decision for *now* given the tracker history.

    Walks the tracker exactly once and computes everything the bash script
    used three separate ``python3 -c`` invocations to extract: window-cost
    sum, last exit_code + ts, and whether any rate_limit event landed within
    the failure-backoff window (×2). A rate_limit event that carries
    ``resets_at`` (the reset time Claude Code named) backs off until then
    instead of for the window: the runtime's newest such row, not the one
    naming the latest reset.

    With ``runtime`` (the run's agent runtime, plan 2F.2) the back-offs read only that runtime's rows, so one
    provider's quota or failure never pauses another's slots; the window's cost is everyone's. Without it, every
    row counts, as before.
    """
    from scout import jsonl_log

    if not tracker_path.exists() and not jsonl_log.rotated(tracker_path).exists():
        return BudgetDecision(EXIT_PROCEED, "no tracker — first run")

    now = now or datetime.now(UTC)
    window_start = now - timedelta(hours=config.window_hours)
    rate_limit_cutoff = now - timedelta(minutes=config.failure_backoff_min * 2)

    last_exit: int | None = None
    last_ts: datetime | None = None
    saw_recent_rate_limit = False
    # Each runtime's newest limit row that named its reset: (row ts, reset). Claude Code names the limit that
    # holds when a run hits it, so a newer message is newer news, even when it names an earlier reset (the older
    # limit lifted early). health.usage_pause reads the newest failure's reset too, but finds no pause when that
    # failure names none; here the one named before it still holds.
    newest_reset: dict[str, tuple[datetime, datetime]] = {}
    in_window: list[tuple[datetime, dict]] = []

    for row in iter_tracker_rows(tracker_path):
        ts = row_ts(row)
        if ts is None:
            continue
        mine = runtime is None or row_runtime(row) == runtime

        if mine and row.get("type") == "rate_limit":
            # A usage limit that named its reset (#407) is waited out exactly:
            # a session limit can outlast the window below by hours, or lift
            # minutes after the run.
            resets_at = _parse_ts(row.get("resets_at"))
            if resets_at is not None:
                if resets_at.tzinfo is None:
                    resets_at = resets_at.replace(tzinfo=UTC)
                held = newest_reset.get(row_runtime(row))
                if held is None or ts >= held[0]:
                    newest_reset[row_runtime(row)] = (ts, resets_at)
            # Otherwise the gate uses the wider 2× backoff window from bash:86-103.
            elif ts >= rate_limit_cutoff:
                saw_recent_rate_limit = True

        if ts < window_start:
            continue

        in_window.append((ts, row))
        if not mine:
            continue
        try:
            last_exit = int(row.get("exit_code", 0))
        except (TypeError, ValueError):
            pass
        last_ts = ts

    total_cost = window_cost_of_rows(in_window)

    # The limit still in force that lifts last, across runtimes (one runtime's limit never ends another's).
    limit_lifts_at: datetime | None = None
    limit_runtime = DEFAULT_RUNTIME  # whose limit it is, for the message (#909 review)
    for who, (_, resets_at) in sorted(newest_reset.items()):
        if resets_at > now and (limit_lifts_at is None or resets_at > limit_lifts_at):
            limit_lifts_at, limit_runtime = resets_at, who

    # The owner's cap comes first: a skip over it is recorded as cost_cap even while a limit or a failure also
    # holds, so the tick never offers the slot again just to skip it on the cap (#919 review).
    if total_cost >= config.skip_threshold_usd:
        return BudgetDecision(
            EXIT_SKIP_OVER_BUDGET,
            f"window cost ${total_cost:.2f} >= skip threshold ${config.skip_threshold_usd:.2f}",
            COST_CAP,
        )

    if limit_lifts_at is not None:
        lifts = limit_lifts_at.astimezone(UTC).strftime("%Y-%m-%dT%H:%M:%SZ")
        who = "Claude" if limit_runtime == DEFAULT_RUNTIME else limit_runtime
        return BudgetDecision(EXIT_BACKOFF, f"{who} usage limit — backing off until {lifts}", USAGE_LIMIT)

    if saw_recent_rate_limit:
        return BudgetDecision(
            EXIT_BACKOFF,
            f"rate_limit event in last {config.failure_backoff_min * 2}m — backing off",
            RATE_LIMIT,
        )

    if last_exit not in (0, None) and last_ts is not None:
        minutes_since = int((now - last_ts).total_seconds() / 60)
        if minutes_since < config.failure_backoff_min:
            return BudgetDecision(
                EXIT_BACKOFF,
                f"recent failure {minutes_since}m ago (backoff: {config.failure_backoff_min}m)",
                RECENT_FAILURE,
            )

    return BudgetDecision(
        EXIT_PROCEED,
        f"budget OK — ${total_cost:.2f} spent (threshold: ${config.skip_threshold_usd:.2f})",
    )


def slot_runtime(data_dir: Path, slot: str) -> str:
    """The runtime the slot's run will use (``resolve_runtime``), Claude Code when that can't be resolved: the
    runner falls back to it then too."""
    from scout.agent_runtimes.resolve import resolve_runtime
    from scout.errors import ConfigError

    try:
        return resolve_runtime(data_dir, slot).runtime
    except (ConfigError, ValueError, OSError):
        return DEFAULT_RUNTIME


def run(*, verbose: bool = False, data_dir: Path | None = None, slot: str | None = None) -> int:
    """Execute the check and return the appropriate exit code.

    ``data_dir`` is exposed so tests can target a tmp vault without setting
    the environment variable. Production callers leave it None. With ``slot``
    the back-offs are that slot's runtime's only (:func:`decide`).
    """
    target = data_dir or paths.data_dir()
    tracker_path = paths.logs_dir(target) / "usage-tracker.jsonl"
    config_path = paths.config_path(target)
    config, source = load_config_with_source(config_path)
    runtime = slot_runtime(target, slot) if slot else None
    decision = decide(tracker_path, config, runtime=runtime)
    now = datetime.now().astimezone()
    paused = pause.active(target, now)
    if paused is not None:
        decision = BudgetDecision(EXIT_BACKOFF, pause.describe(paused, now=now), PAUSED)
    if verbose:
        if runtime is not None:
            print(f"[budget-check] runtime: {runtime} (slot {slot}); back-offs count its rows only")
        # Say WHICH file supplied the numbers — the silent-defaults fallback
        # is what kept #202 invisible for months.
        state = "" if config_path.exists() else " (missing — using engine defaults)"
        print(f"[budget-check] config: {config_path}{state}")
        # And WHICH key shape, so a vault still on the pre-canonical spelling
        # doesn't look configured when it is one `budget set` from being so.
        if source == SOURCE_LEGACY:
            print(
                "[budget-check] values came from the legacy plan:/thresholds: keys — "
                "`scoutctl budget set` writes the canonical budget: block"
            )
        elif source == SOURCE_DEFAULTS:
            print("[budget-check] no budget: block in the vault — running on engine defaults")
        print(f"[budget-check] {decision.reason}")
        if decision.code:
            # One line the runner reads back (run-scout.sh and its siblings): the skip's ledger row records it.
            print(f"[budget-check] skip_reason: {decision.code}")
        print(
            f"[budget-check] window: {config.window_hours}h, "
            f"daily: ${config.daily_budget_usd:.2f}, "
            f"window budget: ${config.window_budget_usd:.2f}, "
            f"skip at: ${config.skip_threshold_usd:.2f}"
        )
    return decision.exit_code


__all__ = [
    "CONFIG_BOUNDS",
    "COST_CAP",
    "DEFAULT_DAILY_BUDGET_USD",
    "DEFAULT_FAILURE_BACKOFF_MIN",
    "DEFAULT_RUNTIME",
    "DEFAULT_SKIP_THRESHOLD_PCT",
    "DEFAULT_WINDOW_HOURS",
    "EXIT_BACKOFF",
    "EXIT_PROCEED",
    "EXIT_SKIP_OVER_BUDGET",
    "PAUSED",
    "RATE_LIMIT",
    "RECENT_FAILURE",
    "SOURCE_DEFAULTS",
    "SOURCE_LEGACY",
    "SOURCE_VAULT",
    "USAGE_LIMIT",
    "BudgetConfig",
    "BudgetDecision",
    "config_from_text",
    "decide",
    "iter_tracker_rows",
    "load_config",
    "load_config_with_source",
    "row_runtime",
    "run",
    "slot_runtime",
    "window_cost",
]
