"""scout.scripts.release_ci: the CI gate release.sh finalize and rc run before building (#920)."""

from __future__ import annotations

import io
import json
import subprocess

import pytest

from scout.scripts import release_ci
from tests.unit.release_harness import REQUIRED_CI, XCODE_27, ci_runs

SHA = "a3c97f8c" + "0" * 32


class Clock:
    """A clock that moves only when the check sleeps."""

    def __init__(self) -> None:
        self.now = 0.0
        self.sleeps: list[float] = []

    def __call__(self) -> float:
        return self.now

    def sleep(self, seconds: float) -> None:
        self.sleeps.append(seconds)
        self.now += seconds


def _run_check(
    results,
    *,
    timeout=3600.0,
    interval=60.0,
    start_grace=300.0,
    wait_all=False,
    summary_out=None,
    event=None,
    advisory=release_ci.ADVISORY_JOBS,
):
    """Run check() over a sequence of `gh run list` results (the last repeats); an exception in it is a failed
    lookup. A run's jobs are its `_jobs` in the same result. Returns (code, out, err, looks)."""
    looks: list[tuple[str, str]] = []

    def fetch(repo, sha):
        looks.append((repo, sha))
        item = results[min(len(looks), len(results)) - 1]
        if isinstance(item, Exception):
            raise item
        return item

    def fetch_run_jobs(repo, run_id):
        item = results[min(len(looks), len(results)) - 1]
        jobs = next(run["_jobs"] for run in item if run["databaseId"] == run_id)
        if isinstance(jobs, Exception):
            raise jobs
        return jobs

    clock = Clock()
    out, err = io.StringIO(), io.StringIO()
    code = release_ci.check(
        "Raven-Scout/Scout",
        SHA,
        REQUIRED_CI,
        timeout=timeout,
        interval=interval,
        start_grace=start_grace,
        event=event,
        wait_all=wait_all,
        summary_out=summary_out,
        out=out,
        err=err,
        fetch=fetch,
        fetch_run_jobs=fetch_run_jobs,
        advisory=advisory,
        sleep=clock.sleep,
        clock=clock,
    )
    return code, out.getvalue(), err.getvalue(), looks


def test_every_required_workflow_passed():
    code, out, err, looks = _run_check([ci_runs()])
    assert code == release_ci.PASSED and err == ""
    assert looks == [("Raven-Scout/Scout", SHA)]
    assert "✓ every required workflow passed" in out
    assert "plugin-test: success (https://github.com/Raven-Scout/Scout/actions/runs/1001)" in out


def test_a_failed_run_refuses_at_once_and_says_how_to_rerun_it():
    """v0.18.28's case: plugin-test failed on the release commit. No waiting on the rest."""
    code, out, err, looks = _run_check([ci_runs(plugin_test="failure", app_ci="in_progress")])
    assert code == release_ci.FAILED and len(looks) == 1
    assert "CI did not pass" in err and "plugin-test (failure)" in err
    assert "gh run rerun 1001 --failed --repo Raven-Scout/Scout" in err


def test_timed_out_is_a_failure_too():
    code, _, err, _ = _run_check([ci_runs(contract="timed_out")])
    assert code == release_ci.FAILED and "contract (timed_out)" in err


# --- A run is judged by its gating jobs, not its conclusion (v0.18.33) --------------------------------------


def _with_jobs(runs, workflow, *jobs, status="completed", conclusion="success"):
    """RUNS with WORKFLOW's run given exactly JOBS: (name, status-or-conclusion) pairs."""
    made = [
        {"name": name, "status": "completed", "conclusion": state}
        if state not in ("in_progress", "queued")
        else {"name": name, "status": state, "conclusion": ""}
        for name, state in jobs
    ]
    return [
        {**run, "_jobs": made, "status": status, "conclusion": conclusion} if run["workflowName"] == workflow else run
        for run in runs
    ]


@pytest.mark.parametrize("xcode_27", ["failure", "timed_out", "cancelled", "startup_failure"])
def test_the_advisory_xcode_27_job_failing_alone_does_not_refuse_the_release(xcode_27):
    """v0.18.33: app-ci's push run ended `failure` only because its non-blocking Xcode 27 leg failed; the
    required app-ci check and ScoutTests had passed. That is a pass, and the line still shows the leg."""
    runs = ci_runs(xcode_27=xcode_27)
    app_ci = next(run for run in runs if run["workflowName"] == "app-ci")
    assert app_ci["status"] == "completed" and app_ci["conclusion"] not in ("success", "")
    code, out, err, looks = _run_check([runs], event="push")
    assert code == release_ci.PASSED and err == "" and len(looks) == 1
    assert (
        "app-ci: success (https://github.com/Raven-Scout/Scout/actions/runs/1004);"
        f" not a release gate: {XCODE_27} {xcode_27}" in out
    )


