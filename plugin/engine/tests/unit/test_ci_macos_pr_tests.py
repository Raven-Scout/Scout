"""`.github/scripts/macos_pr_tests.py`: which tests plugin-test's macOS leg runs on a pull request.

The plugin only loads on that leg, where nothing else could notice it keeping too little, so the rules
are pinned here against a small project of their own, collected by a real pytest, and the workflow's
own shell is run with stand-ins for pytest.
"""

from __future__ import annotations

import os
import re
import shutil
import subprocess
import sys
import sysconfig
from pathlib import Path

import pytest
import yaml

REPO = Path(__file__).resolve().parents[4]
SCRIPTS = REPO / ".github" / "scripts"
PLUGIN = SCRIPTS / "macos_pr_tests.py"
WORKFLOW = REPO / ".github" / "workflows" / "plugin-test.yml"

UNIT = '''
"""Plain tests, and tests that each name the platform one way."""
import sys
import pytest

BASH = "/bin/bash"
kernel = pytest.mark.skipif(True, reason="needs sandbox-exec")


def run_in_bash(cmd):
    return [BASH, "-c", cmd]


def helper_of_a_helper(cmd):
    return run_in_bash(cmd)


@pytest.fixture
def folded(tmp_path):
    if (tmp_path / "A").exists():
        pytest.skip("needs a case-insensitive disk")
    return tmp_path


@pytest.fixture(autouse=True)
def everywhere():
    assert "launchctl"  # autouse: applies to every test alike, keeps none
    yield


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


def test_uses_a_conftest_fixture_that_names_the_platform(on_a_pty):
    assert on_a_pty


def test_runs_the_hook(tmp_path):
    hook = "prefilter"
    assert hook


def test_uses_a_module_helper_that_names_it():
    assert helper_of_a_helper("true")


SHELLS = ["/bin/sh", "/bin/" + "ba" + "sh"]  # spelled so only the parameter's value names it


@pytest.mark.parametrize("shell", SHELLS)
def test_by_parameter(shell):
    assert shell


CASES = ["ls", "emulate -L zsh; ls"]


def slow_on_a_mac():
    """Prose that says git is slow on macOS is not a platform difference."""
    return 1  # nor is a comment that says so on macOS


def test_uses_a_corpus_that_mentions_it():
    assert all(CASES)


def test_uses_a_helper_whose_docstring_mentions_it():
    assert slow_on_a_mac()


@pytest.mark.parametrize("cmd", CASES)
def test_over_the_corpus(cmd):
    assert cmd


class TestZsh:
    """Words as zsh splits them."""

    def test_in_a_class_that_names_it(self):
        pass
'''

CONFTEST = """
import pytest


@pytest.fixture
def on_a_pty():
    import pty
    return pty
"""

DATED = '''
"""Dates as BSD date prints them: naming the platform here keeps nothing by itself."""
from tests.unit._helpers import in_bsd_date


def test_in_a_file_whose_docstring_names_it():
    pass


def test_uses_an_imported_helper_that_names_it():
    assert in_bsd_date()
'''

HELPERS = """
def in_bsd_date():
    return {"flavour": "BSD", "argv": ["date", "-j"]}
"""

INTEGRATION = """
def test_anything_under_integration():
    pass
"""

KEPT = [
    "test_anything_under_integration",
    "test_by_parameter[/bin/bash]",
    "test_in_a_class_that_names_it",
    "test_named_by_its_skip_reason",
    "test_over_the_corpus[emulate -L zsh; ls]",
    "test_names_a_mac_tool_in_its_body",
    "test_runs_the_hook",
    "test_skips_off_a_mac",
    "test_uses_a_conftest_fixture_that_names_the_platform",
    "test_uses_a_fixture_that_names_the_platform",
    "test_uses_a_module_helper_that_names_it",
    "test_uses_an_imported_helper_that_names_it",
]
# Not kept: test_plain, test_plain_params x2, test_by_parameter[/bin/sh], test_in_a_file_whose_docstring_names_it,
# test_uses_a_corpus_that_mentions_it, test_uses_a_helper_whose_docstring_mentions_it, test_over_the_corpus[ls].
COLLECTED = len(KEPT) + 8


