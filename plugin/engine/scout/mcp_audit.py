"""Who called what, and when, on a ``scoutctl mcp serve --accounts`` server: one log per account.

``<folder>/<account>.jsonl`` holds one JSON line per tool call, and per connection a client opens (``initialize``).
The folder is the server's own, ``audit`` beside the accounts file unless ``--audit-dir`` (``SCOUT_MCP_AUDIT_DIR``)
says otherwise. It is never in an account's vault: a vault is a clone of what its owner pushes, so a log kept there
could be replaced by the person it is about, and goes when the clone is made again. The log each vault does keep
(``.scout-logs/kb-reads.jsonl``) is about the notes: how many a call returned, and how many of them private. This one
is about the calls, those that never reached a note included: refused, over a limit, or given up on.

A row holds, and only holds, :data:`FIELDS`. Never an argument, not even its hash: no word searched for, no note's
name, path or text, no error message (only its fixed ``kind``), no token, and a signed-in person only as the tag the
other logs use. A tool or method the server doesn't have is ``?``, as its name is the client's own text.

What can be repeated without limit is written once a minute with ``times``: requests over the rate limit, and requests
with a token that has expired or been revoked. The log is capped by size (:data:`MAX_BYTES`, plus one older copy,
:mod:`scout.jsonl_log`), so one account's calls can't fill the disk the others share.
"""

from __future__ import annotations

import tempfile
import threading
import time
from collections.abc import Callable, Mapping
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from scout import jsonl_log

AUDIT_ENV = "SCOUT_MCP_AUDIT_DIR"
FOLDER = "audit"  # beside the accounts file, by default
# A log this large moves to <account>.1.jsonl: about 80,000 calls in each. What jsonl_log's readers read of a file.
MAX_BYTES = jsonl_log.MAX_READ_BYTES
# A repeated refusal gets one row in this long.
REPEAT_S = 60.0
FIELDS = ("ts", "account", "agent", "person", "call", "outcome", "error", "results", "ms", "times")


class AuditError(ValueError):
    """An audit folder that can't be used."""


def audit_dir(given: Path | None, env: Mapping[str, str], accounts_file: Path) -> Path:
    """``--audit-dir``, else ``SCOUT_MCP_AUDIT_DIR``, else ``audit`` beside the accounts file."""
    if given is not None:
        return given
    value = env.get(AUDIT_ENV, "").strip()
    return Path(value) if value else accounts_file.absolute().parent / FOLDER


@dataclass
class _Repeat:
    due: float  # when the next row may be written
    times: int  # refusals since the last one
    row: dict[str, Any]


class CallAudit:
    """The logs in ``folder``. :meth:`open` checks it can be written; after that a row that can't be written never
    fails the call it is about, and the server's log says so once until rows are written again."""

    def __init__(
        self,
        folder: Path,
        *,
        clock: Callable[[], float] = time.time,
        ticks: Callable[[], float] = time.monotonic,
        max_bytes: int = MAX_BYTES,
    ) -> None:
        self.folder = folder
        self.clock = clock
        self.ticks = ticks
        self.max_bytes = max_bytes
        self.log: Callable[[str], None] | None = None  # the server's own (make_server sets it)
        self._lock = threading.Lock()
        self._repeats: dict[tuple[str, str, str, str], _Repeat] = {}
        self._failing = False

    def open(self) -> CallAudit:
        """Make the folder, and check that this user can write it and nobody else can. ``AuditError`` when not."""
        try:
            self.folder.mkdir(mode=0o700, parents=True, exist_ok=True)
            with tempfile.TemporaryFile(dir=self.folder):
                pass
            mode = self.folder.stat().st_mode
        except OSError as e:
            raise AuditError(f"the audit log can't be written in {self.folder}: {e.strerror or e}") from e
        if mode & 0o022:
            raise AuditError(f"the audit folder {self.folder} is writable by its group or everyone (chmod go-w)")
        return self

    def path(self, account: str) -> Path:
        return self.folder / f"{account}.jsonl"  # an account id is letters, digits and hyphens: a plain file name

    def call(
        self,
        account: str,
        agent: str,
        person: str,
        call: str,
        outcome: str,
        *,
        ms: int,
        error: str | None = None,
        results: int | None = None,
    ) -> None:
        """One call that was answered (or failed)."""
        row = self._row(account, agent, person, call, outcome, error)
        if results is not None:
            row["results"] = results
        self._write([*self._due(account), {**row, "ms": ms}])

    def refused(self, account: str, agent: str, person: str, call: str, why: str) -> None:
        """A request turned away for ``why``: the first at once, then one row a minute saying how many ``times``."""
        key = (account, agent, person, why)
        with self._lock:
            now = self.ticks()
            seen = self._repeats.get(key)
            row = self._row(account, agent, person, call, "refused", why)
            if seen is not None and now < seen.due:
                seen.times, seen.row = seen.times + 1, row
                return
            missed = seen.times if seen is not None else 0
            self._repeats[key] = _Repeat(now + REPEAT_S, 0, row)
        self._write([{**row, "times": missed + 1}])

    def close(self) -> None:
        """Write what :meth:`refused` still holds back."""
        with self._lock:
            held = [r for r in self._repeats.values() if r.times]
            rows = [{**r.row, "times": r.times} for r in held]
            for r in held:
                r.times = 0
        self._write(rows)

    def _row(self, account: str, agent: str, person: str, call: str, outcome: str, error: str | None) -> dict[str, Any]:
        ts = datetime.fromtimestamp(self.clock(), UTC).isoformat(timespec="seconds")
        row: dict[str, Any] = {"ts": ts, "account": account, "agent": agent}
        if person:
            row["person"] = person
        row.update(call=call, outcome=outcome)
        if error is not None:
            row["error"] = error
        return row

    def _due(self, account: str) -> list[dict[str, Any]]:
        """``account``'s held-back refusals whose minute is over, so its next call writes them."""
        with self._lock:
            now = self.ticks()
            held = [r for k, r in self._repeats.items() if k[0] == account and r.times and now >= r.due]
            rows = [{**r.row, "times": r.times} for r in held]
            for r in held:
                r.times = 0
        return rows

    def _write(self, rows: list[dict[str, Any]]) -> None:
        for row in rows:
            try:
                jsonl_log.append(self.path(row["account"]), row, max_bytes=self.max_bytes)
            except (OSError, ValueError) as e:
                if not self._failing and self.log is not None:
                    why = e.strerror if isinstance(e, OSError) and e.strerror else type(e).__name__
                    self.log(f"the audit log can't be written ({why}): calls go on without it until it can")
                self._failing = True
            else:
                if self._failing and self.log is not None:
                    self.log("the audit log is written again")
                self._failing = False


__all__ = ["AUDIT_ENV", "FIELDS", "FOLDER", "MAX_BYTES", "AuditError", "CallAudit", "audit_dir"]
