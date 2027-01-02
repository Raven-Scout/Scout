"""What a scheduled run cost, by claude's own figure, recorded by the runner.

A scheduled session can't know its spend: the phases logged it with
``write-session-cost.sh ... "${CLAUDE_BUDGET_SPENT_USD:-0}"``, a variable Claude
Code never sets (they pass ``0`` now), and the runner's fallback row is $0. So every scheduled run
reached ``usage-tracker.jsonl`` as $0 and the budget gate's window total
stayed at $0.00, however much the runs spent.

The runner knows more once claude has exited. Claude Code writes a
``cost-state`` row (``totalCostUSD``, the figure ``--max-budget-usd`` is checked
against) to the transcript when the process exits, and the transcript carries
the ``--name`` the runner gave the session as a ``custom-title`` row. The retry
wrapper reuses that name for every attempt, so summing the transcripts that
carry it counts a failed attempt's spend too (#561).

An attempt killed before it exits never writes ``cost-state``. Its usage rows
are priced instead, each message once (Claude Code repeats a message's usage on
every content-block row), with the session-tokens hook's rates.

The row this writes is the runner's row, with ``cost_source: "transcript"``,
``run_started`` and the ``sessions`` it measured (each transcript's session id).
:func:`scout.scripts.budget_check.decide` counts it in place of any row written
during the run for one of those sessions, so neither the session's own $0 (or a
guess) nor an attempt row is added on top.

A runtime that isn't Claude Code (the runner's ``SCOUT_AGENT_RUNTIME``) writes no transcript here and reports no
cost, only tokens: its row comes from the run's events file instead (``scout.agent_runtimes.run_events``, plan
2F.1), with ``cost_kind: "unpriced"`` and $0 spent. When that file is missing or holds no usage, the row has no
tokens and an ``agent_runtime.unparsed`` event says so (spec §9); the run itself stands.

A runtime whose model runs on this machine (``registry.LOCAL_RUNTIMES``) is Claude Code, so it does write a
transcript, with a cost in it: Claude Code's price for a model it doesn't know, for a run nobody is billed for.
Its row keeps the tokens and the sessions, and records $0 with ``cost_kind: "unpriced"``.

When an attempt fails, ``claude-with-retry.sh`` calls :func:`record_attempt`
first: it writes a ``source: "attempt"`` row for each attempt not yet recorded,
so the attempt's spend reaches the budget gate even if no runner row follows,
and says what the run has left for a retry.
"""

from __future__ import annotations

import json
import math
import os
import re
from collections.abc import Mapping
from dataclasses import dataclass, field, replace
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

from scout import jsonl_log, log_retention, paths
from scout.agent_runtimes.base import AgentRuntime
from scout.agent_runtimes.run_events import RunSummary
from scout.config import resolve_timezone
from scout.hooks.session_tokens import _compute_cost_usd
from scout.scripts import budget_check

COST_SOURCE_TRANSCRIPT = "transcript"
COST_SOURCE_CAP = "cap"  # a run that died, whose cost nobody could read: counted as its whole cap
TRACKER_FILENAME = "usage-tracker.jsonl"
SOURCE_ATTEMPT = "attempt"

# How an attempt's spend was found: claude's own cost-state, or its usage rows priced.
PRICED_BY_CLAUDE = "transcript"
PRICED_BY_USAGE = "usage"

# `scoutctl budget record-attempt`'s exit code when no retry should follow.
EXIT_NO_RETRY = 3

# claude checks --max-budget-usd after a turn, so a retry runs at least one, and
# a scheduled run's first turn (system prompt, phase reads, cache write) costs
# far more than a cent. A retry needs this much left: $1, or 10% of the run's cap,
# but never more than the cap itself, so a run with a cap under $1 still retries.
_MIN_RETRY_USD = 1.00
_MIN_RETRY_FRACTION = 0.10


def _retry_floor(cap: float) -> float:
    return min(max(_MIN_RETRY_USD, _MIN_RETRY_FRACTION * cap), cap)


# The same guard write-session-cost.sh puts on SCOUT_MODEL: only a plain model
# name is written.
_MODEL_RE = re.compile(r"^[a-z0-9][a-z0-9._:-]*$")


