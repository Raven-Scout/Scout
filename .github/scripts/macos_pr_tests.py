"""pytest plugin: on a pull request, plugin-test's macOS leg runs only the tests
that can come out differently on a Mac.

Loaded by `.github/workflows/plugin-test.yml` on the macOS leg of a pull
request only: the step copies this file into the venv's site-packages and runs
`pytest -p macos_pr_tests`. Not through PYTHONPATH: the suite's subprocesses
would inherit it, and the read gate judges Python commands by it. Ubuntu runs
the whole suite on every pull request, and the push to main after a merge runs
the whole suite on macOS too (the push trigger's `paths:` cover every path the
pull request filter runs this workflow for).

Accepted knowingly: a release candidate is gated on the release pull request's
`pull_request` runs, so an rc is published on this subset of the macOS tests.
The release itself (`release.sh finalize`) is gated on the push to main, which
runs everything.

Why: GitHub's free macOS arm64 runners are scarce. A macOS job that waits too
long for one is cancelled ("The job was not acquired by Runner of type hosted
even after multiple attempts") and the required check goes red although no
test ran. The whole suite held a macOS runner for 20 to 44 minutes on every
pull request, and the next pull request waited behind it (#921, #933).

A test is kept when any of these holds:

- its file is under tests/integration, tests/smoke or tests/concurrency
  (WHOLE_DIRS): whole runs through the shipped shell scripts, real processes
  and locks, on the real OS;
- its file, or the test itself, is listed in EXTRA: everything that has failed
  on macOS alone, and files whose subject only ever runs on a Mac;
- a `skipif` on it names the platform in its condition or reason;
- its parameters do (`/bin/bash`, `python3-intel64`, ...);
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
"<kept> <collected>" to PATH for the job summary. Fewer than
`--macos-pr-min-kept` kept tests (MIN_KEPT by default) is an error: a rule that
stopped matching must not turn the leg green by running nothing.
tests/unit/test_ci_macos_pr_tests.py pins the rules.
"""

from __future__ import annotations

import ast
import copy
import functools
import inspect
import os
import re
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
    r"|intel64"
    r"|\bpty\b|openpty|termios|\btty\b"
    r"|case.(?:in)?sensitive"
    r"|/private/(?:var|tmp)"
    r"|st_birthtime"
    r"|[Pp]refilter|PREFILTER"
    r"|keychain|osascript|pbcopy|plutil|xattr"
)

# Run on macOS whatever their text says: a file (relative to plugin/engine),
# or one test in it ("file::test_name", every parametrization). Every test
# that failed on macOS alone in the 150 failed plugin-test runs to 2026-12-11
# is here, and so are files whose subject only ever runs on a Mac. Add one
# when a platform difference shows up that PLATFORM misses. Several of
# these failed on a time budget, not a behaviour (a slow runner, not a
# different OS); they stay, because a budget that only a Mac runner blows is
# still a pull request's to fix.
EXTRA: tuple[str, ...] = (
    # failed on macOS alone
    "tests/unit/test_kb_read_gate_clobber_negation_links.py",
    "tests/unit/test_kb_read_gate_zsh_words.py",
    "tests/unit/test_kb_read_gate_git.py::test_the_engine_change_flow_is_allowed",
    "tests/unit/test_claude_sign_in.py",
    "tests/unit/test_eval_runner.py",
    "tests/unit/test_kb_read_gate_expansions.py",
    "tests/unit/test_hooks_write_gate.py",
    "tests/unit/test_lab_robustness.py",
    "tests/unit/test_symlink_write_gate.py",
    # shell and date behaviour that differs between macOS's and Linux's tools
    "tests/unit/test_prefilter_payload_cwd.py",
    "tests/unit/test_bootstrap_scout_tz.py",
    "tests/unit/test_shell_portability.py",
    "tests/unit/test_scoutctl_launcher.py",
    "tests/unit/test_bootstrap_install.py",
    # scripts/release.sh only ever runs on a Mac
    "tests/unit/test_release_script.py",
)

