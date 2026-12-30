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
BY_RULE = len(KEPT) - 1  # all but the integration folder's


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
        root, "--collect-only", "-q", "--macos-pr-min-kept=1", "--macos-pr-min-rule-kept=1",
        f"--macos-pr-counts={counts}",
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


def _constant(name: str) -> int:
    found = re.search(rf"^{name} = (\d+)$", PLUGIN.read_text(), re.M)
    assert found, name
    return int(found.group(1))


def test_keeping_fewer_than_the_floor_fails(tmp_path):
    proc = _on_pythonpath(
        _project(tmp_path), "--collect-only", "-q", f"--macos-pr-min-kept={len(KEPT) + 1}",
        "--macos-pr-min-rule-kept=1",
    )  # fmt: skip
    assert proc.returncode != 0
    assert f"kept {len(KEPT)} tests of {COLLECTED}, under the floor of {len(KEPT) + 1}" in proc.stdout + proc.stderr


def test_the_rules_keeping_fewer_than_their_own_floor_fails(tmp_path):
    """The folders and EXTRA alone clear the total floor; the rules must clear theirs too."""
    proc = _on_pythonpath(
        _project(tmp_path), "--collect-only", "-q", "--macos-pr-min-kept=1", f"--macos-pr-min-rule-kept={BY_RULE + 1}"
    )
    assert proc.returncode != 0
    assert (
        f"kept {BY_RULE} tests by the skipif, parameter and source rules of {COLLECTED}, "
        f"under the floor of {BY_RULE + 1}" in proc.stdout + proc.stderr
    )
    ok = _on_pythonpath(
        _project(tmp_path / "again"), "--collect-only", "-q", "--macos-pr-min-kept=1",
        f"--macos-pr-min-rule-kept={BY_RULE}",
    )  # fmt: skip
    assert ok.returncode == 0, ok.stdout + ok.stderr


def test_the_default_floors_fail_a_project_this_small(tmp_path):
    assert _constant("MIN_KEPT") > 4000 and _constant("MIN_RULE_KEPT") > 2000
    proc = _on_pythonpath(_project(tmp_path), "--collect-only", "-q")
    assert proc.returncode != 0
    assert f"under the floor of {_constant('MIN_KEPT')}" in proc.stdout + proc.stderr
    proc = _on_pythonpath(_project(tmp_path / "again"), "--collect-only", "-q", "--macos-pr-min-kept=1")
    assert proc.returncode != 0
    assert f"under the floor of {_constant('MIN_RULE_KEPT')}" in proc.stdout + proc.stderr


SUBJECT_FILES = {"release": "test_release_script.py", "eval": "test_eval_runner.py"}
SUBJECT_TESTS = """
def test_plain_but_about_the_tool():
    pass


def test_a_runner_that_overruns_is_killed_with_its_session_and_not_scored():
    pass  # EXTRA lists this one of the eval runner's by name


def test_zsh():
    pass
"""


@pytest.mark.parametrize(
    ("answer", "whole"),
    [(None, {"release", "eval"}), ("release eval", {"release", "eval"}), ("eval", {"eval"}), ("none", set())],
)
def test_a_subjects_files_run_when_the_pull_request_touches_it(tmp_path, answer, whole):
    root = _project(tmp_path)
    for file in SUBJECT_FILES.values():
        (root / "tests" / "unit" / file).write_text(SUBJECT_TESTS)
    explain = tmp_path / "explain.tsv"
    proc = _on_pythonpath(
        root, "--collect-only", "-q", "--macos-pr-min-kept=1", f"--macos-pr-min-rule-kept={BY_RULE}",
        f"--macos-pr-explain={explain}", *([] if answer is None else [f"--macos-pr-subjects={answer}"]),
    )  # fmt: skip
    assert proc.returncode == 0, proc.stdout + proc.stderr
    why = dict(line.split("\t") for line in explain.read_text().splitlines())
    for subject, file in SUBJECT_FILES.items():
        got = {n.split("::")[-1]: r for n, r in why.items() if f"/{file}::" in n}
        listed = "test_a_runner_that_overruns_is_killed_with_its_session_and_not_scored"
        want = dict.fromkeys(("test_plain_but_about_the_tool", listed, "test_zsh"), f"subject {subject}")
        if subject not in whole:
            want = {}
        if subject == "eval":
            want[listed] = "EXTRA"
        assert got == want
    # Nothing else moves, and a subject's tests never count towards the rules' floor.
    assert len([n for n in why if not any(f"/{f}::" in n for f in SUBJECT_FILES.values())]) == len(KEPT)
    over = _on_pythonpath(
        root, "--collect-only", "-q", "--macos-pr-min-kept=1", f"--macos-pr-min-rule-kept={BY_RULE + 1}"
    )
    assert f"kept {BY_RULE} tests by the skipif" in over.stdout + over.stderr