def _project(tmp_path: Path) -> Path:
    root = tmp_path / "project"
    (root / "tests" / "unit").mkdir(parents=True)
    (root / "tests" / "integration").mkdir(parents=True)
    (root / "pytest.ini").write_text("[pytest]\n")
    (root / "tests" / "unit" / "conftest.py").write_text(CONFTEST)
    (root / "tests" / "unit" / "test_mixed.py").write_text(UNIT)
    (root / "tests" / "__init__.py").write_text("")
    (root / "tests" / "unit" / "__init__.py").write_text("")
    (root / "tests" / "integration" / "__init__.py").write_text("")
    (root / "tests" / "unit" / "_helpers.py").write_text(HELPERS)
    (root / "tests" / "unit" / "test_dated.py").write_text(DATED)
    (root / "tests" / "integration" / "test_whole.py").write_text(INTEGRATION)
    return root


def _clean_env() -> dict[str, str]:
    return {k: v for k, v in os.environ.items() if not k.startswith(("PYTEST_", "COV_", "PYTHONPATH"))}


def _run(python: str, root: Path, *args: str, env: dict[str, str]) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        [python, "-m", "pytest", "tests", "-p", "macos_pr_tests", "-p", "no:cacheprovider", "-p", "no:cov", *args],
        cwd=root, env=env, capture_output=True, text=True, timeout=180,
    )  # fmt: skip


def _on_pythonpath(root: Path, *args: str) -> subprocess.CompletedProcess[str]:
    return _run(sys.executable, root, "-p", "no:xdist", *args, env={**_clean_env(), "PYTHONPATH": str(SCRIPTS)})


def test_keeps_only_what_can_differ_on_a_mac(tmp_path):
    root = _project(tmp_path)
    counts, explain = tmp_path / "counts.txt", tmp_path / "explain.tsv"
    proc = _on_pythonpath(
        root, "--collect-only", "-q", "--macos-pr-min-kept=1", f"--macos-pr-counts={counts}",
        f"--macos-pr-explain={explain}",
    )  # fmt: skip
    assert proc.returncode == 0, proc.stdout + proc.stderr
    names = sorted(line.split("::")[-1] for line in proc.stdout.splitlines() if "::" in line)
    assert names == sorted(KEPT)
    assert counts.read_text().split() == [str(len(KEPT)), str(COLLECTED)]
    why = dict(line.split("\t") for line in explain.read_text().splitlines())
    assert why["tests/integration/test_whole.py::test_anything_under_integration"] == "folder"
    assert why["tests/unit/test_dated.py::test_uses_an_imported_helper_that_names_it"] == "source test uses in_bsd_date"
    assert (
        why["tests/unit/test_mixed.py::test_uses_a_module_helper_that_names_it"]
        == "source test uses helper_of_a_helper"
    )
    assert why["tests/unit/test_mixed.py::test_by_parameter[/bin/bash]"] == "params '/bin/bash'"
    assert why["tests/unit/test_mixed.py::test_uses_a_conftest_fixture_that_names_the_platform"] == (
        "source fixture on_a_pty 'pty'"
    )


def test_keeping_fewer_than_the_floor_fails(tmp_path):
    proc = _on_pythonpath(_project(tmp_path), "--collect-only", "-q", f"--macos-pr-min-kept={len(KEPT) + 1}")
    assert proc.returncode != 0
    assert f"kept {len(KEPT)} of {COLLECTED} tests, under the floor of {len(KEPT) + 1}" in proc.stdout + proc.stderr


def test_the_default_floor_fails_a_project_this_small(tmp_path):
    proc = _on_pythonpath(_project(tmp_path), "--collect-only", "-q")
    assert proc.returncode != 0
    assert "under the floor of 2000" in proc.stdout + proc.stderr


