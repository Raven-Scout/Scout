"""pytest plugin: on a pull request, plugin-test's macOS leg runs only the tests
that can come out differently on a Mac.

Loaded by `.github/workflows/plugin-test.yml` on plugin-test's macOS leg: the
step copies this file into the venv's site-packages and runs
`pytest -p macos_pr_tests`. Not through PYTHONPATH: the suite's subprocesses
would inherit it, and the read gate judges Python commands by it.

- On a pull request (not a release branch's) it deselects everything the rules
  below don't keep. Ubuntu runs the whole suite on every pull request.
- On the push to main after a merge, `--macos-pr-report` keeps every test and
  only writes down which ones a pull request would have run. A test that then
  fails on macOS outside that set is a platform difference the rules missed:
  `python macos_pr_tests.py misses` names it and the line to add to EXTRA.
  The push trigger's `paths:` cover every path the pull request filter runs
  this workflow for, so that push always happens.
- A release pull request (`release/...`) runs everything on macOS: a release
  candidate is gated on its `pull_request` runs.

Why: GitHub's free macOS arm64 runners are scarce. A macOS job that waits too
long for one is cancelled ("The job was not acquired by Runner of type hosted
even after multiple attempts") and the required check goes red although no
test ran. The whole suite held a macOS runner for 20 to 47 minutes on every
pull request, and the next pull request waited behind it (#921, #933).

A test is kept when any of these holds:

- its file is under tests/integration, tests/smoke or tests/concurrency
  (WHOLE_DIRS): whole runs through the shipped shell scripts, real processes
  and locks, on the real OS;
- its file is about one tool of ours (SUBJECTS: the release script, the eval
  harness) and the pull request touches that tool. These files take about a
  quarter of the subset's time, and what can come out differently on a Mac in
  them is the tool's own shell and process handling. The workflow says which
  subjects are touched (`--macos-pr-subjects`,
  .github/scripts/macos-subjects.sh); without the option every one is.
  An untouched subject's file is left out whatever the rules below say of it,
  except for a test EXTRA lists by name;
- its file, or the test itself, is listed in EXTRA: everything that has failed
  on macOS alone, and files whose subject only ever runs on a Mac;
- a `skipif` on it names the platform in its condition or reason;
- its parameters do (`/bin/bash`, a zsh command line, ...);
- its own source (decorators included), its class's, or that of a fixture it
  asks for (from its module or a conftest.py; autouse fixtures apply to every
  test alike and are not counted) names the platform, or uses a module-level
  helper or constant of its file whose code does (not its docstring or
  comments; and not a list or dict of cases, which the parameter rule judges
  case by case), directly or through other helpers,
  including helpers it imports from other files under tests/. (A file's
  docstring is not enough: a gate file that mentions zsh once would keep all
  of its hundreds of tests.)

PLATFORM names `sys.platform`, Darwin, sandbox-exec, libproc, launchd, zsh,
bash's path and version, BSD and GNU tools, a case-insensitive disk,
/private/var, birth times, the hook's prefilter, pseudo-terminals, the
keychain. A test that skips on Linux says why in those words, so a new one is
kept without anyone listing it.

Everything else is deselected. With `--macos-pr-counts PATH` the plugin writes
"<kept> <collected>" to PATH for the job summary. Two floors make a selection
that stopped working an error rather than a green leg that ran little: fewer
than MIN_KEPT tests kept in all (`--macos-pr-min-kept`), or fewer than
MIN_RULE_KEPT kept by the skipif, parameter and source rules
(`--macos-pr-min-rule-kept`), which the folders and EXTRA alone would never
reach. tests/unit/test_ci_macos_pr_tests.py pins the rules.
"""

from __future__ import annotations

import ast
import functools
import inspect
import os
import re
import sys
import xml.etree.ElementTree as ET
from pathlib import Path
from typing import Any

import pytest

WHOLE_DIRS = ("tests/integration/", "tests/smoke/", "tests/concurrency/")

