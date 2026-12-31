"""scripts/affected-tests.py: the test files a change can reach, or "run everything" when unsure (#933).

Each case builds a small engine in a git repository, changes something, and
checks what the script prints. The rule it must never break: when it can't be
sure, it prints ``tests/``.
"""

from __future__ import annotations

import importlib.util
import subprocess
import sys
from collections.abc import Callable
from pathlib import Path, PurePosixPath
from types import ModuleType

import pytest

SCRIPT = Path(__file__).resolve().parents[4] / "scripts" / "affected-tests.py"
ENGINE = Path(__file__).resolve().parents[2]


def _load() -> ModuleType:
    spec = importlib.util.spec_from_file_location("affected_tests_script", SCRIPT)
    assert spec and spec.loader
    mod = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = mod  # dataclasses look their module up
    spec.loader.exec_module(mod)
    return mod


aff = _load()


def _git(repo: Path, *args: str) -> str:
    return subprocess.run(["git", "-C", str(repo), *args], capture_output=True, text=True, check=True).stdout.strip()


def _write(repo: Path, rel: str, text: str) -> None:
    (repo / rel).parent.mkdir(parents=True, exist_ok=True)
    (repo / rel).write_text(text, encoding="utf-8")


BASE_FILES = {
    "plugin/engine/scout/__init__.py": "",
    "plugin/engine/scout/cli.py": "from scout import top\n\ndef main():\n    from scout import lazy_target\n",
    "plugin/engine/scout/__main__.py": "from scout.cli import main\n",
    "plugin/engine/scout/top.py": "from scout.leaf import VALUE\n",
    "plugin/engine/scout/leaf.py": "VALUE = 1\n",
    "plugin/engine/scout/lazy_user.py": "def run():\n    from scout import lazy_target\n    return lazy_target\n",
    "plugin/engine/scout/lazy_target.py": "X = 2\n",
    "plugin/engine/scout/patched.py": "def now():\n    return 0\n",
    "plugin/engine/scout/alone.py": "Y = 3\n",
    "plugin/engine/scout/used_by_conftest.py": "Z = 4\n",
    "plugin/engine/scout/kb/__init__.py": "",
    "plugin/engine/scout/kb/rel.py": "from . import sib\nfrom ..leaf import VALUE\n",
    "plugin/engine/scout/kb/sib.py": "S = 5\n",
    "plugin/engine/scout/data.yaml": "a: 1\n",
    "plugin/engine/scout/scanner.py": (
        "from pathlib import Path\n\ndef scan():\n    return sorted(Path(__file__).parents[1].glob('scout/**/*.py'))\n"
    ),
    "plugin/engine/tests/__init__.py": "",
    "plugin/engine/tests/conftest.py": (
        "import subprocess\n\ndef pytest_configure(config):\n    from scout import used_by_conftest\n"
    ),
    "plugin/engine/tests/_helper.py": "from scout.alone import Y\n",
    "plugin/engine/tests/unit/__init__.py": "",
    "plugin/engine/tests/unit/test_top.py": "from scout.top import VALUE\n\ndef test_it():\n    assert VALUE\n",
    "plugin/engine/tests/unit/test_leaf.py": "from scout import leaf\n\ndef test_it():\n    assert leaf.VALUE\n",
    "plugin/engine/tests/unit/test_lazy.py": "from scout.lazy_user import run\n\ndef test_it():\n    run()\n",
    "plugin/engine/tests/unit/test_patch.py": (
        "def test_it(monkeypatch):\n    monkeypatch.setattr('scout.patched.now', lambda: 1)\n"
    ),
    "plugin/engine/tests/unit/test_helper_user.py": "from tests._helper import Y\n\ndef test_it():\n    assert Y\n",
    "plugin/engine/tests/unit/test_cli_process.py": (
        "import subprocess\n\ndef test_it():\n    subprocess.run(['scoutctl', '--help'])\n"
    ),
    "plugin/engine/tests/unit/test_names_file.py": "SRC = 'scout/alone.py'\n\ndef test_it():\n    assert SRC\n",
    "plugin/engine/tests/unit/test_walks.py": (
        "from pathlib import Path\n\nROOT = Path(__file__).resolve().parents[2]\n\n"
        "def test_it():\n    assert list((ROOT / 'scout').rglob('*.py'))\n"
    ),
    "plugin/engine/tests/unit/test_kb_rel.py": "from scout.kb import rel\n\ndef test_it():\n    assert rel\n",
    "plugin/engine/tests/unit/test_changelog_check.py": "def test_it():\n    assert 'changelog'\n",
    "plugin/engine/tests/unit/test_unrelated.py": "def test_it():\n    assert True\n",
    "plugin/engine/tests/unit/test_scan.py": "from scout.scanner import scan\n\ndef test_it():\n    assert scan()\n",
    "plugin/changelog.d/README.md": "how to\n",
    ".github/workflows/plugin-test.yml": "name: x\n",
}


