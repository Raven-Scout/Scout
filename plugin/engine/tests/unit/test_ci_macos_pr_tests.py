"""`.github/scripts/macos_pr_tests.py`: which tests plugin-test's macOS leg runs on a pull request.

The plugin only loads on that leg, where nothing else could notice it keeping too little, so the rules
are pinned here against a small project of their own, collected by a real pytest.
"""

from __future__ import annotations

import os
import re
import subprocess
import sys
from pathlib import Path

REPO = Path(__file__).resolve().parents[4]
SCRIPTS = REPO / ".github" / "scripts"
WORKFLOW = REPO / ".github" / "workflows" / "plugin-test.yml"

UNIT = '''
import sys
import pytest

kernel = pytest.mark.skipif(True, reason="needs sandbox-exec")


@pytest.fixture
def folded(tmp_path):
    if (tmp_path / "A").exists():
        pytest.skip("needs a case-insensitive disk")
    return tmp_path


def test_plain():
    assert 1 + 1 == 2


@pytest.mark.parametrize("n", [1, 2])
def test_plain_params(n):
    assert n


@pytest.mark.skipif(sys.platform != "darwin", reason="macOS only")
def test_skips_off_a_mac():
    pass


@kernel
def test_named_by_its_skip_reason():
    pass


def test_names_a_mac_tool_in_its_body():
    assert "sandbox-exec"


def test_uses_a_fixture_that_names_the_platform(folded):
    assert folded


def test_runs_the_hook(tmp_path):
    hook = "prefilter"
    assert hook


class TestZsh:
    """Words as zsh splits them."""

    def test_in_a_class_that_names_it(self):
        pass
'''

INTEGRATION = """
def test_anything_under_integration():
    pass
"""


def _collect(tmp_path: Path) -> tuple[list[str], str]:
    (tmp_path / "pytest.ini").write_text("[pytest]\n")
    (tmp_path / "tests" / "unit").mkdir(parents=True)
    (tmp_path / "tests" / "integration").mkdir(parents=True)
    (tmp_path / "tests" / "unit" / "test_mixed.py").write_text(UNIT)
    (tmp_path / "tests" / "integration" / "test_whole.py").write_text(INTEGRATION)
    counts = tmp_path / "counts.txt"
    env = {k: v for k, v in os.environ.items() if not k.startswith(("PYTEST_", "COV_"))}
    env["PYTHONPATH"] = str(SCRIPTS)
    proc = subprocess.run(
        [sys.executable, "-m", "pytest", "tests", "-p", "macos_pr_tests", f"--macos-pr-counts={counts}",
         "--collect-only", "-q", "-p", "no:cacheprovider", "-p", "no:xdist", "-p", "no:cov"],
        cwd=tmp_path, env=env, capture_output=True, text=True, timeout=120,
    )  # fmt: skip
    assert proc.returncode == 0, proc.stdout + proc.stderr
    ids = [line for line in proc.stdout.splitlines() if "::" in line]
    return ids, counts.read_text()


def test_keeps_only_what_can_differ_on_a_mac(tmp_path):
    ids, counts = _collect(tmp_path)
    names = sorted(i.split("::")[-1] for i in ids)
    assert names == [
        "test_anything_under_integration",
        "test_in_a_class_that_names_it",
        "test_named_by_its_skip_reason",
        "test_names_a_mac_tool_in_its_body",
        "test_runs_the_hook",
        "test_skips_off_a_mac",
        "test_uses_a_fixture_that_names_the_platform",
    ]
    # 7 kept of 10 collected: test_plain and both test_plain_params cases go to Ubuntu only.
    assert counts.split() == ["7", "10"]


def test_the_workflow_loads_it_only_on_a_macos_pull_request():
    text = WORKFLOW.read_text()
    assert "MACOS_PR: ${{ runner.os == 'macOS' && github.event_name == 'pull_request' }}" in text
    assert re.search(r'if \[ "\$MACOS_PR" = true \]; then\n\s+cp \.\./\.\./\.github/scripts/macos_pr_tests\.py ', text)
    assert "set -- -p macos_pr_tests --macos-pr-counts=" in text
    # Not through PYTHONPATH: the suite's subprocesses would inherit it.
    step = text.split("- name: Pytest (parallel)")[1].split("- name: Pytest (perf, serial)")[0]
    assert "PYTHONPATH" not in step


def test_a_change_to_it_runs_plugin_test():
    # changed-paths.sh's pattern decides whether a pull request runs this workflow at all.
    pattern = re.search(r"changed-paths\.sh '([^']+)'", WORKFLOW.read_text())
    assert pattern
    assert re.search(pattern.group(1), ".github/scripts/macos_pr_tests.py")


def test_the_folders_it_keeps_whole_exist():
    spec_text = (SCRIPTS / "macos_pr_tests.py").read_text()
    whole = re.search(r"WHOLE_DIRS = \(([^)]*)\)", spec_text)
    assert whole
    engine = Path(__file__).resolve().parents[2]
    for folder in re.findall(r'"([^"]+)"', whole.group(1)):
        assert (engine / folder).is_dir(), folder
