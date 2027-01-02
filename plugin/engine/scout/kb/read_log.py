"""The ``scoutctl kb`` audit log (#453, spec §7.4).

Every ``scoutctl kb`` call by a reader other than ``owner``, and every blocked
check (``check-outbound`` / ``check-query`` failures, any reader), appends one
JSON line to ``<vault>/.scout-logs/kb-reads.jsonl`` with exactly
:data:`LOG_FIELDS`.

The log holds no content: the arguments are a SHA-256 hash, and the paths a
call returned, was denied, or returned as private are counts, not paths, so not
even a private note's slug reaches the log. A row may carry one more key,
``event``, for something that isn't a read: ``privacy.check_unavailable``
marks an owner's commit the privacy check could not look at (the pre-commit
hook writes it, from Python or from the shell template). A call a scheduled run's broker ran
for it (:mod:`scout.sandbox.kb_broker`) also carries ``run``, the run's id. A failure to write
it never fails the read: it costs a warning on stderr.

At :data:`MAX_BYTES` the file moves to ``kb-reads.1.jsonl``, replacing the copy there, so a vault keeps between
one and two caps of it, months of rows at the rate runs write them (the doctor reads the last week). A hosted
vault's log isn't moved aside.
"""

from __future__ import annotations

import hashlib
import json
import os
import sys
from collections.abc import Mapping, Sequence
from datetime import UTC, datetime
from pathlib import Path

from scout import safe_write
from scout.kb import hosted

LOG_NAME = "kb-reads.jsonl"
MAX_BYTES = 8 * 1024 * 1024  # half of log_retention.WARN_BYTES, past which the doctor reports a log
ENV_RUN = "SCOUT_KB_BROKER_RUN"  # scout.sandbox.kb_broker.ENV_RUN: the run a broker's kb call is for


def brokered(env: Mapping[str, str] | None = None) -> bool:
    """Whether this ``scoutctl kb`` call is one a run's broker runs (:data:`ENV_RUN` set): its options may not name a
    file or a vault of the caller's choosing."""
    return bool((os.environ if env is None else env).get(ENV_RUN))


LOG_FIELDS = (
    "ts",
    "reader",
    "command",
    "surface",
    "args_hash",
    "paths_returned",
    "paths_denied",
    "private_paths",
    "blocked",
    "scout_mode",
)


def args_hash(args: Sequence[str]) -> str:
    """SHA-256 hex of the arguments joined with NUL."""
    return hashlib.sha256("\x00".join(args).encode("utf-8", errors="surrogatepass")).hexdigest()


def log_event(
    vault: Path,
    *,
    reader: str,
    command: str,
    surface: str | None,
    args: Sequence[str] | None,
    returned: int,
    denied: int,
    private_paths: int,
    blocked: bool,
    event: str | None = None,
    agent: str | None = None,
    person: str = "",
) -> None:
    """Append one audit line, unless this is an unblocked ``owner`` call with no ``event``.

    ``event`` marks a row that records something other than a read, such as
    ``privacy.check_unavailable`` (an owner's commit the privacy check could not
    look at); it is added to the row as ``event``. ``agent``, the agent a ``scoutctl query``
    call names, is added as ``agent``, and the short hash of whoever signed in to an accounts server
    (:func:`scout.mcp_accounts.person_tag`) as ``person``. ``args=None`` logs a null hash.
    """
    if reader == "owner" and not blocked and event is None:
        return
    row: dict[str, object] = {
        "ts": datetime.now(UTC).isoformat(timespec="seconds"),
        "reader": reader,
        "command": command,
        "surface": surface,
        "args_hash": args_hash(args) if args is not None else None,
        "paths_returned": int(returned),
        "paths_denied": int(denied),
        "private_paths": int(private_paths),
        "blocked": bool(blocked),
        "scout_mode": os.environ.get("SCOUT_MODE") or None,
    }
    if event is not None:
        row["event"] = event
    if agent is not None:
        row["agent"] = agent
    if person:
        row["person"] = person
    run = os.environ.get(ENV_RUN)
    if run:
        row["run"] = run[:64]
    path = vault / ".scout-logs" / LOG_NAME
    line = json.dumps(row, sort_keys=True) + "\n"
    try:
        if hosted.is_hosted(vault):
            with (
                hosted.folder(vault, (".scout-logs",)) as fd,
                safe_write.open_append_at(fd, LOG_NAME, mode=0o600) as log,
            ):
                log.write(line)
            return
        path.parent.mkdir(parents=True, exist_ok=True)
        if path.is_file() and path.stat().st_size >= MAX_BYTES:
            from scout import jsonl_log  # every kb read logs, and hardly any finds the log full

            jsonl_log.rotate_if_full(path, max_bytes=MAX_BYTES)
        # One write per line, O_APPEND: concurrent runs don't interleave a line.
        with safe_write.open_append(path, mode=0o600, binary=True) as fh:
            fh.write(line.encode("utf-8"))
    except OSError as e:
        print(f"warning: couldn't write the kb audit log {path}: {e.strerror or e}", file=sys.stderr)
