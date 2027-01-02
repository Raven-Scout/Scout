#!/usr/bin/env python3
"""Name the engine's test files a change can affect, or say to run them all (#933).

    scripts/affected-tests.py [BASE]          # BASE defaults to origin/main
    scripts/affected-tests.py --direct        # only the tests closest to the change

Compares the working tree (commits since the merge base with BASE, staged and
unstaged edits, untracked files) and prints the test files to run, one per
line, relative to plugin/engine: run them from there with
``.venv/bin/python -m pytest $(../../scripts/affected-tests.py)``. Why each
was chosen, and the summary, go to stderr (``--explain`` for every file).

It errs towards running more. It prints ``tests/``, the whole suite, when it
can't be sure, and says why:

- a conftest.py changed (its fixtures reach every test below it);
- a Python file under plugin/engine was added (other than a new test_*.py,
  which is simply run), deleted or renamed;
- a module changed that a conftest.py imports, directly or not;
- any other file changed: data, templates, phases, pyproject, workflows,
  scripts, docs. Tests read files in ways no import graph shows. The one
  exception is a changelog fragment (``*/changelog.d/*.md``), which picks the
  test files that mention "changelog".

Otherwise a changed module picks every test file that imports it, directly or
through other modules (a function-level import counts, and so does a
``"scout.x.y"`` string, as monkeypatch targets and ``-m`` arguments are), and
every test file that names its file (``live_run.py``) or walks a source tree.
A test file that runs scoutctl or a subprocess counts as importing
``scout.cli``, ``scout.__main__`` and ``scout.hooks.__main__``.

That is sound, and for the engine's own modules it nearly always says "run
everything": counting function-level imports, almost every module reaches
scout.cli, and the root conftest.py reaches almost every module.
``--heuristic`` follows only the engine's module-level imports (tests,
conftests and test helpers still count every import). It picks far fewer
files and can miss a test that reaches the change only through a function
that imports it when called: use it for a quick local loop, never as the last
check before pushing.

``--direct`` is the shortest list, a few files for most changes, and what
``scripts/check.py`` runs: the tests that import a changed module themselves
or name a changed file. Where more than ``HUB`` test files do (scout/cli.py),
it keeps those that mention a function or command the change is in. It says
"run everything" only for a conftest.py. It misses a test that reaches the
change through another module, so CI may still find one.

It is a local convenience, not CI's gate: CI still runs everything. It needs
only the standard library and git.
"""

from __future__ import annotations

import argparse
import ast
import fnmatch
import re
import subprocess
import sys
from collections import deque
from dataclasses import dataclass, field
from pathlib import Path, PurePosixPath

ENGINE = PurePosixPath("plugin/engine")
PACKAGES = ("scout", "tests")
# A test that starts a process may reach any engine code through these.
PROCESS_ENTRIES = ("scout.cli", "scout.__main__", "scout.hooks.__main__")
# A test file that starts any process counts; a conftest or helper only one that names the engine,
# so that one blocking `subprocess.run` in a conftest does not tie every test to the whole CLI.
PROCESS_WORDS = re.compile(r"scoutctl|subprocess|Popen|pexpect|\bsystem\b|\bexecv|-m\s*scout")
ENGINE_PROCESS_WORDS = re.compile(r"scoutctl|-m\s*scout")
# A test that walks a source tree, rather than importing what it reads.
TREE_WALK = re.compile(r"\brglob\(|os\.walk\(|glob\(\s*[\"']\*\*|walk_packages|iter_modules")
# ...over the source: located from the package, or from this file up to the engine or the repo.
SOURCE_ROOT = re.compile(
    r"scout\.__(?:file|path)__|[\"']scout[\"']|[\"']plugin[\"']|[\"']engine[\"']|parents\[\d\]|\.parent\.parent"
)
PACKAGE_WALK = re.compile(r"walk_packages|iter_modules")
# A module (engine or test helper) that reads the engine's Python source as text: it globs
# for scout/.../*.py. A test that imports one reads every engine file (test_env_registry
# through scout/scripts/env_reference.py).
SOURCE_SCAN = re.compile(r"(?:\brglob\(|\.glob\(|os\.walk\()")
PY_PATTERN = re.compile(r"[\"'][^\"'\n]*scout/[^\"'\n]*\*[^\"'\n]*\.py[\"']")  # "engine/scout/**/*.py"
DOTTED = re.compile(r"\b(?:scout|tests)(?:\.[A-Za-z_][A-Za-z0-9_]*)+\.?")
# --direct: a module with more direct test files than this is narrowed to what the change touched.
HUB = 40
# --direct: every command's help and exit codes are checked here, whatever the command.
CLI_TESTS = ("tests/unit/test_cli_help_text.py", "tests/unit/test_cli_surface.py")
# --direct: names too common to look for alone; these are looked for with their folder.
COMMON_NAMES = ("README.md", "SKILL.md", "CLAUDE.md", "__init__.py", "__main__.py", "cli.py")
CHANGELOG_FRAGMENT = re.compile(r"(^|/)changelog\.d/[^/]+\.md$")