@pytest.mark.parametrize("answer", ["", "evals", "none eval"])
def test_an_answer_that_names_no_known_subject_fails(tmp_path, answer):
    """An empty one is a step that said nothing, not a pull request that touches nothing."""
    proc = _on_pythonpath(
        _project(tmp_path), "--collect-only", "-q", "--macos-pr-min-kept=1", "--macos-pr-min-rule-kept=1",
        f"--macos-pr-subjects={answer}",
    )  # fmt: skip
    assert proc.returncode != 0
    assert "expected 'none' or some of: release eval" in proc.stdout + proc.stderr


SUBJECTS_SCRIPT = SCRIPTS / "macos-subjects.sh"


def _subjects(tmp_path: Path, *changed: str, event: str = "pull_request", **env: str):
    """What macos-subjects.sh answers for a pull request that changes the files in ``changed``."""
    repo = tmp_path / "repo"
    repo.mkdir()

    def git(*args: str) -> str:
        who = ["-c", "user.name=t", "-c", "user.email=t@example.com", "-c", "commit.gpgsign=false"]
        return subprocess.run(
            ["git", *who, *args], cwd=repo, check=True, capture_output=True, text=True, timeout=60
        ).stdout.strip()

    git("init", "-q")
    git("commit", "-q", "--allow-empty", "-m", "base")
    base = git("rev-parse", "HEAD")
    for rel in changed:
        (repo / rel).parent.mkdir(parents=True, exist_ok=True)
        (repo / rel).write_text("x\n")
    git("add", "-A")
    git("commit", "-q", "--allow-empty", "-m", "change")
    out = tmp_path / "out"
    out.write_text("")
    env = {
        **_clean_env(), "GITHUB_EVENT_NAME": event, "GITHUB_OUTPUT": str(out),
        "BASE_SHA": base, "HEAD_SHA": git("rev-parse", "HEAD"), **env,
    }  # fmt: skip
    proc = subprocess.run([str(SUBJECTS_SCRIPT)], cwd=repo, env=env, capture_output=True, text=True, timeout=60)
    return proc, out.read_text()


@pytest.mark.parametrize(
    ("changed", "answer"),
    [
        (["plugin/engine/scout/kb/read.py", "README.md"], "none"),
        ([], "none"),
        (["scripts/release.sh"], "release"),
        (["scripts/release.sh.md", "docs/scripts/release.sh"], "none"),
        (["apps/macos/scripts/sparkle-release.sh"], "release"),
        (["plugin/engine/scout/scripts/release_ci.py"], "release"),
        (["plugin/engine/tests/unit/release_harness.py"], "release"),
        (["plugin/engine/tests/eval/harness/runner.py"], "eval"),
        (["plugin/engine/tests/unit/test_eval_compare.py"], "eval"),
        (["plugin/templates/run-scout.sh.tmpl"], "eval"),
        (["plugin/scripts/eval.sh", "scripts/release.sh"], "release eval"),
        (["plugin/engine/tests/conftest.py"], "release eval"),
        ([".github/scripts/macos_pr_tests.py"], "release eval"),
        ([".github/workflows/plugin-test.yml"], "release eval"),
    ],
)
def test_the_subjects_a_pull_request_touches(tmp_path, changed, answer):
    proc, out = _subjects(tmp_path, *changed)
    assert proc.returncode == 0, proc.stdout + proc.stderr
    assert out == f"subjects={answer}\n"