@pytest.fixture
def repo(tmp_path: Path) -> Path:
    r = tmp_path / "r"
    r.mkdir()
    _git(r, "init", "-q", "-b", "main")
    _git(r, "config", "user.email", "t@example.com")
    _git(r, "config", "user.name", "t")
    for rel, text in BASE_FILES.items():
        _write(r, rel, text)
    _git(r, "add", "-A")
    _git(r, "commit", "-q", "-m", "base")
    _git(r, "checkout", "-q", "-b", "change")
    return r


def _run(repo: Path, *args: str, base: str = "main") -> tuple[list[str], str]:
    proc = subprocess.run(
        [sys.executable, str(SCRIPT), base, "--repo", str(repo), *args],
        capture_output=True,
        text=True,
        timeout=60,
    )
    assert proc.returncode == 0, proc.stderr
    return proc.stdout.split(), proc.stderr


def _commit(repo: Path) -> None:
    _git(repo, "add", "-A")
    _git(repo, "commit", "-q", "-m", "change")


def test_a_changed_module_picks_its_importers_direct_and_not(repo: Path) -> None:
    _write(repo, "plugin/engine/scout/leaf.py", "VALUE = 2\n")
    _commit(repo)
    tests, err = _run(repo, "--explain")
    assert "tests/unit/test_leaf.py" in tests and "tests/unit/test_top.py" in tests
    assert "tests/unit/test_kb_rel.py" in tests  # a relative import, two levels up
    assert "tests/unit/test_unrelated.py" not in tests
    assert "tests/unit/test_top.py: imports scout/leaf.py <- scout/top.py" in err


def test_a_relative_import_from_the_package_counts(repo: Path) -> None:
    _write(repo, "plugin/engine/scout/kb/sib.py", "S = 6\n")
    _commit(repo)
    tests, _ = _run(repo)
    # test_walks and test_scan read the source tree, so any engine change picks them.
    assert tests == ["tests/unit/test_kb_rel.py", "tests/unit/test_scan.py", "tests/unit/test_walks.py"]


def test_a_function_level_import_counts_unless_heuristic(repo: Path) -> None:
    _write(repo, "plugin/engine/scout/lazy_target.py", "X = 3\n")
    _commit(repo)
    sound, _ = _run(repo)
    assert "tests/unit/test_lazy.py" in sound
    # scout.cli imports it lazily too, and a test that starts scoutctl reaches scout.cli.
    assert "tests/unit/test_cli_process.py" in sound
    quick, err = _run(repo, "--heuristic")
    assert "tests/unit/test_lazy.py" not in quick and "tests/unit/test_cli_process.py" not in quick
    assert "heuristic" in err and "can miss" in err


def test_a_dotted_string_counts_as_an_import(repo: Path) -> None:
    _write(repo, "plugin/engine/scout/patched.py", "def now():\n    return 1\n")
    _commit(repo)
    tests, _ = _run(repo)
    assert tests == ["tests/unit/test_patch.py", "tests/unit/test_scan.py", "tests/unit/test_walks.py"]


def test_a_test_that_starts_scoutctl_depends_on_the_cli(repo: Path) -> None:
    _write(repo, "plugin/engine/scout/top.py", "from scout.leaf import VALUE\nW = 0\n")
    _commit(repo)
    tests, _ = _run(repo, "--heuristic")
    assert "tests/unit/test_cli_process.py" in tests and "tests/unit/test_top.py" in tests


def test_a_test_that_names_the_file_or_walks_the_source_is_picked(repo: Path) -> None:
    _write(repo, "plugin/engine/scout/alone.py", "Y = 4\n")
    _commit(repo)
    tests, err = _run(repo, "--explain")
    assert "tests/unit/test_names_file.py" in tests and "tests/unit/test_walks.py" in tests
    assert "tests/unit/test_helper_user.py" in tests  # through tests/_helper.py
    assert "names alone.py" in err and "walks a source tree" in err


def test_a_test_using_a_module_that_reads_source_as_text_is_picked_in_both_modes(repo: Path) -> None:
    # Like test_env_registry, whose scan of every engine file is in scout/scripts/env_reference.py.
    _write(repo, "plugin/engine/scout/alone.py", "Y = 5\n")
    _commit(repo)
    for mode in ((), ("--heuristic",)):
        tests, err = _run(repo, "--explain", *mode)
        assert "tests/unit/test_scan.py" in tests
        assert "test_scan.py: imports a module that reads source files as text" in err


def test_a_changed_test_helper_picks_its_importers(repo: Path) -> None:
    _write(repo, "plugin/engine/tests/_helper.py", "from scout.alone import Y\nQ = 1\n")
    _commit(repo)
    tests, _ = _run(repo)
    assert tests == ["tests/unit/test_helper_user.py"]