PLATFORM = re.compile(
    r"sys\.platform"
    r"|platform\.system|platform\.mac_ver"
    r"|[Dd]arwin|\bmacOS\b"
    r"|sandbox-exec|SANDBOX_EXEC|profile\.available\b"
    r"|libproc|proc_pid_rusage|sysctl"
    r"|launchctl|launchd"
    r"|\bzsh\b"
    r"|/bin/bash|\bbash ?3\b|BASH_VERSINFO"
    r"|\bBSD\b|\bGNU\b"
    r"|\bpty\b|openpty|termios|\btty\b"
    r"|case.(?:in)?sensitive"
    r"|/private/(?:var|tmp)"
    r"|st_birthtime"
    r"|[Pp]refilter|PREFILTER"
    r"|keychain|osascript|pbcopy|plutil|xattr"
)

# Run on macOS whatever their text says: a file (relative to plugin/engine),
# or one test in it ("file::test_name", every parametrization). Every test
# that failed on macOS alone in the 300 failed plugin-test runs to 2026-12-11
# is here, and so are files whose subject only ever runs on a Mac. Add one
# when a platform difference shows up that PLATFORM misses: the push to main
# names it (`misses` below). Several of these failed on a time budget, not a
# behaviour (a slow runner, not a different OS); they stay, because a budget
# that only a Mac runner blows is still a pull request's to fix, but only the
# test that blew it, not its whole file.
EXTRA: tuple[str, ...] = (
    # failed on macOS alone
    "tests/unit/test_kb_read_gate_clobber_negation_links.py",
    "tests/unit/test_kb_read_gate_zsh_words.py",
    "tests/unit/test_kb_read_gate_git.py::test_the_engine_change_flow_is_allowed",
    "tests/unit/test_claude_sign_in.py",
    "tests/unit/test_eval_runner.py::test_a_runner_that_overruns_is_killed_with_its_session_and_not_scored",
    "tests/unit/test_kb_read_gate_expansions.py::test_a_glob_that_runs_out_of_time_is_refused",
    "tests/unit/test_hooks_write_gate.py::test_a_command_under_the_cap_is_checked_path_by_path_and_quickly",
    "tests/unit/test_lab_robustness.py::test_long_single_line_parses_quickly",
    "tests/unit/test_symlink_write_gate.py::test_copies_of_wide_folders_share_one_scan",
    "tests/unit/test_cli_kb_read.py",  # 16 of its tests failed on macOS alone
    "tests/unit/test_kb_hook.py::test_install_writes_executable_marked_hook",
    # shell and date behaviour that differs between macOS's and Linux's tools
    "tests/unit/test_prefilter_payload_cwd.py",
    "tests/unit/test_bootstrap_scout_tz.py",
    "tests/unit/test_shell_portability.py",
    "tests/unit/test_scoutctl_launcher.py",
    "tests/unit/test_bootstrap_install.py",
)

# Files about one tool of ours, by subject. A pull request's macOS leg runs a
# subject's files when the pull request touches what the subject's line in
# .github/scripts/macos-subjects.sh lists, and leaves them to Ubuntu when it
# doesn't. The push to main and a release pull request run them always. Summed
# test time on 2026-12-24, Linux, out of 1,973 s for the whole subset: release
# 173 s, eval 313 s. The harness's quick files are not listed: the rules decide.
SUBJECTS: dict[str, tuple[str, ...]] = {
    # scripts/release.sh only ever runs on a Mac
    "release": ("tests/unit/test_release_script.py",),
    # each sample builds a vault and starts the real runner with a fake claude
    "eval": (
        "tests/unit/test_eval_arms_and_track_r.py",
        "tests/unit/test_eval_build.py",
        "tests/unit/test_eval_compare.py",
        "tests/unit/test_eval_runner.py",
        "tests/unit/test_eval_track_s.py",
        "tests/unit/test_eval_validate.py",
    ),
}
_SUBJECT_OF = {file: subject for subject, files in SUBJECTS.items() for file in files}

# About 80% of what the tree keeps for a pull request that touches no subject
# (9,084 in all and 6,888 by the skipif, parameter and source rules, on
# 2026-12-24). Far fewer means a rule stopped matching, not that the suite
# shrank. Raise them as the suite grows.
MIN_KEPT = 7200
MIN_RULE_KEPT = 5500

