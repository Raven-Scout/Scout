"""Stop hook: reconstruct per-tool-call records from the Claude Code session JSONL.

Replaces the per-PostToolUse Python spawn in ``connector_log`` (#72). The
old hook fired on every tool call, paying ~200-500 ms of Python cold-start
each time. For a 100-tool-call Scout session that was 20-50 seconds of
pure interpreter startup — the dominant CPU sink during a run.

This module fires once at session end (Stop hook), walks the session's
transcript JSONL, pairs ``tool_use`` events with their ``tool_result``
counterparts, and writes the same ``connector-calls-YYYY-MM-DD.jsonl``
rows the PostToolUse hook produced. Output is wire-compatible — the
``connector_health_report`` consumer doesn't notice the change.

Hook contract (Claude Code Stop hook stdin JSON):
  - ``transcript_path``: absolute path to the session JSONL (preferred)
  - ``session_id``: fallback used to derive the path under
    ``~/.claude/projects/<encoded-cwd>/<session_id>.jsonl``

Short-circuits for interactive sessions, which don't need tool-call
accounting: ``SCOUT_MODE`` unset, and no run mode named in the prompt of a
session inside a vault (``run_context``). Writes to $SCOUT_DATA_DIR, else
the vault containing the payload's ``cwd``, else ~/Scout. Never raises —
hooks must never block a session.

Two things the first version missed, both measured in a live vault on
2026-11-22:

- **Subagent calls.** A subagent's tool calls are not in the session's own
  transcript; Claude Code writes them to ``<transcript-stem>/subagents/*.jsonl``.
  Those files are replayed too, so a connector a run reaches only through a
  subagent (``gh``, WebFetch, an MCP server) is no longer reported as not called.
- **Repeat Stops.** Stop can fire more than once in a session (a background
  subagent finishing wakes the session, which then stops again), and every
  firing replayed the whole transcript: one session's 201 calls were logged
  again as 211. Each row now carries the call's ``tool_use`` id as ``id``, and a
  call whose id is already in the ledger for this session is skipped. The
  PostToolUse hook writes the same ``id``, so a vault that still wires it is no
  longer counted twice either. The same check covers a transcript that repeats
  a ``tool_use`` block (one measured transcript held 101 blocks for 56 calls).

It also records how many claude.ai connectors the run was offered
(``scout.claude_ai_offer``), which the runner copies into the run's ledger row: a
run that signs in with a long-lived token is offered none, and health and the
connector report must not read that as outages.
"""

from __future__ import annotations

import json
import os
import sys
from collections.abc import Iterable, Iterator
from dataclasses import dataclass
from datetime import UTC, date, datetime, timedelta
from pathlib import Path
from typing import IO, Any

from scout import claude_ai_offer, connector_calls, error_log
from scout import run_id as run_ids
from scout.config import today as config_today
from scout.events import Event, now_iso
from scout.hooks import run_context
from scout.hooks.connector_log import _custom_bash_connectors, classify
from scout.ids import new_ulid


@dataclass(frozen=True)
class ToolCallRecord:
    """One tool call reconstructed from a JSONL pair (tool_use + tool_result)."""

    tool_name: str
    tool_input: dict[str, Any]
    tool_response: dict[str, Any]
    tool_use_id: str = ""


# ----- transcript discovery ------------------------------------------------


def _resolve_transcript_path(payload: dict[str, Any]) -> Path | None:
    """Pick the transcript path from the Stop-hook payload.

    Order:
      1. ``transcript_path`` if present and exists
      2. ``session_id`` resolved against ``~/.claude/projects/<encoded-cwd>/``
         using ``cwd`` from the payload (Claude Code encodes the cwd's path
         segments with leading-dash + each ``/`` becoming ``-``)
    """
    raw_path = payload.get("transcript_path")
    if isinstance(raw_path, str) and raw_path:
        candidate = Path(raw_path).expanduser()
        if candidate.is_file():
            return candidate

    session_id = payload.get("session_id")
    if not isinstance(session_id, str) or not session_id:
        return None

    cwd = payload.get("cwd")
    if isinstance(cwd, str) and cwd:
        encoded = cwd.replace("/", "-")
        candidate = Path.home() / ".claude" / "projects" / encoded / f"{session_id}.jsonl"
        if candidate.is_file():
            return candidate

    # Last resort — scan every project dir for the session ID. Slow but only
    # used as a fallback when cwd is missing.
    projects = Path.home() / ".claude" / "projects"
    if projects.is_dir():
        for projdir in projects.iterdir():
            candidate = projdir / f"{session_id}.jsonl"
            if candidate.is_file():
                return candidate
    return None


def subagent_transcripts(transcript_path: Path) -> list[Path]:
    """The session's subagent transcripts: ``<transcript-stem>/subagents/*.jsonl``.

    Sorted by name so a replay is deterministic. Empty when the session started
    no subagent, or the directory can't be listed.
    """
    try:
        return sorted((transcript_path.with_suffix("") / "subagents").glob("*.jsonl"))
    except OSError:
        return []


