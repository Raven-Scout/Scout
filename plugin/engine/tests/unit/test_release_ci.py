"""scout.scripts.release_ci: the CI gate release.sh finalize and rc run before building (#920)."""

from __future__ import annotations

import io
import json
import subprocess

import pytest

from scout.scripts import release_ci
from tests.unit.release_harness import REQUIRED_CI, ci_runs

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
    results, *, timeout=3600.0, interval=60.0, start_grace=300.0, wait_all=False, summary_out=None, event=None
):
    """Run check() over a sequence of `gh run list` results (the last repeats); an exception in it is a failed
    lookup. Returns (code, out, err, looks)."""
    looks: list[tuple[str, str]] = []

    def fetch(repo, sha):
        looks.append((repo, sha))
        item = results[min(len(looks), len(results)) - 1]
        if isinstance(item, Exception):
            raise item
        return item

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
    assert release_ci.latest_runs(runs, ["plugin-test"])["plugin-test"].passed  # type: ignore[union-attr]
    newer_failure = {**old, "createdAt": "2026-12-10T13:00:00Z"}
    picked = release_ci.latest_runs([*ci_runs(), newer_failure], ["plugin-test"])["plugin-test"]
    assert picked is not None and picked.conclusion == "failure"
    older_listed_last = release_ci.latest_runs([*ci_runs(), old], ["plugin-test"])["plugin-test"]
    assert older_listed_last is not None and older_listed_last.passed


def test_other_workflows_and_odd_fields_are_tolerated():
    runs = [
        {"workflowName": "e2e-self-update", "status": "completed", "conclusion": "failure"},
        {"workflowName": "contract", "status": None, "conclusion": None, "databaseId": "x"},
    ]
    got = release_ci.latest_runs(runs, ["contract", "app-ci"])
    assert set(got) == {"contract", "app-ci"} and got["app-ci"] is None
    contract = got["contract"]
    assert contract is not None and contract.run_id == 0 and contract.describe() == "unknown status"
    done = release_ci.Run("contract", "completed", "", 0, "", "")
    assert done.describe() == "no conclusion" and not done.passed and done.unfinished and not done.failed


@pytest.mark.parametrize(
    ("conclusion", "code"), [("failure", release_ci.FAILED), ("cancelled", release_ci.NOT_FINISHED)]
)
def test_a_run_without_a_run_id_has_no_rerun_hint(conclusion, code):
    runs = [{**r, "databaseId": None} if r["workflowName"] == "contract" else r for r in ci_runs(contract=conclusion)]
    got, _, err, _ = _run_check([runs])
    assert got == code and "gh run rerun" not in err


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


def test_main_runs_the_check_and_writes_the_summary(tmp_path, monkeypatch, capsys):
    monkeypatch.setattr(release_ci, "fetch_runs", lambda repo, sha: ci_runs(app_ci="failure"))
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
    monkeypatch.setattr(release_ci, "fetch_runs", lambda repo, sha: ci_runs())
    out = io.StringIO()
    code = release_ci.check(
        "Raven-Scout/Scout", SHA, REQUIRED_CI, timeout=0, interval=0, start_grace=0, out=out, err=io.StringIO()
    )
    assert code == release_ci.PASSED
