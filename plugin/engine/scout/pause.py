"""The owner's pause: ``scoutctl pause`` stops every run until a time, or until ``scoutctl resume``.

One file, ``.scout-state/pause.json``, says whether Scout is paused. Everything that starts a run asks it:

- the schedule tick starts nothing while a pause is on: no slot, no event trigger, no queued run, and none of the
  copies it makes between runs (``schedule_tick._do_tick``). The tick itself keeps running, so the scheduler never
  looks stalled, and nothing has to be installed again to resume;
- the heartbeat launches nothing;
- Run now and one-off runs are refused, in words;
- every runner's budget check says no (``budget_check``, reason ``paused``). That is the one gate every run passes,
  so a run that was already waiting for the session lock, or one started by hand from its script, stops there.

A run that already has its session finishes: a pause never kills work half done.

The file keeps the pauses that have ended too, the newest :data:`KEEP`. Two readers need them: the tick drops an
``on_miss: skip`` slot whose time fell in a pause, as it does for one the Mac slept through, and run health doesn't
count paused time when it judges how long ago something last ran.

A run may not write the file (``hook_paths.SCHEDULE_FILES``), nor call the commands. A file that can't be read
counts as a pause with no end: what an owner stopped must not start again because a file was damaged. Run health
says so, and ``scoutctl resume`` writes a good one.
"""

from __future__ import annotations

import datetime as _dt
import json
import re
from collections.abc import Iterable
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from scout import safe_write

PAUSE_FILENAME = "pause.json"
PAUSE_VERSION = 1
KEEP = 20

_AMOUNT = re.compile(r"(\d{1,4})\s*([hdw])", re.IGNORECASE)
_DAY = re.compile(r"\d{4}-\d{2}-\d{2}")
_UNITS = {"h": "hours", "d": "days", "w": "weeks"}


@dataclass(frozen=True)
class Pause:
    """One pause. ``until`` is the end the owner chose (None: until resumed), ``ended`` when they resumed early."""

    since: _dt.datetime
    until: _dt.datetime | None = None
    ended: _dt.datetime | None = None
    readable: bool = True  # False: the file is there and can't be read, which counts as a pause

    def end(self) -> _dt.datetime | None:
        """When it ended or will end; None while it has no end."""
        ends = [t for t in (self.until, self.ended) if t is not None]
        return min(ends) if ends else None

    def on(self, now: _dt.datetime) -> bool:
        end = self.end()
        return end is None or now < end


def path(vault: Path) -> Path:
    return vault / ".scout-state" / PAUSE_FILENAME


def _iso(at: _dt.datetime) -> str:
    return at.astimezone(_dt.UTC).isoformat(timespec="seconds").replace("+00:00", "Z")


def _time(raw: object) -> _dt.datetime:
    if not isinstance(raw, str):
        raise ValueError("not a time")
    at = _dt.datetime.fromisoformat(raw)
    if at.tzinfo is None:
        raise ValueError("a time without a zone")
    return at


def _from_dict(raw: Any) -> Pause:
    if not isinstance(raw, dict):
        raise ValueError("not a pause")
    until, ended = raw.get("until"), raw.get("ended")
    return Pause(
        since=_time(raw.get("since")),
        until=None if until is None else _time(until),
        ended=None if ended is None else _time(ended),
    )


def read(vault: Path) -> list[Pause]:
    """Every pause on file, oldest first. A file that can't be read is one unreadable pause with no end."""
    file = path(vault)
    try:
        data = json.loads(file.read_text(encoding="utf-8"))
        if data["schema_version"] != PAUSE_VERSION:
            raise ValueError("another version")
        return [_from_dict(raw) for raw in data["pauses"]]
    except FileNotFoundError:
        return []
    except (OSError, ValueError, KeyError, TypeError):
        try:
            since = _dt.datetime.fromtimestamp(file.lstat().st_mtime, _dt.UTC)
        except OSError:
            since = _dt.datetime.now(_dt.UTC)
        return [Pause(since=since, readable=False)]