# ----- JSONL parsing -------------------------------------------------------


def _iter_rows(jsonl_path: Path) -> Iterator[dict[str, Any]]:
    """Yield decoded JSON rows from the transcript. Malformed lines are skipped."""
    try:
        with jsonl_path.open("r", encoding="utf-8", errors="replace") as f:
            for raw in f:
                line = raw.strip()
                if not line:
                    continue
                try:
                    row = json.loads(line)
                except json.JSONDecodeError:
                    continue
                if isinstance(row, dict):
                    yield row
    except OSError:
        return


def _tool_response_from_result(result: dict[str, Any]) -> dict[str, Any]:
    """Convert a JSONL ``tool_result`` block to the PostToolUse-shaped dict.

    The PostToolUse hook saw ``tool_response`` with fields like ``isError``,
    ``returncode``, ``error``, ``content`` (sometimes a list of blocks). The
    transcript ``tool_result`` block uses ``is_error`` (snake) and stores
    ``content`` as either a string or a list of typed blocks. We normalise
    so ``connector_log.classify``'s error detection still works.
    """
    out: dict[str, Any] = {}
    if result.get("is_error") is True:
        out["isError"] = True
    raw_content = result.get("content")
    if isinstance(raw_content, list):
        out["content"] = raw_content
    elif isinstance(raw_content, str):
        # Stuff the string into a single text block so callers expecting the
        # list shape don't crash. classify() doesn't read this path, but
        # we keep it compatible for downstream consumers.
        out["content"] = [{"type": "text", "text": raw_content}]
    return out


def extract_tool_calls(rows: Iterable[dict[str, Any]]) -> list[ToolCallRecord]:
    """Walk the transcript and emit one ``ToolCallRecord`` per completed call.

    Pairs ``tool_use`` blocks (in assistant messages) with their matching
    ``tool_result`` blocks (in subsequent user messages) by ``tool_use_id``.
    Tool calls without a matching result are still emitted with an empty
    response — they happened, even if the session ended before the result
    landed.
    """
    pending: dict[str, ToolCallRecord] = {}
    completed: list[tuple[int, ToolCallRecord]] = []
    order: dict[str, int] = {}

    for row in rows:
        msg = row.get("message")
        if not isinstance(msg, dict):
            continue
        role = msg.get("role")
        content = msg.get("content")
        if not isinstance(content, list):
            continue

        if role == "assistant":
            for block in content:
                if not isinstance(block, dict):
                    continue
                if block.get("type") != "tool_use":
                    continue
                tool_id = block.get("id")
                if not isinstance(tool_id, str):
                    continue
                rec = ToolCallRecord(
                    tool_name=str(block.get("name") or "unknown"),
                    tool_input=dict(block.get("input") or {}),
                    tool_response={},
                    tool_use_id=tool_id,
                )
                pending[tool_id] = rec
                order[tool_id] = len(order)

        elif role == "user":
            for block in content:
                if not isinstance(block, dict):
                    continue
                if block.get("type") != "tool_result":
                    continue
                tool_id = block.get("tool_use_id")
                if not isinstance(tool_id, str):
                    continue
                prior = pending.pop(tool_id, None)
                if prior is None:
                    continue
                paired = ToolCallRecord(
                    tool_name=prior.tool_name,
                    tool_input=prior.tool_input,
                    tool_response=_tool_response_from_result(block),
                    tool_use_id=tool_id,
                )
                completed.append((order[tool_id], paired))

    # Tool calls without a matching result — still record them.
    for tool_id, rec in pending.items():
        completed.append((order[tool_id], rec))

    completed.sort(key=lambda t: t[0])
    return [rec for _, rec in completed]


# ----- emit JSONL ----------------------------------------------------------


def _local_date() -> str:
    """Configured-zone date string YYYY-MM-DD (scout.config.today, #207)."""
    return config_today().isoformat()


def _is_error(tool_response: dict[str, Any]) -> tuple[bool, str]:
    """Mirror the error-detection logic from connector_log.run."""
    is_error = False
    err_snippet = ""
    if tool_response.get("isError") is True:
        is_error = True
    rc = tool_response.get("returncode")
    if isinstance(rc, int) and rc != 0:
        is_error = True
    if tool_response.get("error"):
        is_error = True
        err_snippet = str(tool_response["error"])[:160]
    content = tool_response.get("content")
    if isinstance(content, list):
        for item in content:
            if isinstance(item, dict) and item.get("isError"):
                is_error = True
                if not err_snippet:
                    err_snippet = (item.get("text") or "")[:160]
    return is_error, err_snippet


