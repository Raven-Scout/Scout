"""How much of Scout's own JSONL logs a vault keeps, and the doctor's check on their size (#939).

``.scout-logs`` holds append-only JSONL logs that every run, hook and tick adds to. They are kept bounded by
size, never by date, so each keeps its name and a reader that opens it by name (the macOS app, a shell script,
a phase) still finds it:

- ``usage-tracker.jsonl`` is written through :mod:`scout.jsonl_log` at :func:`max_bytes`: at that size it moves
  to ``usage-tracker.1.jsonl``, replacing the copy there, so the vault keeps between one and two caps of it.
- ``session-tokens.jsonl`` holds one row per session and mode and is rewritten on each Stop
  (``scout/hooks/session_tokens.py``); past :func:`max_bytes` the rewrite drops the sessions that stopped longest
  ago, keeping the newest row of every mode (the schedule's last-fire index reads them).
- ``run-events.jsonl`` and ``engine-errors.jsonl`` rotate at their own fixed caps (#941), the connector-call logs
  by day with a daily cap.

The cap is ``logs.max_mb`` in ``scout-config.yaml`` (default :data:`DEFAULT_MB`, at most :data:`MAX_MB`, so both
files fit what a reader reads). Readers read every row of both files and check times themselves (see
:func:`scout.jsonl_log.since`). Size and not monthly shards:
a size cap bounds the disk and the cost of a whole-file read whatever the rate of writes, and it keeps every
file's name, where shards would rename every file each month for every reader. At the rates these logs grow, the
default keeps months of rows, more than any reader asks of them (the budget check, a week; the usage summary,
this week; the token ceiling's formula, its own window).
"""

from __future__ import annotations

import os
import stat
from collections.abc import Iterator
from datetime import UTC, datetime, timedelta
from pathlib import Path

from scout import paths
from scout.typed_config import BY_KEY, int_default

MiB = 1024 * 1024
# logs.max_mb's default and range are scout.typed_config.SCHEMA's (#943); read here by line, no link followed.
_SETTING = BY_KEY["logs.max_mb"]
DEFAULT_MB = int_default("logs.max_mb")
# At most 7: the tracker and its copy (about twice the cap) then stay within what a reader reads
# (jsonl_log.MAX_READ_BYTES, 16 MiB), so a reader that reads "every row" does.
MIN_MB, MAX_MB = int(_SETTING.low or 0), int(_SETTING.high or 0)
MIN_BYTES = MIN_MB * MiB

TRACKER = "usage-tracker.jsonl"
SESSION_TOKENS = "session-tokens.jsonl"

# The doctor flags a JSONL log under .scout-logs or .scout-state past this, or past twice the cap when that is
# more. A log with a cap of its own larger than that is judged against its own.
WARN_BYTES = 16 * MiB
_OWN_CAPS = {"connector-calls-": 64 * MiB}  # connector_calls.MAX_DAY_BYTES: a day's file


def setting(vault: Path | None = None) -> tuple[int, str | None]:
    """``logs.max_mb`` from the vault's config, in MiB, and what is wrong with it, if anything.

    No value gives :data:`DEFAULT_MB`; a value that isn't a whole number from :data:`MIN_MB` to :data:`MAX_MB`
    gives it too, with a line saying so. Read with no link followed and no FIFO waited on; an unreadable config
    gives the default. Never raises."""
    from scout import safe_write
    from scout.scripts._config_scan import scan_overrides

    try:
        with safe_write.open_read(paths.config_path(vault), encoding="utf-8", errors="replace") as f:
            text = f.read(MiB)
    except OSError:
        return DEFAULT_MB, None
    raw = scan_overrides(text, nested_keys={("logs", "max_mb"): "max_mb"}).get("max_mb")
    if raw is None:
        return DEFAULT_MB, None
    try:
        mb = int(raw)
    except ValueError:
        mb = 0
    if MIN_MB <= mb <= MAX_MB:
        return mb, None
    return DEFAULT_MB, (
        f"scout-config.yaml: logs.max_mb: {raw!r} is not a whole number from {MIN_MB} to {MAX_MB}, "
        f"so the default, {DEFAULT_MB}, is used"
    )


def max_bytes(vault: Path | None = None) -> int:
    """The size a capped log may reach: :func:`setting`, in bytes."""
    return setting(vault)[0] * MiB


def _jsonl_files(folder: Path) -> Iterator[tuple[Path, int]]:
    """Each plain ``*.jsonl`` file under ``folder`` and its size; links are neither followed nor counted."""
    for root, dirs, files in os.walk(folder, followlinks=False):
        dirs.sort()
        for name in sorted(files):
            if not name.endswith(".jsonl"):
                continue
            p = Path(root) / name
            try:
                st = p.lstat()
            except OSError:
                continue
            if stat.S_ISREG(st.st_mode):
                yield p, st.st_size


