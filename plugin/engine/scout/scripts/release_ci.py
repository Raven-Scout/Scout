"""Gate a Scout release on CI: the required workflows must have passed on the exact commit being
published (#920). `scripts/release.sh finalize` and `rc` run it before they build anything.

It reads the commit's workflow runs with `gh run list --commit SHA`, keeps the newest run of each
required workflow, and waits, up to a bound, while any of them is still queued or running.

Exit codes:
  0  every required workflow completed with success on SHA
  1  one ran to the end and failed: conclusion `failure` or `timed_out`
  2  the runs could not be read, even after retries (gh missing or signed out, no network, output
     that is not a run list). The check fails closed: it never treats "could not ask" as "passed".
  3  one did not run to the end: still queued or running at the timeout, never started on SHA, or
     completed as `cancelled`, `startup_failure`, `stale`, `action_required`, `skipped`, ...

release.sh lets `--allow-failed-ci "<reason>"` through exit 1 only: tests that ran and failed in a
way someone has looked at and judged flaky. A run that never finished tested nothing (a merge to
main cancels the release commit's app-ci run, for one), and a run that cannot be read is unknown, so
both always stop a release.
"""

from __future__ import annotations

import argparse
import json
import re
import subprocess
import sys
import time
from collections.abc import Callable, Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import IO, Any

PASSED, FAILED, LOOKUP_FAILED, NOT_FINISHED = 0, 1, 2, 3

_FIELDS = "databaseId,workflowName,status,conclusion,createdAt,event,url"
# Conclusions of a run that ran its jobs to the end and failed. GitHub reports a job that hit its
# timeout-minutes as `failure` at the workflow level; `timed_out` covers the rest.
_FAILED_CONCLUSIONS = frozenset({"failure", "timed_out"})
# Consecutive lookups that may fail before the check gives up (exit 2), and the longest pause between them.
_LOOKUP_ATTEMPTS = 3
_MAX_RETRY_DELAY = 15.0
_SHA_RE = re.compile(r"^[0-9a-f]{7,40}$")


class CiLookupError(Exception):
    """The commit's workflow runs could not be read."""


@dataclass(frozen=True)
class Run:
    workflow: str
    status: str
    conclusion: str
    run_id: int
    created_at: str
    url: str

    @property
    def done(self) -> bool:
        return self.status == "completed"

    @property
    def passed(self) -> bool:
        return self.done and self.conclusion == "success"

    @property
    def failed(self) -> bool:
        """Ran to the end and failed: what --allow-failed-ci may cover."""
        return self.done and self.conclusion in _FAILED_CONCLUSIONS

    @property
    def unfinished(self) -> bool:
        """Completed without running to the end (cancelled, startup_failure, ...): it tested nothing."""
        return self.done and not self.passed and not self.failed

    def describe(self) -> str:
        state = (self.conclusion or "no conclusion") if self.done else (self.status or "unknown status")
        return f"{state}{f' ({self.url})' if self.url else ''}"


Runner = Callable[..., "subprocess.CompletedProcess[str]"]


def fetch_runs(repo: str, sha: str, *, runner: Runner = subprocess.run) -> list[dict[str, Any]]:
    """SHA's workflow runs as gh reports them. Raises CiLookupError when they can't be read."""
    cmd = ["gh", "run", "list", "--repo", repo, "--commit", sha, "--json", _FIELDS, "--limit", "200"]
    try:
        done = runner(cmd, capture_output=True, text=True, timeout=120)
    except (OSError, subprocess.TimeoutExpired) as exc:
        raise CiLookupError(f"could not run gh: {exc}") from exc
    if done.returncode != 0:
        detail = (done.stderr or "").strip() or "no output"
        raise CiLookupError(f"`{' '.join(cmd)}` failed (exit {done.returncode}): {detail}")
    try:
        data = json.loads(done.stdout)
    except json.JSONDecodeError as exc:
        raise CiLookupError(f"gh printed something that is not JSON: {exc}") from exc
    if not isinstance(data, list) or not all(isinstance(item, dict) for item in data):
        raise CiLookupError("gh did not print a list of workflow runs")
    return data


