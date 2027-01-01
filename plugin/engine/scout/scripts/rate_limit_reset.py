"""When does a Claude usage limit lift? Read it from the run's own log (#407).

Claude Code ends a run that hits its quota with a line that names the reset:

    You've hit your session limit · resets 2:10pm (Europe/Prague)
    You've hit your weekly limit · resets Mon 9am

A session limit lifts hours later, so a fixed back-off is wrong both ways: two
hours is too short for a five-hour window and too long for a limit that lifts in
ten minutes. The runner records the parsed time (``scoutctl budget resets-at``)
in the usage tracker and the run ledger, the budget gate waits exactly until
then, and run health says when Scout resumes.

The zone in parentheses is optional; without it the time is the machine's local
time, which is what Claude Code prints and where the runner reads the log.
Anything this can't read returns None, and every caller keeps its old behaviour.
"""

from __future__ import annotations

import re
from datetime import UTC, datetime, timedelta, tzinfo
from pathlib import Path
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

# The same words as run_failure.USAGE_LIMIT_PATTERN before "resets", so a "resets" that isn't a quota message never
# counts. Not anchored to the line's start: a caller that has the limit's own line passes only that.
# The weekly form can name a calendar date instead of a weekday: "Oct 15 at 2pm" or
# "15 Oct 2pm". Claude Code prints "resets Oct 15 at 2pm" when the limit lifts more
# than a week out, and adds the year when it isn't this one: "Jan 2, 2027, 2pm".
_MONTH = r"(?:jan|feb|mar|apr|may|jun|jul|aug|sep|oct|nov|dec)[a-z]*\.?"
_RESET_RE = re.compile(
    r"(?:limit|budget|out of extra usage|out of usage credits)\b.{0,20}?\bresets\s+"
    r"(?:(?P<dow>mon|tue|wed|thu|fri|sat|sun)[a-z]*\.?\s+"
    r"|(?P<month>" + _MONTH + r")\s+(?P<mday>\d{1,2})(?:st|nd|rd|th)?(?:,?\s+(?P<year>20\d\d))?,?\s+(?:at\s+)?"
    r"|(?P<mday2>\d{1,2})(?:st|nd|rd|th)?\s+(?P<month2>" + _MONTH + r")(?:,?\s+(?P<year2>20\d\d))?,?\s+(?:at\s+)?)?"
    r"(?P<hour>\d{1,2})(?::(?P<minute>\d{2}))?\s*(?P<ampm>[ap]\.?m\b\.?)?"
    r"(?:\s*\((?P<zone>[A-Za-z][A-Za-z0-9_+\-]*(?:/[A-Za-z0-9_+\-]+)*)\))?",
    re.IGNORECASE,
)
_WEEKDAYS = ("mon", "tue", "wed", "thu", "fri", "sat", "sun")
_MONTHS = ("jan", "feb", "mar", "apr", "may", "jun", "jul", "aug", "sep", "oct", "nov", "dec")

# The log is read after the run winds down, so a reset that passed a little
# while ago has happened: it is today, not tomorrow (or next week).
_ALREADY_PASSED_GRACE = timedelta(hours=1)

# Matches run-outcome.sh's classify window: the tail decides how the run ended.
LOG_TAIL_BYTES = 20000


def _wall_clock(match: re.Match[str]) -> tuple[int, int] | None:
    """(hour, minute) on a 24-hour clock, or None when the time is not a time."""
    hour = int(match["hour"])
    minute = int(match["minute"]) if match["minute"] else 0
    ampm = (match["ampm"] or "").lower().replace(".", "")
    if not 0 <= minute <= 59:
        return None
    if ampm:
        if not 1 <= hour <= 12:
            return None
        hour = hour % 12 + (12 if ampm == "pm" else 0)
    elif match["minute"] is None or hour > 23:
        # "resets 3" is not a time; "resets 15:00" is.
        return None
    return hour, minute


def _attach(naive: datetime, zone: tzinfo | None) -> datetime:
    # A naive datetime's .astimezone() reads it as local time, DST included.
    return naive.replace(tzinfo=zone) if zone is not None else naive.astimezone()


