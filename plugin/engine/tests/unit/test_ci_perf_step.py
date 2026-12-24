"""CI's serial perf step must not spend its time deleting the parallel step's temp tree.

Both pytest steps of ``plugin-test`` run on one runner. Left to pytest's default
temp folder, the perf session ends by removing the suite's ``pytest-N`` folder
(3.6 GB, ~760k entries): 55-140 s per leg, more than the perf tests take. A
session given ``--basetemp`` removes nothing but its own folder.
"""

from __future__ import annotations

import re
import subprocess
import sys
from pathlib import Path

import pytest
import yaml

ENGINE = Path(__file__).resolve().parents[2]
WORKFLOW = ENGINE.parents[1] / ".github" / "workflows" / "plugin-test.yml"


def _pytest_runs() -> list[str]:
    if not WORKFLOW.exists():
        pytest.skip("plugin-test.yml only exists in a Raven-Scout/Scout checkout")
    steps = yaml.safe_load(WORKFLOW.read_text(encoding="utf-8"))["jobs"]["test"]["steps"]
    return [str(s["run"]) for s in steps if "bin/pytest" in str(s.get("run", ""))]


def test_the_perf_step_has_a_temp_folder_of_its_own() -> None:
    parallel, perf = _pytest_runs()
    assert '-m "not perf"' in parallel and "-m perf " in perf
    assert '--basetemp="$RUNNER_TEMP/' in perf
    # conftest.py leaves out the files that can't hold a perf test only for exactly this expression.
    assert perf.count(" -m ") == 1
    # The suite itself stays on pytest's default: xdist workers share its numbered folder.
    assert "--basetemp" not in parallel


def _collected(*args: str) -> set[str]:
    done = subprocess.run(
        [sys.executable, "-m", "pytest", "--collect-only", "-q", "-p", "no:cacheprovider", "-p", "no:xdist", *args],
        cwd=ENGINE, capture_output=True, text=True, timeout=300,
    )  # fmt: skip
    assert done.returncode == 0, done.stdout + done.stderr
    return {line for line in done.stdout.splitlines() if "::" in line and not line.startswith(("SKIPPED", "ERROR"))}


def test_every_perf_test_is_in_a_file_the_perf_step_collects() -> None:
    """``-m perf`` skips the files that don't spell ``perf``; ``-m "perf or perf"`` picks the same tests from all.

    The files are read here rather than the whole suite collected twice: a marker reaches a test only through its
    own file or a conftest.py, and no conftest.py adds one.
    """
    marks = [p for p in (ENGINE / "tests").rglob("*.py") if re.search(r"\bmark\.perf\b", p.read_text("utf-8"))]
    assert len(marks) >= 10
    for path in marks:
        assert path.name.startswith("test_"), f"{path}: a perf marker outside a test file"
    files = [str(p.relative_to(ENGINE)) for p in marks]
    plain = [str(p.relative_to(ENGINE)) for p in (ENGINE / "tests" / "smoke").glob("test_*.py")]
    assert _collected("-m", "perf", *files, *plain) == _collected("-m", "perf or perf", *files, *plain)


def test_a_file_that_names_no_perf_test_is_not_collected_by_the_perf_step_alone(tmp_path: Path) -> None:
    from tests import conftest

    class Config:
        def __init__(self, **options: str) -> None:
            self.options = options

        def getoption(self, name: str, default: str | None = None) -> str | None:
            return self.options.get(name, default)

    plain, marked = tmp_path / "test_plain.py", tmp_path / "test_marked.py"
    plain.write_text("def test_a(): pass\n")
    marked.write_text("import pytest\n\n@pytest.mark.perf\ndef test_b(): pass\n")
    ignored = conftest.pytest_ignore_collect
    assert ignored(plain, Config(markexpr="perf")) is True  # type: ignore[arg-type]
    assert ignored(marked, Config(markexpr="perf")) is None  # type: ignore[arg-type]
    for expression in ("", "not perf", "perf or slow"):
        assert ignored(plain, Config(markexpr=expression)) is None  # type: ignore[arg-type]
