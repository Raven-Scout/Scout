"""Stop-hook port — sums message.usage across a session transcript.

Port of ~/Scout/scripts/sum-session-tokens.sh. Reads a Stop-hook JSON payload
on stdin (session_id / transcript_path / cwd), sums the transcript's per-turn
token counts, prices each turn against its own model, and keeps the session's
row in .scout-logs/session-tokens.jsonl.

The Swift `SessionTokenEntry` decoder (apps/macos/Scout/Models/SessionTokenEntry.swift)
consumes this JSONL — schema MUST stay byte-stable on field names and types.

One row per session (#924). Stop fires after every turn, and the row holds the
session's running total, so each Stop replaces the session's row instead of
appending another: the file is rewritten whole, under a lock, by an atomic
write (``_replace_row``). The same rewrite keeps only the last row of every
other session, so a file full of rows from older engines heals on the next
Stop. A session that ran under two modes keeps a row for each: the schedule
reads the newest ``ts`` per ``scout_mode`` from this file
(``schedule_tick._read_last_fire_index``), and that must not move.

The transcript is read from where the last Stop left off. What was counted, and
up to which byte, is saved per session in
.scout-logs/session-tokens.offsets/<session_id>.offset.json; when that no
longer describes the file (truncated, rewritten, replaced, another file) the
whole transcript is read again. The saved file is a cache: losing it costs one
full read.

Which sessions are counted (#924): a scheduled run (SCOUT_MODE set), and any
session whose vault is named, by SCOUT_DATA_DIR or by a vault around the
payload's ``cwd``. That includes interactive sessions in a vault, as "manual".
A session that is neither, with ``paths.resolve_vault`` falling back to the
default vault, is not counted: the hook exits before it reads the transcript or
writes a row (``_counted``). The plugin's hooks run in every Claude Code
session on the machine, and until #924 such a session was written to ~/Scout as
"manual", so work unrelated to Scout filled that file. That was never meant:
these hooks were registered to "activate only inside scheduled scout runs"
(hooks.json, 2026-04), and no reader of the file wants those rows. The
reliance pass (``scout.changes.reliance``) still runs: it has its own rule and
consent for sessions outside the vault.

Phase 1 of the usage-and-connector-health design. Pricing is a static table
(see MODEL_PRICING_USD_PER_M_TOKENS); Phase 2 will replace dollar display with
quota utilization and the table becomes irrelevant. The estimate reproduces
claude's own total_cost_usd, which the hook can't read: claude writes it to the
transcript (the `cost-state` row) only when the process exits, after Stop.

Environment:
  SCOUT_MODE             — set by runner scripts. Without it, the mode named in
                           the run prompt when the session runs in a vault
                           (scout.hooks.run_context), else "manual" (note:
                           differs from connector_log which short-circuits when
                           unset).
  SESSION_TOKENS_TRACKER — override tracker path (used by tests / parity bats).

The vault is $SCOUT_DATA_DIR, else the one containing the payload's ``cwd``,
else ~/Scout (reached only by a run with SCOUT_MODE set: anything else is not
counted there). A run whose mode came from its prompt has no runner to record its
cost, so this hook also writes its spend to .scout-logs/usage-tracker.jsonl,
where the budget gate reads it (``record_run_cost``).

Hooks must NEVER raise — main() catches all exceptions and returns 0.
"""

from __future__ import annotations

import errno
import fcntl
import hashlib
import json
import os
import re
import stat
import sys
import time
from collections import Counter
from collections.abc import Callable, Iterator
from contextlib import contextmanager, suppress
from datetime import UTC, datetime
from operator import itemgetter
from pathlib import Path
from typing import IO, Any

from scout import error_log, log_retention, paths, safe_write
from scout import run_id as run_ids
from scout.config import resolve_timezone
from scout.events import Event, now_iso
from scout.hooks import run_context
from scout.ids import new_ulid


def _rates(input_: float, output: float, cache_read: float) -> dict[str, float]:
    # Cache writes: 1.25x input for the 5-minute TTL, 2x for the 1-hour TTL.
    return {
        "input": input_,
        "output": output,
        "cache_read": cache_read,
        "cache_create": input_ * 1.25,
        "cache_create_1h": input_ * 2,
    }


# PRICING: $ per 1M tokens, by model family. These price a model no row of
# MODEL_PRICING_USD_PER_M_TOKENS names: the dearest current rates in each
# family, so an unpriced model is over- rather than under-estimated. Phase 2
# makes this table irrelevant — quota utilization replaces dollar display.
PRICING_USD_PER_M_TOKENS: dict[str, dict[str, float]] = {
    "claude-opus": _rates(5.00, 25.00, 0.50),
    "claude-sonnet": _rates(3.00, 15.00, 0.30),
    "claude-haiku": _rates(1.00, 5.00, 0.10),
}

# Per-model rates, $ per 1M tokens, from Anthropic's first-party API price list
# (checked 2026-10-21). Cache reads are 0.1x input unless the list says
# otherwise. The longest matching prefix wins, so `claude-opus-5` doesn't price
# `claude-opus-5-5`. Pinned in tests against claude's own totalCostUSD for real
# Opus 5, Sonnet 5 and Haiku 4.5 runs (tests/fixtures/usage-pinning/).
MODEL_PRICING_USD_PER_M_TOKENS: dict[str, dict[str, float]] = {
    "claude-fable-5-1": _rates(10.00, 50.00, 0.25),
    "claude-mythos-5-1": _rates(10.00, 50.00, 0.25),
    "claude-fable-5": _rates(10.00, 50.00, 1.00),
    "claude-mythos-5": _rates(10.00, 50.00, 1.00),
    "claude-opus-5-5": _rates(4.00, 20.00, 0.20),
    "claude-opus-5": _rates(5.00, 25.00, 0.50),
    "claude-opus-4-8": _rates(5.00, 25.00, 0.50),
    "claude-opus-4-7": _rates(5.00, 25.00, 0.50),
    "claude-opus-4-6": _rates(5.00, 25.00, 0.50),
    "claude-opus-4-5": _rates(5.00, 25.00, 0.50),
    "claude-opus-4-1": _rates(15.00, 75.00, 1.50),
    "claude-opus-4-2": _rates(15.00, 75.00, 1.50),  # claude-opus-4-2025xxxx (Opus 4)
    "claude-sonnet-5-5": _rates(2.00, 10.00, 0.20),
    "claude-sonnet-5": _rates(2.00, 10.00, 0.20),
    "claude-sonnet-4": _rates(3.00, 15.00, 0.30),
    "claude-haiku-5-5": _rates(0.10, 0.50, 0.01),  # prompts up to 100K tokens
    "claude-haiku-4-5": _rates(1.00, 5.00, 0.10),
    "claude-3-5-haiku": _rates(0.80, 4.00, 0.08),
}

