"""The suite's two parts (tests/_suite_parts.py) and ``--suite-part`` (tests/conftest.py), #933.

CI runs the gate tests and the rest as separate jobs. Together they must run
every test file exactly once, so each pattern must still name a file, and a
file outside the chosen part must be left uncollected while folders and
non-test files are left to pytest.
"""

from __future__ import annotations

import fnmatch
import re
import subprocess
import sys
from pathlib import Path
from types import SimpleNamespace

import pytest
import yaml

from tests import conftest
from tests._suite_parts import GATE_PATTERNS, PARTS, part_of

TESTS = Path(__file__).resolve().parents[1]
WORKFLOW = TESTS.parents[2] / ".github" / "workflows" / "plugin-test.yml"


def _test_files() -> list[Path]:
    return sorted(p for p in TESTS.rglob("test_*.py") if "fixtures" not in p.relative_to(TESTS).parts)


def test_every_gate_pattern_names_a_test_file() -> None:
    names = [p.name for p in _test_files()]
    for pattern in GATE_PATTERNS:
        assert any(fnmatch.fnmatchcase(n, pattern) for n in names), f"{pattern} matches no test file: rename or drop it"


def test_the_parts_split_the_suite_and_neither_is_empty() -> None:
    counts = {part: 0 for part in PARTS}
    for path in _test_files():
        counts[part_of(path)] += 1
    assert set(counts) == {"gate", "rest"}
    assert counts["gate"] >= 50 and counts["rest"] >= 300, counts


@pytest.mark.parametrize(
    ("name", "part"),
    [
        ("test_kb_read_gate_git.py", "gate"),
        ("test_symlink_write_gate.py", "gate"),
        ("test_hooks_write_gate.py", "gate"),
        ("test_run_gate_wrapper_writes.py", "gate"),
        ("test_kb_live_run.py", "gate"),
        ("test_hooks_session_tokens_unsafe_reads.py", "gate"),
        ("test_health_gates.py", "rest"),
        ("test_coverage_gate.py", "rest"),
        ("test_connector_draft_gate.py", "rest"),
        ("test_hook_probe.py", "rest"),
        ("test_suite_parts.py", "rest"),
    ],
)
def test_part_of_goes_by_the_file_name(name: str, part: str) -> None:
    assert part_of(Path("tests/unit") / name) == part
    assert part_of(name) == part


def _config(part: str | None) -> pytest.Config:
    options = {"suite_part": part}
    return SimpleNamespace(getoption=lambda name, default=None: options.get(name, default))  # type: ignore[return-value]


def test_without_a_part_nothing_is_ignored() -> None:
    assert conftest.pytest_ignore_collect(Path("tests/unit/test_kb_read_gate_git.py"), _config(None)) is None
    assert conftest.pytest_ignore_collect(Path("tests/unit/test_cli.py"), _config(None)) is None


def test_a_part_ignores_the_other_parts_test_files_only() -> None:
    gate, rest = Path("tests/unit/test_kb_read_gate_git.py"), Path("tests/unit/test_cli.py")
    assert conftest.pytest_ignore_collect(gate, _config("gate")) is None
    assert conftest.pytest_ignore_collect(rest, _config("gate")) is True
    assert conftest.pytest_ignore_collect(gate, _config("rest")) is True
    assert conftest.pytest_ignore_collect(rest, _config("rest")) is None
    # Folders, helpers and conftests are left to pytest in either part.
    for part in PARTS:
        for path in (
            Path("tests/unit"),
            Path("tests/_suite_parts.py"),
            Path("tests/conftest.py"),
            Path("tests/x.json"),
        ):
            assert conftest.pytest_ignore_collect(path, _config(part)) is None


def test_the_option_takes_only_the_two_parts() -> None:
    proc = subprocess.run(
        [
            sys.executable,
            "-m",
            "pytest",
            "--suite-part=gates",
            "--collect-only",
            "-q",
            "-p",
            "no:cacheprovider",
            __file__,
        ],
        cwd=TESTS.parent,
        capture_output=True,
        text=True,
        timeout=120,
    )
    assert proc.returncode == 4, proc.stdout + proc.stderr
    assert "invalid choice: 'gates'" in proc.stderr


def _workflow() -> dict:
    if not WORKFLOW.exists():
        pytest.skip("plugin-test.yml only exists in a Raven-Scout/Scout checkout")
    return yaml.safe_load(WORKFLOW.read_text(encoding="utf-8"))


def test_every_split_leg_runs_both_parts_and_an_unsplit_leg_runs_everything() -> None:
    legs = _workflow()["jobs"]["test"]["strategy"]["matrix"]["include"]
    parts: dict[tuple[str, str, str], list[str | None]] = {}
    for leg in legs:
        parts.setdefault((leg["os"], leg["python"], leg["extras"]), []).append(leg.get("part"))
    for key, got in parts.items():
        assert sorted(got, key=str) in (["gate", "rest"], [None]), f"{key} runs parts {got}"
    # macOS stays one job: its runners are the scarce ones.
    assert parts[("macos-latest", "3.12", "dev")] == [None]


def test_both_pytest_steps_pass_the_part() -> None:
    steps = _workflow()["jobs"]["test"]["steps"]
    runs = [s for s in steps if "bin/pytest" in str(s.get("run", ""))]
    assert len(runs) == 2
    for step in runs:
        assert step["env"]["SUITE_PART"] == "${{ matrix.part }}"
        assert '.venv/bin/pytest tests/ ${SUITE_PART:+"--suite-part=$SUITE_PART"} ' in step["run"]


@pytest.mark.parametrize(
    ("part", "pytest_exit", "step_exit"),
    [
        ("gate", 5, 0),  # no perf test in the gate part: a pass
        ("rest", 5, 5),  # every perf test deselected where they live: the selection broke
        ("", 5, 5),  # macOS, both parts
        ("gate", 1, 1),
        ("rest", 1, 1),
        ("gate", 0, 0),
        ("rest", 0, 0),
    ],
)
def test_the_perf_step_lets_only_the_gate_part_have_no_perf_tests(
    tmp_path: Path, part: str, pytest_exit: int, step_exit: int
) -> None:
    step = next(s for s in _workflow()["jobs"]["test"]["steps"] if s.get("name") == "Pytest (perf, serial)")
    script = re.sub(r"\$\{\{ matrix\.coverage[^}]*\}\}", "", step["run"])
    assert "${{" not in script
    stub = tmp_path / ".venv" / "bin" / "pytest"
    stub.parent.mkdir(parents=True)
    stub.write_text(f"#!/bin/sh\nexit {pytest_exit}\n")
    stub.chmod(0o755)
    proc = subprocess.run(
        ["bash", "-e", "-c", script],
        cwd=tmp_path,
        env={"PATH": "/usr/bin:/bin", "SUITE_PART": part, "RUNNER_TEMP": str(tmp_path)},
        capture_output=True,
        text=True,
        timeout=30,
    )
    assert proc.returncode == step_exit, proc.stdout + proc.stderr