def logged_call_ids(log_dir: Path, session_id: str, today: str) -> set[str]:
    """The ``id`` of every row already in the ledger for ``session_id``.

    Reads today's file and the day before's (a session can cross midnight, and
    its earlier rows are then in yesterday's file). A row without an ``id``
    (written by an older engine) is not counted, so it can't hide a call.
    """
    days = [today]
    try:
        days.append((date.fromisoformat(today) - timedelta(days=1)).isoformat())
    except ValueError:
        pass
    seen: set[str] = set()
    for day in days:
        try:
            with connector_calls.day_path(log_dir, day).open("r", encoding="utf-8", errors="replace") as f:
                for line in f:
                    if session_id not in line:
                        continue
                    try:
                        row = json.loads(line)
                    except json.JSONDecodeError:
                        continue
                    if isinstance(row, dict) and row.get("session_id") == session_id:
                        call_id = row.get("id")
                        if isinstance(call_id, str) and call_id:
                            seen.add(call_id)
        except OSError:
            continue
    return seen


def write_records(
    records: Iterable[ToolCallRecord],
    *,
    mode: str,
    session_id: str,
    log_dir: Path,
) -> int:
    """Append one JSONL row per record not yet in the ledger. Returns the number written.

    A record whose ``tool_use_id`` is already logged for this session (by an
    earlier Stop, or by the PostToolUse hook) is skipped, and so is a repeat of
    an id within ``records``.
    """
    if not records:
        return 0
    log_dir.mkdir(parents=True, exist_ok=True)
    today = _local_date()
    out_path = connector_calls.day_path(log_dir, today)
    seen = logged_call_ids(log_dir, session_id, today)
    bash_connectors = _custom_bash_connectors()  # computed once per batch, not once per record (#perf)
    ts_utc = datetime.now(UTC).isoformat(timespec="seconds").replace("+00:00", "Z")
    lines: list[str] = []
    for rec in records:
        if rec.tool_use_id:
            if rec.tool_use_id in seen:
                continue
            seen.add(rec.tool_use_id)
        is_err, err_snippet = _is_error(rec.tool_response)
        connector = classify(rec.tool_name, rec.tool_input, bash_connectors=bash_connectors)
        row: dict[str, Any] = {
            "ts": ts_utc,
            "session_id": session_id,
            "mode": mode,
            "tool": rec.tool_name,
            "connector": connector,
            "error": is_err,
        }
        if err_snippet:
            row["err"] = err_snippet
        if rec.tool_use_id:
            row["id"] = rec.tool_use_id
        run_ids.stamp(row)  # the run's id, when this session is a run's (#941)
        lines.append(json.dumps(row) + "\n")
    try:
        # Same lock as the PostToolUse hook, which may be appending to this
        # file right now; capped and pruned like it too (#66).
        return connector_calls.append_rows(out_path, lines)
    except OSError:
        return 0


# ----- driver --------------------------------------------------------------


def run(*, stdin: IO[str] | None = None) -> Event | None:
    """Read one Stop-hook payload from stdin and replay its tool calls.

    Returns ``None`` for an interactive session (no SCOUT_MODE, and no run mode named
    in the prompt of a session inside a vault; see ``run_context``) or if the
    transcript can't be found. Errors are swallowed — hooks must never raise.
    """
    env_mode = os.environ.get("SCOUT_MODE")

    src = stdin if stdin is not None else sys.stdin
    try:
        payload = json.load(src)
    except Exception:
        error_log.record("hook:session-tool-log:payload")
        return None
    if not isinstance(payload, dict) or not run_context.may_be_a_run(payload):
        return None

    transcript_path = _resolve_transcript_path(payload)
    if transcript_path is None:
        return None

    ctx = run_context.resolve(payload, transcript_path)
    mode = env_mode or ctx.mode
    if not mode:
        return None

    session_id = str(payload.get("session_id") or transcript_path.stem)
    log_dir = ctx.vault / ".scout-logs"

    # Which claude.ai connectors the run was offered, counted in the same pass over its transcript:
    # the runner copies it into the run's ledger row, where `scoutctl health` and the connector report
    # tell "runs get no claude.ai connectors" from outages.
    offered = claude_ai_offer.Counter()
    records = extract_tool_calls(offered.watch(_iter_rows(transcript_path)))
    for sub_path in subagent_transcripts(transcript_path):
        records.extend(extract_tool_calls(_iter_rows(sub_path)))
    count = write_records(records, mode=mode, session_id=session_id, log_dir=log_dir)
    offered.saw_calls(r.tool_name for r in records)
    offer = claude_ai_offer.record(
        ctx.vault,
        offered,
        session_id=session_id,
        mode=mode,
        run_log=os.environ.get(claude_ai_offer.RUN_LOG_ENV),
    )

    return Event(
        id=new_ulid(),
        ts=now_iso(),
        kind="session.tool_log.written",
        source="hook:session-tool-log",
        payload={
            "session_id": session_id,
            "mode": mode,
            "transcript_path": str(transcript_path),
            "calls_written": count,
            "claude_ai_offer": offer.to_dict(),
        },
    )


def main() -> int:
    try:
        run()
    except Exception:  # never break the session
        error_log.record("hook:session-tool-log")
    return 0


__all__ = [
    "ToolCallRecord",
    "extract_tool_calls",
    "logged_call_ids",
    "main",
    "run",
    "subagent_transcripts",
    "write_records",
]