# Polling for transcript flush. Bash line 61: 6 attempts × 0.5s = 3s ceiling.
# On the happy path the first attempt finds usage and we never sleep.
# Module-level so tests can monkeypatch them down to zero.
_POLL_ATTEMPTS = 6
_POLL_INTERVAL_S = 0.5


def _model_family(model: str | None) -> str:
    """Map a Claude Code model string to its pricing family.

    Mirrors bash lines 99-102: prefix-match against {claude-opus, claude-sonnet,
    claude-haiku}; unknown / empty / None falls back to claude-opus
    (conservative — bash line 102 `else [$oi,$oo,$ocr,$occ]`).
    """
    if not model:
        return "claude-opus"
    for prefix in PRICING_USD_PER_M_TOKENS:
        if model.startswith(prefix):
            return prefix
    return "claude-opus"


def _model_rates(model: str | None) -> dict[str, float]:
    """The rates for one turn's model: the longest matching model prefix, else its family row."""
    if model:
        matches = [p for p in MODEL_PRICING_USD_PER_M_TOKENS if model.startswith(p)]
        if matches:
            return MODEL_PRICING_USD_PER_M_TOKENS[max(matches, key=len)]
    return PRICING_USD_PER_M_TOKENS[_model_family(model)]


def _is_known_model(model: str) -> bool:
    """Whether `model` matches a known family or a priced model (non-empty)."""
    if not model:
        return False
    return any(model.startswith(p) for p in (*PRICING_USD_PER_M_TOKENS, *MODEL_PRICING_USD_PER_M_TOKENS))


def _utc_ts() -> str:
    """UTC ISO-8601 with `Z` suffix at seconds precision (matches bash line 36)."""
    return datetime.now(UTC).isoformat(timespec="seconds").replace("+00:00", "Z")


def _local_ts(vault: Path | None = None) -> str:
    """Configured-zone timestamp like '2026-04-28 16:00 EDT' (#207).

    The emitted JSONL field stays named ``ts_et`` — it is a persisted schema
    key that downstream consumers grep for; only the zone became configurable.
    """
    return datetime.now(resolve_timezone(vault)).strftime("%Y-%m-%d %H:%M %Z")


def _tracker_path(vault: Path | None = None) -> Path:
    """Resolve the session-tokens.jsonl path.

    Precedence:
      1. SESSION_TOKENS_TRACKER env var (override; used by parity tests).
      2. <vault> / .scout-logs / session-tokens.jsonl (default; vault defaults to paths.data_dir()).
    """
    override = os.environ.get("SESSION_TOKENS_TRACKER")
    if override:
        return Path(override).expanduser()
    return (vault or paths.data_dir()) / ".scout-logs" / "session-tokens.jsonl"


def _zero_row(
    *,
    session_id: str,
    scout_mode: str,
    cwd: str,
    error: str,
) -> dict[str, Any]:
    """Build the error / no-data row (bash lines 41-48 and 67-74).

    Same shape as the success row, all numeric fields = 0, primary_model=null,
    error string set to `error`.
    """
    return {
        "ts": _utc_ts(),
        "ts_et": _local_ts(),
        "session_id": session_id,
        "scout_mode": scout_mode,
        "cwd": cwd,
        "primary_model": None,
        "input_tokens": 0,
        "output_tokens": 0,
        "cache_read_input_tokens": 0,
        "cache_creation_input_tokens": 0,
        "cost_usd": 0,
        "num_turns": 0,
        "duration_ms": 0,
        "error": error,
    }


_USAGE_KEYS = ("input_tokens", "output_tokens", "cache_read_input_tokens", "cache_creation_input_tokens")
_ONE_HOUR_KEY = "ephemeral_1h_input_tokens"
_ENTRY_LEN = 2 + len(_USAGE_KEYS) + 1


def _count(value: object) -> int | float:
    return value if isinstance(value, int | float) and not isinstance(value, bool) else 0