# The current tree keeps about 6,500 tests. Far fewer means a rule stopped
# matching, not that the suite shrank.
MIN_KEPT = 2000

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


def _rel(path: Any, root: Path) -> str:
    try:
        return Path(str(path)).resolve().relative_to(root).as_posix()
    except ValueError:
        return Path(str(path)).as_posix()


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
    elif node.module.split(".")[0] == "tests" and "tests" in here.parts:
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
    """
    if isinstance(node, (ast.Assign, ast.AnnAssign)) and isinstance(node.value, _COLLECTIONS):
        return None
    node = copy.deepcopy(node)
    for sub in ast.walk(node):
        body = getattr(sub, "body", None)
        if (
            isinstance(sub, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef))
            and body
            and isinstance(body[0], ast.Expr)
            and isinstance(body[0].value, ast.Constant)
            and isinstance(body[0].value.value, str)
        ):
            sub.body = body[1:] or [ast.Pass()]
    return ast.unparse(node)


def _module_facts(path: Any) -> frozenset[str]:
    """The module-level non-test names of a test file that name the platform, directly or through others.

    Helpers it imports from other files under tests/ count with what they name there.
    """
    here = Path(str(path)).resolve()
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
        code = _code(node)
        if code is None:
            continue
        for name in _bound_names(node):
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
    tests_dir = Path(str(item.config.rootpath)).resolve() / "tests"
    for defs in info.name2fixturedefs.values():
        for fixdef in defs:
            fn = getattr(fixdef, "func", None)
            if fn is None:
                continue
            src = _source(fn)
            if _AUTOUSE.search(src.split("def ", 1)[0]):
                continue  # applies to every test alike
            where = getattr(inspect.getmodule(fn), "__file__", None)
            if not where or tests_dir not in Path(where).resolve().parents:
                continue  # pytest's own and plugins' fixtures
            found = _platform_in(src, _module_facts(where))
            if found:
                return f"fixture {fixdef.argname} {found}"
    return None


def why(item: pytest.Item, root: Path) -> str | None:
    """Why the macOS leg of a pull request runs ``item``, or None when it doesn't."""
    rel = _rel(item.path, root)
    if rel.startswith(WHOLE_DIRS):
        return "folder"
    if _in_extra(item, rel):
        return "EXTRA"
    platform_names = _module_facts(item.path)
    for rule, found in (
        ("skipif", _skipif_reason(item)),
        ("params", _params_reason(item)),
        ("source", _source_reason(item, platform_names)),
    ):
        if found:
            return f"{rule} {found}"
    return None


def keep(item: pytest.Item, root: Path) -> bool:
    """Whether the macOS leg of a pull request runs ``item``."""
    return why(item, root) is not None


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
        "--macos-pr-explain",
        default=None,
        metavar="PATH",
        help="write each kept test's id and why it was kept to PATH (macos_pr_tests)",
    )


def pytest_collection_modifyitems(config: pytest.Config, items: list[pytest.Item]) -> None:
    root = Path(str(config.rootpath)).resolve()
    # EXTRA naming a file or test that is gone is caught by
    # tests/unit/test_ci_macos_pr_tests.py, which every leg runs.
    kept, dropped, reasons = [], [], []
    for item in items:
        reason = why(item, root)
        if reason is None:
            dropped.append(item)
        else:
            kept.append(item)
            reasons.append(f"{item.nodeid}\t{reason}")
    floor = config.getoption("--macos-pr-min-kept")
    if len(kept) < floor:
        # Raised in every xdist worker alike, so the run fails whichever reports first.
        raise pytest.UsageError(
            f"macos_pr_tests: kept {len(kept)} of {len(items)} tests, under the floor of {floor}: "
            "a selection rule stopped matching"
        )
    if dropped:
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
        Path(explain).write_text("".join(f"{r}\n" for r in reasons), encoding="utf-8")