@dataclass
class Graph:
    """The engine's modules and who imports whom."""

    files: dict[str, PurePosixPath] = field(default_factory=dict)  # module -> engine-relative path
    imports: dict[str, set[str]] = field(default_factory=dict)  # module -> modules it imports
    text: dict[str, str] = field(default_factory=dict)

    def importers(self) -> dict[str, set[str]]:
        rev: dict[str, set[str]] = {m: set() for m in self.files}
        for mod, deps in self.imports.items():
            for dep in deps:
                rev.setdefault(dep, set()).add(mod)
        return rev

    def closure(self, start: set[str]) -> set[str]:
        """Every module the given ones import, directly or not."""
        seen, todo = set(start), deque(start)
        while todo:
            for dep in self.imports.get(todo.popleft(), ()):
                if dep not in seen:
                    seen.add(dep)
                    todo.append(dep)
        return seen


def module_name(rel: PurePosixPath) -> str:
    parts = list(rel.with_suffix("").parts)
    if parts[-1] == "__init__":
        parts.pop()
    return ".".join(parts)


def _parents(mod: str) -> list[str]:
    parts = mod.split(".")
    return [".".join(parts[:i]) for i in range(1, len(parts))]


def _docstrings(tree: ast.AST) -> set[int]:
    ids = set()
    for node in ast.walk(tree):
        if isinstance(node, (ast.Module, ast.ClassDef, ast.FunctionDef, ast.AsyncFunctionDef)) and node.body:
            first = node.body[0]
            if isinstance(first, ast.Expr) and isinstance(first.value, ast.Constant):
                ids.add(id(first.value))
    return ids


def _in_functions(tree: ast.AST) -> set[int]:
    """The ids of every node inside a function body: code that runs only if it is called."""
    inside: set[int] = set()
    for node in ast.walk(tree):
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef, ast.Lambda)):
            for child in ast.walk(node):
                if child is not node:
                    inside.add(id(child))
    return inside


def code_words(tree: ast.AST, skip_nodes: set[int] = frozenset()) -> str:  # type: ignore[assignment]
    """The file's names and string literals, one per line: no comments, no docstrings."""
    skip = _docstrings(tree) | skip_nodes
    words: list[str] = []
    for node in ast.walk(tree):
        if id(node) in skip_nodes:
            continue
        if isinstance(node, ast.Constant) and isinstance(node.value, str) and id(node) not in skip:
            words.append(node.value)
        elif isinstance(node, ast.Name):
            words.append(node.id)
        elif isinstance(node, ast.Attribute):
            words.append(node.attr)
        elif isinstance(node, ast.alias):
            words.append(node.name)
    return "\n".join(words)