def test_the_advisory_job_still_running_does_not_hold_the_release():
    runs = ci_runs(xcode_27="in_progress")
    assert next(run for run in runs if run["workflowName"] == "app-ci")["status"] == "in_progress"
    code, out, _, looks = _run_check([runs])
    assert code == release_ci.PASSED and len(looks) == 1
    assert f"not a release gate: {XCODE_27} in_progress" in out


def test_the_advisory_job_does_not_hide_a_gating_failure():
    code, _, err, _ = _run_check([ci_runs(app_ci="failure", xcode_27="failure")])
    assert code == release_ci.FAILED and "app-ci (failure)" in err
    assert "gh run rerun 1004 --failed" in err


def test_an_undeclared_job_that_did_not_pass_refuses():
    """Only the jobs ADVISORY_JOBS names are let off: an unknown one fails closed, as the Xcode 27 leg would
    if it were not declared."""
    code, _, err, _ = _run_check([ci_runs(xcode_27="failure")], advisory={})
    assert code == release_ci.FAILED and "app-ci (failure)" in err
    extra = _with_jobs(
        ci_runs(),
        "app-ci",
        ("changes", "success"),
        ("ScoutTests", "success"),
        ("a new check nobody declared", "cancelled"),
        ("app-ci", "success"),
        conclusion="cancelled",
    )
    code, _, err, _ = _run_check([extra])
    assert code == release_ci.NOT_FINISHED and "app-ci (cancelled)" in err


def test_a_cancelled_gating_job_is_unfinished_though_the_aggregate_says_failure():
    """The aggregate fails on any needed job that didn't pass; a cancelled one tested nothing, so no override."""
    runs = _with_jobs(
        ci_runs(),
        "plugin-test",
        ("changes", "success"),
        ("test (3.12)", "cancelled"),
        ("plugin-test", "failure"),
        conclusion="failure",
    )
    code, _, err, _ = _run_check([runs], wait_all=True)
    assert code == release_ci.NOT_FINISHED and "plugin-test (cancelled)" in err


@pytest.mark.parametrize(
    ("jobs", "shown"),
    [
        ((("changes", "success"), ("verify", "success")), "no contract job"),  # aggregate renamed or gone
        ((("changes", "success"), ("verify", "skipped"), ("contract", "skipped")), "skipped"),
        ((), "no contract job"),
    ],
)
def test_a_run_whose_aggregate_job_did_not_pass_never_passes(jobs, shown):
    """The aggregate job is the required check: without its success nothing judged the run, whatever the run's
    own conclusion says."""
    code, _, err, _ = _run_check([_with_jobs(ci_runs(), "contract", *jobs)])
    assert code == release_ci.NOT_FINISHED and f"contract ({shown})" in err


def test_it_waits_until_the_aggregate_job_and_every_gating_job_have_finished():
    no_aggregate_yet = _with_jobs(
        ci_runs(), "plugin-lint", ("changes", "success"), ("lint", "success"), status="in_progress", conclusion=""
    )
    gating_still_going = _with_jobs(
        ci_runs(),
        "plugin-lint",
        ("changes", "success"),
        ("lint", "in_progress"),
        ("plugin-lint", "success"),
        status="in_progress",
        conclusion="",
    )
    code, out, _, looks = _run_check([no_aggregate_yet, gating_still_going, ci_runs()])
    assert code == release_ci.PASSED and len(looks) == 3
    assert out.count("waiting for CI on a3c97f8c0000: plugin-lint in_progress") == 2


def test_a_job_still_going_in_a_completed_run_is_not_trusted():
    runs = _with_jobs(ci_runs(), "contract", ("changes", "success"), ("verify", "queued"), ("contract", "success"))
    code, _, err, _ = _run_check([runs])
    assert code == release_ci.NOT_FINISHED and "contract (verify queued)" in err


def test_a_jobs_lookup_that_keeps_failing_refuses():
    boom = release_ci.CiLookupError("HTTP 502")
    runs = [{**run, "_jobs": boom} if run["workflowName"] == "app-ci" else run for run in ci_runs()]
    code, out, err, looks = _run_check([runs])
    assert code == release_ci.LOOKUP_FAILED and len(looks) == 3
    assert "HTTP 502" in err and out.count("trying again") == 2
    code, _, _, looks = _run_check([runs, runs, ci_runs()])
    assert code == release_ci.PASSED and len(looks) == 3