_AUTOUSE = re.compile(r"autouse\s*=\s*True")
_source_cache: dict[Any, str] = {}
_module_cache: dict[str, frozenset[str]] = {}


def _source(obj: Any) -> str:
    try:
        key = inspect.unwrap(obj)
    except ValueError:
        key = obj
    if key not in _source_cache:
        try:
            _source_cache[key] = inspect.getsource(key)
        except (OSError, TypeError):
            _source_cache[key] = ""
    return _source_cache[key]


@functools.cache
def _resolved(path: str) -> Path:
    """``path`` resolved, once per file: 46,000 tests are in some 760 files."""
    return Path(path).resolve()


@functools.cache
def _rel(path: str, root: Path) -> str:
    try:
        return _resolved(path).relative_to(root).as_posix()
    except ValueError:
        return Path(path).as_posix()


def _is_test(node: ast.stmt) -> bool:
    if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
        return node.name.startswith("test")
    return isinstance(node, ast.ClassDef) and node.name.startswith("Test")


def _bound_names(node: ast.stmt) -> list[str]:
    if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
        return [node.name]
    targets: list[ast.expr] = []
    if isinstance(node, ast.Assign):
        targets = list(node.targets)
    elif isinstance(node, (ast.AnnAssign, ast.AugAssign)):
        targets = [node.target]
    names = []
    for t in targets:
        names += [n.id for n in ast.walk(t) if isinstance(n, ast.Name)]
    return names


@functools.cache
def _used_names(src: str) -> frozenset[str]:
    try:
        tree = ast.parse(src)
    except SyntaxError:
        return frozenset(re.findall(r"[A-Za-z_][A-Za-z0-9_]*", src))
    return frozenset(n.id for n in ast.walk(tree) if isinstance(n, ast.Name))


def _imported_from_tests(node: ast.stmt, here: Path) -> tuple[Path, list[tuple[str, str]]] | None:
    """For ``from tests.x import a as b`` or ``from ._x import a``: the file under tests/ and (a, b) pairs."""
    if not isinstance(node, ast.ImportFrom) or node.module is None and not node.level:
        return None
    if node.level:
        base = here.parent
        for _ in range(node.level - 1):
            base = base.parent
        target = base.joinpath(*(node.module or "").split("."))
    elif node.module and node.module.split(".")[0] == "tests" and "tests" in here.parts:
        root = Path(*here.parts[: here.parts.index("tests")])
        target = root.joinpath(*node.module.split("."))
    else:
        return None
    file = target.with_suffix(".py")
    if not file.is_file():
        return None
    return file, [(a.name, a.asname or a.name) for a in node.names]


_COLLECTIONS = (ast.List, ast.Tuple, ast.Set, ast.Dict, ast.ListComp, ast.SetComp, ast.DictComp, ast.GeneratorExp)


def _code(node: ast.stmt) -> str | None:
    """A helper's code without its docstrings or comments, or None for a data table.

    Helpers count by what they do, not by what their prose mentions (a note that
    git is slow on macOS is not a platform difference). A constant that is a
    list, tuple, set or dict is a corpus: its entries are judged one by one
    where a test is parametrized over them, so naming it does not keep a test.

    Drops the docstrings from ``node`` itself; the caller is done with it.
    """
    if isinstance(node, (ast.Assign, ast.AnnAssign)) and isinstance(node.value, _COLLECTIONS):
        return None
    for sub in ast.walk(node):
        body = getattr(sub, "body", None)
        if (
            isinstance(sub, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef))
            and body
            and isinstance(body[0], ast.Expr)
            and isinstance(body[0].value, ast.Constant)
            and isinstance(body[0].value.value, str)
        ):
            sub.body = body[1:] or [ast.Pass()]  # type: ignore[assignment]
    return ast.unparse(node)