def _needed_span(vault: Path) -> timedelta:
    """How far back the tracker's readers look: the budget check's window and its usage-limit lookback, and the
    token ceiling's formula."""
    from scout.agent_runtimes.limits import FORMULA_WINDOW
    from scout.scripts.budget_check import LIMIT_LOOKBACK, load_config

    return max(LIMIT_LOOKBACK, FORMULA_WINDOW, timedelta(hours=load_config(paths.config_path(vault)).window_hours))


def _tracker_span_warning(vault: Path, mb: int, now: datetime) -> str | None:
    """A warning when the tracker has been moved aside (or holds more than a reader reads) and the rows its
    readers see start later than :func:`_needed_span` ago: the cap is too small for this vault's rate of rows."""
    from scout import jsonl_log

    tracker = paths.logs_dir(vault) / TRACKER
    try:
        live = tracker.lstat().st_size
    except OSError:
        live = 0
    if not jsonl_log.rotated(tracker).exists() and live <= jsonl_log.MAX_READ_BYTES:
        return None  # nothing moved aside or cut: a short history is a young vault
    # Newest first, so the oldest dated row the readers see is the smallest; min, as rows may be out of order.
    oldest = min(
        (ts for row in jsonl_log.since(tracker, None) if (ts := jsonl_log.parse_ts(row.get("ts"))) is not None),
        default=None,
    )
    need = _needed_span(vault)
    if oldest is None or now - oldest >= need:
        return None
    fix = f"raise logs.max_mb (now {mb}, at most {MAX_MB})" if mb < MAX_MB else "report it"
    return (
        f".scout-logs/{TRACKER} and its older copy keep less than {need.days} days of rows, and the budget check "
        f"and the token ceiling read back that far: {fix}"
    )


def doctor_report(vault: Path, *, now: datetime | None = None) -> tuple[list[str], list[str]]:
    """The doctor's warnings and notes about Scout's JSONL logs (#939). Read-only.

    - Warnings: a log nothing caps past its threshold, and a tracker whose kept rows don't reach back as far as
      its readers look (:func:`_tracker_span_warning`).
    - Notes: a capped log past its threshold, which its next write deals with (the tracker moves aside, the
      session-tokens file is cut back), the older copy a capped log moved aside, which the next move replaces,
      and a ``logs.max_mb`` that was ignored.

    The size in a line is a band (16 MB, 32 MB, 64 MB…), so the line only changes when the file doubles."""
    from scout import jsonl_log
    from scout.vault_maintenance import band, human_size

    mb, problem = setting(vault)
    cap = mb * MiB
    warnings: list[str] = []
    notes: list[str] = [problem] if problem else []
    for folder in (paths.logs_dir(vault), paths.state_dir(vault)):
        for path, size in _jsonl_files(folder):
            limit = max(WARN_BYTES, 2 * cap, *(c for p, c in _OWN_CAPS.items() if path.name.startswith(p)))
            if (past := band(size, limit)) is None:
                continue
            head = f"{path.relative_to(vault).as_posix()} is past {human_size(past)}, the log size threshold: "
            if path.name.endswith(".1.jsonl"):
                notes.append(
                    head + f"the older copy of {path.name.removesuffix('.1.jsonl')}.jsonl, moved aside at its cap; "
                    f"the next move replaces it, and until then its readers read the newest "
                    f"{human_size(jsonl_log.MAX_READ_BYTES)} of the two files"
                )
            elif path.name == TRACKER:
                notes.append(head + f"it moves aside to {path.stem}.1.jsonl at its next row, and a new one starts")
            elif path.name == SESSION_TOKENS:
                notes.append(head + f"the next session's Stop cuts it back to logs.max_mb ({human_size(cap)})")
            else:
                warnings.append(head + "nothing caps this log yet: report it, with `ls -l` of the folder")
    if (span := _tracker_span_warning(vault, mb, now or datetime.now(UTC))) is not None:
        warnings.append(span)
    return warnings, notes


def append_tracker(vault: Path | None, row: dict[str, object]) -> None:
    """Append ``row`` to the vault's ``usage-tracker.jsonl``, moving the file aside at :func:`max_bytes`.
    Raises OSError (or ValueError for a row JSON can't hold), as :func:`scout.jsonl_log.append` does."""
    from scout import jsonl_log

    jsonl_log.append(paths.logs_dir(vault) / TRACKER, row, max_bytes=max_bytes(vault))


__all__ = [
    "DEFAULT_MB",
    "MAX_MB",
    "MIN_BYTES",
    "MIN_MB",
    "SESSION_TOKENS",
    "TRACKER",
    "WARN_BYTES",
    "MiB",
    "append_tracker",
    "doctor_report",
    "max_bytes",
    "setting",
]