@pytest.mark.parametrize(
    "conclusion", ["cancelled", "startup_failure", "stale", "action_required", "skipped", "neutral"]
)
def test_a_run_that_did_not_run_to_the_end_is_not_a_failure_to_override(conclusion):
    """Its tests never finished on the commit (a merge to main cancels the release commit's app-ci run), so
    it is exit 3, which no --allow-failed-ci covers, even beside a real failure and even with wait_all."""
    for wait_all in (False, True):
        code, _, err, looks = _run_check(
            [ci_runs(plugin_test="failure", app_ci=conclusion, contract="in_progress")], wait_all=wait_all
        )
        assert code == release_ci.NOT_FINISHED and len(looks) == 1
        assert f"CI did not run to the end on a3c97f8c0000: app-ci ({conclusion})" in err
        assert "gh run rerun 1004 --repo Raven-Scout/Scout" in err and "1004 --failed" not in err
        assert "cancelled by its timeout-minutes or never picked up by a runner" in err
        assert "once it has finished, run the release again" in err


def test_it_waits_while_a_run_is_in_progress_then_passes():
    code, out, _, looks = _run_check([ci_runs(plugin_test="queued"), ci_runs(plugin_test="in_progress"), ci_runs()])
    assert code == release_ci.PASSED and len(looks) == 3
    assert "waiting for CI on a3c97f8c0000: plugin-test queued (0 min of 60 min)" in out
    assert "plugin-test in_progress (1 min of 60 min)" in out


def test_it_stops_waiting_at_the_timeout():
    code, out, err, looks = _run_check([ci_runs(app_ci="in_progress")], timeout=180, interval=60)
    assert code == release_ci.NOT_FINISHED and len(looks) == 4
    assert "still running on a3c97f8c0000 after 3 min: app-ci (in_progress)" in err
    assert "app-ci: in_progress" in out


def test_a_workflow_with_no_run_waits_only_the_start_grace():
    code, _, err, looks = _run_check([ci_runs(app_ci="absent")], timeout=3600, interval=60, start_grace=120)
    assert code == release_ci.NOT_FINISHED and len(looks) == 3
    assert "no run on a3c97f8c0000 for: app-ci" in err


def test_only_runs_of_the_given_event_count():
    """finalize reads push runs: a newer pull_request run (whose suites may have skipped) can't outvote them."""
    later_pr = [{**run, "createdAt": "2026-12-10T13:00:00Z"} for run in ci_runs("pull_request")]
    code, _, err, _ = _run_check([ci_runs(plugin_test="failure") + later_pr], event="push")
    assert code == release_ci.FAILED and "plugin-test (failure)" in err
    assert _run_check([ci_runs(plugin_test="failure") + later_pr])[0] == release_ci.PASSED  # without the filter
    code, _, err, _ = _run_check([ci_runs("pull_request")], event="push", timeout=0)
    assert code == release_ci.NOT_FINISHED and "no push run on a3c97f8c0000 for: plugin-test" in err


def test_a_run_that_appears_late_is_waited_for():
    code, _, _, looks = _run_check([ci_runs(app_ci="absent"), ci_runs()])
    assert code == release_ci.PASSED and len(looks) == 2


def test_wait_all_still_waits_for_the_rest_after_a_failure():
    """An override must not publish over a run in progress, so it waits for every run to finish."""
    code, _, err, looks = _run_check(
        [ci_runs(plugin_test="failure", app_ci="in_progress"), ci_runs(plugin_test="failure")], wait_all=True
    )
    assert code == release_ci.FAILED and len(looks) == 2 and "plugin-test (failure)" in err


def test_wait_all_with_a_run_still_going_at_the_timeout_is_not_finished():
    code, _, err, _ = _run_check([ci_runs(plugin_test="failure", app_ci="in_progress")], wait_all=True, timeout=60)
    assert code == release_ci.NOT_FINISHED and "still running" in err


def test_wait_all_with_a_missing_run_is_not_finished():
    code, _, err, _ = _run_check([ci_runs(plugin_test="failure", app_ci="absent")], wait_all=True, start_grace=0)
    assert code == release_ci.NOT_FINISHED and "no run on" in err