def latest_runs(
    raw: list[dict[str, Any]], required: Sequence[str], *, event: str | None = None
) -> dict[str, Run | None]:
    """The newest run of each required workflow (None: it has no run on this commit). With `event`, only
    runs that event started count, so a newer pull_request run can't stand in for a release commit's push run."""
    best: dict[str, Run] = {}
    for item in raw:
        name = item.get("workflowName")
        if name not in required or (event is not None and item.get("event") != event):
            continue
        run_id = item.get("databaseId")
        run = Run(
            workflow=str(name),
            status=str(item.get("status") or ""),
            conclusion=str(item.get("conclusion") or ""),
            run_id=run_id if isinstance(run_id, int) else 0,
            created_at=str(item.get("createdAt") or ""),
            url=str(item.get("url") or ""),
        )
        current = best.get(run.workflow)
        if current is None or (run.created_at, run.run_id) > (current.created_at, current.run_id):
            best[run.workflow] = run
    return {name: best.get(name) for name in required}


@dataclass(frozen=True)
class Verdict:
    runs: dict[str, Run | None]

    @property
    def failed(self) -> list[Run]:
        return [run for run in self.runs.values() if run is not None and run.failed]

    @property
    def unfinished(self) -> list[Run]:
        return [run for run in self.runs.values() if run is not None and run.unfinished]

    @property
    def running(self) -> list[Run]:
        return [run for run in self.runs.values() if run is not None and not run.done]

    @property
    def missing(self) -> list[str]:
        return [name for name, run in self.runs.items() if run is None]

    @property
    def passed(self) -> bool:
        return all(run is not None and run.passed for run in self.runs.values())

    def lines(self) -> list[str]:
        return [
            f"{name}: {run.describe() if run is not None else 'no run on this commit'}"
            for name, run in self.runs.items()
        ]

    def waiting_on(self) -> str:
        parts = [f"{run.workflow} {run.status or 'unknown'}" for run in self.running]
        parts += [f"{name} not started" for name in self.missing]
        return ", ".join(parts)


def _minutes(seconds: float) -> str:
    return f"{int(seconds // 60)} min"


