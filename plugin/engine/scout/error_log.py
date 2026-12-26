"""The engine error log, ``.scout-logs/engine-errors.jsonl``: an exception the engine caught and went on from (#941).

A hook, a gate or a reader that must never stop a session catches broadly and carries on. Before this, what it
caught was dropped; :func:`record` keeps it instead, one row::

    {"ts": "2026-12-12T08:00:01Z", "where": "hook:connector-log", "type": "KeyError",
     "traceback": ["scout/hooks/connector_log.py:189 in run", …], "run_id": "…", "pid": 4242, "engine": "0.18.34"}

``record`` never raises and never changes what the caller does: the caller's ``except`` stays as it was, with the
call added.

The row holds where the exception was raised, never what it said. Its text can carry what the engine was reading
(a YAML error quotes the note it could not parse; a gate's, the command it judged), and a scheduled run can read
``.scout-logs``: an error log that kept the text would hand a run what the privacy gates keep from it. So the row
has the type, an ``OSError``'s errno name (``errno``), the types it was raised from (``chain``) and the
traceback's frames as ``<file>:<line> in <function>``, without their source lines. Each frame's file is judged
as a whole path, spaces and all (:func:`_frame_file`): an engine file is named from the engine's folder, a vault
helper (``scout/scripts/<name>.py``) from the vault's, any other file in the vault is ``<vault file>`` (its path could
be a note's name) and anything else ``<path>``, so a row names no folder or note of the owner's. Text read back
for the doctor goes through :func:`scrub` (escape codes out, other paths ``<path>``, with
:mod:`scout.vault_maintenance`'s rules). The file is capped at :data:`MAX_BYTES` and rotated once
(:mod:`scout.jsonl_log`); ``scoutctl bootstrap doctor`` notes how many rows the last :data:`RECENT_DAYS` days hold
and the newest (:func:`summary`).

Nothing here is imported until a row is written, so a hook that imports this module pays nothing for it.
"""

from __future__ import annotations

import errno
import os
import re
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

FILENAME = "engine-errors.jsonl"
MAX_BYTES = 1024 * 1024
RECENT_DAYS = 7
MAX_FRAMES = 12
_WHERE_RE = re.compile(r"[A-Za-z0-9][A-Za-z0-9._:/-]{0,79}")
_PATH_TEXT = "<path>"


def errors_path(vault: Path) -> Path:
    return vault / ".scout-logs" / FILENAME


def _engine_root() -> str:
    """The folder that holds the ``scout`` package: cut from paths, so a frame reads ``scout/hooks/x.py``."""
    return str(Path(__file__).resolve().parent.parent)


def scrub(text: str, *, vault: Path | None = None) -> str:
    """``text`` with escape codes out, the engine's and vault's folders cut, and every other path hidden."""
    from scout import vault_maintenance as vm

    text = vm._ESCAPES.sub("", text)  # noqa: SLF001 - the one scrub, shared (#923)
    roots = [_engine_root(), os.path.dirname(_engine_root())]
    for root in sorted({r for r in roots if r and r != os.sep}, key=len, reverse=True):
        text = text.replace(root + os.sep, "")
    if vault is not None:
        text = vm._from_the_vaults_top(text, vault)  # noqa: SLF001
    whole = re.compile(r"(?:" + vm._OUTSIDE_PATH.pattern + r""")[^\s'"`]*""")  # noqa: SLF001
    return whole.sub(_PATH_TEXT, text)


_PSEUDO_FILE = re.compile(r"<string>|<frozen [A-Za-z0-9_.]{1,60}>")  # code with no file: kept as it is
_VAULT_FILE = "<vault file>"


def _under(path: str, roots: list[str]) -> str | None:
    for root in sorted({r for r in roots if r and r != os.sep}, key=len, reverse=True):
        if path.startswith(root + os.sep):
            return path[len(root) + 1 :]
    return None


def _frame_file(filename: str, vault: Path) -> str:
    """A frame's file, judged as a whole path (spaces and all) rather than found in text: an engine file is
    named from the engine's folder (``scout/hooks/pre_tool.py``), a vault helper from the vault's
    (``scout/scripts/run.py``), any other vault file is :data:`_VAULT_FILE` (its path can be a note's name), and
    everything else :data:`_PATH_TEXT`."""
    if _PSEUDO_FILE.fullmatch(filename):
        return filename
    if not os.path.isabs(filename):
        return _PATH_TEXT
    filename = os.path.normpath(filename)  # an engine path with ../ in it can point anywhere
    engine = _engine_root()
    inside = _under(filename, [engine, os.path.dirname(engine)])
    if inside is not None:
        return inside
    inside = _under(filename, [str(vault), os.path.realpath(vault)])
    if inside is not None:
        parts = inside.split(os.sep)
        # A helper sits in the vault's scripts folder: scout/scripts/ on layout v2, scripts/ before the move.
        in_scripts = parts[:-1] in (["scout", "scripts"], ["scripts"])
        helper = in_scripts and re.fullmatch(r"[A-Za-z0-9_.-]{1,60}\.py", parts[-1])
        return inside if helper else _VAULT_FILE
    return _PATH_TEXT