def _module_facts(path: Any) -> frozenset[str]:
    """The module-level non-test names of a test file that name the platform, directly or through others.

    Helpers it imports from other files under tests/ count with what they name there.
    """
    here = _resolved(str(path))
    key = str(here)
    if key in _module_cache:
        return _module_cache[key]
    _module_cache[key] = frozenset()  # an import cycle sees nothing rather than recursing
    try:
        text = here.read_text(encoding="utf-8", errors="replace")
        tree = ast.parse(text)
    except (OSError, SyntaxError):
        return _module_cache[key]
    sources: dict[str, str] = {}
    platform: set[str] = set()
    for node in tree.body:
        if _is_test(node):
            continue
        imported = _imported_from_tests(node, here)
        if imported:
            file, pairs = imported
            theirs = _module_facts(file)
            platform |= {mine for name, mine in pairs if name in theirs}
            continue
        names = _bound_names(node)
        code = _code(node) if names else None
        if code is None:
            continue
        for name in names:
            sources[name] = sources.get(name, "") + "\n" + code
    platform |= {n for n, s in sources.items() if PLATFORM.search(s)}
    uses = {n: _used_names(s) for n, s in sources.items()}
    changed = True
    while changed:
        changed = False
        for n, used in uses.items():
            if n not in platform and used & platform:
                platform.add(n)
                changed = True
    _module_cache[key] = frozenset(platform)
    return _module_cache[key]


@functools.cache
def _platform_in(src: str, platform_names: frozenset[str]) -> str | None:
    """What in ``src`` names the platform: the matched words, or a module helper that does."""
    m = PLATFORM.search(src)
    if m:
        return repr(m.group(0))
    used = _used_names(src) & platform_names if platform_names else frozenset()
    return f"uses {sorted(used)[0]}" if used else None


def _in_extra(item: pytest.Item, rel: str) -> bool:
    name = getattr(item, "originalname", None) or item.name.split("[")[0]
    return rel in EXTRA or f"{rel}::{name}" in EXTRA


def _skipif_reason(item: pytest.Item) -> str | None:
    for mark in item.iter_markers("skipif"):
        texts = [str(mark.kwargs.get("reason", ""))]
        texts += [a for a in mark.args if isinstance(a, str)]
        for t in texts:
            m = PLATFORM.search(t)
            if m:
                return repr(m.group(0))
    return None


def _params_reason(item: pytest.Item) -> str | None:
    callspec = getattr(item, "callspec", None)
    if callspec is None:
        return None
    m = PLATFORM.search(callspec.id) or PLATFORM.search(repr(callspec.params))
    return repr(m.group(0)) if m else None


def _source_reason(item: pytest.Item, platform_names: frozenset[str]) -> str | None:
    func = getattr(item, "function", None)
    if func is None:
        return None
    found = _platform_in(_source(func), platform_names)
    if found:
        return f"test {found}"
    cls = getattr(item, "cls", None)
    if cls is not None:
        found = _platform_in(_source(cls), platform_names)
        if found:
            return f"class {found}"
    info = getattr(item, "_fixtureinfo", None)
    if info is None:
        return None
    tests_dir = _resolved(str(item.config.rootpath)) / "tests"
    for defs in info.name2fixturedefs.values():
        for fixdef in defs:
            fn = getattr(fixdef, "func", None)
            if fn is None:
                continue
            src = _source(fn)
            if _AUTOUSE.search(src.split("def ", 1)[0]):
                continue  # applies to every test alike
            where = getattr(inspect.getmodule(fn), "__file__", None)
            if not where or not _resolved(where).is_relative_to(tests_dir):
                continue  # pytest's own and plugins' fixtures
            found = _platform_in(src, _module_facts(where))
            if found:
                return f"fixture {fixdef.argname} {found}"
    return None


def _source_reason_once(item: pytest.Item, seen: dict[Any, str | None]) -> str | None:
    """``_source_reason``, worked out once for all the parametrizations of a test.

    They share its function, class and fixtures, which is all that rule reads. ``seen`` lives as long
    as one collection, whose items keep every object in a key alive, so no ``id`` in it is reused.
    """
    key = (
        item.path,
        getattr(item, "function", None),
        getattr(item, "cls", None),
        id(getattr(item, "_fixtureinfo", None)),
    )
    if key not in seen:
        seen[key] = _source_reason(item, _module_facts(item.path))
    return seen[key]