def check(
    repo: str,
    sha: str,
    required: Sequence[str],
    *,
    timeout: float,
    interval: float,
    start_grace: float,
    event: str | None = None,
    wait_all: bool = False,
    summary_out: Path | None = None,
    out: IO[str] | None = None,
    err: IO[str] | None = None,
    fetch: Callable[[str, str], list[dict[str, Any]]] | None = None,
    sleep: Callable[[float], None] = time.sleep,
    clock: Callable[[], float] = time.monotonic,
) -> int:
    """Look at SHA's runs until every required workflow has finished, then say whether all passed.

    Stops waiting early when one failed (unless `wait_all`: an override still waits for the rest, so it
    never publishes over a run in progress), when one ended without running to the end (no override
    covers that), and when one has had no run for `start_grace` seconds (GitHub creates a run, queued,
    within seconds of the push; one still missing after that will never come). A lookup that fails is
    retried, `_LOOKUP_ATTEMPTS` in a row at most, so one network blip doesn't end an hour's wait."""
    look = fetch if fetch is not None else fetch_runs
    out = out if out is not None else sys.stdout
    err = err if err is not None else sys.stderr
    retry_delay = min(interval, _MAX_RETRY_DELAY)
    start = clock()
    lookup_failures = 0
    while True:
        try:
            verdict = Verdict(latest_runs(look(repo, sha), required, event=event))
        except CiLookupError as exc:
            lookup_failures += 1
            if lookup_failures >= _LOOKUP_ATTEMPTS:
                print(f"✗ could not read the CI runs of {sha} ({lookup_failures} tries): {exc}", file=err)
                return LOOKUP_FAILED
            print(f"… could not read the CI runs ({exc}); trying again", file=out, flush=True)
            sleep(retry_delay)
            continue
        lookup_failures = 0
        elapsed = clock() - start
        if verdict.passed or verdict.unfinished or (verdict.failed and not wait_all):
            break
        if not (verdict.running or verdict.missing):
            break
        if elapsed >= timeout or (verdict.missing and elapsed >= start_grace):
            break
        print(
            f"… waiting for CI on {sha[:12]}: {verdict.waiting_on()} ({_minutes(elapsed)} of {_minutes(timeout)})",
            file=out,
            flush=True,
        )
        sleep(interval)

    print(f"CI on {sha}:", file=out)
    for line in verdict.lines():
        print(f"  {line}", file=out)
    if summary_out is not None:
        summary_out.write_text("".join(f"- {line}\n" for line in verdict.lines()), encoding="utf-8")
    if verdict.passed:
        print(f"✓ every required workflow passed on {sha[:12]}", file=out)
        return PASSED
    if verdict.unfinished:
        names = ", ".join(f"{run.workflow} ({run.conclusion or 'no conclusion'})" for run in verdict.unfinished)
        print(f"✗ CI did not run to the end on {sha[:12]}: {names}. Its tests never finished there.", file=err)
        for run in verdict.unfinished:
            if run.run_id:
                print(f"  re-run it: gh run rerun {run.run_id} --repo {repo}", file=err)
        return NOT_FINISHED
    if verdict.failed and not (wait_all and (verdict.running or verdict.missing)):
        names = ", ".join(f"{run.workflow} ({run.conclusion})" for run in verdict.failed)
        print(f"✗ CI did not pass on {sha[:12]}: {names}", file=err)
        for run in verdict.failed:
            if run.run_id:
                print(f"  re-run it: gh run rerun {run.run_id} --failed --repo {repo}", file=err)
        return FAILED
    if verdict.missing:
        print(
            f"✗ no {event + ' ' if event else ''}run on {sha[:12]} for: {', '.join(verdict.missing)}. Every"
            " required workflow must run on the commit being released (a release commit's push to main"
            " starts all of them; a release candidate is checked against the release PR's runs).",
            file=err,
        )
    if verdict.running:
        print(
            f"✗ still running on {sha[:12]} after {_minutes(clock() - start)}: "
            + ", ".join(f"{run.workflow} ({run.status})" for run in verdict.running),
            file=err,
        )
    return NOT_FINISHED


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description="Refuse a release unless CI passed on its exact commit (#920).")
    ap.add_argument("--repo", required=True, help="owner/repo")
    ap.add_argument("--sha", required=True, help="the commit being released")
    ap.add_argument("--require", action="append", required=True, metavar="WORKFLOW", help="a workflow's name:")
    ap.add_argument("--event", help="count only runs this event started (push, pull_request)")
    ap.add_argument("--timeout", type=float, default=3600, help="seconds to wait for runs to finish")
    ap.add_argument("--interval", type=float, default=60, help="seconds between looks")
    ap.add_argument("--start-grace", type=float, default=300, help="seconds a missing run may take to appear")
    ap.add_argument("--wait-all", action="store_true", help="after a failure, still wait for the other runs")
    ap.add_argument("--summary-out", type=Path, help="write one Markdown line per workflow here")
    args = ap.parse_args(argv)
    if not _SHA_RE.match(args.sha):
        ap.error(f"--sha must be a hex commit id, got {args.sha!r}")
    return check(
        args.repo,
        args.sha,
        list(dict.fromkeys(args.require)),
        timeout=args.timeout,
        interval=args.interval,
        start_grace=args.start_grace,
        event=args.event,
        wait_all=args.wait_all,
        summary_out=args.summary_out,
    )


if __name__ == "__main__":
    raise SystemExit(main())