def test_a_changed_or_new_test_file_runs_itself(repo: Path) -> None:
    _write(repo, "plugin/engine/tests/unit/test_unrelated.py", "def test_it():\n    assert 1\n")
    _write(repo, "plugin/engine/tests/unit/test_brand_new.py", "def test_it():\n    assert 1\n")
    _commit(repo)
    tests, _ = _run(repo)
    assert tests == ["tests/unit/test_brand_new.py", "tests/unit/test_unrelated.py"]


@pytest.mark.parametrize(
    ("change", "why"),
    [
        (lambda r: _write(r, "plugin/engine/tests/conftest.py", "# changed\n"), "its fixtures reach every test"),
        (lambda r: _write(r, "plugin/engine/scout/used_by_conftest.py", "Z = 5\n"), "a conftest.py imports it"),
        (lambda r: _write(r, "plugin/engine/scout/brand_new.py", "N = 1\n"), "was added"),
        (lambda r: _write(r, "plugin/engine/tests/_new_helper.py", "N = 1\n"), "was added"),
        (lambda r: (r / "plugin/engine/scout/alone.py").unlink(), "deleted or renamed"),
        (lambda r: _git(r, "mv", "plugin/engine/scout/alone.py", "plugin/engine/scout/moved.py"), "deleted or renamed"),
        (lambda r: _write(r, "plugin/engine/scout/data.yaml", "a: 2\n"), "tests may read it"),
        (lambda r: _write(r, "plugin/engine/pyproject.toml", "[x]\n"), "tests may read it"),
        (lambda r: _write(r, ".github/workflows/plugin-test.yml", "name: y\n"), "outside the engine"),
        (lambda r: _write(r, "scripts/new.sh", "true\n"), "outside the engine"),
    ],
)
def test_when_unsure_it_runs_everything(repo: Path, change: Callable[[Path], object], why: str) -> None:
    change(repo)
    _commit(repo)
    tests, err = _run(repo)
    assert tests == ["tests/"]
    assert "run everything" in err and why in err


def test_a_conftest_reaching_a_module_through_a_lazy_import_still_means_everything(repo: Path) -> None:
    # The conftest imports used_by_conftest inside a hook function: it counts in both modes.
    _write(repo, "plugin/engine/scout/used_by_conftest.py", "Z = 6\n")
    _commit(repo)
    for mode in ((), ("--heuristic",)):
        tests, _ = _run(repo, *mode)
        assert tests == ["tests/"]


def test_a_conftest_that_only_patches_subprocess_is_not_tied_to_the_cli(repo: Path) -> None:
    # tests/conftest.py imports subprocess; only a test file's process counts as reaching scout.cli.
    _write(repo, "plugin/engine/scout/top.py", "from scout.leaf import VALUE\nW = 1\n")
    _commit(repo)
    tests, _ = _run(repo, "--heuristic")
    assert tests != ["tests/"]


def test_a_changelog_fragment_picks_the_changelog_tests(repo: Path) -> None:
    _write(repo, "plugin/changelog.d/fix-x.fixed.md", "- x\n")
    _commit(repo)
    tests, _ = _run(repo)
    assert tests == ["tests/unit/test_changelog_check.py"]


def test_uncommitted_staged_and_untracked_changes_count(repo: Path) -> None:
    _write(repo, "plugin/engine/scout/patched.py", "def now():\n    return 2\n")  # unstaged
    _write(repo, "plugin/engine/scout/kb/sib.py", "S = 9\n")
    _git(repo, "add", "plugin/engine/scout/kb/sib.py")  # staged
    _write(repo, "plugin/engine/tests/unit/test_untracked.py", "def test_it():\n    assert 1\n")
    tests, _ = _run(repo)
    assert tests == [
        "tests/unit/test_kb_rel.py",
        "tests/unit/test_patch.py",
        "tests/unit/test_scan.py",
        "tests/unit/test_untracked.py",
        "tests/unit/test_walks.py",
    ]


def test_nothing_changed_prints_nothing_and_says_so(repo: Path) -> None:
    tests, err = _run(repo)
    assert tests == []
    assert "pytest given no paths runs everything" in err


def test_a_base_git_cannot_find_means_everything(repo: Path) -> None:
    tests, err = _run(repo, base="no-such-branch")
    assert tests == ["tests/"]
    assert "git failed" in err


def test_direct_picks_the_tests_that_import_or_name_the_module_and_no_others(repo: Path) -> None:
    _write(repo, "plugin/engine/scout/leaf.py", "VALUE = 9\n")
    _write(repo, "plugin/engine/scout/alone.py", "Y = 9\n")
    tests, err = _run(repo, "--direct")
    # test_top reaches leaf through scout.top, and test_walks reads every file: neither is direct.
    assert tests == ["tests/unit/test_leaf.py", "tests/unit/test_names_file.py"]
    assert "CI runs them all" in err


