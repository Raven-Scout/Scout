"""Run the three local sources and merge their items, bounded by ``ctx.deadline``."""

from __future__ import annotations

import time
from collections.abc import Callable
from concurrent.futures import Future, ThreadPoolExecutor, wait
from dataclasses import dataclass, replace

from scout.first_run.model import Item, MineContext, SourceReport
from scout.first_run.rank import ranked
from scout.first_run.sources.git import discover_repos, mine_git
from scout.first_run.sources.notes import mine_notes
from scout.first_run.sources.sessions import mine_sessions, session_cwds

_PREFIX = {"sessions": "s", "git": "g", "notes": "n"}


@dataclass
class MineResult:
    items: list[Item]
    reports: list[SourceReport]
    elapsed_s: float


def _skipped(name: str, reason: str) -> SourceReport:
    return SourceReport(name, [], {}, skipped=reason)


def _timed(fn: Callable[[], SourceReport]) -> tuple[SourceReport, float]:
    report = fn()
    return report, time.monotonic()


def _finish(name: str, report: SourceReport, ctx: MineContext) -> SourceReport:
    prefix = _PREFIX[name]
    items = [replace(item, id=f"{prefix}{n}") for n, item in enumerate(ranked(report.items, ctx.now), start=1)]
    return SourceReport(name, items, report.counts, report.skipped)


def mine(ctx: MineContext) -> MineResult:
    started = time.monotonic()
    reports: dict[str, SourceReport] = {}

    try:
        sessions = mine_sessions(ctx)
        if time.monotonic() > ctx.deadline and sessions.skipped is None:
            sessions = SourceReport(sessions.name, sessions.items, sessions.counts, skipped="timed out")
        reports["sessions"] = sessions
    except Exception as exc:  # noqa: BLE001 - one source must never take down the run
        reports["sessions"] = _skipped("sessions", f"error: {type(exc).__name__}")

    if time.monotonic() > ctx.deadline:
        reports["git"] = _skipped("git", "timed out")
        reports["notes"] = _skipped("notes", "timed out")
    else:
        repos: list = []
        try:
            repos = discover_repos(ctx, session_cwds(ctx))
        except Exception as exc:  # noqa: BLE001
            for name in ("git", "notes"):
                reports[name] = _skipped(name, f"error: {type(exc).__name__}")
        if "git" not in reports:
            executor = ThreadPoolExecutor(max_workers=2, thread_name_prefix="try-mine")
            futures: dict[str, Future] = {
                "git": executor.submit(_timed, lambda: mine_git(ctx, repos)),
                "notes": executor.submit(_timed, lambda: mine_notes(ctx, repos)),
            }
            wait(list(futures.values()), timeout=max(0.0, ctx.deadline - time.monotonic()))
            for name, fut in futures.items():
                if not fut.done():
                    reports[name] = _skipped(name, "timed out")
                    continue
                try:
                    report, finished_at = fut.result()
                except Exception as exc:  # noqa: BLE001
                    reports[name] = _skipped(name, f"error: {type(exc).__name__}")
                    continue
                if finished_at > ctx.deadline and report.skipped is None:
                    report = SourceReport(report.name, report.items, report.counts, skipped="timed out")
                reports[name] = report
            executor.shutdown(wait=False, cancel_futures=True)

    ordered = [_finish(name, reports[name], ctx) for name in ("sessions", "git", "notes")]
    items = [item for report in ordered for item in report.items]
    return MineResult(items=items, reports=ordered, elapsed_s=time.monotonic() - started)