def touched_subjects(answer: str | None) -> frozenset[str]:
    """The subjects ``--macos-pr-subjects`` names: every one without the option, none for ``none``.

    An empty answer or an unknown name is an error, so a step that said nothing can't pass for a
    pull request that touches nothing.
    """
    if answer is None:
        return frozenset(SUBJECTS)
    names = answer.split()
    if names == ["none"]:
        return frozenset()
    if not names or set(names) - set(SUBJECTS):
        raise pytest.UsageError(
            f"macos_pr_tests: --macos-pr-subjects={answer!r}: expected 'none' or some of: {' '.join(SUBJECTS)}"
        )
    return frozenset(names)


def why(item: pytest.Item, root: Path, touched: frozenset[str], seen: dict[Any, str | None]) -> str | None:
    """Why the macOS leg of a pull request that touches ``touched`` runs ``item``, or None when it doesn't."""
    rel = _rel(str(item.path), root)
    if rel.startswith(WHOLE_DIRS):
        return "folder"
    if _in_extra(item, rel):
        return "EXTRA"
    subject = _SUBJECT_OF.get(rel)
    if subject:
        return f"subject {subject}" if subject in touched else None
    for rule, found in (
        ("skipif", _skipif_reason(item)),
        ("params", _params_reason(item)),
        ("source", _source_reason_once(item, seen)),
    ):
        if found:
            return f"{rule} {found}"
    return None


def pytest_addoption(parser: pytest.Parser) -> None:
    parser.addoption(
        "--macos-pr-counts",
        default=None,
        metavar="PATH",
        help='write "<kept> <collected>" to PATH (macos_pr_tests: the job summary reads it)',
    )
    parser.addoption(
        "--macos-pr-min-kept",
        type=int,
        default=MIN_KEPT,
        metavar="N",
        help=f"fail when fewer than N tests are kept (macos_pr_tests; default {MIN_KEPT})",
    )
    parser.addoption(
        "--macos-pr-min-rule-kept",
        type=int,
        default=MIN_RULE_KEPT,
        metavar="N",
        help=f"fail when the skipif, parameter and source rules keep fewer than N (default {MIN_RULE_KEPT})",
    )
    parser.addoption(
        "--macos-pr-explain",
        default=None,
        metavar="PATH",
        help="write each kept test's id and why it was kept to PATH (macos_pr_tests)",
    )
    parser.addoption(
        "--macos-pr-subjects",
        default=None,
        metavar="NAMES",
        help="the subjects the pull request touches, or 'none'; without it, all of them (macos_pr_tests: SUBJECTS)",
    )
    parser.addoption(
        "--macos-pr-report",
        action="store_true",
        help="deselect nothing and check no floor; only write the counts and explain files (macos_pr_tests)",
    )


def _by_rule(reason: str) -> bool:
    return reason not in ("folder", "EXTRA") and not reason.startswith("subject ")


def pytest_collection_modifyitems(config: pytest.Config, items: list[pytest.Item]) -> None:
    root = Path(str(config.rootpath)).resolve()
    report_only = config.getoption("--macos-pr-report")
    touched = touched_subjects(config.getoption("--macos-pr-subjects"))
    # EXTRA or SUBJECTS naming a file or test that is gone is caught by
    # tests/unit/test_ci_macos_pr_tests.py, which every leg runs.
    kept, dropped, reasons = [], [], []
    seen: dict[Any, str | None] = {}
    for item in items:
        reason = why(item, root, touched, seen)
        if reason is None:
            dropped.append(item)
        else:
            kept.append(item)
            reasons.append((item.nodeid, reason))
    by_rule = sum(_by_rule(r) for _, r in reasons)
    for got, floor, what in (
        (len(kept), config.getoption("--macos-pr-min-kept"), "tests"),
        (by_rule, config.getoption("--macos-pr-min-rule-kept"), "tests by the skipif, parameter and source rules"),
    ):
        if got < floor and not report_only:
            # Raised in every xdist worker alike, so the run fails whichever reports first.
            raise pytest.UsageError(
                f"macos_pr_tests: kept {got} {what} of {len(items)}, under the floor of {floor}: "
                "a selection rule stopped matching"
            )
    if dropped and not report_only:
        config.hook.pytest_deselected(items=dropped)
        items[:] = kept
    # Under xdist every worker collects and decides alike; one of them (or the
    # only process, without xdist) writes for the job summary.
    if os.environ.get("PYTEST_XDIST_WORKER", "gw0") != "gw0":
        return
    out = config.getoption("--macos-pr-counts")
    if out:
        Path(out).write_text(f"{len(kept)} {len(kept) + len(dropped)}\n", encoding="utf-8")
    explain = config.getoption("--macos-pr-explain")
    if explain:
        Path(explain).write_text("".join(f"{n}\t{r}\n" for n, r in reasons), encoding="utf-8")