class _Usage:
    """What a transcript's usage rows come to: one entry per API message, in the order each first appeared.

    Claude Code writes a transcript row per content block (thinking, text,
    tool_use), and every row of one API message repeats that message's usage.
    Rows are therefore keyed by message.id — the last row of each message wins,
    in the position of its first — or summing them counts each message once per
    block (2-4x on real runs). A row without an id is its own turn.

    An entry is ``[id or None, model or None, input, output, cache_read,
    cache_creation, cache_creation_1h]``: all a row's price and totals need, and
    small enough to save between Stops (``_save_state``), so the next Stop can
    add the new rows to it and get what a full read would.
    """

    __slots__ = ("entries", "index")

    def __init__(self, entries: list[list[Any]] | None = None) -> None:
        self.entries: list[list[Any]] = entries if entries is not None else []
        self.index: dict[str, int] = {e[0]: n for n, e in enumerate(self.entries) if e[0] is not None}

    def add_line(self, raw: bytes) -> None:
        """Count one transcript line. Blank and malformed lines are skipped (jq `fromjson?`, bash line 62)."""
        if b'"usage"' not in raw:  # most of a transcript is tool output: don't parse a row that can't count
            return
        try:
            obj = json.loads(raw)
        except ValueError:
            return
        msg = obj.get("message") if isinstance(obj, dict) else None
        if not isinstance(msg, dict) or msg.get("usage") is None:
            return
        usage = msg["usage"] if isinstance(msg["usage"], dict) else {}
        split = usage.get("cache_creation")
        mid = msg.get("id")
        mid = mid if isinstance(mid, str) and mid else None
        model = msg.get("model")
        entry = [
            mid,
            model if isinstance(model, str) else None,
            *(_count(usage.get(key)) for key in _USAGE_KEYS),
            _count(split.get(_ONE_HOUR_KEY)) if isinstance(split, dict) else 0,
        ]
        at = self.index.get(mid) if mid is not None else None
        if at is not None:
            self.entries[at] = entry
            return
        if mid is not None:
            self.index[mid] = len(self.entries)
        self.entries.append(entry)

    def turns(self) -> list[dict[str, Any]]:
        """The entries as the transcript rows the summing helpers read: ``message.model`` and ``message.usage``."""
        return [
            {
                "message": {
                    "id": e[0],
                    "model": e[1],
                    "usage": {**dict(zip(_USAGE_KEYS, e[2:6], strict=True)), "cache_creation": {_ONE_HOUR_KEY: e[6]}},
                }
            }
            for e in self.entries
        ]


# What a Stop saves so the next one reads only the transcript's new bytes.
_STATE_VERSION = 1
_STATE_DIR_SUFFIX = ".offsets"  # session-tokens.jsonl -> session-tokens.offsets/
_STATE_SUFFIX = ".offset.json"  # never a name that means something elsewhere (safe_write's rule for .scout-logs)
_SESSION_ID_NAME = re.compile(r"[A-Za-z0-9][A-Za-z0-9_-]{0,127}")
# The most a saved offset may take: ~100 bytes a turn, so a session of some 300,000 API messages. A larger one is
# not saved, and a file this size found there is not read: the next Stop reads in full.
_STATE_MAX_BYTES = 32 * 1024 * 1024
_HEAD_CHECK_BYTES = 4096  # as scout.kb.usage.extract and scout.sessions.transcript check a resumed file
_TAIL_CHECK_BYTES = 256
# A session quiet this long loses its saved offset (its next Stop reads the transcript in full), so the
# folder holds the sessions of the last week and not every session there ever was.
_STATE_KEEP_S = 7 * 24 * 3600
_SWEEP_EVERY_S = 24 * 3600
_SWEEP_STAMP = ".swept"
# A temp file as safe_write names it for an atomic write of <name>: gone within milliseconds unless the write died.
_TEMP_NAME = re.compile(r"\.(.+)\.[0-9a-f]{12}\.tmp")
_TMP_KEEP_S = 3600


def _state_dir(tracker: Path) -> Path:
    return tracker.with_name(tracker.name.removesuffix(".jsonl") + _STATE_DIR_SUFFIX)


def _state_path(tracker: Path, session_id: str) -> Path | None:
    """Where the session's offset is saved, beside the tracker. None when its id can't safely name a file."""
    if not _SESSION_ID_NAME.fullmatch(session_id):
        return None
    return _state_dir(tracker) / f"{session_id}{_STATE_SUFFIX}"


def _marks(f: IO[bytes], offset: int) -> tuple[str, str]:
    """SHA-1 of the file's first bytes and of the bytes just before ``offset``: what was read is still there."""
    f.seek(0)
    head = f.read(min(_HEAD_CHECK_BYTES, offset))
    f.seek(max(0, offset - _TAIL_CHECK_BYTES))
    tail = f.read(min(_TAIL_CHECK_BYTES, offset))
    return hashlib.sha1(head).hexdigest(), hashlib.sha1(tail).hexdigest()


def _load_state(state_path: Path) -> dict[str, Any] | None:
    """The session's saved offset, or None: missing, damaged, or another version's.

    Which file it describes is in ``dev`` and ``ino``, not a path: a session that
    moves to another transcript has another file, and ``_read_usage`` reads it in full.

    Any run can write `.scout-logs`, so what is at the name may be a FIFO (a read
    of it would block the Stop until the hook's timeout), a link (to any file, or
    a device that never ends) or a folder. It is opened through the offsets
    folder's descriptor (``_state_folder``) with no link followed and without
    blocking, and only a regular file of at most ``_STATE_MAX_BYTES`` is read;
    anything else is no offset, which costs one full read.
    """
    try:
        with (
            _state_folder(state_path.parent) as dir_fd,
            safe_write.open_read(state_path.name, dir_fd=dir_fd) as f,
        ):
            size = os.fstat(f.fileno()).st_size
            if size > _STATE_MAX_BYTES:
                return None
            # Not the cap: read(n) allocates n bytes up front. A file that grew since is cut short, so doesn't parse.
            data = f.read(size + 1)
        if len(data) > _STATE_MAX_BYTES:
            return None
        doc = json.loads(data)
    except (OSError, ValueError, RecursionError):  # RecursionError: JSON nested deeper than the decoder goes
        return None
    if not isinstance(doc, dict) or doc.get("v") != _STATE_VERSION:
        return None
    if not all(type(doc.get(key)) is int for key in ("dev", "ino", "offset")) or doc["offset"] < 0:
        return None
    if not isinstance(doc.get("head"), str) or not isinstance(doc.get("tail"), str):
        return None
    turns = doc.get("turns")
    if not isinstance(turns, list) or not set(map(type, turns)) <= {list} or not set(map(len, turns)) <= {_ENTRY_LEN}:
        return None
    # Column by column, in C: a long session has thousands of entries and this runs on every Stop.
    for column in range(_ENTRY_LEN):
        allowed = {str, type(None)} if column < 2 else {int, float}  # bool is its own type, so it is refused
        if not set(map(type, map(itemgetter(column), turns))) <= allowed:
            return None
    return doc


