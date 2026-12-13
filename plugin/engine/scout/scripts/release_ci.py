"""Gate a Scout release on CI: the required workflows must have passed on the exact commit being
published (#920). `scripts/release.sh finalize` and `rc` run it before they build anything.

It reads the commit's workflow runs with `gh run list --commit SHA`, keeps the newest run of each
required workflow, reads that run's jobs with `gh run view RUN --json jobs`, and waits, up to a bound,
while a job that gates it is still queued or running.

A run is judged by its jobs, not by its conclusion. Each required workflow ends in an aggregate job
named like the workflow (`app-ci`, `plugin-test`, ...): it is the check the merge ruleset requires, and
it fails unless every job it needs passed or skipped. A job a workflow runs only as an early warning,
outside the aggregate's `needs`, is named in ADVISORY_JOBS, and its result never decides a release:
app-ci's Xcode 27 leg runs on pushes to main only and failing it turned every push run's conclusion
into `failure`, which refused v0.18.33 although every gating job had passed. Every other job of the
run still counts, so a job nobody declared fails closed.

Exit codes:
  0  on every required workflow, the aggregate job and every other non-advisory job passed on SHA
  1  one ran to the end and failed: a gating job's conclusion is `failure` (or `timed_out`)
  2  the runs or their jobs could not be read, even after retries (gh missing or signed out, no
     network, output that is not a run or job list). The check fails closed: it never treats
     "could not ask" as "passed".
  3  one did not run to the end: still queued or running at the timeout, never started on SHA, a
     gating job `cancelled`, `startup_failure`, `stale`, `action_required`, ..., or no aggregate job
     that passed. A job that hit its `timeout-minutes`, and a macOS job no runner ever picked up ("not
     acquired by Runner", with five macOS runners shared by every PR), both end `cancelled`, so they
     land here too: re-run that run's failed jobs on SHA, then run the release again.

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
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import IO, Any

PASSED, FAILED, LOOKUP_FAILED, NOT_FINISHED = 0, 1, 2, 3

_FIELDS = "databaseId,workflowName,status,conclusion,createdAt,event,url"
# Conclusions of a job that ran to the end and failed. A job that hit its `timeout-minutes` does NOT
# land here: GitHub ends it `cancelled` (as it does a job no runner ever picked up), which is exit 3, so
# --allow-failed-ci can't cover it; `timed_out` is kept for a check that does report it.
_FAILED_CONCLUSIONS = frozenset({"failure", "timed_out"})
# Conclusions of a gating job that let the release through: one skipped by its `if:` (a `changes` job
# said there was nothing to test) reports `skipped`, as the aggregate job itself allows.
_OK_CONCLUSIONS = frozenset({"success", "skipped"})
# Jobs, by their `name:`, that a required workflow runs outside its aggregate job's `needs`, as an early
# warning that never blocks a merge. Their result never decides a release; any other job that did not
# pass still refuses it, so a new non-blocking job must be added here and to the workflow together.
# test_release_script parses each required workflow to keep this list and the aggregate's `needs` in step.
ADVISORY_JOBS: dict[str, frozenset[str]] = {
    # #337: the next Xcode's ScoutTests, on pushes to main only. It failed on v0.18.33's release commit.
    "app-ci": frozenset({"ScoutTests (Xcode 27, non-blocking)"}),
}
# Consecutive lookups that may fail before the check gives up (exit 2), and the longest pause between them.
_LOOKUP_ATTEMPTS = 3
_MAX_RETRY_DELAY = 15.0
_SHA_RE = re.compile(r"^[0-9a-f]{7,40}$")


class CiLookupError(Exception):
    """The commit's workflow runs, or a run's jobs, could not be read."""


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


@dataclass(frozen=True)
class Job:
    name: str
    status: str
    conclusion: str

    @property
    def done(self) -> bool:
        return self.status == "completed"

    @property
    def state(self) -> str:
        return (self.conclusion or "no conclusion") if self.done else (self.status or "unknown status")


# What a Gate decided: the run's gating jobs are still going, or they ended and passed, failed, or didn't
# run to the end.
_RUNNING, _PASSED, _FAILED, _UNFINISHED = "running", "passed", "failed", "unfinished"


@dataclass(frozen=True)
class Gate:
    """A required workflow's newest run on the commit, judged by its jobs, not by the run's conclusion.

    The run's gating jobs are every job but the advisory ones; among them is the aggregate job, named
    like the workflow, that the merge ruleset requires. They decide once all have finished: the run may
    still be going for an advisory job, and that doesn't hold the release."""

    run: Run
    jobs: tuple[Job, ...]
    advisory: frozenset[str] = frozenset()

    @property
    def workflow(self) -> str:
        return self.run.workflow

    @property
    def _gating(self) -> list[Job]:
        return [job for job in self.jobs if job.name not in self.advisory]

    @property
    def _aggregate(self) -> Job | None:
        return next((job for job in self.jobs if job.name == self.workflow), None)

    @property
    def done(self) -> bool:
        """The run has finished, or its aggregate job and every other gating job have."""
        if self.run.done:
            return True
        return self._aggregate is not None and all(job.done for job in self._gating)

    def _judge(self) -> tuple[str, str]:
        """(what it decided, the conclusion to show for it)."""
        if not self.done:
            return _RUNNING, self.run.status or "unknown status"
        gating = self._gating
        pending = [job for job in gating if not job.done]
        if pending:  # the run says completed, a job of it doesn't: nothing to trust
            return _UNFINISHED, f"{pending[0].name} {pending[0].state}"
        odd = [job for job in gating if job.conclusion not in _OK_CONCLUSIONS | _FAILED_CONCLUSIONS]
        if odd:  # cancelled, startup_failure, neutral, ...: its tests never finished
            return _UNFINISHED, odd[0].conclusion or "no conclusion"
        aggregate = self._aggregate
        if aggregate is None:  # e.g. startup_failure: no job ever ran, so nothing passed
            ended = self.run.conclusion
            known = _OK_CONCLUSIONS | _FAILED_CONCLUSIONS
            return _UNFINISHED, ended if ended and ended not in known else f"no {self.workflow} job"
        # The job that failed rather than the aggregate that failed because of it.
        failed = sorted((job for job in gating if job.conclusion in _FAILED_CONCLUSIONS), key=lambda j: j is aggregate)
        if failed:
            return _FAILED, failed[0].conclusion
        if aggregate.conclusion != "success":  # the aggregate itself skipped: nothing judged the run
            return _UNFINISHED, aggregate.conclusion
        return _PASSED, "success"

    @property
    def conclusion(self) -> str:
        return self._judge()[1]

    @property
    def passed(self) -> bool:
        return self._judge()[0] == _PASSED

    @property
    def failed(self) -> bool:
        """Ran to the end and failed: what --allow-failed-ci may cover."""
        return self._judge()[0] == _FAILED

    @property
    def unfinished(self) -> bool:
        """Ended without running its gating jobs to the end (cancelled, startup_failure, ...): it tested nothing."""
        return self._judge()[0] == _UNFINISHED

    def describe(self) -> str:
        text = f"{self.conclusion}{f' ({self.run.url})' if self.run.url else ''}"
        advisory = [
            f"{job.name} {job.state}"
            for job in self.jobs
            if job.name in self.advisory and not (job.done and job.conclusion in _OK_CONCLUSIONS)
        ]
        return text + (f"; not a release gate: {', '.join(advisory)}" if advisory else "")


