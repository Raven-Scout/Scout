"""pytest plugin: on a pull request, plugin-test's macOS leg runs only the tests
that can come out differently on a Mac.

Loaded by `.github/workflows/plugin-test.yml` on the macOS leg of a pull
request only: the step copies this file into the venv's site-packages and runs
`pytest -p macos_pr_tests`. Not through PYTHONPATH: the suite's subprocesses
would inherit it, and the read gate judges Python commands by it. Ubuntu runs
the whole suite on every pull request, and the push to main after a merge runs
the whole suite on macOS too, so nothing here leaves a test unrun on a Mac for
longer than one merge.

Why: GitHub's free macOS arm64 runners are scarce. A macOS job that waits too
long for one is cancelled ("The job was not acquired by Runner of type hosted
even after multiple attempts") and the required check goes red although no
test ran. The whole suite held a macOS runner for 20 to 44 minutes on every
pull request, and the next pull request waited behind it (#921, #933).

A test is kept when any of these holds:

- its file is under tests/integration, tests/smoke or tests/concurrency
  (WHOLE_DIRS): whole runs through the shipped shell scripts, real processes
  and locks, on the real OS;
- it carries a `skipif` whose condition or reason names the platform
  (PLATFORM below): today that is every test that skips on Linux;
- its own source, its class's, or the source of a fixture it uses that is
  defined in its test module, names the platform: `sys.platform`, Darwin,
  sandbox-exec, libproc, launchd, zsh, a case-insensitive disk, /private/var,
  birth times, the hook's prefilter.sh, the keychain. A test that skips at run
  time says why in those words, so a new one is kept without anyone listing it;
- its file is listed in EXTRA.

Everything else is deselected. With `--macos-pr-counts PATH` the plugin writes
"<kept> <collected>" to PATH for the job summary.
tests/unit/test_ci_macos_pr_tests.py pins the rules.
"""

from __future__ import annotations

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
    r"|case.(?:in)?sensitive"
    r"|/private/(?:var|tmp)"
    r"|st_birthtime"
    r"|[Pp]refilter|PREFILTER"
    r"|keychain|osascript|pbcopy|plutil|xattr"
)

# Test files (relative to plugin/engine) to run whole on macOS whatever their
# text says. Add one when a platform difference shows up that PLATFORM misses.
EXTRA: tuple[str, ...] = ()

_source_cache: dict[Any, str] = {}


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


def _rel(item: pytest.Item, root: Path) -> str:
    try:
        return Path(str(item.path)).resolve().relative_to(root).as_posix()
    except ValueError:
        return Path(str(item.path)).as_posix()


def _names_platform_in_skipif(item: pytest.Item) -> bool:
    for mark in item.iter_markers("skipif"):
        texts = [str(mark.kwargs.get("reason", ""))]
        texts += [a for a in mark.args if isinstance(a, str)]
        if any(PLATFORM.search(t) for t in texts):
            return True
    return False


def _names_platform_in_source(item: pytest.Item) -> bool:
    func = getattr(item, "function", None)
    if func is None:
        return False
    if PLATFORM.search(_source(func)):
        return True
    cls = getattr(item, "cls", None)
    if cls is not None and PLATFORM.search(_source(cls)):
        return True
    module = getattr(item, "module", None)
    info = getattr(item, "_fixtureinfo", None)
    if module is None or info is None:
        return False
    for defs in info.name2fixturedefs.values():
        for fixdef in defs:
            fn = getattr(fixdef, "func", None)
            if fn is not None and getattr(fn, "__module__", None) == module.__name__ and PLATFORM.search(_source(fn)):
                return True
    return False


def keep(item: pytest.Item, root: Path) -> bool:
    """Whether the macOS leg of a pull request runs ``item``."""
    rel = _rel(item, root)
    return (
        rel.startswith(WHOLE_DIRS) or rel in EXTRA or _names_platform_in_skipif(item) or _names_platform_in_source(item)
    )


def pytest_addoption(parser: pytest.Parser) -> None:
    parser.addoption(
        "--macos-pr-counts",
        default=None,
        metavar="PATH",
        help='write "<kept> <collected>" to PATH (macos_pr_tests: the job summary reads it)',
    )


def pytest_collection_modifyitems(config: pytest.Config, items: list[pytest.Item]) -> None:
    root = Path(str(config.rootpath)).resolve()
    missing = [e for e in EXTRA if not (root / e).is_file()]
    if missing:
        raise pytest.UsageError(f"macos_pr_tests: EXTRA names files that are not there: {missing}")
    kept, dropped = [], []
    for item in items:
        (kept if keep(item, root) else dropped).append(item)
    if dropped:
        config.hook.pytest_deselected(items=dropped)
        items[:] = kept
    # Under xdist every worker collects and decides alike; one of them (or the
    # only process, without xdist) writes the counts for the job summary.
    out = config.getoption("--macos-pr-counts")
    if out and os.environ.get("PYTEST_XDIST_WORKER", "gw0") == "gw0":
        Path(out).write_text(f"{len(kept)} {len(kept) + len(dropped)}\n", encoding="utf-8")