@pytest.fixture
def ci_venv(tmp_path: Path) -> Path:
    """A venv that finds the plugin in its own site-packages, as the workflow's copy leaves it."""
    pytest.importorskip("xdist")  # CI's venv has it ([dev]); a bare local venv may not
    venv = tmp_path / "venv"
    subprocess.run([sys.executable, "-m", "venv", "--without-pip", str(venv)], check=True, timeout=120)
    python = venv / "bin" / "python"
    purelib = subprocess.run(
        [str(python), "-c", "import sysconfig; print(sysconfig.get_paths()['purelib'])"],
        check=True, capture_output=True, text=True,
    ).stdout.strip()  # fmt: skip
    shutil.copy(PLUGIN, purelib)
    # pytest and xdist come from the venv this test runs in; the plugin does not.
    (Path(purelib) / "parent.pth").write_text(sysconfig.get_paths()["purelib"] + "\n")
    return python


def test_under_xdist_from_site_packages_every_worker_keeps_the_same_tests(tmp_path, ci_venv):
    root = _project(tmp_path)
    counts = tmp_path / "counts.txt"
    proc = _run(
        str(ci_venv), root, "-n", "2", "--macos-pr-min-kept=1", f"--macos-pr-counts={counts}", "-q",
        env=_clean_env(),
    )  # fmt: skip
    assert proc.returncode == 0, proc.stdout + proc.stderr
    assert counts.read_text().split() == [str(len(KEPT)), str(COLLECTED)]


def test_under_xdist_from_site_packages_the_floor_fails_the_run(tmp_path, ci_venv):
    proc = _run(str(ci_venv), _project(tmp_path), "-n", "2", "-q", env=_clean_env())
    assert proc.returncode != 0, proc.stdout + proc.stderr
    assert "under the floor of 2000" in proc.stdout + proc.stderr


def _workflow() -> dict:
    return yaml.safe_load(WORKFLOW.read_text())


def _pytest_step() -> dict:
    steps = _workflow()["jobs"]["test"]["steps"]
    return next(s for s in steps if s.get("name") == "Pytest (parallel)")


def test_the_workflow_loads_it_only_on_a_macos_pull_request():
    step = _pytest_step()
    assert step["env"]["MACOS_PR"] == "${{ runner.os == 'macOS' && github.event_name == 'pull_request' }}"
    assert re.search(
        r'if \[ "\$MACOS_PR" = true \]; then\n\s+cp \.\./\.\./\.github/scripts/macos_pr_tests\.py ', step["run"]
    )
    assert "set -- -p macos_pr_tests --macos-pr-counts=" in step["run"]
    # Not through PYTHONPATH: the suite's subprocesses would inherit it.
    assert "PYTHONPATH" not in step["run"] and "PYTHONPATH" not in str(step["env"])


def _run_step(tmp_path: Path, pytest_stub: str, macos_pr: str = "true") -> subprocess.CompletedProcess[str]:
    """Run the step's shell in a stand-in checkout, with ${{ }} filled in as on the macOS leg."""
    engine = tmp_path / "plugin" / "engine"
    (engine / ".venv" / "bin").mkdir(parents=True)
    (tmp_path / ".github" / "scripts").mkdir(parents=True)
    shutil.copy(PLUGIN, tmp_path / ".github" / "scripts")
    site = tmp_path / "site"
    site.mkdir()
    python = engine / ".venv" / "bin" / "python"
    python.write_text(f"#!/bin/sh\necho '{site}'\n")
    stub = engine / ".venv" / "bin" / "pytest"
    stub.write_text("#!/bin/sh\n" + pytest_stub)
    for f in (python, stub):
        f.chmod(0o755)
    runner_temp = tmp_path / "rt"
    runner_temp.mkdir()
    script = _pytest_step()["run"].replace("${{ matrix.workers }}", "6")
    script = re.sub(r"\$\{\{ matrix\.coverage[^}]*\}\}", "", script)
    assert "${{" not in script
    env = {**_clean_env(), "MACOS_PR": macos_pr, "RUNNER_TEMP": str(runner_temp)}
    proc = subprocess.run(["bash", "-e", "-c", script], cwd=engine, env=env, capture_output=True, text=True, timeout=60)
    if macos_pr == "true":
        assert (site / "macos_pr_tests.py").is_file()
    return proc