# The cost kind of a row (spec 2026-11-13 §8.6, task 1.6), beside the older ``cost_source``:
# "reported" when the runtime said what the run cost (Claude Code's cost-state), "priced" when Scout
# priced it from usage rows, "unpriced" when a runtime reports tokens only (Phase 2).
COST_KIND_REPORTED = "reported"
COST_KIND_PRICED = "priced"
COST_KIND_UNPRICED = "unpriced"
# The event a run's row records when its runtime's events couldn't be read for usage (spec §9).
UNPARSED_EVENT = "agent_runtime.unparsed"
_RUNTIME_RE = re.compile(r"^[a-z0-9][a-z0-9-]{0,40}$")


def runtime_keys(env: Mapping[str, str] | None = None) -> dict[str, str]:
    """``{agent_runtime, provider}`` for a row, from the runner's ``SCOUT_AGENT_RUNTIME``; {} when unset or unknown.

    A row without them is Claude Code's (every row written before the keys existed).
    """
    env = os.environ if env is None else env
    runtime = env.get("SCOUT_AGENT_RUNTIME", "")
    if not _RUNTIME_RE.match(runtime):
        return {}
    try:
        from scout.agent_runtimes import registry

        return {"agent_runtime": runtime, "provider": registry.get(runtime).provider}
    except KeyError:
        return {"agent_runtime": runtime}


def _is_local_run() -> bool:
    """Whether the run's model runs on this machine, by its registered id (as ``exec.is_local``)."""
    from scout.agent_runtimes import registry

    return runtime_keys().get("agent_runtime") in registry.LOCAL_RUNTIMES


def measure_run(vault: Path, name: str, *, started: datetime, home: Path | None = None) -> RunCost:
    """:func:`measure`, with every dollar figure dropped for a run whose model runs on this machine."""
    cost = measure(vault, name, started=started, home=home)
    if not _is_local_run():
        return cost
    sessions = tuple(replace(s, usd=0.0, priced_by=None) for s in cost.sessions)
    return RunCost(usd=0.0, attempts=cost.attempts, measured=0, sessions=sessions, unpriced=True)


def _cost_kind(priced_by: str | None) -> str | None:
    return {PRICED_BY_CLAUDE: COST_KIND_REPORTED, PRICED_BY_USAGE: COST_KIND_PRICED}.get(priced_by or "")


@dataclass(frozen=True)
class TokenCount:
    """A transcript's tokens with its subagents', each message counted once. ``total`` is everything the model
    processed: input, output and cache tokens."""

    input: int = 0
    output: int = 0
    cache_read: int = 0
    cache_creation: int = 0

    @property
    def total(self) -> int:
        return self.input + self.output + self.cache_read + self.cache_creation

    def __add__(self, other: TokenCount) -> TokenCount:
        return TokenCount(
            self.input + other.input,
            self.output + other.output,
            self.cache_read + other.cache_read,
            self.cache_creation + other.cache_creation,
        )


@dataclass(frozen=True)
class AttemptCost:
    session_id: str  # the transcript's file stem, Claude Code's session id
    usd: float
    priced_by: str | None  # PRICED_BY_CLAUDE, PRICED_BY_USAGE, or None: nothing to price
    # What the attempt's usage rows add up to, each message once (for the token ceiling; not part of equality).
    tokens: TokenCount | None = field(default=None, compare=False)


@dataclass(frozen=True)
class RunCost:
    usd: float
    attempts: int  # transcripts that carry the run's name
    measured: int  # of those, the ones with claude's cost-state row
    estimated: int = 0  # the ones priced from their usage rows instead
    sessions: tuple[AttemptCost, ...] = ()
    # The run's model costs nothing (a local runtime): $0 whatever its transcripts say.
    unpriced: bool = False

    @property
    def tokens(self) -> TokenCount | None:
        """The run's tokens over every attempt that had usage rows, or None when none did."""
        counted = [s.tokens for s in self.sessions if s.tokens is not None]
        if not counted:
            return None
        total = TokenCount()
        for t in counted:
            total = total + t
        return total

    @property
    def priced(self) -> bool:
        return bool(self.measured or self.estimated)


def projects_dir(home: Path | None = None) -> Path:
    """Where Claude Code keeps transcripts: ``$CLAUDE_CONFIG_DIR/projects``, else ``~/.claude/projects``."""
    raw = os.environ.get("CLAUDE_CONFIG_DIR")
    base = Path(raw).expanduser() if raw else (home or Path.home()) / ".claude"
    return base / "projects"