def _save_state(state_path: Path, st: os.stat_result, f: IO[bytes], offset: int, usage: _Usage) -> None:
    """Best-effort: a Stop that can't save its offset is only slower next time."""
    head, tail = _marks(f, offset)
    doc = {
        "v": _STATE_VERSION,
        "dev": st.st_dev,
        "ino": st.st_ino,
        "offset": offset,
        "head": head,
        "tail": tail,
        "turns": usage.entries,
    }
    data = json.dumps(doc, separators=(",", ":")).encode("utf-8")
    if len(data) > _STATE_MAX_BYTES:
        return  # _load_state would not read it back
    with suppress(OSError):
        state_path.parent.parent.mkdir(parents=True, exist_ok=True)
        # Through a descriptor on the folder, opened with no link followed (_state_folder): a link put there at any
        # time after the Stop looked is refused, not written through.
        with _state_folder(state_path.parent, create=True) as dir_fd:
            # No fsync: after a power cut a missing or torn file reads as "no offset", which is a full read.
            safe_write.atomic_write_bytes_at(dir_fd, state_path.name, data, fsync=False)


@contextmanager
def _state_folder(state_dir: Path, *, create: bool = False) -> Iterator[int]:
    """A descriptor on the offsets folder, which no link is followed into; raises OSError when there is none.

    Any run can write `.scout-logs`, so it can plant a link where the offsets
    folder goes, at any moment. Everything written or removed in the folder goes
    through this descriptor, so a link is refused (UnsafeFileError) instead of
    followed, however late it arrives. The folder is made when missing and
    ``create``.
    """
    with safe_write.nofollow_dir(state_dir.parent, [state_dir.name], create=create, mode=0o777) as dir_fd:
        if dir_fd is None:
            raise FileNotFoundError(errno.ENOENT, "no offsets folder", str(state_dir))
        yield dir_fd


def _is_own_folder(path: Path) -> bool:
    """Whether ``path`` is a real folder, or not there yet.

    A Stop that finds a link (or anything else that is not a folder) where the
    offsets folder goes reads the transcript in full, and saves and sweeps
    nothing. This look is only the Stop's first: a link put there after it is
    refused by ``_state_folder``.
    """
    try:
        return stat.S_ISDIR(os.lstat(path).st_mode)
    except FileNotFoundError:
        return True
    except OSError:
        return False


def _remove_older(dir_fd: int, now: float, keep_for: Callable[[str], float | None]) -> None:
    """Unlink the regular files in the folder ``dir_fd`` older than ``keep_for(name)`` seconds; None leaves a name."""
    with suppress(OSError), os.scandir(dir_fd) as entries:
        for entry in entries:
            keep_s = keep_for(entry.name)
            if keep_s is None:
                continue
            with suppress(OSError):
                found = entry.stat(follow_symlinks=False)
                if stat.S_ISREG(found.st_mode) and now - found.st_mtime > keep_s:
                    os.unlink(entry.name, dir_fd=dir_fd)


def _sweep_due(dir_fd: int, now: float) -> bool:
    """Whether a day has passed since the last sweep; if so the stamp is renewed, first, so Stops landing together
    sweep once."""
    try:
        if now - os.stat(_SWEEP_STAMP, dir_fd=dir_fd, follow_symlinks=False).st_mtime < _SWEEP_EVERY_S:
            return False
    except FileNotFoundError:
        pass
    except OSError:
        return False
    try:
        safe_write.atomic_write_bytes_at(dir_fd, _SWEEP_STAMP, b"", fsync=False)
    except OSError:
        return False
    return True


def _sweep(tracker: Path) -> None:
    """Once a day, remove what this hook left and no longer needs.

    The saved offsets of sessions quiet for ``_STATE_KEEP_S``, and the temp
    files of writes that died before their rename: in the offsets folder, and
    beside the tracker only those named for the tracker itself. Nothing is
    followed into a link at the offsets folder (``_state_folder``); the
    tracker's own folder is opened as every write of the tracker opens it.
    """

    def in_state_dir(name: str) -> float | None:
        if name.endswith(_STATE_SUFFIX):
            return _STATE_KEEP_S
        return _TMP_KEEP_S if _TEMP_NAME.fullmatch(name) else None

    def beside_tracker(name: str) -> float | None:
        temp = _TEMP_NAME.fullmatch(name)
        return _TMP_KEEP_S if temp and temp.group(1) == tracker.name else None

    now = time.time()
    with suppress(OSError):
        with _state_folder(_state_dir(tracker)) as dir_fd:
            if not _sweep_due(dir_fd, now):
                return
            _remove_older(dir_fd, now, in_state_dir)
        with safe_write.nofollow_dir(tracker.parent, []) as here:
            if here is not None:
                _remove_older(here, now, beside_tracker)


def _read_usage(transcript_path: Path, state_path: Path | None) -> _Usage:
    """The transcript's usage: the saved entries plus the rows after the saved offset, else every row.

    Only whole lines move the offset. Bytes after the last newline (a row Claude
    Code is still writing, or a file that doesn't end in one) are counted for
    this Stop and read again by the next.

    The transcript is a path Claude Code gave, so a link to it is followed; a
    FIFO or a device found there after ``run`` looked is refused, not read
    (``safe_write.open_read``).
    """
    saved = _load_state(state_path) if state_path is not None else None
    try:
        with safe_write.open_read(transcript_path, follow_symlinks=True) as f:
            st = os.fstat(f.fileno())
            usage, start = _Usage(), 0
            if (
                saved is not None
                and (saved["dev"], saved["ino"]) == (st.st_dev, st.st_ino)
                and st.st_size >= saved["offset"]
                and _marks(f, saved["offset"]) == (saved["head"], saved["tail"])
            ):
                usage, start = _Usage(saved["turns"]), saved["offset"]
            f.seek(start)
            offset, rest = start, b""
            for raw in f:
                if not raw.endswith(b"\n"):
                    rest = raw
                    break
                offset += len(raw)
                usage.add_line(raw)
            if state_path is not None and (start == 0 or offset != start):
                _save_state(state_path, st, f, offset, usage)
    except OSError:
        # Treated upstream as no usage turns; here we just return empty.
        return _Usage()
    if rest:
        usage.add_line(rest)
    return usage