def _write(vault: Path, pauses: list[Pause]) -> None:
    rows = [
        {
            "since": _iso(p.since),
            "until": _iso(p.until) if p.until else None,
            "ended": _iso(p.ended) if p.ended else None,
        }
        for p in pauses[-KEEP:]
    ]
    file = path(vault)
    file.parent.mkdir(parents=True, exist_ok=True)
    safe_write.atomic_write_text(file, json.dumps({"schema_version": PAUSE_VERSION, "pauses": rows}, indent=2) + "\n")


def active(vault: Path, now: _dt.datetime) -> Pause | None:
    """The pause in force at ``now``, or None."""
    return next((p for p in reversed(read(vault)) if p.on(now)), None)


def start(vault: Path, *, now: _dt.datetime, until: _dt.datetime | None) -> Pause:
    """Pause from ``now`` until ``until`` (None: until resumed). A pause already on keeps its start and gets the
    new end."""
    kept = [p for p in read(vault) if p.readable]
    since = now
    if kept and kept[-1].on(now):
        since = kept.pop().since
    paused = Pause(since=since, until=until)
    _write(vault, [*kept, paused])
    return paused


def resume(vault: Path, *, now: _dt.datetime) -> Pause | None:
    """End the pause in force and return it, or None when there is none."""
    pauses = read(vault)
    found = next((p for p in reversed(pauses) if p.on(now)), None)
    if found is None:
        return None
    _write(vault, [Pause(p.since, p.until, now) if p.on(now) else p for p in pauses])
    return found


def covering(pauses: Iterable[Pause], at: _dt.datetime) -> Pause | None:
    """The pause ``at`` fell in, or None."""
    return next((p for p in pauses if p.since <= at and p.on(at)), None)


def paused_time(pauses: Iterable[Pause], start: _dt.datetime, end: _dt.datetime) -> _dt.timedelta:
    """How much of the time from ``start`` to ``end`` Scout was paused."""
    total = _dt.timedelta(0)
    for p in pauses:
        stop = p.end()
        overlap = (end if stop is None else min(stop, end)) - max(p.since, start)
        total += max(overlap, _dt.timedelta(0))
    return total


def parse_until(text: str, *, now: _dt.datetime) -> _dt.datetime:
    """``2027-01-05`` (the start of that day), ``2027-01-05 09:00``, or an amount of time from now: ``12h``,
    ``3d``, ``2w``. A time without a zone is in ``now``'s. ValueError, in words, for anything else."""
    raw = text.strip()
    if amount := _AMOUNT.fullmatch(raw):
        until = now + _dt.timedelta(**{_UNITS[amount[2].lower()]: int(amount[1])})
    else:
        try:
            until = _dt.datetime.fromisoformat(raw)
        except ValueError:
            raise ValueError(
                f"can't read {raw!r} as a time: give a date (2027-01-05), a date and time (2027-01-05 09:00), "
                "or an amount of time (12h, 3d, 2w)"
            ) from None
        if until.tzinfo is None:
            until = until.replace(tzinfo=now.tzinfo)
    if until <= now:
        today = " (a date means the start of that day)" if _DAY.fullmatch(raw) else ""
        raise ValueError(f"{raw} has already passed{today}")
    return until


def when(at: _dt.datetime, *, now: _dt.datetime) -> str:
    """``at`` in ``now``'s zone, for people: ``Tue 2027-01-05 09:00 CET``."""
    return at.astimezone(now.tzinfo).strftime("%a %Y-%m-%d %H:%M %Z").strip()


def describe(paused: Pause, *, now: _dt.datetime) -> str:
    """The pause in one sentence without its full stop."""
    if not paused.readable:
        return "Scout is paused: its pause file can't be read, so nothing starts until you run `scoutctl resume`"
    if paused.until is None:
        return "Scout is paused until you run `scoutctl resume`"
    return f"Scout is paused until {when(paused.until, now=now)}, or until you run `scoutctl resume`"