Runner = Callable[..., "subprocess.CompletedProcess[str]"]


def _gh_json(cmd: list[str], runner: Runner) -> Any:
    try:
        done = runner(cmd, capture_output=True, text=True, timeout=120)
    except (OSError, subprocess.TimeoutExpired) as exc:
        raise CiLookupError(f"could not run gh: {exc}") from exc
    if done.returncode != 0:
        detail = (done.stderr or "").strip() or "no output"
        raise CiLookupError(f"`{' '.join(cmd)}` failed (exit {done.returncode}): {detail}")
    try:
        return json.loads(done.stdout)
    except json.JSONDecodeError as exc:
        raise CiLookupError(f"gh printed something that is not JSON: {exc}") from exc


def fetch_runs(repo: str, sha: str, *, runner: Runner = subprocess.run) -> list[dict[str, Any]]:
    """SHA's workflow runs as gh reports them. Raises CiLookupError when they can't be read."""
    cmd = ["gh", "run", "list", "--repo", repo, "--commit", sha, "--json", _FIELDS, "--limit", "200"]
    data = _gh_json(cmd, runner)
    if not isinstance(data, list) or not all(isinstance(item, dict) for item in data):
        raise CiLookupError("gh did not print a list of workflow runs")
    return data


def fetch_jobs(repo: str, run_id: int, *, runner: Runner = subprocess.run) -> list[dict[str, Any]]:
    """The jobs of a run's latest attempt as gh reports them. Raises CiLookupError when they can't be read."""
    data = _gh_json(["gh", "run", "view", str(run_id), "--repo", repo, "--json", "jobs"], runner)
    jobs = data.get("jobs") if isinstance(data, dict) else None
    if not isinstance(jobs, list) or not all(isinstance(item, dict) for item in jobs):
        raise CiLookupError(f"gh did not print the jobs of run {run_id}")
    return jobs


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