def test_a_lookup_that_keeps_failing_refuses_even_mid_wait():
    """Fail closed: losing gh or the network never counts as CI passing."""
    boom = release_ci.CiLookupError("gh: not logged in")
    code, out, err, looks = _run_check([boom])
    assert code == release_ci.LOOKUP_FAILED and len(looks) == 3
    assert "could not read the CI runs of" in err and "(3 tries)" in err and "not logged in" in err
    assert out.count("trying again") == 2
    code, _, _, looks = _run_check([ci_runs(app_ci="in_progress"), boom])
    assert code == release_ci.LOOKUP_FAILED and len(looks) == 4


def test_a_passing_blip_does_not_end_the_wait():
    """Two failed lookups in a row are retried (at most 15 s apart), and a good one resets the count."""
    boom = release_ci.CiLookupError("connection reset")
    looks_seq = [ci_runs(app_ci="in_progress"), boom, boom, ci_runs(app_ci="in_progress"), boom, boom, ci_runs()]
    code, _, _, looks = _run_check(looks_seq)
    assert code == release_ci.PASSED and len(looks) == 7


def test_the_newest_run_of_a_workflow_decides():
    old = {**ci_runs(plugin_test="failure")[0], "createdAt": "2026-12-10T11:00:00Z", "databaseId": 900}
    runs = [old, *ci_runs()]
    assert release_ci.latest_runs(runs, ["plugin-test"])["plugin-test"].conclusion == "success"  # type: ignore[union-attr]
    newer_failure = {**old, "createdAt": "2026-12-10T13:00:00Z"}
    picked = release_ci.latest_runs([*ci_runs(), newer_failure], ["plugin-test"])["plugin-test"]
    assert picked is not None and picked.conclusion == "failure"
    older_listed_last = release_ci.latest_runs([*ci_runs(), old], ["plugin-test"])["plugin-test"]
    assert older_listed_last is not None and older_listed_last.conclusion == "success"


def test_other_workflows_and_odd_fields_are_tolerated():
    runs = [
        {"workflowName": "e2e-self-update", "status": "completed", "conclusion": "failure"},
        {"workflowName": "contract", "status": None, "conclusion": None, "databaseId": "x"},
    ]
    got = release_ci.latest_runs(runs, ["contract", "app-ci"])
    assert set(got) == {"contract", "app-ci"} and got["app-ci"] is None
    contract = got["contract"]
    assert contract is not None and contract.run_id == 0 and contract.status == ""
    assert release_ci.Gate(contract, ()).describe() == "unknown status"
    jobs = release_ci.parse_jobs([{"name": None, "status": "completed", "conclusion": None, "steps": []}])
    assert jobs == (release_ci.Job("", "completed", ""),)
    done = release_ci.Gate(release_ci.Run("contract", "completed", "", 1, "", ""), jobs)
    assert done.describe() == "no conclusion" and not done.passed and done.unfinished and not done.failed


@pytest.mark.parametrize("conclusion", ["success", "failure", "cancelled"])
def test_a_run_without_an_id_is_a_failed_lookup(conclusion):
    """Its jobs can't be asked for, so whatever its conclusion, nothing about it is known: fail closed."""
    runs = [{**r, "databaseId": None} if r["workflowName"] == "contract" else r for r in ci_runs(contract=conclusion)]
    got, _, err, looks = _run_check([runs])
    assert got == release_ci.LOOKUP_FAILED and len(looks) == 3
    assert "gh listed a contract run without an id" in err and "gh run rerun" not in err


def test_the_summary_is_one_markdown_line_per_workflow(tmp_path):
    summary = tmp_path / "ci-summary.md"
    _run_check([ci_runs(plugin_test="failure")], summary_out=summary)
    lines = summary.read_text(encoding="utf-8").splitlines()
    assert [line.split(":")[0] for line in lines] == [f"- {name}" for name in REQUIRED_CI]
    assert lines[0] == "- plugin-test: failure (https://github.com/Raven-Scout/Scout/actions/runs/1001)"


def _completed(returncode=0, stdout="", stderr=""):
    return subprocess.CompletedProcess(args=[], returncode=returncode, stdout=stdout, stderr=stderr)


def test_fetch_runs_asks_gh_for_the_exact_commit():
    seen: list[list[str]] = []

    def runner(cmd, **kwargs):
        seen.append(cmd)
        return _completed(stdout=json.dumps(ci_runs()))

    assert release_ci.fetch_runs("Raven-Scout/Scout", SHA, runner=runner) == ci_runs()
    assert seen[0][:7] == ["gh", "run", "list", "--repo", "Raven-Scout/Scout", "--commit", SHA]
    assert "workflowName,status,conclusion" in " ".join(seen[0])