def build_graph(engine: Path, lazy: bool = True) -> Graph:
    """With ``lazy`` False, an import inside a function of the engine (scout/) doesn't count: the
    heuristic mode. Test files, conftests and test helpers count every import either way."""
    graph = Graph()
    for pkg in PACKAGES:
        for path in sorted((engine / pkg).rglob("*.py")):
            rel = PurePosixPath(path.relative_to(engine).as_posix())
            graph.files[module_name(rel)] = rel
            graph.text[module_name(rel)] = path.read_text(encoding="utf-8", errors="replace")
    known = set(graph.files)

    def resolve(name: str) -> set[str]:
        """The module a dotted name is, or is in, and the packages around it."""
        name = name.rstrip(".")
        while name and name not in known:
            name = name.rpartition(".")[0]
        return {name, *_parents(name)} & known if name else set()

    for mod, src in graph.text.items():
        deps: set[str] = set()
        is_pkg = graph.files[mod].name == "__init__.py"
        try:
            tree: ast.AST | None = ast.parse(src)
        except SyntaxError:
            tree = None
        skip = _in_functions(tree) if tree and not lazy and mod.split(".")[0] == "scout" else set()
        # A file that won't parse is judged on its whole text.
        words_text = code_words(tree, skip) if tree else src
        for node in ast.walk(tree) if tree else ():
            if id(node) in skip:
                continue
            if isinstance(node, ast.Import):
                for alias in node.names:
                    deps |= resolve(alias.name)
            elif isinstance(node, ast.ImportFrom):
                if node.level:
                    base = mod.split(".") if is_pkg else mod.split(".")[:-1]
                    base = base[: len(base) - (node.level - 1)]
                    target = ".".join([*base, node.module] if node.module else base)
                else:
                    target = node.module or ""
                deps |= resolve(target)
                for alias in node.names:
                    deps |= resolve(f"{target}.{alias.name}") if f"{target}.{alias.name}" in known else set()
        # Strings: monkeypatch targets, `-m scout.x`, importlib.import_module("scout.x").
        for word in DOTTED.findall(words_text):
            if word.endswith("."):  # "scout.kb." + name: anything in that package
                prefix = word
                deps |= {m for m in known if m.startswith(prefix)}
            deps |= resolve(word)
        words = PROCESS_WORDS if is_test_file(graph.files[mod]) else ENGINE_PROCESS_WORDS
        if mod.startswith("tests.") and words.search(words_text):
            deps |= {m for m in PROCESS_ENTRIES if m in known}
        if PACKAGE_WALK.search(words_text):  # imports whatever it finds
            deps |= {m for m in known if m.startswith("scout.")}
        deps.discard(mod)
        graph.imports[mod] = deps
    return graph


@dataclass
class Selection:
    all_reason: str | None = None
    tests: dict[str, str] = field(default_factory=dict)  # engine-relative test path -> why


def is_test_file(rel: PurePosixPath) -> bool:
    return rel.parts[0] == "tests" and fnmatch.fnmatchcase(rel.name, "test_*.py")


def select(changes: list[tuple[str, str]], engine: Path, graph: Graph | None = None) -> Selection:
    """changes: (git status letter, repo-relative path)."""
    sel = Selection()
    graph = graph or build_graph(engine)
    by_path = {str(p): m for m, p in graph.files.items()}
    tests = {m for m, p in graph.files.items() if is_test_file(p)}
    conftests = {m for m, p in graph.files.items() if p.name == "conftest.py"}
    conftest_reach = graph.closure(conftests) - conftests
    changed_mods: dict[str, str] = {}
    changelog = False

    for status, path in changes:
        repo_path = PurePosixPath(path)
        if CHANGELOG_FRAGMENT.search(path):
            changelog = True
            continue
        try:
            rel = repo_path.relative_to(ENGINE)
        except ValueError:
            sel.all_reason = f"{path} changed, outside the engine"
            return sel
        if rel.suffix != ".py" or rel.parts[0] not in PACKAGES:
            sel.all_reason = f"{path} changed: tests may read it in ways no import shows"
            return sel
        if rel.name == "conftest.py":
            sel.all_reason = f"{path} changed: its fixtures reach every test below it"
            return sel
        if status[0] in "DR" or (status[0] in "A?" and not is_test_file(rel)):
            sel.all_reason = f"{path} was {'added' if status[0] in 'A?' else 'deleted or renamed'}"
            return sel
        mod = by_path.get(str(rel))
        if mod is None:  # deleted after all, or not a module we parsed
            sel.all_reason = f"{path} is not a module of the engine any more"
            return sel
        if mod in conftest_reach:
            sel.all_reason = f"{path} changed and a conftest.py imports it, so it reaches every test"
            return sel
        changed_mods[mod] = path

    importers = graph.importers()
    scanners = {
        m
        for m, src in graph.text.items()
        if not is_test_file(graph.files[m]) and SOURCE_SCAN.search(src) and PY_PATTERN.search(src)
    }
    scanner_users = _reverse_closure(importers, scanners) & tests
    for mod in changed_mods:
        via: dict[str, str] = {mod: mod}  # module -> the module it imports on its way to the change
        todo = deque([mod])
        while todo:
            cur = todo.popleft()
            for user in importers.get(cur, ()):
                if user not in via:
                    via[user] = cur
                    todo.append(user)
        for t in tests & set(via):
            sel.tests.setdefault(str(graph.files[t]), "changed" if t == mod else _chain(graph, via, t))
        if not mod.startswith("tests."):
            filename = graph.files[mod].name
            for t in tests:
                src = graph.text[t]
                if filename != "__init__.py" and filename in src:
                    sel.tests.setdefault(str(graph.files[t]), f"names {filename}")
                elif TREE_WALK.search(src) and SOURCE_ROOT.search(src):
                    sel.tests.setdefault(str(graph.files[t]), "walks a source tree")
                elif t in scanner_users:
                    sel.tests.setdefault(str(graph.files[t]), "imports a module that reads source files as text")
    if changelog:
        for t in tests:
            if "changelog" in graph.text[t].lower():
                sel.tests.setdefault(str(graph.files[t]), "a changelog fragment changed")
    return sel