def _resolve(match: re.Match[str], *, now: datetime, default_zone: tzinfo | None) -> datetime | None:
    clock = _wall_clock(match)
    if clock is None:
        return None
    zone = default_zone  # None: the machine's local time
    if match["zone"]:
        try:
            zone = ZoneInfo(match["zone"])
        except (ZoneInfoNotFoundError, ValueError):
            return None
    local_now = now.astimezone(zone) if zone is not None else now.astimezone()
    # Step in wall-clock days, then attach the zone, so a DST change between now
    # and the reset lands on the right UTC instant.
    day = local_now.replace(tzinfo=None, hour=clock[0], minute=clock[1], second=0, microsecond=0)
    month = match["month"] or match["month2"]
    if month:
        # A date with no year lifts on that day next year once this year's has passed.
        year = match["year"] or match["year2"]
        try:
            day = day.replace(
                year=int(year) if year else day.year,
                month=_MONTHS.index(month[:3].lower()) + 1,
                day=int(match["mday"] or match["mday2"]),
            )
            reset = _attach(day, zone)
            if not year and reset < now - _ALREADY_PASSED_GRACE:
                day = day.replace(year=day.year + 1)
                reset = _attach(day, zone)
        except ValueError:  # e.g. Feb 30, or Feb 29 in a non-leap year
            return None
        return reset.astimezone(UTC)
    step = timedelta(days=1)
    if match["dow"]:
        step = timedelta(days=7)
        day += timedelta(days=(_WEEKDAYS.index(match["dow"][:3].lower()) - day.weekday()) % 7)
    reset = _attach(day, zone)
    if reset < now - _ALREADY_PASSED_GRACE:
        reset = _attach(day + step, zone)
    return reset.astimezone(UTC)


def find_reset(text: str, *, now: datetime, default_zone: tzinfo | None = None) -> datetime | None:
    """The UTC instant the newest usage-limit message in ``text`` says the limit lifts.

    ``now`` (timezone-aware) anchors a bare time to its next occurrence; a time
    that passed within the last hour is taken as already past. ``default_zone``
    applies when the message names none (None: the machine's local time).
    Only the newest message counts: an earlier one may describe a limit that has
    since lifted. Returns None when it names no time this can read.
    """
    if now.tzinfo is None:
        raise ValueError("now must be timezone-aware")
    matches = list(_RESET_RE.finditer(text))
    return _resolve(matches[-1], now=now, default_zone=default_zone) if matches else None


def reset_from_log(log: Path, *, now: datetime) -> datetime | None:
    """When the limit that ended a run lifts, from the tail of its log; None if it can't be read.

    Claude Code's own limit line speaks, by the rules that name the run (``run_failure``): another "limit resets 9pm"
    in the log may be anybody's. A log with no such line (another runtime's) is read whole.
    """
    from scout import run_failure

    try:
        with log.open("rb") as fh:
            size = log.stat().st_size
            fh.seek(max(0, size - LOG_TAIL_BYTES))
            text = fh.read().decode("utf-8", errors="replace")
    except OSError:
        return None
    lines = text.splitlines()
    named, limits = (
        [ln for ln in lines if re.search(pattern, ln, re.IGNORECASE)]
        for pattern in (run_failure.USAGE_LIMIT_PATTERN, run_failure.LIMIT_PATTERN)
    )
    if named or limits:
        return find_reset(named[-1], now=now) if named else None
    return find_reset(text, now=now)


def log_tail_lines(log: Path, *, limit: int = LOG_TAIL_BYTES) -> str | None:
    """The whole lines in the last ``limit`` bytes of a run log (a line the cut falls inside is dropped); None when
    it can't be read. An adapter's ``classify_failure`` reads lines whole: half an event must not pass for the
    runtime's own text."""
    try:
        with log.open("rb") as fh:
            size = log.stat().st_size
            start = max(0, size - limit)
            fh.seek(start)
            data = fh.read()
    except OSError:
        return None
    if start > 0:
        cut = data.find(b"\n")
        data = data[cut + 1 :] if cut >= 0 else b""
    return data.decode("utf-8", errors="replace")


def write_runtime_limit_row(
    vault: Path | None,
    *,
    runtime: str,
    log: Path,
    detail: str,
    resets_at: datetime | None,
    now: datetime | None = None,
) -> dict:
    """Append a ``rate_limit`` row for a runtime that isn't Claude Code to ``usage-tracker.jsonl``.

    The shape ``rate-limit-detect.sh`` writes, plus the runtime (``agent_runtime``, ``provider``), so the budget
    check backs off only that runtime's slots (plan 2F.2).
    """
    from scout import log_retention, paths
    from scout.agent_runtimes import registry
    from scout.config import resolve_timezone

    target = vault or paths.data_dir()
    now = now or datetime.now(UTC)
    local = now.astimezone(resolve_timezone(target))
    row: dict = {
        "ts": now.astimezone(UTC).strftime("%Y-%m-%dT%H:%M:%SZ"),
        "ts_et": local.strftime("%Y-%m-%d %H:%M %Z"),
        "type": "rate_limit",
        "signal": detail[:200],
        "log_file": log.name,
        "agent_runtime": runtime,
    }
    try:
        row["provider"] = registry.get(runtime).provider
    except KeyError:
        pass
    if resets_at is not None:
        row["resets_at"] = resets_at.astimezone(UTC).strftime("%Y-%m-%dT%H:%M:%SZ")
    log_retention.append_tracker(target, row)  # moved aside at the vault's log cap (#939)
    return row


__all__ = ["LOG_TAIL_BYTES", "find_reset", "log_tail_lines", "reset_from_log", "write_runtime_limit_row"]
