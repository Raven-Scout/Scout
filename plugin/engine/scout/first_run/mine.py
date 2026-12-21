"""Run the three local sources and merge their items, bounded by ``ctx.deadline`` (plus a moment to hand over)."""

from __future__ import annotations

import queue
import threading
import time
from collections.abc import Callable
from dataclasses import dataclass, replace

from scout.first_run.model import Item, MineContext, SourceReport
from scout.first_run.rank import ranked
from scout.first_run.sources.git import discover_repos, mine_git
from scout.first_run.sources.notes import mine_notes
from scout.first_run.sources.sessions import mine_sessions, session_cwds

# How long past the deadline to wait for a source that stopped at it to hand over what it has.
HANDOVER_S = 1.5
_PREFIX = {"sessions": "s", "git": "g", "notes": "n"}


@dataclass
class MineResult:
    items: list[Item]
    reports: list[SourceReport]
    elapsed_s: float


def _skipped(name: str, reason: str) -> SourceReport:
    return SourceReport(name, [], {}, skipped=reason)


def _mark_late(report: SourceReport, finished_at: float, ctx: MineContext) -> SourceReport:
    """A source that finished after the deadline keeps its items but is flagged as timed out."""
    if finished_at <= ctx.deadline or report.skipped is not None:
        return report
    reason = "timed out (partial results)" if report.items else "timed out"
    return replace(report, skipped=reason)


def _worker(name: str, fn: Callable[[], SourceReport], out: queue.Queue) -> None:
    try:
        result: SourceReport | BaseException = fn()
    except Exception as exc:  # noqa: BLE001 - reported back, never raised in the thread
        result = exc
    out.put((name, result, time.monotonic()))


def _finish(name: str, report: SourceReport, ctx: MineContext) -> SourceReport:
    prefix = _PREFIX[name]
    items = [replace(item, id=f"{prefix}{n}") for n, item in enumerate(ranked(report.items, ctx.now), start=1)]
    return replace(report, items=items)


def mine(ctx: MineContext) -> MineResult:
    started = time.monotonic()
    reports: dict[str, SourceReport] = {}

    try:
        sessions = mine_sessions(ctx)
        reports["sessions"] = _mark_late(sessions, time.monotonic(), ctx)
    except Exception as exc:  # noqa: BLE001 - one source must never take down the run
        reports["sessions"] = _skipped("sessions", f"error: {type(exc).__name__}")

    if time.monotonic() > ctx.deadline:
        reports["git"] = _skipped("git", "timed out")
        reports["notes"] = _skipped("notes", "timed out")
        return _result(reports, ctx, started)

    try:
        cwds = session_cwds(ctx)
    except Exception:  # noqa: BLE001 - unreadable sessions must not cost the code and notes folders
        cwds = []
    repos: list = []
    try:
        repos = discover_repos(ctx, cwds)
    except Exception as exc:  # noqa: BLE001
        for name in ("git", "notes"):
            reports[name] = _skipped(name, f"error: {type(exc).__name__}")
        return _result(reports, ctx, started)
    if time.monotonic() > ctx.deadline:  # discovery itself can be slow
        reports["git"] = _skipped("git", "timed out")
        reports["notes"] = _skipped("notes", "timed out")
        return _result(reports, ctx, started)

    # Daemon threads (not a ThreadPoolExecutor): concurrent.futures joins its workers at interpreter
    # exit, which would keep a hung source alive past the deadline.
    out: queue.Queue = queue.Queue()
    jobs = {"git": lambda: mine_git(ctx, repos, cwds), "notes": lambda: mine_notes(ctx, repos)}
    for name, fn in jobs.items():
        threading.Thread(target=_worker, args=(name, fn, out), name=f"try-mine-{name}", daemon=True).start()
    while True:
        remaining = ctx.deadline + HANDOVER_S - time.monotonic()
        try:
            name, result, finished_at = out.get(timeout=max(0.0, remaining))
        except queue.Empty:
            break
        if isinstance(result, BaseException):
            reports[name] = _skipped(name, f"error: {type(result).__name__}")
        else:
            reports[name] = _mark_late(result, finished_at, ctx)
        if "git" in reports and "notes" in reports:
            break
    for name in jobs:
        reports.setdefault(name, _skipped(name, "timed out"))
    return _result(reports, ctx, started)


def _result(reports: dict[str, SourceReport], ctx: MineContext, started: float) -> MineResult:
    ordered = [_finish(name, reports[name], ctx) for name in ("sessions", "git", "notes")]
    items = [item for report in ordered for item in report.items]
    return MineResult(items=items, reports=ordered, elapsed_s=time.monotonic() - started)