def changed_lines(base: str, repo: Path, path: str) -> set[int]:
    """The line numbers, in the working tree's copy, that differ from the merge base with BASE."""
    diff = subprocess.run(
        ["git", "-C", str(repo), "diff", "-U0", "--no-color", "--no-ext-diff", merge_base(base, repo), "--", path],
        check=True,
        capture_output=True,
        text=True,
    ).stdout
    lines: set[int] = set()
    for start, count in re.findall(r"^@@ -\S+ \+(\d+)(?:,(\d+))? @@", diff, re.MULTILINE):
        # A pure deletion has count 0 and names the line before it.
        lines |= set(range(int(start), int(start) + max(int(count or 1), 1)))
    return lines


def touched(src: str, lines: set[int]) -> list[set[str]]:
    """What a test of the changed lines would mention: for each top-level function or class they are in,
    its name; for a command, also ``{group, command}``, which a test has to name together."""
    try:
        tree = ast.parse(src)
    except SyntaxError:
        return []
    wanted: list[set[str]] = []
    # Some groups are defined inside a function that registers them, so look at every depth.
    for node in ast.walk(tree):
        if not isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
            continue
        first = min([node.lineno, *(d.lineno for d in node.decorator_list)])
        if not lines & set(range(first, (node.end_lineno or node.lineno) + 1)):
            continue
        wanted.append({node.name})
        for deco in node.decorator_list:
            func = deco.func if isinstance(deco, ast.Call) else None
            if not (isinstance(func, ast.Attribute) and func.attr == "command" and isinstance(func.value, ast.Name)):
                continue
            args = deco.args if isinstance(deco, ast.Call) else []
            given = args[0].value if args and isinstance(args[0], ast.Constant) else None
            command = given if isinstance(given, str) else node.name.strip("_").replace("_", "-")
            group = func.value.id.removesuffix("app").strip("_").replace("_", "-")
            wanted.append({group, command} if group else {command})
    return wanted


def _mentions(src: str, wanted: list[set[str]]) -> str | None:
    for words in wanted:
        if all(re.search(rf"(?<![\w-]){re.escape(w)}(?![\w-])", src) for w in words):
            return " ".join(sorted(words))
    return None


def select_direct(changes: list[tuple[str, str]], engine: Path, base: str, repo: Path) -> Selection:
    """The tests closest to the change: a few files, and it can miss some."""
    sel = Selection()
    graph = build_graph(engine, lazy=False)
    importers = graph.importers()
    by_path = {str(p): m for m, p in graph.files.items()}
    tests = {m for m, p in graph.files.items() if is_test_file(p)}

    def pick(mods: set[str], why: str) -> None:
        for m in mods:
            sel.tests.setdefault(str(graph.files[m]), why)

    for _status, path in changes:
        repo_path = PurePosixPath(path)
        if CHANGELOG_FRAGMENT.search(path):
            continue  # scripts/check.py and CI run the changelog check itself
        if repo_path.name == "conftest.py":
            sel.all_reason = f"{path} changed: its fixtures reach every test below it"
            return sel
        mod = by_path.get(path.removeprefix(f"{ENGINE}/"))
        if mod in tests:
            pick({mod}, "changed")
            continue
        name = repo_path.name if repo_path.name not in COMMON_NAMES else "/".join(repo_path.parts[-2:])
        near = {t for t in tests if name in graph.text[t]}
        if mod:
            near |= importers.get(mod, set()) & tests
            if mod.startswith("tests."):  # a helper: what uses it, through other helpers too
                near |= _reverse_closure(importers, {mod}) & tests
        elif path.startswith("plugin/phases/"):
            near |= {t for t in tests if t.rpartition(".")[2].startswith("test_phase")}
        why = f"imports or names {name}"
        if len(near) > HUB and mod:
            wanted = touched(graph.text[mod], changed_lines(base, repo, path))
            near = {t for t in near if _mentions(graph.text[t], wanted)}
            why = f"mentions what changed in {name}"
        pick(near, why)
        if mod and repo_path.name == "cli.py":
            pick({m for m in tests if str(graph.files[m]) in CLI_TESTS}, "checks every command")
    return sel