def transcript_dirs(vault: Path, projects: Path) -> list[Path]:
    """The project dirs a session run in *vault* writes to.

    Claude Code names the dir after the session's cwd with every character that
    isn't a letter or digit replaced by ``-``. The runner ``cd``s into the vault,
    so both its spelling and its resolved path are tried.
    """
    found: list[Path] = []
    for cwd in (vault, vault.resolve()):
        d = projects / re.sub(r"[^A-Za-z0-9]", "-", str(cwd))
        if d.is_dir() and d not in found:
            found.append(d)
    return found


def _title_and_cost(path: Path) -> tuple[str | None, float | None]:
    """The session's ``custom-title`` and its last ``cost-state`` total, from one transcript.

    Only the lines that can hold either are decoded; a transcript runs to
    megabytes of message rows.
    """
    title: str | None = None
    cost: float | None = None
    try:
        with path.open("r", encoding="utf-8", errors="replace") as f:
            for line in f:
                if '"custom-title"' not in line and '"cost-state"' not in line:
                    continue
                try:
                    row = json.loads(line)
                except json.JSONDecodeError:
                    continue
                if not isinstance(row, dict):
                    continue
                if row.get("type") == "custom-title" and isinstance(row.get("customTitle"), str):
                    title = row["customTitle"]
                elif row.get("type") == "cost-state":
                    value = row.get("totalCostUSD")
                    if isinstance(value, int | float) and not isinstance(value, bool) and value >= 0:
                        cost = float(value)
    except OSError:
        return None, None
    return title, cost


def _usage_turns(path: Path) -> list[dict[str, Any]]:
    """A transcript's usage rows, each message once.

    Claude Code writes one row per content block, each repeating its message's
    usage, so rows are deduped by ``message.id`` (the last row of a message wins).
    Subagent turns live in their own transcripts and aren't read here (``_run_turns`` adds them, for tokens).
    """
    turns: dict[str, dict[str, Any]] = {}
    try:
        with path.open("r", encoding="utf-8", errors="replace") as f:
            for line in f:
                if '"usage"' not in line:
                    continue
                try:
                    row = json.loads(line)
                except json.JSONDecodeError:
                    continue
                message = row.get("message") if isinstance(row, dict) else None
                if not isinstance(message, dict) or not isinstance(message.get("usage"), dict):
                    continue
                key = message.get("id")
                turns[key if isinstance(key, str) and key else f"line-{len(turns)}"] = row
    except OSError:
        return []
    return list(turns.values())


def _usage_cost(path: Path) -> float:
    """What a transcript's usage rows cost, each message counted once. A floor (see ``_usage_turns``)."""
    turns = _usage_turns(path)
    return _compute_cost_usd(turns) if turns else 0.0


def _int(value: object) -> int:
    return value if isinstance(value, int) and not isinstance(value, bool) and value > 0 else 0


