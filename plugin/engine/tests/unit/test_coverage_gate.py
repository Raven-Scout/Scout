"""The coverage floor must fail CI whenever the total is below it.

pytest-cov prints ``FAIL Required test coverage of 98.0% not reached`` from the
raw total, but decides the exit code with coverage's ``should_fail_under``,
which first rounds the total to ``[tool.coverage.report] precision`` digits.
Left at coverage's default of 0, a 97.82% total rounds to 98 and exits 0 while
the log says FAIL, and a 97.44% total rounds to 97 and exits 1 — so the
required ``plugin-test`` gate let some sub-floor merges through and blocked
others. These tests pin the config and the CI steps so the floor is enforced
deterministically.
"""

from __future__ import annotations

import tomllib
from pathlib import Path
from typing import Any

import pytest
import yaml
from coverage.results import should_fail_under

ENGINE = Path(__file__).resolve().parents[2]
WORKFLOW = ENGINE.parents[1] / ".github" / "workflows" / "plugin-test.yml"


def _report_config() -> dict[str, Any]:
    pyproject = tomllib.loads((ENGINE / "pyproject.toml").read_text(encoding="utf-8"))
    report: dict[str, Any] = pyproject["tool"]["coverage"]["report"]
    return report


def test_total_just_under_the_floor_fails() -> None:
    report = _report_config()
    floor = float(report["fail_under"])
    precision = int(report.get("precision", 0))

    # 0.01pp under the floor — e.g. 97.99% against 98 — must be a failure,
    # not rounded up onto the floor.
    assert should_fail_under(floor - 0.01, floor, precision)
    assert not should_fail_under(floor, floor, precision)


def test_main_regression_total_fails() -> None:
    # The total main actually shipped with (ebc8d5e, 128bbba) while green.
    report = _report_config()
    assert should_fail_under(97.82, float(report["fail_under"]), int(report.get("precision", 0)))


def _workflow() -> dict[str, Any]:
    if not WORKFLOW.exists():
        pytest.skip("plugin-test.yml only exists in a Raven-Scout/Scout checkout")
    workflow: dict[str, Any] = yaml.safe_load(WORKFLOW.read_text(encoding="utf-8"))
    return workflow


def _test_job() -> dict[str, Any]:
    job: dict[str, Any] = _workflow()["jobs"]["test"]
    return job


def _masks(step: dict[str, Any]) -> list[str]:
    run = str(step.get("run", ""))
    return [m for m in ("|| true", "|| :", "|| exit 0", "set +e") if m in run]


def test_the_coverage_jobs_are_both_parts_of_one_leg_with_the_tui_installed() -> None:
    legs = _test_job()["strategy"]["matrix"]["include"]
    covered = [leg for leg in legs if leg.get("coverage")]
    # One leg, split into the suite's two parts (tests/_suite_parts.py, #933):
    # together they measure what the one job measured before.
    assert sorted(leg["part"] for leg in covered) == ["gate", "rest"]
    assert len({(leg["os"], leg["python"], leg["extras"]) for leg in covered}) == 1
    # Without [full], every scout/tui test importorskips textual and the total
    # drops ~3 points under the floor.
    assert "full" in covered[0]["extras"].split(",")


def test_each_coverage_job_collects_the_whole_of_its_part_and_keeps_it() -> None:
    job = _test_job()
    assert not job.get("continue-on-error"), "the test job must fail when a test does"
    steps = job["steps"]
    assert not [s for s in steps if "coverage report" in str(s.get("run", ""))], "the floor is the coverage job's"
    # Every pytest step collecting coverage appends after the first, so the
    # kept data is the whole part's.
    cov_steps = [s for s in steps if "--cov" in str(s.get("run", ""))]
    assert len(cov_steps) == 2
    assert "--cov-append" not in cov_steps[0]["run"] and "--cov-append" in cov_steps[1]["run"]
    for s in cov_steps:
        assert not s.get("continue-on-error")
        assert not _masks(s), f"coverage step masks pytest's exit code with {_masks(s)}"
    names = [s.get("name") for s in steps]
    keep, upload = steps[names.index("Keep coverage data")], steps[names.index("Upload coverage data")]
    assert all(steps.index(s) < steps.index(keep) < steps.index(upload) for s in cov_steps)
    assert keep["if"] == upload["if"] == "matrix.coverage"
    assert 'mv .coverage "$RUNNER_TEMP/coverage/coverage-$SUITE_PART.data"' in keep["run"]
    assert upload["with"]["name"] == "coverage-data-${{ matrix.part }}"
    assert upload["with"]["if-no-files-found"] == "error"


def test_the_coverage_floor_checks_both_parts_combined_and_fails_the_job() -> None:
    job = _workflow()["jobs"]["coverage"]
    assert job["needs"] == "test"
    assert job["if"] == "needs.test.result == 'success'"
    assert not job.get("continue-on-error")
    steps = job["steps"]
    download = next(s for s in steps if str(s.get("uses", "")).startswith("actions/download-artifact@"))
    assert download["with"]["pattern"] == "coverage-data-*"
    names = [s.get("name") for s in steps]
    combine, floor = steps[names.index("Combine both parts")], steps[names.index("Coverage floor")]
    assert steps.index(download) < steps.index(combine) < steps.index(floor)
    # Both parts must be there: a combine of one part would check the floor on
    # half the suite.
    assert "for part in rest gate; do" in combine["run"] and "exit 1" in combine["run"]
    data = '"$RUNNER_TEMP/coverage/coverage-rest.data" "$RUNNER_TEMP/coverage/coverage-gate.data"'
    assert f".venv/bin/coverage combine {data}" in combine["run"]
    assert floor["run"] == ".venv/bin/coverage report"
    for s in (combine, floor):
        assert not s.get("continue-on-error") and "if" not in s
        assert not _masks(s), f"{s['name']} masks its exit code with {_masks(s)}"


def test_coverage_gate_needs_the_test_and_coverage_jobs() -> None:
    needs = _workflow()["jobs"]["plugin-test"]["needs"]
    assert "test" in needs and "coverage" in needs