def test_anything_but_a_pull_request_touches_every_subject(tmp_path):
    proc, out = _subjects(tmp_path, event="push", BASE_SHA="", HEAD_SHA="")
    assert proc.returncode == 0, proc.stdout + proc.stderr
    assert out == "subjects=release eval\n"


def test_a_diff_that_cannot_be_read_fails_the_subjects_step(tmp_path):
    proc, out = _subjects(tmp_path, BASE_SHA="0" * 40)
    assert proc.returncode != 0
    assert out == ""


def _subject_table() -> dict[str, list[str]]:
    table = re.search(r"^SUBJECTS: [^\n]* = \{\n(.*?)\n\}", PLUGIN.read_text(), re.M | re.S)
    assert table
    return {
        name: re.findall(r'"(tests/[^"]+)"', files)
        for name, files in re.findall(r'^    "(\w+)": \((.*?)\),$', table.group(1), re.M | re.S)
    }


def test_the_plugin_and_the_subjects_script_name_the_same_subjects_and_real_files():
    table = _subject_table()
    script = SUBJECTS_SCRIPT.read_text()
    asked = dict(re.findall(r"^subject (\w+) '([^']+)'$", script, re.M))
    assert list(table) == list(asked) == ["release", "eval"]
    engine = Path(__file__).resolve().parents[2]
    for subject, files in table.items():
        assert files
        for file in files:
            assert (engine / file).is_file(), file
            # A change to a subject's own tests runs them on macOS.
            assert re.match(f"^({asked[subject]})", f"plugin/engine/{file}"), file


FAILS = """
import pytest


def test_plain_and_failing():
    assert False


def test_on_zsh_and_failing():
    assert "zsh" == ""


class TestFailing:
    @pytest.mark.parametrize("n", [1])
    def test_in_a_class(self, n):
        assert not n
"""


def test_reporting_deselects_nothing_and_names_the_failures_it_would_have_missed(tmp_path):
    root = _project(tmp_path)
    (root / "tests" / "unit" / "test_fails.py").write_text(FAILS)
    explain, junit, summary = tmp_path / "explain.tsv", tmp_path / "junit.xml", tmp_path / "summary.md"
    # Default floors: a report run never fails on them.
    run = _on_pythonpath(root, "-q", "--macos-pr-report", f"--macos-pr-explain={explain}", f"--junitxml={junit}")
    assert run.returncode == 1, run.stdout + run.stderr  # the three failures, nothing else
    # Passed and skipped split differently by platform (`test_skips_off_a_mac`),
    # so count what ran: every test of the project plus the three failing ones.
    assert "3 failed" in run.stdout
    assert junit.read_text().count("<testcase ") == COLLECTED + 3
    assert len(explain.read_text().splitlines()) == len(KEPT) + 1
    proc = subprocess.run(
        [sys.executable, str(PLUGIN), "misses", str(explain), str(junit)],
        cwd=root, env={**_clean_env(), "GITHUB_STEP_SUMMARY": str(summary)}, capture_output=True, text=True,
        timeout=60,
    )  # fmt: skip
    assert proc.returncode == 0, proc.stdout + proc.stderr
    errors = [line for line in proc.stdout.splitlines() if line.startswith("::error::")]
    assert [e.split(" ", 1)[0] for e in errors] == [
        "::error::tests/unit/test_fails.py::test_plain_and_failing",
        "::error::tests/unit/test_fails.py::test_in_a_class",
    ]
    assert "add it to EXTRA" in errors[0]
    assert "- `tests/unit/test_fails.py::test_in_a_class`" in summary.read_text()


