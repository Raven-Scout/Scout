"""The reruns in tests/conftest.py, run as CI runs them: ``@pytest.mark.flaky`` and ``--retry-failed-once``.

CI runs the suite under pytest-xdist, where the rerun happens in a worker and
the summary prints in the controller. A quarantined rerun, and a test that
passed only on its retry, must still show up there, or a flake goes unseen
(#921).
"""

from __future__ import annotations

import subprocess
import sys
import xml.etree.ElementTree as ET
from pathlib import Path

import pytest

from tests import conftest

ENGINE = Path(__file__).resolve().parents[2]

_TESTS = """
import pytest
from pathlib import Path

ROOT = Path({root!r})


def _fails_first_time(name):
    marker = ROOT / name
    if not marker.exists():
        marker.write_text("failed once")
        assert False, "first attempt fails"


@pytest.mark.flaky(reruns=2, issue="https://github.com/example-org/repo/issues/1")
def test_fails_once_then_passes():
    _fails_first_time("quarantined")


def test_a_flake_with_no_marker():
    _fails_first_time("unmarked")


@pytest.mark.parametrize("n", range(11))
def test_always_fails(n):
    assert False, "broken, not flaky"


def test_z_a_flake_after_the_retries_ran_out():
    _fails_first_time("late")


@pytest.fixture
def breaks_its_teardown_once():
    yield
    _fails_first_time("teardown")


def test_a_broken_teardown_is_reported(breaks_its_teardown_once):
    _fails_first_time("call")


def test_records_a_property_then_flakes(record_property):
    record_property("attempt", "recorded")
    _fails_first_time("recorded")
"""


def _run(tmp_path: Path, *extra: str) -> subprocess.CompletedProcess[str]:
    (tmp_path / "test_reruns.py").write_text(_TESTS.format(root=str(tmp_path)))
    return subprocess.run(
        [sys.executable, "-m", "pytest", "-c", str(ENGINE / "pyproject.toml"), "--rootdir", str(tmp_path),
         "-p", "tests.conftest", "-p", "no:cacheprovider", *extra, str(tmp_path / "test_reruns.py")],
        cwd=ENGINE, capture_output=True, text=True,
        # A hang guard: a run takes ~3 s here, 27-55 s on a loaded macOS CI runner, and over 120 s twice (#921).
        timeout=600,
    )  # fmt: skip


@pytest.mark.parametrize("extra", [(), ("-n", "2")], ids=["serial", "xdist"])
def test_a_quarantined_rerun_is_listed_in_the_summary(tmp_path: Path, extra: tuple[str, ...]) -> None:
    r = _run(tmp_path, *extra, "-k", "fails_once")
    assert r.returncode == 0, r.stdout + r.stderr
    assert "1 passed" in r.stdout
    assert "quarantined flaky reruns" in r.stdout
    assert "test_fails_once_then_passes attempt 1/3: AssertionError: first attempt fails" in r.stdout
    assert "issues/1" in r.stdout


def test_without_the_option_a_failed_test_is_not_retried(tmp_path: Path) -> None:
    r = _run(tmp_path, "-k", "no_marker")
    assert r.returncode == 1, r.stdout + r.stderr
    assert "1 failed" in r.stdout
    assert "flaky:" not in r.stdout


@pytest.mark.parametrize("extra", [(), ("-n", "2")], ids=["serial", "xdist"])
def test_a_test_that_passes_on_its_retry_is_named_flaky_and_passes(tmp_path: Path, extra: tuple[str, ...]) -> None:
    report, junit = tmp_path / "out" / "flaky.md", tmp_path / "junit.xml"
    r = _run(
        tmp_path, *extra, "-k", "flake_with_no_marker", "--retry-failed-once", f"--flaky-report={report}",
        f"--junitxml={junit}",
    )  # fmt: skip
    assert r.returncode == 0, r.stdout + r.stderr
    assert "1 passed" in r.stdout
    assert "flaky: failed, then passed on a retry" in r.stdout
    line = "test_reruns.py::test_a_flake_with_no_marker`: AssertionError: first attempt fails assert False"
    assert report.read_text().splitlines() == [f"- `{line}"]
    (case,) = ET.parse(junit).getroot().iter("testcase")
    props = {p.get("name"): p.get("value") for p in case.iter("property")}
    assert props["flaky"] == "test_reruns.py::test_a_flake_with_no_marker"
    assert props["flaky-first-failure"] == "AssertionError: first attempt fails assert False"


def test_a_flakes_reason_is_one_line_with_the_failures_end_not_only_its_start() -> None:
    """A regex mismatch's first line, or a traceback's, says nothing about what happened (#921)."""
    mismatch = "AssertionError: Regex pattern did not match.\n  Expected regex: 'a'\n  Actual message: 'b'"
    assert conftest._reason(mismatch) == (
        "AssertionError: Regex pattern did not match. Expected regex: 'a' Actual message: 'b'"
    )
    long = conftest._reason("Traceback (most recent call last):\n" + "  File x\n" * 200 + "KeyError: 'pid'")
    assert len(long) == 300
    assert long.startswith("Traceback (most recent call last): File x") and long.endswith("File x KeyError: 'pid'")


def test_a_test_that_fails_twice_fails_and_retries_stop_after_the_limit(tmp_path: Path) -> None:
    """Serial, so the order is fixed: the 11 broken tests use up the process's 10 retries, so the last flake gets
    none and fails. A broken change fails its tests once more each, not the whole suite twice over."""
    report = tmp_path / "flaky.md"
    r = _run(tmp_path, "-k", "always or after", "--retry-failed-once", f"--flaky-report={report}")
    assert r.returncode == 1, r.stdout + r.stderr
    assert "12 failed" in r.stdout
    assert "flaky:" not in r.stdout
    assert report.read_text() == ""
    # A retry would have passed it (its marker file exists after the first try), so failing means it got none.
    failed = [line for line in r.stdout.splitlines() if line.startswith("FAILED ")]
    assert len(failed) == 12
    # The short summary adds " - <message>" only on CI (the CI variable) or with -vv, so match the node id alone.
    assert "test_reruns.py::test_z_a_flake_after_the_retries_ran_out" in failed[-1]
    assert (tmp_path / "late").exists()


def test_an_attempt_whose_teardown_failed_too_is_not_retried(tmp_path: Path) -> None:
    """A retry would drop the first attempt's reports, its teardown error with them: the attempt is reported."""
    report = tmp_path / "flaky.md"
    r = _run(tmp_path, "-k", "broken_teardown", "--retry-failed-once", f"--flaky-report={report}")
    assert r.returncode == 1, r.stdout + r.stderr
    assert "1 failed" in r.stdout and "1 error" in r.stdout
    assert "flaky:" not in r.stdout
    assert report.read_text() == ""


def test_a_flakes_junit_properties_are_its_passing_attempts_only(tmp_path: Path) -> None:
    junit = tmp_path / "junit.xml"
    r = _run(tmp_path, "-k", "records_a_property", "--retry-failed-once", f"--junitxml={junit}")
    assert r.returncode == 0, r.stdout + r.stderr
    (case,) = ET.parse(junit).getroot().iter("testcase")
    names = [p.get("name") for p in case.iter("property")]
    assert names == ["attempt", "flaky", "flaky-first-failure"]
