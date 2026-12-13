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

The cap is ``logs.max_mb`` in ``scout-config.yaml`` (default :data:`DEFAULT_MB`). Size and not monthly shards:
a size cap bounds the disk and the cost of a whole-file read whatever the rate of writes, and it keeps every
file's name, where shards would rename every file each month for every reader. At the rates these logs grow, the
default keeps months of rows, more than any reader asks of them (the budget check, a week; the usage summary,
this week; the token ceiling's formula, its own window).
"""

from __future__ import annotations

import os
import stat
from collections.abc import Iterator
from pathlib import Path

from scout import paths

DEFAULT_MB = 4
MIN_MB, MAX_MB = 1, 1024
MIN_BYTES = MIN_MB * 1024 * 1024

TRACKER = "usage-tracker.jsonl"
SESSION_TOKENS = "session-tokens.jsonl"

# The doctor warns about a JSONL log under .scout-logs or .scout-state past this, or past twice the cap when that is
# more. A log with a cap of its own larger than that is judged against its own.
WARN_BYTES = 16 * 1024 * 1024
_OWN_CAPS = {"connector-calls-": 64 * 1024 * 1024}  # connector_calls.MAX_DAY_BYTES: a day's file


def max_bytes(vault: Path | None = None) -> int:
    """The size a capped log may reach: ``logs.max_mb`` in the vault's config, in MiB, else :data:`DEFAULT_MB`.

    A value that isn't a whole number from :data:`MIN_MB` to :data:`MAX_MB` is ignored. Read with no link
    followed and no FIFO waited on; an unreadable config gives the default. Never raises."""
    from scout import safe_write
    from scout.scripts._config_scan import scan_overrides

    try:
        with safe_write.open_read(paths.config_path(vault), encoding="utf-8", errors="replace") as f:
            text = f.read(1024 * 1024)
        raw = scan_overrides(text, nested_keys={("logs", "max_mb"): "max_mb"}).get("max_mb")
        mb = int(raw) if raw is not None else DEFAULT_MB
    except (OSError, ValueError):
        mb = DEFAULT_MB
    return (mb if MIN_MB <= mb <= MAX_MB else DEFAULT_MB) * 1024 * 1024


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


def doctor_warnings(vault: Path) -> list[str]:
    """One warning per JSONL log under ``.scout-logs`` or ``.scout-state`` past its threshold. Read-only.

    The size in the text is a band (16 MB, 32 MB, 64 MB…), so the line only changes when the file doubles."""
    from scout.vault_maintenance import band, human_size

    cap = max_bytes(vault)
    out: list[str] = []
    for folder in (paths.logs_dir(vault), paths.state_dir(vault)):
        for path, size in _jsonl_files(folder):
            limit = max(WARN_BYTES, 2 * cap, *(c for p, c in _OWN_CAPS.items() if path.name.startswith(p)))
            if (past := band(size, limit)) is None:
                continue
            rel = path.relative_to(vault).as_posix()
            if path.name.endswith(".1.jsonl"):
                why = (
                    "it is the older copy a capped log moved aside, and it goes at the next move; until then nothing "
                    "reads more of it than recent rows, and deleting it loses only old rows"
                )
            elif path.name == TRACKER:
                why = f"it moves aside to {path.stem}.1.jsonl at its next row, and a new one starts"
            elif path.name == SESSION_TOKENS:
                why = f"the next session's Stop cuts it back to logs.max_mb (now {human_size(cap)})"
            else:
                why = "nothing caps this log yet: report it, with `ls -l` of the folder"
            out.append(f"{rel} is past {human_size(past)}, the log size threshold: {why}")
    return out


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
    "append_tracker",
    "doctor_warnings",
    "max_bytes",
]