def _read_usage_turns(transcript_path: Path, state_path: Path | None = None) -> list[dict[str, Any]]:
    """One turn per API message that has message.usage (see ``_Usage``), reading on from ``state_path`` if given."""
    return _read_usage(transcript_path, state_path).turns()


def _poll_for_usage_turns(transcript_path: Path, state_path: Path | None = None) -> list[dict[str, Any]]:
    """Poll up to _POLL_ATTEMPTS × _POLL_INTERVAL_S for usage turns to appear.

    Bash lines 60-65: on very short sessions Claude Code can fire Stop before
    the final assistant turn lands on disk; a brief poll lets the write flush.
    Zero latency on the happy path (first attempt finds usage and returns).
    """
    for attempt in range(_POLL_ATTEMPTS):
        turns = _read_usage_turns(transcript_path, state_path)
        if turns:
            return turns
        if attempt < _POLL_ATTEMPTS - 1 and _POLL_INTERVAL_S > 0:
            time.sleep(_POLL_INTERVAL_S)
    return []


def _compute_cost_usd(turns: list[dict[str, Any]]) -> float:
    """Per-turn cost summation (bash lines 89-107).

    Each turn is priced against ITS OWN model's rates, not the primary's.
    Unknown models fall back to the Opus family row. Order of operations matches
    the bash: sum(per_turn_dollar_amounts) where each per_turn_dollar_amount is
    (i*price_in + o*price_out + cr*price_cr + cc*price_cc) / 1_000_000, with
    cache writes split by TTL.
    """
    total = 0.0
    rates_of: dict[str | None, dict[str, float]] = {}  # a session uses a handful of models over thousands of turns
    for t in turns:
        msg = t.get("message") or {}
        usage = msg.get("usage") or {}
        model = msg.get("model")
        rates = rates_of.get(model) or rates_of.setdefault(model, _model_rates(model))
        i = usage.get("input_tokens") or 0
        o = usage.get("output_tokens") or 0
        cr = usage.get("cache_read_input_tokens") or 0
        cc = usage.get("cache_creation_input_tokens") or 0
        # A 1-hour cache write costs more than a 5-minute one; Claude Code's usage
        # splits them under cache_creation. Without the split, all are 5-minute.
        split = usage.get("cache_creation")
        cc_1h = (split.get("ephemeral_1h_input_tokens") or 0) if isinstance(split, dict) else 0
        cc_1h = min(cc_1h, cc)
        total += (
            i * rates["input"]
            + o * rates["output"]
            + cr * rates["cache_read"]
            + (cc - cc_1h) * rates["cache_create"]
            + cc_1h * rates["cache_create_1h"]
        ) / 1_000_000
    return total


def _primary_model(turns: list[dict[str, Any]]) -> str:
    """Most-frequent model across usage turns (bash lines 86-87).

    Tie-break: Counter.most_common is stable in iteration order. The bash uses
    jq `group_by | max_by(length)`, which picks the first by sort order — so on
    ties the two implementations may diverge. The fixture deliberately uses
    2 Opus + 1 Sonnet so primary is unambiguous.
    """
    models = [(t.get("message") or {}).get("model") or "" for t in turns]
    counts = Counter(m for m in models if m)
    if not counts:
        return ""
    return counts.most_common(1)[0][0]


def _first_unknown_model(turns: list[dict[str, Any]]) -> str:
    """First turn whose model is not in {opus, sonnet, haiku} (bash lines 112-116).

    jq selects all unknowns then takes `.[0]` — so iteration order = transcript
    order. Returns "" if all turns use known models.
    """
    known: set[str] = set()
    for t in turns:
        model = (t.get("message") or {}).get("model") or ""
        if model in known:
            continue
        if not _is_known_model(model):
            return model
        known.add(model)
    return ""


def _append_row(record: dict[str, Any], vault: Path | None = None) -> None:
    """Append one compact JSON line to the tracker. Best-effort — never raises.

    What every engine before #924 did on each Stop, and still the fallback when
    the row can't be replaced (``_write_row``): a session's extra rows are
    dropped by the next Stop that can. Like every append here it starts its own
    line (``_append_bytes``): a writer with no lock may be halfway through a row.
    """
    tracker = _tracker_path(vault)
    try:
        tracker.parent.mkdir(parents=True, exist_ok=True)
        with safe_write.nofollow_dir(tracker.parent, []) as dir_fd:
            if dir_fd is not None:
                _append_bytes(dir_fd, tracker.name, (_dumped(record) + "\n").encode("utf-8"))
    except OSError:
        pass


# How long a Stop waits for the tracker's lock before it appends instead. Each holder has it for one read and
# one write of the file (milliseconds), so this is only reached when a holder is stuck.
_LOCK_WAIT_S = 2.0
_LOCK_POLL_S = 0.01
# Rebuilds before giving up on a file that a writer with no lock (an older engine) keeps appending to.
_REWRITE_TRIES = 3
# How long a rewrite waits for a writer with no lock to finish a row it is halfway through when the file is read.
# Between two writes of one row there are microseconds; this is only reached when the row is never finished.
_LATE_WAIT_S = 0.25


def _lock_path(tracker: Path) -> Path:
    return tracker.with_name(tracker.name + ".lock")