WRITES_COUNTS = 'for a; do case "$a" in --macos-pr-counts=*) echo "3000 31000" > "${a#*=}";; esac; done\nexit 0\n'


def test_the_step_passes_when_the_plugin_wrote_its_counts(tmp_path):
    proc = _run_step(tmp_path, WRITES_COUNTS)
    assert proc.returncode == 0, proc.stdout + proc.stderr


def test_the_step_fails_when_the_plugin_wrote_nothing(tmp_path):
    proc = _run_step(tmp_path, "exit 0\n")
    assert proc.returncode == 1
    assert "macos_pr_tests wrote no counts" in proc.stdout


def test_the_step_on_other_legs_asks_for_no_counts(tmp_path):
    proc = _run_step(tmp_path, 'case "$*" in *macos_pr*) exit 9;; esac\nexit 0\n', macos_pr="false")
    assert proc.returncode == 0, proc.stdout + proc.stderr


def _filter_alternatives() -> list[str]:
    pattern = re.search(r"changed-paths\.sh '\^\((.+)\)'", WORKFLOW.read_text())
    assert pattern
    alts, depth, cur = [], 0, ""
    for ch in pattern.group(1):
        if ch == "|" and depth == 0:
            alts.append(cur)
            cur = ""
            continue
        depth += {"(": 1, ")": -1}.get(ch, 0)
        cur += ch
    return [*alts, cur]


# One path per alternative of the `changes` filter; each must also start a push run.
FILTERED = [
    "plugin/engine/scout/cli.py",
    ".claude-plugin/marketplace.json",
    "scripts/release.sh",
    "apps/macos/Scout.xcodeproj/project.pbxproj",
    ".github/workflows/plugin-test.yml",
    ".github/scripts/macos_pr_tests.py",
    ".github/scripts/changed-paths.sh",
]
ALSO_FILTERED = [
    ".github/workflows/rerun-unacquired.yml",
    ".github/scripts/rerun_unacquired.py",
    ".github/scripts/version-bump-only.sh",
]


def _glob(pattern: str) -> re.Pattern[str]:
    out = ""
    i = 0
    while i < len(pattern):
        if pattern.startswith("**", i):
            out += ".*"
            i += 2
        elif pattern[i] == "*":
            out += "[^/]*"
            i += 1
        else:
            out += re.escape(pattern[i])
            i += 1
    return re.compile(out + r"\Z")


def test_every_path_a_pull_request_runs_for_also_runs_the_push_after_the_merge():
    alts = _filter_alternatives()
    assert len(alts) == len(FILTERED), f"a new alternative in the changes filter needs a path here: {alts}"
    for alt, path in zip(alts, FILTERED, strict=True):
        assert re.match(f"^({alt})", path), (alt, path)
    push_paths = _workflow()[True]["push"]["paths"]  # YAML reads the `on:` key as True
    for path in FILTERED + ALSO_FILTERED:
        assert re.match(f"^({'|'.join(alts)})", path), path
        assert any(_glob(p).match(path) for p in push_paths), f"{path}: the push to main would not run plugin-test"


def test_the_folders_it_keeps_whole_and_its_extra_files_exist():
    text = PLUGIN.read_text()
    engine = Path(__file__).resolve().parents[2]
    whole = re.search(r"WHOLE_DIRS = \(([^)]*)\)", text)
    extra = re.search(r"EXTRA: tuple\[str, \.\.\.\] = \((.*?)\n\)", text, re.S)
    assert whole and extra
    for folder in re.findall(r'"([^"]+)"', whole.group(1)):
        assert (engine / folder).is_dir(), folder
    for entry in re.findall(r'"([^"]+)"', extra.group(1)):
        file, _, test = entry.partition("::")
        assert (engine / file).is_file(), entry
        if test:
            assert re.search(rf"^def {re.escape(test)}\(", (engine / file).read_text(), re.M), entry