def test_misses_without_its_files_says_so_and_passes(tmp_path):
    proc = subprocess.run(
        [sys.executable, str(PLUGIN), "misses", str(tmp_path / "none.tsv"), str(tmp_path / "none.xml")],
        cwd=tmp_path, env=_clean_env(), capture_output=True, text=True, timeout=60,
    )  # fmt: skip
    assert proc.returncode == 0
    assert proc.stdout.startswith("::warning::")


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
        str(ci_venv), root, "-n", "2", "--macos-pr-min-kept=1", "--macos-pr-min-rule-kept=1",
        f"--macos-pr-counts={counts}", "-q", env=_clean_env(),
    )  # fmt: skip
    assert proc.returncode == 0, proc.stdout + proc.stderr
    assert counts.read_text().split() == [str(len(KEPT)), str(COLLECTED)]


def test_under_xdist_from_site_packages_the_floor_fails_the_run(tmp_path, ci_venv):
    proc = _run(str(ci_venv), _project(tmp_path), "-n", "2", "-q", env=_clean_env())
    assert proc.returncode != 0, proc.stdout + proc.stderr
    assert f"under the floor of {_constant('MIN_KEPT')}" in proc.stdout + proc.stderr


def _workflow() -> dict:
    return yaml.safe_load(WORKFLOW.read_text())


def _pytest_step() -> dict:
    steps = _workflow()["jobs"]["test"]["steps"]
    return next(s for s in steps if s.get("name") == "Pytest (parallel)")


def test_the_workflow_loads_it_only_on_macos_and_selects_only_on_a_pull_request():
    step = _pytest_step()
    assert step["env"]["MACOS_PR"] == (
        "${{ runner.os == 'macOS' && github.event_name == 'pull_request' && !startsWith(github.head_ref, 'release/') }}"
    )
    assert step["env"]["MACOS_PUSH"] == "${{ runner.os == 'macOS' && github.event_name == 'push' }}"
    assert re.search(r"then\n\s+cp \.\./\.\./\.github/scripts/macos_pr_tests\.py ", step["run"])
    assert "set -- -p macos_pr_tests --macos-pr-counts=" in step["run"]
    assert '--macos-pr-subjects="$MACOS_SUBJECTS"' in step["run"]
    assert step["env"]["MACOS_SUBJECTS"] == "${{ needs.changes.outputs.macos_subjects }}"
    changes = _workflow()["jobs"]["changes"]
    assert changes["outputs"]["macos_subjects"] == "${{ steps.subjects.outputs.subjects }}"
    (asks,) = [s for s in changes["steps"] if s.get("id") == "subjects"]
    assert asks["run"] == ".github/scripts/macos-subjects.sh"
    assert asks["env"] == {
        "BASE_SHA": "${{ github.event.pull_request.base.sha }}",
        "HEAD_SHA": "${{ github.event.pull_request.head.sha }}",
    }
    assert "set -- -p macos_pr_tests --macos-pr-report --macos-pr-explain=" in step["run"]
    # Not through PYTHONPATH: the suite's subprocesses would inherit it.
    assert "PYTHONPATH" not in step["run"] and "PYTHONPATH" not in str(step["env"])


def _run_step(
    tmp_path: Path, pytest_stub: str, macos_pr: str = "true", macos_push: str = "false"
) -> subprocess.CompletedProcess[str]:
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
    env = {**_clean_env(), "MACOS_PR": macos_pr, "MACOS_PUSH": macos_push, "RUNNER_TEMP": str(runner_temp)}
    env["MACOS_SUBJECTS"] = "none"
    proc = subprocess.run(["bash", "-e", "-c", script], cwd=engine, env=env, capture_output=True, text=True, timeout=60)
    if "true" in (macos_pr, macos_push):
        assert (site / "macos_pr_tests.py").is_file()
    return proc


WRITES_COUNTS = 'for a; do case "$a" in --macos-pr-counts=*) echo "3000 31000" > "${a#*=}";; esac; done\nexit 0\n'


def test_the_step_passes_when_the_plugin_wrote_its_counts(tmp_path):
    proc = _run_step(tmp_path, WRITES_COUNTS)
    assert proc.returncode == 0, proc.stdout + proc.stderr