def parse_jobs(raw: list[dict[str, Any]]) -> tuple[Job, ...]:
    return tuple(
        Job(
            name=str(item.get("name") or ""),
            status=str(item.get("status") or ""),
            conclusion=str(item.get("conclusion") or ""),
        )
        for item in raw
    )


@dataclass(frozen=True)
class Verdict:
    gates: dict[str, Gate | None]

    @property
    def failed(self) -> list[Gate]:
        return [gate for gate in self.gates.values() if gate is not None and gate.failed]

    @property
    def unfinished(self) -> list[Gate]:
        return [gate for gate in self.gates.values() if gate is not None and gate.unfinished]

    @property
    def running(self) -> list[Gate]:
        return [gate for gate in self.gates.values() if gate is not None and not gate.done]

    @property
    def missing(self) -> list[str]:
        return [name for name, gate in self.gates.items() if gate is None]

    @property
    def passed(self) -> bool:
        return all(gate is not None and gate.passed for gate in self.gates.values())

    def lines(self) -> list[str]:
        return [
            f"{name}: {gate.describe() if gate is not None else 'no run on this commit'}"
            for name, gate in self.gates.items()
        ]

    def waiting_on(self) -> str:
        parts = [f"{gate.workflow} {gate.run.status or 'unknown'}" for gate in self.running]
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
    fetch_run_jobs: Callable[[str, int], list[dict[str, Any]]] | None = None,
    advisory: Mapping[str, frozenset[str]] = ADVISORY_JOBS,
    sleep: Callable[[float], None] = time.sleep,
    clock: Callable[[], float] = time.monotonic,
) -> int:
    """Look at SHA's runs until every required workflow's gating jobs have finished, then say whether all
    passed. A run's advisory jobs (`advisory`, by workflow) are shown but neither waited for nor judged.

    Stops waiting early when one failed (unless `wait_all`: an override still waits for the rest, so it
    never publishes over a run in progress), when one ended without running to the end (no override
    covers that), and when one has had no run for `start_grace` seconds (GitHub creates a run, queued,
    within seconds of the push; one still missing after that will never come). A lookup that fails is
    retried, `_LOOKUP_ATTEMPTS` in a row at most, so one network blip doesn't end an hour's wait."""
    look = fetch if fetch is not None else fetch_runs
    look_jobs = fetch_run_jobs if fetch_run_jobs is not None else fetch_jobs

    def gate(name: str, run: Run | None) -> Gate | None:
        if run is None:
            return None
        if not run.run_id:  # its jobs can't be asked for, so nothing about it is known
            raise CiLookupError(f"gh listed a {run.workflow} run without an id")
        # `gh run view` reads the run's latest attempt. A re-run started between the two calls pairs the
        # listed run's status with the new attempt's jobs, still queued: a completed run with a pending
        # gating job, which ends the wait with exit 3 rather than waiting for the new attempt. Retrying the
        # release then judges the re-run; it never lets anything through.
        return Gate(run, parse_jobs(look_jobs(repo, run.run_id)), advisory.get(name, frozenset()))

    out = out if out is not None else sys.stdout
    err = err if err is not None else sys.stderr
    retry_delay = min(interval, _MAX_RETRY_DELAY)
    start = clock()
    lookup_failures = 0
    while True:
        try:
            runs = latest_runs(look(repo, sha), required, event=event)
            verdict = Verdict({name: gate(name, run) for name, run in runs.items()})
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
        names = ", ".join(f"{g.workflow} ({g.conclusion})" for g in verdict.unfinished)
        print(
            f"✗ CI did not run to the end on {sha[:12]}: {names}. Its tests never finished there (a job"
            " cancelled by its timeout-minutes or never picked up by a runner ends this way too). Re-run it"
            " on that commit and, once it has finished, run the release again:",
            file=err,
        )
        for g in verdict.unfinished:
            print(f"  re-run it: gh run rerun {g.run.run_id} --repo {repo}", file=err)
        return NOT_FINISHED
    if verdict.failed and not (wait_all and (verdict.running or verdict.missing)):
        names = ", ".join(f"{g.workflow} ({g.conclusion})" for g in verdict.failed)
        print(f"✗ CI did not pass on {sha[:12]}: {names}", file=err)
        for g in verdict.failed:
            print(f"  re-run it: gh run rerun {g.run.run_id} --failed --repo {repo}", file=err)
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
            + ", ".join(f"{g.workflow} ({g.run.status})" for g in verdict.running),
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