def _run_turns(path: Path, turns: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """*turns* (the transcript at *path*'s own) plus its subagents' (``<stem>/subagents/*.jsonl``), each message
    once, as ``budget usage`` (#658) reads them. For tokens only: what a run costs in USD is unchanged."""
    sub = path.parent / path.stem / "subagents"
    if not sub.is_dir():
        return turns
    merged: dict[str, dict[str, Any]] = {}
    sources = [(path, turns)] + [(p, _usage_turns(p)) for p in sorted(sub.glob("*.jsonl"))]
    for source, rows in sources:
        for j, row in enumerate(rows):
            key = row["message"].get("id")
            merged[key if isinstance(key, str) and key else f"{source.name}-{j}"] = row
    return list(merged.values())


def _tokens(turns: list[dict[str, Any]]) -> TokenCount | None:
    if not turns:
        return None
    total = TokenCount()
    for row in turns:
        usage = row["message"]["usage"]
        total = total + TokenCount(
            _int(usage.get("input_tokens")),
            _int(usage.get("output_tokens")),
            _int(usage.get("cache_read_input_tokens")),
            _int(usage.get("cache_creation_input_tokens")),
        )
    return total


def measure(vault: Path, name: str, *, started: datetime, home: Path | None = None) -> RunCost:
    """Sum claude's cost over every transcript named *name* written since *started*.

    A transcript without claude's ``cost-state`` (an attempt killed before exit)
    is priced from its usage rows.
    """
    sessions: list[AttemptCost] = []
    floor = started.timestamp() - 60  # the transcript is created as the session starts
    for d in transcript_dirs(vault, projects_dir(home)):
        for path in d.glob("*.jsonl"):
            try:
                if path.stat().st_mtime < floor:
                    continue
            except OSError:
                continue
            title, cost = _title_and_cost(path)
            if title != name:
                continue
            turns = _usage_turns(path)
            tokens = _tokens(_run_turns(path, turns))
            if cost is not None:
                sessions.append(AttemptCost(path.stem, round(cost, 4), PRICED_BY_CLAUDE, tokens))
                continue
            estimate = _compute_cost_usd(turns) if turns else 0.0
            if estimate > 0:
                sessions.append(AttemptCost(path.stem, round(estimate, 4), PRICED_BY_USAGE, tokens))
            else:
                sessions.append(AttemptCost(path.stem, 0.0, None, tokens))
    return RunCost(
        usd=round(sum(s.usd for s in sessions), 4),
        attempts=len(sessions),
        measured=sum(1 for s in sessions if s.priced_by == PRICED_BY_CLAUDE),
        estimated=sum(1 for s in sessions if s.priced_by == PRICED_BY_USAGE),
        sessions=tuple(sessions),
    )


def _runner_row(
    *, run_type: str, spent: float, cap: float, exit_code: int, now: datetime, vault: Path, model: str | None
) -> dict[str, Any]:
    local = now.astimezone(resolve_timezone(vault))
    row: dict[str, Any] = {
        "ts": now.astimezone(UTC).strftime("%Y-%m-%dT%H:%M:%SZ"),
        "ts_local": local.strftime("%Y-%m-%d %H:%M %Z"),
        "type": run_type,
        "budget_cap": cap,
        "budget_spent": spent,
        "exit_code": exit_code,
        "source": "runner",
    }
    if model and _MODEL_RE.match(model):
        row["model"] = model
    row.update(runtime_keys())
    return row


def tracker_row(
    *,
    run_type: str,
    cost: RunCost,
    cap: float,
    exit_code: int,
    started: datetime,
    now: datetime,
    vault: Path,
    model: str | None,
) -> dict[str, Any]:
    """The runner's usage-tracker row, in write-session-cost.sh's shape plus what was measured."""
    row = _runner_row(
        run_type=run_type, spent=cost.usd, cap=cap, exit_code=exit_code, now=now, vault=vault, model=model
    )
    # The run's tokens, every attempt included (the daily token ceiling and its formula count these; only the
    # runner's row carries them, so attempts aren't counted twice). ``tokens`` is everything the model processed.
    if (tokens := cost.tokens) is not None:
        row["tokens"] = tokens.total
        row["input_tokens"] = tokens.input
        row["output_tokens"] = tokens.output
        row["cache_read_tokens"] = tokens.cache_read
        row["cache_creation_tokens"] = tokens.cache_creation
    if cost.unpriced:
        row["cost_kind"] = COST_KIND_UNPRICED
    elif cost.estimated:
        row["cost_kind"] = COST_KIND_PRICED
    elif cost.measured:
        row["cost_kind"] = COST_KIND_REPORTED
    row["run_started"] = _utc(started)
    row["attempts"] = cost.attempts
    if cost.priced or (cost.unpriced and cost.sessions):
        # Only a row measured from the transcripts stands in for the session's own row (a guess at a cost).
        row["cost_source"] = COST_SOURCE_TRANSCRIPT
        if cost.priced:  # an unpriced row measured nothing: its $0 isn't a measurement
            row["measured_attempts"] = cost.measured
        if cost.estimated:
            row["estimated_attempts"] = cost.estimated
    if cost.sessions:
        # Every attempt this row accounts for, so their own rows aren't counted again.
        row["sessions"] = [s.session_id for s in cost.sessions]
    return row


def events_row(
    *,
    run_type: str,
    summary: RunSummary | None,
    cap: float,
    exit_code: int,
    started: datetime,
    now: datetime,
    vault: Path,
    model: str | None,
) -> dict[str, Any]:
    """The runner's row for a runtime that reports tokens only: ``cost_kind: "unpriced"``, $0 spent, and the
    tokens its events add up to (none when it reported none)."""
    row = _runner_row(run_type=run_type, spent=0.0, cap=cap, exit_code=exit_code, now=now, vault=vault, model=model)
    if summary is not None and summary.tokens is not None:
        row["tokens"] = summary.tokens
        for key in ("input_tokens", "output_tokens", "cache_read_tokens"):
            if (value := getattr(summary, key)) is not None:
                row[key] = value
    row["cost_kind"] = COST_KIND_UNPRICED
    row["run_started"] = _utc(started)
    row["attempts"] = summary.attempts if summary is not None else 0
    return row


def _events_runtime() -> AgentRuntime | None:
    """The run's runtime when the runner named one that isn't Claude Code's and keeps an events file; else None."""
    runtime_id = runtime_keys().get("agent_runtime")
    if not runtime_id:
        return None
    from scout.agent_runtimes import registry

    if runtime_id in registry.ANTHROPIC_RUNTIMES:
        return None
    try:
        runtime = registry.get(runtime_id)
    except KeyError:
        return None
    return runtime if getattr(runtime, "keeps_events", False) else None


def _utc(when: datetime) -> str:
    return when.astimezone(UTC).strftime("%Y-%m-%dT%H:%M:%SZ")


def _append(tracker: Path, rows: list[dict[str, Any]]) -> None:
    """Each row on its own line, the file moved aside at the vault's log cap (``scout.log_retention``, #939)."""
    cap = log_retention.max_bytes(tracker.parent.parent)
    for row in rows:
        jsonl_log.append(tracker, row, max_bytes=cap)


def record(
    run_type: str,
    *,
    name: str,
    started: datetime,
    cap: float,
    exit_code: int,
    vault: Path | None = None,
    now: datetime | None = None,
    home: Path | None = None,
) -> tuple[dict[str, Any], RunCost]:
    """Measure the run and append the runner's row to ``usage-tracker.jsonl``.

    For a runtime that isn't Claude Code the row comes from the run's events file (:func:`record_events`), and
    the cost returned is an empty one.
    """
    target = vault or paths.data_dir()
    if (runtime := _events_runtime()) is not None:
        row, _summary = record_events(
            run_type, runtime, name=name, started=started, cap=cap, exit_code=exit_code, vault=target, now=now
        )
        return row, RunCost(usd=0.0, attempts=0, measured=0)
    cost = measure_run(target, name, started=started, home=home)
    row = tracker_row(
        run_type=run_type,
        cost=cost,
        cap=cap,
        exit_code=exit_code,
        started=started,
        now=now or datetime.now(UTC),
        vault=target,
        model=os.environ.get("SCOUT_MODEL"),
    )
    _append(paths.logs_dir(target) / TRACKER_FILENAME, [row])
    return row, cost


def record_events(
    run_type: str,
    runtime: AgentRuntime,
    *,
    name: str,
    started: datetime,
    cap: float,
    exit_code: int,
    vault: Path,
    now: datetime | None = None,
) -> tuple[dict[str, Any], RunSummary | None]:
    """Append the runner's row for a runtime that reports tokens only, from the run's events file.

    With no events file, or one with no usage in it, the row has no tokens and an ``agent_runtime.unparsed``
    event records why (spec §9). Lines that weren't the runtime's events are counted in that event too.
    """
    from scout.agent_runtimes import run_events
    from scout.events import append_event

    summary = run_events.summarize_run(runtime, vault, name)
    row = events_row(
        run_type=run_type,
        summary=summary,
        cap=cap,
        exit_code=exit_code,
        started=started,
        now=now or datetime.now(UTC),
        vault=vault,
        model=os.environ.get("SCOUT_MODEL"),
    )
    logs = paths.logs_dir(vault)
    _append(logs / TRACKER_FILENAME, [row])
    if summary is None or summary.tokens is None or summary.unparsed:
        reason = "no_events_file" if summary is None else ("no_usage" if summary.tokens is None else "unparsed_lines")
        try:
            append_event(
                logs,
                kind=UNPARSED_EVENT,
                source="budget.record-run",
                payload={
                    "agent_runtime": runtime.id,
                    "run": name,
                    "reason": reason,
                    "unparsed_lines": summary.unparsed if summary is not None else 0,
                },
            )
        except OSError:
            pass
    return row, summary


@dataclass(frozen=True)
class AttemptOutcome:
    cost: RunCost  # every attempt of the run so far
    recorded: tuple[AttemptCost, ...]  # the attempts this call wrote a row for
    retry: bool
    next_cap: float | None  # the retry's --max-budget-usd; None when the run has no cap
    reason: str


def _recorded_attempts(tracker: Path) -> set[str]:
    return {
        row["session_id"]
        for row in budget_check.iter_tracker_rows(tracker)
        if row.get("source") == SOURCE_ATTEMPT and isinstance(row.get("session_id"), str)
    }


def record_attempt(
    run_type: str,
    *,
    name: str,
    started: datetime,
    cap: float,
    exit_code: int,
    vault: Path | None = None,
    now: datetime | None = None,
    home: Path | None = None,
) -> AttemptOutcome:
    """Record a failed attempt's spend and say whether a retry may follow, with what budget.

    Writes a ``source: "attempt"`` row for each of the run's attempts not yet
    recorded that spent anything. The retry may follow while the run's attempts
    have left some of *cap* and the window is under the skip threshold; its cap
    is what is left, rounded down to the cent.
    """
    target = vault or paths.data_dir()
    now = now or datetime.now(UTC)
    tracker = paths.logs_dir(target) / TRACKER_FILENAME
    cost = measure_run(target, name, started=started, home=home)

    seen = _recorded_attempts(tracker)
    new = tuple(s for s in cost.sessions if s.usd > 0 and s.session_id not in seen)
    local = now.astimezone(resolve_timezone(target))
    model = os.environ.get("SCOUT_MODEL")
    rows = []
    for attempt in new:
        row: dict[str, Any] = {
            "ts": _utc(now),
            "ts_local": local.strftime("%Y-%m-%d %H:%M %Z"),
            "type": run_type,
            "budget_cap": cap,
            "budget_spent": attempt.usd,
            "exit_code": exit_code,
            "source": SOURCE_ATTEMPT,
            "session_id": attempt.session_id,
            "cost_source": attempt.priced_by,
            "run_started": _utc(started),
        }
        if model and _MODEL_RE.match(model):
            row["model"] = model
        row.update(runtime_keys())
        if kind := _cost_kind(attempt.priced_by):
            row["cost_kind"] = kind
        rows.append(row)
    if rows:
        _append(tracker, rows)

    next_cap = None
    if cap > 0:
        # Rounded before the floor, so float error (16.599999…) doesn't cost a cent.
        next_cap = math.floor(round(max(cap - cost.usd, 0.0) * 100, 6)) / 100
        floor = _retry_floor(cap)
        if next_cap < floor:
            return AttemptOutcome(
                cost,
                new,
                False,
                next_cap,
                f"this run's attempts spent ${cost.usd:.2f} of its ${cap:.2f} cap; "
                f"${next_cap:.2f} left, under the ${floor:.2f} a retry needs",
            )

    config = budget_check.load_config(paths.config_path(target))
    spent = budget_check.window_cost(tracker, config, now=now)
    if spent >= config.skip_threshold_usd:
        return AttemptOutcome(
            cost,
            new,
            False,
            next_cap,
            f"window cost ${spent:.2f} >= skip threshold ${config.skip_threshold_usd:.2f}",
        )
    return AttemptOutcome(cost, new, True, next_cap, f"window cost ${spent:.2f}")


# ----- a run that died partway (#1181; scout.lost_runs) -------------------


def _lost_run_endings(run_type: str, started: datetime) -> tuple[str, ...]:
    """How the ``--name`` a dead run's session had ends, which the runner alone knew whole:
    ``<instance>-<mode>-<YYYYmmdd-HHMM>`` in this computer's time, stamped in the minutes before ``started``."""
    minutes = (started.astimezone() - timedelta(minutes=n) for n in range(6))
    return tuple(f"-{run_type}-{at:%Y%m%d-%H%M}" for at in minutes)


def _lost_run_name(vault: Path, run_type: str, *, started: datetime, home: Path | None) -> str | None:
    """That name, read off the transcripts' titles; None when no transcript that can be read carries one."""
    endings = _lost_run_endings(run_type, started)
    floor = started.timestamp() - 60
    for d in transcript_dirs(vault, projects_dir(home)):
        for path in d.glob("*.jsonl"):
            try:
                if path.stat().st_mtime < floor:
                    continue
            except OSError:
                continue
            title, _ = _title_and_cost(path)
            if title is not None and title.endswith(endings):
                return title
    return None


def record_lost(
    run_type: str,
    *,
    started: datetime,
    ended: datetime,
    run_id: str,
    vault: Path,
    cap: float,
    model: str | None = None,
    runtime: AgentRuntime | None = None,
    home: Path | None = None,
) -> dict[str, Any] | None:
    """Append the runner's row for a run whose runner died before it could; None when its cost and its cap are both
    unknown.

    The row is as :func:`record`'s, at the time the run died, with its ``run_id`` and without its exit code, which
    nobody knows: the budget check backs off after a failed exit, and this run did not fail at anything a pause would
    help. When no transcript says what it cost, it counts as ``cap``, the most it could have (``cost_source: "cap"``):
    left out, a run that dies again and again would start over with a full budget each time and never be seen.
    ``runtime``: the one the run used when it reports tokens only; the row then comes from its events file.
    """
    if runtime is not None:
        row = _lost_events_row(run_type, runtime, started=started, ended=ended, vault=vault, cap=cap, model=model)
    elif (name := _lost_run_name(vault, run_type, started=started, home=home)) is not None:
        cost = measure(vault, name, started=started, home=home)
        row = tracker_row(
            run_type=run_type, cost=cost, cap=cap, exit_code=0, started=started, now=ended, vault=vault, model=model
        )
    elif cap > 0:
        row = _runner_row(run_type=run_type, spent=cap, cap=cap, exit_code=0, now=ended, vault=vault, model=model)
        row["run_started"] = _utc(started)
        row["cost_source"] = COST_SOURCE_CAP
    else:
        return None
    del row["exit_code"]
    if cap <= 0:
        del row["budget_cap"]
    row["run_id"] = run_id
    _append(paths.logs_dir(vault) / TRACKER_FILENAME, [row])
    return row


def _lost_events_row(
    run_type: str,
    runtime: AgentRuntime,
    *,
    started: datetime,
    ended: datetime,
    vault: Path,
    cap: float,
    model: str | None,
) -> dict[str, Any]:
    """The row of a dead run whose runtime reports tokens only, from the events file it left. With none the row has no
    tokens, as :func:`record_events`'s."""
    from scout.agent_runtimes import run_events

    endings = tuple(f"{e}{run_events.EVENTS_SUFFIX}" for e in _lost_run_endings(run_type, started))
    names = [
        p.name.removesuffix(run_events.EVENTS_SUFFIX)
        for p in paths.logs_dir(vault).glob(f"*{run_events.EVENTS_SUFFIX}")
        if p.name.endswith(endings)
    ]
    summary = run_events.summarize_run(runtime, vault, max(names)) if names else None
    row = events_row(
        run_type=run_type, summary=summary, cap=cap, exit_code=0, started=started, now=ended, vault=vault, model=model
    )
    row["agent_runtime"], row["provider"] = runtime.id, runtime.provider
    return row


def lost_run_cap(vault: Path, run_id: str, *, cap: float) -> float:
    """What a run that continues the dead run ``run_id`` may spend: what that run left of ``cap``, and never less
    than a retry needs, so that a run cut off near its end, or whose cost nobody could read, can still finish."""
    spent = 0.0
    for row in budget_check.iter_tracker_rows(paths.logs_dir(vault) / TRACKER_FILENAME):
        if row.get("run_id") == run_id and row.get("source") == "runner":
            spent = budget_check._spent(row)
    left = math.floor(round(max(cap - spent, 0.0) * 100, 6)) / 100
    return max(left, _retry_floor(cap))


__all__ = [
    "COST_KIND_PRICED",
    "COST_KIND_REPORTED",
    "COST_KIND_UNPRICED",
    "UNPARSED_EVENT",
    "events_row",
    "record_events",
    "TokenCount",
    "runtime_keys",
    "COST_SOURCE_CAP",
    "COST_SOURCE_TRANSCRIPT",
    "EXIT_NO_RETRY",
    "PRICED_BY_CLAUDE",
    "PRICED_BY_USAGE",
    "SOURCE_ATTEMPT",
    "AttemptCost",
    "AttemptOutcome",
    "RunCost",
    "measure",
    "projects_dir",
    "record",
    "record_attempt",
    "tracker_row",
    "transcript_dirs",
]