def test_the_step_hands_the_plugin_the_subjects_the_pull_request_touches(tmp_path):
    stub = 'case "$*" in *" --macos-pr-subjects=none "*) ;; *) exit 9;; esac\n' + WRITES_COUNTS
    proc = _run_step(tmp_path, stub)
    assert proc.returncode == 0, proc.stdout + proc.stderr


def test_the_step_fails_when_the_plugin_wrote_nothing(tmp_path):
    proc = _run_step(tmp_path, "exit 0\n")
    assert proc.returncode == 1
    assert "macos_pr_tests wrote no counts" in proc.stdout


def test_the_step_on_other_legs_asks_for_no_counts(tmp_path):
    proc = _run_step(tmp_path, 'case "$*" in *macos_pr*) exit 9;; esac\nexit 0\n', macos_pr="false")
    assert proc.returncode == 0, proc.stdout + proc.stderr


def test_the_step_on_the_push_to_main_reports_and_deselects_nothing(tmp_path):
    stub = 'case "$*" in *"-p macos_pr_tests --macos-pr-report --macos-pr-explain="*) exit 0;; esac\nexit 9\n'
    proc = _run_step(tmp_path, stub, macos_pr="false", macos_push="true")
    assert proc.returncode == 0, proc.stdout + proc.stderr


def test_the_push_to_main_names_what_a_pull_request_would_have_missed():
    steps = _workflow()["jobs"]["test"]["steps"]
    names = [s.get("name") for s in steps]
    step = steps[names.index("Pytest (parallel)") + 2]
    assert step["if"] == "${{ failure() && runner.os == 'macOS' && github.event_name == 'push' }}"
    assert step["run"].startswith(".venv/bin/python ../../.github/scripts/macos_pr_tests.py misses ")
    assert '"$RUNNER_TEMP/macos-pr-explain.tsv" "$RUNNER_TEMP/junit/parallel.xml"' in step["run"]


def _expand(rx: str) -> list[str]:
    """Every literal a regex of plain characters, escapes, groups, `|` and `$` matches."""

    def alternatives(i: int) -> tuple[list[str], int]:
        done: list[str] = []
        cur = [""]
        while i < len(rx) and rx[i] != ")":
            ch = rx[i]
            if ch == "|":
                done, cur, i = done + cur, [""], i + 1
            elif ch == "(":
                sub, i = alternatives(i + 1)
                assert rx[i] == ")"
                cur, i = [a + b for a in cur for b in sub], i + 1
            elif ch == "\\":
                cur, i = [a + rx[i + 1] for a in cur], i + 2
            else:
                assert ch not in ".*+?[]{}^", f"{ch!r} in the changes filter: extend _expand"
                cur, i = [a + ch for a in cur], i + 1
        return done + cur, i

    out, end = alternatives(0)
    assert end == len(rx), rx
    return out


def _filtered_paths() -> list[str]:
    """One path for every branch of the `changes` filter: the file itself, or one inside the folder."""
    pattern = re.search(r"changed-paths\.sh '\^(.+)'", WORKFLOW.read_text())
    assert pattern
    paths = []
    for literal in _expand(pattern.group(1)):
        path = literal[:-1] if literal.endswith("$") else literal + "any/file.py"
        assert re.match(pattern.group(1), path), path
        paths.append(path)
    return paths


def test_the_filter_expands_to_every_path_it_names():
    assert _expand(r"a/|b\.(c|d)\.yml$|e/(f|g(h|i))\.sh$") == [
        "a/",
        "b.c.yml$",
        "b.d.yml$",
        "e/f.sh$",
        "e/gh.sh$",
        "e/gi.sh$",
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
    paths = _filtered_paths()
    assert len(paths) >= 10, paths
    push_paths = _workflow()[True]["push"]["paths"]  # YAML reads the `on:` key as True
    for path in paths:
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
            assert re.search(rf"^\s*def {re.escape(test)}\(", (engine / file).read_text(), re.M), entry