def _reverse_closure(importers: dict[str, set[str]], start: set[str]) -> set[str]:
    """The given modules and every module that imports one of them, directly or not."""
    seen, todo = set(start), deque(start)
    while todo:
        for user in importers.get(todo.popleft(), ()):
            if user not in seen:
                seen.add(user)
                todo.append(user)
    return seen


def _chain(graph: Graph, via: dict[str, str], test: str) -> str:
    hops = []
    cur = via[test]
    while True:
        hops.append(str(graph.files[cur]))
        if via[cur] == cur:
            break
        cur = via[cur]
    return "imports " + " <- ".join(reversed(hops))


def merge_base(base: str, repo: Path) -> str:
    cmd = ["git", "-C", str(repo), "merge-base", base, "HEAD"]
    return subprocess.run(cmd, check=True, capture_output=True, text=True).stdout.strip()


def changed_files(base: str, repo: Path) -> list[tuple[str, str]]:
    def git(*args: str) -> str:
        return subprocess.run(["git", "-C", str(repo), *args], check=True, capture_output=True, text=True).stdout

    seen: dict[str, str] = {}
    # Against the working tree: commits since the merge base, staged and unstaged edits.
    for line in git("diff", "--name-status", "-M", merge_base(base, repo)).splitlines():
        fields = line.split("\t")
        status = fields[0]
        for p in fields[1:]:  # a rename names both sides: both count as renamed
            seen[p] = status if status[0] != "M" or p not in seen else seen[p]
    for p in git("ls-files", "--others", "--exclude-standard").splitlines():
        seen.setdefault(p, "?")
    return sorted((s, p) for p, s in seen.items())


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=(__doc__ or "").split("\n\n")[0])
    ap.add_argument(
        "base", nargs="?", default="origin/main", help="branch or commit to compare with (default origin/main)"
    )
    ap.add_argument("--repo", type=Path, default=Path(__file__).resolve().parents[1], help=argparse.SUPPRESS)
    ap.add_argument("--explain", action="store_true", help="say on stderr why each test file was chosen")
    mode = ap.add_mutually_exclusive_group()
    mode.add_argument(
        "--direct",
        action="store_true",
        help="only the tests that import or name what changed: the shortest list, and it can miss some",
    )
    mode.add_argument(
        "--heuristic",
        action="store_true",
        help="follow only module-level imports in scout/: far fewer files, and it can miss some",
    )
    args = ap.parse_args(argv)

    repo = args.repo
    try:
        changes = changed_files(args.base, repo)
    except subprocess.CalledProcessError as exc:
        print(f"affected-tests: git failed ({exc.stderr.strip()}); run everything", file=sys.stderr)
        print("tests/")
        return 0
    engine = repo / ENGINE
    if args.direct:
        sel = select_direct(changes, engine, args.base, repo)
        print("affected-tests: direct: only the closest tests; CI runs them all", file=sys.stderr)
    else:
        sel = select(changes, engine, build_graph(engine, lazy=not args.heuristic))
    if args.heuristic:
        print(
            "affected-tests: heuristic: imports inside scout/ functions not followed, so it can miss tests",
            file=sys.stderr,
        )
    if sel.all_reason:
        print(f"affected-tests: run everything: {sel.all_reason}", file=sys.stderr)
        print("tests/")
        return 0
    for path in sorted(sel.tests):
        if args.explain:
            print(f"  {path}: {sel.tests[path]}", file=sys.stderr)
        print(path)
    print(
        f"affected-tests: {len(sel.tests)} test files for {len(changes)} changed files"
        + ("" if sel.tests else " (none: pytest given no paths runs everything)"),
        file=sys.stderr,
    )
    return 0


if __name__ == "__main__":
    sys.exit(main())