def _junit_failures(junit: Path) -> list[tuple[str, str]]:
    """(classname, name) of every test in a JUnit file that failed or errored."""
    out = []
    for case in ET.parse(junit).getroot().iter("testcase"):
        if case.find("failure") is not None or case.find("error") is not None:
            out.append((case.get("classname", ""), case.get("name", "")))
    return out


def _junit_key(nodeid: str) -> tuple[str, str]:
    """A node id as pytest's JUnit writer names it: dotted module and classes, then the test."""
    parts = nodeid.split("::")
    module = parts[0].removesuffix(".py").replace("/", ".")
    return ".".join([module, *parts[1:-1]]), parts[-1]


def _test_file(classname: str, root: Path) -> str:
    parts = classname.split(".")
    for n in range(len(parts), 0, -1):
        rel = "/".join(parts[:n]) + ".py"
        if (root / rel).is_file():
            return rel
    return classname


def misses(explain: Path, junit: Path, root: Path) -> list[str]:
    """The tests that failed in ``junit`` but that a pull request's macOS leg would not have run.

    ``explain`` is what ``--macos-pr-report --macos-pr-explain`` wrote on the same run. Each line
    is the EXTRA entry that would have caught the failure. A subject's tests count as run: a pull
    request that touches the subject runs them.
    """
    kept = {_junit_key(line.split("\t", 1)[0]) for line in explain.read_text(encoding="utf-8").splitlines()}
    out = []
    for classname, name in _junit_failures(junit):
        if (classname, name) in kept:
            continue
        # EXTRA matches a test by file and name, whatever class it is in.
        entry = f"{_test_file(classname, root)}::{name.split('[')[0]}"
        if entry not in out:
            out.append(entry)
    return out


def main(argv: list[str]) -> int:
    """``misses EXPLAIN JUNIT``: name each macOS failure a pull request would not have run.

    Run from plugin/engine after a `--macos-pr-report` run. Prints a GitHub `::error::` line per
    test and appends the list to $GITHUB_STEP_SUMMARY when set. Exits 0 either way: the failing
    test already fails the job; this only says which line EXTRA lacks.
    """
    if len(argv) != 3 or argv[0] != "misses":
        print("usage: macos_pr_tests.py misses EXPLAIN JUNIT", file=sys.stderr)
        return 2
    explain, junit = Path(argv[1]), Path(argv[2])
    if not explain.is_file() or not junit.is_file():
        print(f"::warning::macos_pr_tests: no {explain if not explain.is_file() else junit}; nothing to compare")
        return 0
    found = misses(explain, junit, Path.cwd())
    for entry in found:
        print(
            f"::error::{entry} failed on macOS, and a pull request's macOS leg would not have run it: "
            "add it to EXTRA in .github/scripts/macos_pr_tests.py"
        )
    summary = os.environ.get("GITHUB_STEP_SUMMARY")
    if summary and found:
        with open(summary, "a", encoding="utf-8") as fh:
            fh.write("### macOS failures a pull request would not have run\n\n")
            fh.write("Add each to `EXTRA` in `.github/scripts/macos_pr_tests.py`:\n\n")
            fh.writelines(f"- `{entry}`\n" for entry in found)
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