def test_direct_picks_a_changed_test_and_the_users_of_a_changed_helper(repo: Path) -> None:
    _write(repo, "plugin/engine/tests/unit/test_new.py", "def test_it():\n    assert True\n")
    _write(repo, "plugin/engine/tests/_helper.py", "from scout.alone import Y\n\nZ = Y\n")
    assert _run(repo, "--direct")[0] == ["tests/unit/test_helper_user.py", "tests/unit/test_new.py"]


def test_direct_looks_for_a_file_outside_the_engine_by_name(repo: Path) -> None:
    _write(repo, "plugin/engine/tests/unit/test_phase_rules.py", "def test_it():\n    assert True\n")
    _write(repo, "plugin/engine/tests/unit/test_reads_guide.py", "GUIDE = 'docs/guide.md'\n")
    _commit(repo)
    _write(repo, "docs/guide.md", "hello\n")
    assert _run(repo, "--direct", base="HEAD")[0] == ["tests/unit/test_reads_guide.py"]
    (repo / "docs/guide.md").unlink()
    _write(repo, "plugin/phases/core/rule.md", "a rule\n")
    assert _run(repo, "--direct", base="HEAD")[0] == ["tests/unit/test_phase_rules.py"]


def test_direct_says_everything_for_a_conftest(repo: Path) -> None:
    _write(repo, "plugin/engine/tests/conftest.py", "X = 1\n")
    assert _run(repo, "--direct")[0] == ["tests/"]


BIG_CLI = """import typer

app = typer.Typer()
slot_app = typer.Typer()


@slot_app.command("show")
def show_slot():
    return 1


@slot_app.command("list")
def list_slots():
    return 2


def helper():
    return 3
"""


def test_direct_narrows_a_module_every_test_imports_to_what_the_change_touched(
    repo: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _write(repo, "plugin/engine/scout/cli.py", BIG_CLI)
    call = "from scout import cli\n\n\ndef test_it():\n    cli.run({})\n"
    _write(repo, "plugin/engine/tests/unit/test_slot_show.py", call.format("['slot', 'show']"))
    _write(repo, "plugin/engine/tests/unit/test_slot_list.py", call.format("['slot', 'list']"))
    _write(repo, "plugin/engine/tests/unit/test_other_show.py", call.format("['run', 'show']"))
    _write(repo, "plugin/engine/tests/unit/test_uses_helper.py", "from scout.cli import helper\n")
    _write(repo, "plugin/engine/tests/unit/test_cli_surface.py", "def test_it():\n    assert True\n")
    _commit(repo)
    monkeypatch.setattr(aff, "HUB", 1)

    def direct() -> list[str]:
        sel = aff.select_direct(aff.changed_files("HEAD", repo), repo / "plugin/engine", "HEAD", repo)
        assert sel.all_reason is None
        return sorted(PurePosixPath(t).stem for t in sel.tests)

    _write(repo, "plugin/engine/scout/cli.py", BIG_CLI.replace("return 1", "return 10"))
    assert direct() == ["test_cli_surface", "test_slot_show"]
    _write(repo, "plugin/engine/scout/cli.py", BIG_CLI.replace("return 3", "return 30"))
    assert direct() == ["test_cli_surface", "test_uses_helper"]
    # A deleted line still belongs to the function it was in.
    _write(
        repo, "plugin/engine/scout/cli.py", BIG_CLI.replace("def list_slots():\n    return 2", "def list_slots(): ...")
    )
    assert direct() == ["test_cli_surface", "test_slot_list"]


def test_direct_would_have_run_the_tests_an_outside_pull_request_broke() -> None:
    """#1153 changed connector_health_report.py and its own tests; two other test files failed in CI."""
    graph = aff.build_graph(ENGINE, lazy=False)
    importers = {str(graph.files[m]) for m in graph.importers()["scout.scripts.connector_health_report"]}
    assert "tests/unit/test_scripts_connector_health_unattempted.py" in importers
    assert "tests/unit/test_scripts_connector_health_required_in_types.py" in importers


def test_the_real_engine_parses_and_its_graph_holds_known_edges() -> None:
    graph = aff.build_graph(ENGINE)
    tests = {m for m, p in graph.files.items() if aff.is_test_file(p)}
    assert len(tests) > 500
    assert "scout.kb.live_run" in graph.imports["tests.unit.test_kb_live_run"]
    assert "scout.cli" in graph.imports["scout.__main__"]
    # The heuristic graph is a subset of the sound one.
    quick = aff.build_graph(ENGINE, lazy=False)
    assert all(quick.imports[m] <= graph.imports[m] for m in graph.imports)