def _frames(exc: BaseException, vault: Path) -> list[str]:
    """The traceback's last :data:`MAX_FRAMES` frames, innermost last, as ``<file>:<line> in <function>``."""
    import traceback

    frames = traceback.extract_tb(exc.__traceback__)[-MAX_FRAMES:]
    return [_clip(f"{_frame_file(f.filename, vault)}:{f.lineno} in {scrub(f.name)}", 200) for f in frames]


def _chain(exc: BaseException) -> list[str]:
    """The types of the exceptions ``exc`` was raised from or during, nearest first."""
    out: list[str] = []
    seen = {id(exc)}
    at = exc.__cause__ or exc.__context__
    while at is not None and id(at) not in seen and len(out) < 5:
        seen.add(id(at))
        out.append(type(at).__name__)
        at = at.__cause__ or at.__context__
    return out


def _clip(text: str, limit: int) -> str:
    return text if len(text) <= limit else text[: limit - 1] + "…"


def _vault(vault: Path | None) -> Path | None:
    if vault is None:
        from scout import paths

        vault = paths.data_dir()
    # Only an existing vault: an error in a session outside one must not make ~/Scout appear.
    return vault if vault.is_dir() else None


def record(where: str, exc: BaseException | None = None, *, vault: Path | None = None) -> bool:
    """Write ``exc`` (default: the one being handled) to the error log, as caught at ``where``.

    ``where`` names the catch: ``hook:connector-log``, ``sessions.index:kb_usage``. Returns whether a row was
    written. Never raises, whatever goes wrong.
    """
    try:
        if exc is None:
            import sys

            exc = sys.exc_info()[1]
        if exc is None:
            return False
        target = _vault(vault)
        if target is None:
            return False
        from scout import __version__, jsonl_log
        from scout import run_id as run_ids

        row: dict[str, Any] = {
            "ts": datetime.now(UTC).isoformat(timespec="seconds").replace("+00:00", "Z"),
            "where": where if _WHERE_RE.fullmatch(where) else "unknown",
            "type": type(exc).__name__,
        }
        if isinstance(exc, OSError) and isinstance(exc.errno, int):
            row["errno"] = errno.errorcode.get(exc.errno, str(exc.errno))
        chain = _chain(exc)
        if chain:
            row["chain"] = chain
        row["traceback"] = _frames(exc, target)
        run_ids.stamp(row)
        row["pid"] = os.getpid()
        row["engine"] = __version__
        jsonl_log.append(errors_path(target), row, max_bytes=MAX_BYTES)
        return True
    except Exception:  # noqa: BLE001 - the error log must never become the error
        return False


@dataclass(frozen=True)
class Summary:
    recent: int
    newest: dict[str, str] | None


def _when(row: dict[str, Any]) -> datetime | None:
    try:
        return datetime.fromisoformat(str(row.get("ts", "")).replace("Z", "+00:00"))
    except ValueError:
        return None


def summary(vault: Path, *, now: datetime | None = None, days: int = RECENT_DAYS) -> Summary:
    """How many rows the last ``days`` days hold, and the newest one's time, catch and type (scrubbed and clipped
    again on the way out: a run can write ``.scout-logs``)."""
    from scout import jsonl_log

    since = (now or datetime.now(UTC)) - timedelta(days=days)
    recent = 0
    newest: dict[str, Any] | None = None
    newest_at: datetime | None = None
    for row in jsonl_log.read(errors_path(vault)):
        at = _when(row)
        if at is None or at.tzinfo is None or at < since:
            continue
        recent += 1
        if newest_at is None or at >= newest_at:
            newest, newest_at = row, at
    if newest is None:
        return Summary(recent, None)
    shown = {k: _clip(scrub(str(newest.get(k, "")), vault=vault), 80) for k in ("ts", "where", "type")}
    return Summary(recent, shown)


__all__ = ["FILENAME", "MAX_BYTES", "RECENT_DAYS", "Summary", "errors_path", "record", "scrub", "summary"]