@pytest.mark.parametrize(
    ("runner", "message"),
    [
        (lambda cmd, **kw: (_ for _ in ()).throw(FileNotFoundError("gh")), "could not run gh"),
        (lambda cmd, **kw: (_ for _ in ()).throw(subprocess.TimeoutExpired(cmd, 120)), "could not run gh"),
        (lambda cmd, **kw: _completed(1, stderr="To get started with GitHub CLI, please run: gh auth login"), "auth"),
        (lambda cmd, **kw: _completed(4), "no output"),
        (lambda cmd, **kw: _completed(stdout="not json"), "not JSON"),
        (lambda cmd, **kw: _completed(stdout='{"runs": []}'), "list of workflow runs"),
        (lambda cmd, **kw: _completed(stdout="[1, 2]"), "list of workflow runs"),
    ],
)
def test_fetch_runs_fails_closed(runner, message):
    with pytest.raises(release_ci.CiLookupError, match=message):
        release_ci.fetch_runs("Raven-Scout/Scout", SHA, runner=runner)


def test_fetch_jobs_asks_gh_for_the_runs_jobs():
    seen: list[list[str]] = []
    jobs = [{"name": "app-ci", "status": "completed", "conclusion": "success", "databaseId": 7}]

    def runner(cmd, **kwargs):
        seen.append(cmd)
        return _completed(stdout=json.dumps({"jobs": jobs}))

    assert release_ci.fetch_jobs("Raven-Scout/Scout", 1004, runner=runner) == jobs
    assert seen == [["gh", "run", "view", "1004", "--repo", "Raven-Scout/Scout", "--json", "jobs"]]


@pytest.mark.parametrize(
    ("runner", "message"),
    [
        (lambda cmd, **kw: (_ for _ in ()).throw(FileNotFoundError("gh")), "could not run gh"),
        (lambda cmd, **kw: _completed(1, stderr="HTTP 404: Not Found"), "404"),
        (lambda cmd, **kw: _completed(stdout="not json"), "not JSON"),
        (lambda cmd, **kw: _completed(stdout="[]"), "jobs of run 1004"),
        (lambda cmd, **kw: _completed(stdout="{}"), "jobs of run 1004"),
        (lambda cmd, **kw: _completed(stdout='{"jobs": [1]}'), "jobs of run 1004"),
    ],
)
def test_fetch_jobs_fails_closed(runner, message):
    with pytest.raises(release_ci.CiLookupError, match=message):
        release_ci.fetch_jobs("Raven-Scout/Scout", 1004, runner=runner)


def _jobs_of(runs):
    return lambda repo, run_id: next(run["_jobs"] for run in runs if run["databaseId"] == run_id)


def test_main_runs_the_check_and_writes_the_summary(tmp_path, monkeypatch, capsys):
    runs = ci_runs(app_ci="failure")
    monkeypatch.setattr(release_ci, "fetch_runs", lambda repo, sha: runs)
    monkeypatch.setattr(release_ci, "fetch_jobs", _jobs_of(runs))
    summary = tmp_path / "s.md"
    argv = ["--repo", "Raven-Scout/Scout", "--sha", SHA, "--event", "push", "--timeout", "0"]
    argv += ["--summary-out", str(summary)]
    argv += [x for name in (*REQUIRED_CI, "contract") for x in ("--require", name)]  # a repeat is harmless
    assert release_ci.main(argv) == release_ci.FAILED
    assert "app-ci (failure)" in capsys.readouterr().err
    assert len(summary.read_text(encoding="utf-8").splitlines()) == len(REQUIRED_CI)


@pytest.mark.parametrize("sha", ["", "main", "HEAD", "A3C97F8C", "abc"])
def test_main_wants_a_commit_id(sha):
    with pytest.raises(SystemExit) as exc:
        release_ci.main(["--repo", "Raven-Scout/Scout", "--sha", sha, "--require", "plugin-test"])
    assert exc.value.code == 2


def test_main_needs_a_required_workflow():
    with pytest.raises(SystemExit):
        release_ci.main(["--repo", "Raven-Scout/Scout", "--sha", SHA])


def test_check_defaults_to_gh(monkeypatch):
    runs = ci_runs(xcode_27="failure")
    monkeypatch.setattr(release_ci, "fetch_runs", lambda repo, sha: runs)
    monkeypatch.setattr(release_ci, "fetch_jobs", _jobs_of(runs))  # and to ADVISORY_JOBS
    out = io.StringIO()
    code = release_ci.check(
        "Raven-Scout/Scout", SHA, REQUIRED_CI, timeout=0, interval=0, start_grace=0, out=out, err=io.StringIO()
    )
    assert code == release_ci.PASSED