@contextmanager
def _rows_lock(tracker: Path) -> Iterator[bool]:
    """Hold the tracker's flock for the block; False, holding nothing, when it isn't free within ``_LOCK_WAIT_S``.

    Raises OSError when the lock file can't be opened. Never waits without limit:
    a hook that hangs would hang every session's Stop.
    """
    with safe_write.open_lock(_lock_path(tracker)) as fh:
        deadline = time.monotonic() + _LOCK_WAIT_S
        held = False
        while not held:
            try:
                fcntl.flock(fh.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
                held = True
            except BlockingIOError:
                if time.monotonic() >= deadline:
                    break
                time.sleep(_LOCK_POLL_S)
        yield held  # closing the file releases the lock


def _row_key(row: object) -> tuple[str, str | None] | None:
    """What makes two rows the same session's: its id and mode. None for a row with no session id.

    The mode is part of the key because the schedule reads the newest ``ts`` per
    ``scout_mode`` from this file (``schedule_tick._read_last_fire_index``): each
    mode's last row has to stay. The cost: a session whose mode changes part-way
    (its cwd leaves the vault, say) keeps two rows, and each holds the session's
    running total at that row's last Stop, so a reader that adds rows up counts
    the earlier part twice. A reader that wants one figure per session takes the
    last row per ``session_id``.
    """
    if not isinstance(row, dict):
        return None
    session_id, mode = row.get("session_id"), row.get("scout_mode")
    if not isinstance(session_id, str) or not session_id:
        return None
    return session_id, mode if isinstance(mode, str) else None


def _dumped(record: dict[str, Any]) -> str:
    # Compact output to match `jq -nc` (bash line 41 etc.).
    return json.dumps(record, separators=(",", ":"))


def _settled(row: dict[str, Any], earlier: dict[str, Any] | None) -> dict[str, Any]:
    """``row``, the session's newer row, unless it has no turns and ``earlier`` has some.

    A Stop that found nothing to count (the transcript was missing, or had no
    usage yet) says nothing about what the session used before. Then ``earlier``
    stands, with the newer row's clock, so the newest ``ts`` per mode is what a
    plain append gave.
    """
    if earlier is None or row.get("num_turns") or not earlier.get("num_turns"):
        return row
    return {**earlier, **{key: row[key] for key in ("ts", "ts_et") if key in row}}


def _within(lines: dict[object, bytes], cap: int) -> dict[object, bytes]:
    """``lines`` cut to about ``cap`` bytes (#939): the rows written longest ago go first, a line that isn't a row
    with them. The last line (the row this Stop writes) and the last row of each mode (the schedule's last-fire
    index reads it, see :func:`_row_key`) always stay, so the file can end a few rows over ``cap``."""
    total = sum(len(line) + 1 for line in lines.values())
    if total <= cap:
        return lines
    keep = {key[1]: key for key in lines if isinstance(key, tuple)}
    kept = set(keep.values()) | {next(reversed(lines))}
    out = dict(lines)
    for key in lines:
        if total <= cap:
            break
        if key not in kept:
            total -= len(out.pop(key)) + 1
    return out


def _merged_rows(data: bytes, record: dict[str, Any], cap: int | None = None) -> tuple[bytes, dict[str, Any]]:
    """The tracker's new content, and ``record`` as it goes in: last at the end, one row per session and mode.

    Of several rows for one session and mode the last in the file wins, where it
    stands, and ``record`` wins over all of them; a row with no turns never
    wins over one that has some (``_settled``), whether it is ``record`` or was
    appended to the file by an older engine or a Stop that could not get the
    lock. A line that isn't a row, and a row with no session id, are kept as
    they are, until the content passes ``cap`` (:func:`_within`).
    """
    lines: dict[object, bytes] = {}
    rows: dict[object, dict[str, Any]] = {}
    for n, line in enumerate(data.split(b"\n")):
        if not line.strip():
            continue
        try:
            row = json.loads(line)
        except (ValueError, RecursionError):  # RecursionError: a line nested too deep, which is not a ValueError
            row = None
        key = _row_key(row)
        if key is None:
            lines[n] = line
            continue
        lines.pop(key, None)
        settled = _settled(row, rows.get(key))
        lines[key] = line if settled is row else _dumped(settled).encode("utf-8")
        rows[key] = settled
    own = _row_key(record)
    written = record
    if own is not None:
        lines.pop(own, None)
        written = _settled(record, rows.get(own))
    lines[own if own is not None else -1] = _dumped(written).encode("utf-8")
    if cap is not None:
        lines = _within(lines, cap)
    return b"\n".join(lines.values()) + b"\n", written


def _pread(fd: int, end: int, start: int = 0) -> bytes:
    """Bytes ``start`` to ``end`` of ``fd``, without moving its position."""
    chunks: list[bytes] = []
    at = start
    while at < end:
        chunk = os.pread(fd, end - at, at)
        if not chunk:
            break
        chunks.append(chunk)
        at += len(chunk)
    return b"".join(chunks)


def _line_start(fd: int) -> bytes:
    """A newline when the file ``fd`` ends partway through a line, so what is appended next starts its own line.

    A writer with no lock can be halfway through a row: then that row is split,
    which loses it, but what is appended is kept, where gluing it on would lose
    both.
    """
    size = os.fstat(fd).st_size
    return b"\n" if size and os.pread(fd, 1, size - 1) != b"\n" else b""


def _append_bytes(dir_fd: int, name: str, data: bytes) -> None:
    with safe_write.open_append_at(dir_fd, name) as f:
        data = _line_start(f.fileno()) + data
        while data:  # the bytes as they are: they need not be UTF-8
            data = data[os.write(f.fileno(), data) :]


def _carry_over(old_fd: int, start: int, dir_fd: int, name: str) -> None:
    """Append what a writer added to the file just replaced, from byte ``start`` on, to the file that replaced it.

    At once, and once: a writer that opens the file by name writes to the new
    file from now on, and waiting here would let its next row start there before
    these land. A last line with no newline goes over as it is, ended with one;
    its writer will finish it in the old file, so that row is lost.

    Never raises. The session's own row is in place by now, so a failure here
    must not send the Stop to the append fallback and write that row twice;
    these rows were lost before this existed. They may repeat a session; the
    next Stop tidies.
    """
    try:
        late = _pread(old_fd, os.fstat(old_fd).st_size, start)
        if late.strip():
            _append_bytes(dir_fd, name, late if late.endswith(b"\n") else late + b"\n")
    except Exception:  # noqa: BLE001 - best-effort, see above
        error_log.record("hook:session-tokens:carry-over")


def _replace_row(tracker: Path, record: dict[str, Any]) -> dict[str, Any]:
    """Rewrite the tracker with ``record`` in place of the session's last row; return the row written.

    Call with the tracker's lock held. The file is opened as an append is (no
    symlink, hard link or non-file: ``safe_write``), read whole, and replaced by
    a temp file renamed over it, so a reader sees the old file or the new one
    and a crash before the rename leaves the old one.

    A writer that takes no lock (an older engine, or this one when the lock was
    busy) can append while this runs. A file that ends partway through a row is
    a writer between the two writes of one row: it is read again until the row
    is finished, up to ``_LATE_WAIT_S``, so the row is finished here and not in
    a file about to be replaced. The size is checked again just before the
    rename (``before_rename``); rows added by then cause a rebuild, and if the
    file keeps growing the row is appended instead. Rows added to the old file
    after that check are read from it once it is replaced, and appended to the
    new one (``_carry_over``). What is left is a writer that opened the old file
    before the rename and writes its row, or the rest of one, in the
    microseconds between that check and the last read: that row is lost.
    Raises OSError when the file can't be opened or replaced; nothing after the
    rename raises.
    """
    dir_fd = os.open(tracker.parent, os.O_RDONLY | getattr(os, "O_DIRECTORY", 0) | getattr(os, "O_CLOEXEC", 0))
    try:
        with safe_write.open_append_at(dir_fd, tracker.name) as f:
            fd = f.fileno()
            wait_until = time.monotonic() + _LATE_WAIT_S
            tries = 0
            cap: int | None = None
            while tries < _REWRITE_TRIES:
                size = os.fstat(fd).st_size
                data = _pread(fd, size)
                if data[-1:] not in (b"", b"\n") and time.monotonic() < wait_until:
                    time.sleep(_LOCK_POLL_S)  # a row half written: let its writer finish it in this file
                    continue
                if cap is None and size > log_retention.MIN_BYTES:  # under the least cap there is, no config read
                    cap = log_retention.max_bytes(tracker.parent.parent)
                content, written = _merged_rows(data, record, cap)

                def unchanged(size: int = size) -> bool:
                    return os.fstat(fd).st_size == size

                # Checked last thing before the rename, after the new file is written and synced.
                if not unchanged() or safe_write.atomic_write_bytes(tracker, content, before_rename=unchanged) is False:
                    tries += 1
                    continue
                _carry_over(fd, size, dir_fd, tracker.name)
                return written
            f.write(_line_start(fd).decode() + _dumped(record) + "\n")
            return record
    finally:
        os.close(dir_fd)


def _write_row(record: dict[str, Any], vault: Path | None = None) -> dict[str, Any]:
    """Keep ``record`` as the session's one row in the tracker; return the row as written.

    Best-effort — never raises. When the row can't be replaced (the lock is
    held too long, the rewrite fails for any reason at all) it is appended, as
    before #924: whatever is in the file, a Stop must leave its row.
    """
    run_ids.stamp(record)  # the run's id, when this session is a run's (#941)
    tracker = _tracker_path(vault)
    try:
        tracker.parent.mkdir(parents=True, exist_ok=True)
        with _rows_lock(tracker) as held:
            if held:
                return _replace_row(tracker, record)
    except Exception:  # noqa: BLE001 - anything the file's content can raise: fall back to the append
        error_log.record("hook:session-tokens:rewrite", vault=vault)
    _append_row(record, vault)
    return record


# usage-tracker.jsonl rows this hook writes carry this source (write-session-cost.sh writes
# "session" and "runner").
USAGE_SOURCE = "session-tokens"


def record_run_cost(vault: Path, *, mode: str, session_id: str, cost_usd: float, model: str) -> float:
    """Add this session's spend to the vault's usage tracker; return the amount added.

    For runs with no runner around them (the mode came from the prompt): nothing else
    records what they cost, and the budget gate (scout.scripts.budget_check) sums
    ``budget_spent`` over this file. The Stop hook fires at the end of every turn with the
    session's running total, so each row carries only what is new since this session's
    earlier rows. Best-effort — never raises.

    The tracker is read and appended through ``scout.jsonl_log``: no link followed,
    no FIFO waited on, ``usage-tracker.1.jsonl`` read too, so a rotation between
    two Stops never makes the session's earlier rows look unwritten, and the file
    moved aside at the vault's log cap (``scout.log_retention``, #939). One that
    can't be read counts as no earlier rows.
    """
    from scout import jsonl_log

    tracker = vault / ".scout-logs" / log_retention.TRACKER
    already = 0.0
    try:
        for prior in jsonl_log.newest_first(tracker):
            if prior.get("source") == USAGE_SOURCE and prior.get("session_id") == session_id:
                spent = float(prior.get("budget_spent") or 0)
                already += spent if spent > 0 else 0.0  # NaN or a negative is no amount (budget_check._spent)
    except (OSError, OverflowError, TypeError, ValueError):
        pass
    delta = round(cost_usd - already, 6)
    if not delta > 0:  # NaN is not written either
        return 0.0
    row: dict[str, Any] = {
        "ts": _utc_ts(),
        "ts_local": _local_ts(),
        "type": mode,
        "budget_cap": 0,
        "budget_spent": delta,
        "exit_code": 0,
        "source": USAGE_SOURCE,
        "session_id": session_id,
    }
    if model:
        row["model"] = model
    try:
        log_retention.append_tracker(vault, row)
    except (OSError, ValueError):
        return 0.0
    return delta


def _make_event(record: dict[str, Any]) -> Event:
    return Event(
        id=new_ulid(),
        ts=now_iso(),
        kind="session.tokens.summed",
        source="hook:session-tokens",
        payload=record,
    )


def _record_reliance(payload: dict[str, Any], transcript_path: Path | None, ctx: run_context.RunContext) -> None:
    """Count which Scout surfaces an owner session used. A side effect: nothing it raises escapes the hook."""
    try:
        from scout.changes import reliance

        reliance.record_reliance(payload, transcript_path, ctx, os.environ, now=datetime.now(UTC))
    except Exception:  # a side effect: nothing it raises escapes the hook
        error_log.record("hook:session-tokens:reliance", vault=ctx.vault)


def _counted(payload: dict[str, Any]) -> bool:
    """Whether this session's tokens are counted: a scheduled run, or a session whose vault is named.

    SCOUT_MODE set (a runner) counts wherever it runs. Otherwise the vault must come from
    SCOUT_DATA_DIR or from a vault around the payload's ``cwd`` (as ``run_context.resolve`` finds it);
    a session for which ``paths.resolve_vault`` falls back to the default vault is outside every vault
    and is not counted (#924, module docstring). Only stats: no transcript read, no write.
    """
    if os.environ.get("SCOUT_MODE"):
        return True
    cwd = payload.get("cwd")
    # A payload with no cwd falls back to the hook process's own cwd here, as run_context.resolve does for
    # the vault it writes to, so a counted row lands in the vault this check found. run_context.may_be_a_run
    # does not fall back: with no cwd it infers no mode, and the row is "manual". Claude Code always sends cwd.
    try:
        choice = paths.resolve_vault(cwd=cwd if isinstance(cwd, str) else None)
    except RuntimeError:  # no home directory: nowhere to count it anyway
        return False
    return choice.source != "default"


def run(*, stdin: IO[str] | None = None) -> Event | None:
    """Read Stop-hook payload, sum transcript usage, keep the session's row, return Event.

    Returns:
        - Event in all success and recoverable-error paths (transcript_not_found,
          no_usage_turns, unknown_model, success).
        - None when the stdin payload itself is unparseable (malformed JSON), and
          for a session outside every vault that is not a run (``_counted``): no row.
    """
    src = stdin if stdin is not None else sys.stdin
    try:
        payload = json.load(src)
    except (json.JSONDecodeError, ValueError):
        return None  # malformed stdin — never raise from a hook

    if not isinstance(payload, dict):
        return None

    transcript_path_str = str(payload.get("transcript_path") or "")
    transcript_path = Path(transcript_path_str).expanduser() if transcript_path_str else None
    if transcript_path is not None and not transcript_path.is_file():
        transcript_path = None
    ctx = run_context.resolve(payload, transcript_path)
    try:
        if not _counted(payload):
            return None  # outside every vault and not a run: no row (#924)
        return _record_tokens(payload, transcript_path, ctx)
    finally:
        # After the token row is on disk, so a slow reliance pass can't cost the session its row.
        _record_reliance(payload, transcript_path, ctx)


def _record_tokens(payload: dict[str, Any], transcript_path: Path | None, ctx: run_context.RunContext) -> Event:
    """Sum the transcript's usage, keep the session's tracker row (and a prompt-named run's cost), return the Event."""
    session_id = str(payload.get("session_id") or "")
    cwd = str(payload.get("cwd") or "")
    scout_mode = ctx.mode or "manual"

    # Guard 1 + 2: missing / empty transcript path (bash line 40 `[ -z ... ]`), or no such
    # file. Don't poll — go straight to the error row.
    if transcript_path is None:
        record = _zero_row(
            session_id=session_id,
            scout_mode=scout_mode,
            cwd=cwd,
            error="transcript_not_found",
        )
        return _make_event(_write_row(record, ctx.vault))

    # File exists but may still be flushing; poll up to ~3s for usage turns.
    tracker = _tracker_path(ctx.vault)
    state_path = _state_path(tracker, session_id)
    if state_path is not None and not _is_own_folder(state_path.parent):
        state_path = None  # a link where the offsets folder goes: read in full, save nothing, sweep nothing
    turns = _poll_for_usage_turns(transcript_path, state_path)
    if state_path is not None:
        _sweep(tracker)
    if not turns:
        record = _zero_row(
            session_id=session_id,
            scout_mode=scout_mode,
            cwd=cwd,
            error="no_usage_turns",
        )
        return _make_event(_write_row(record, ctx.vault))

    # Vectorize the four token sums in a single pass.
    input_tokens = 0
    output_tokens = 0
    cache_read = 0
    cache_create = 0
    for t in turns:
        usage = (t.get("message") or {}).get("usage") or {}
        input_tokens += usage.get("input_tokens") or 0
        output_tokens += usage.get("output_tokens") or 0
        cache_read += usage.get("cache_read_input_tokens") or 0
        cache_create += usage.get("cache_creation_input_tokens") or 0

    primary = _primary_model(turns)
    cost_usd = _compute_cost_usd(turns)
    unknown = _first_unknown_model(turns)
    error = f"unknown_model:{unknown}" if unknown else None

    record = {
        "ts": _utc_ts(),
        "ts_et": _local_ts(ctx.vault),
        "session_id": session_id,
        "scout_mode": scout_mode,
        "cwd": cwd,
        "primary_model": primary,
        "input_tokens": input_tokens,
        "output_tokens": output_tokens,
        "cache_read_input_tokens": cache_read,
        "cache_creation_input_tokens": cache_create,
        "cost_usd": cost_usd,
        "num_turns": len(turns),
        "duration_ms": 0,  # reserved; bash always writes 0
        "error": error,
    }
    record = _write_row(record, ctx.vault)
    if ctx.mode and ctx.mode_source == run_context.SOURCE_PROMPT and session_id:
        record_run_cost(ctx.vault, mode=ctx.mode, session_id=session_id, cost_usd=cost_usd, model=primary)
    return _make_event(record)


def main() -> int:
    """CLI entry point: scoutctl hook session-tokens. Always returns 0."""
    try:
        run()
    except Exception:  # hooks must never break a session
        error_log.record("hook:session-tokens")
    return 0
