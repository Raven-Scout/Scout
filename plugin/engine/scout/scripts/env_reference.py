"""The environment-variable reference: find what the code reads, and render ``scout.env_registry`` as a page (#943).

Scout is switched by environment variables that the engine, its hooks, the run templates and the run prompts
read. ``scout/env_registry.py`` lists every one; this module finds them in the code, so a test can fail when the
code reads a variable the registry doesn't list, or the registry lists one nothing reads, and renders the
registry as ``docs/reference/environment.md``.

What it scans (paths under ``plugin/``):

* Python (``engine/scout``, ``templates``, ``scripts``): a read through ``os.environ`` (``.get``, ``[...]``,
  ``.pop``, ``.setdefault``, ``in``) or ``os.getenv``, whatever the variable is called. The name may be a
  literal, a constant (in the same file, or ``module.NAME`` from another ``scout`` module), or the loop name of
  a comprehension or ``for`` over a literal tuple of names; anything else is an *unresolved* read, which
  ``env_registry.DYNAMIC_READS`` must explain. Every string literal that is exactly a ``SCOUT_*`` name counts
  too (the name of a variable the code reads through a copied ``env`` dict, or sets for a program it starts),
  and so does a ``$SCOUT_*`` reference inside a string (shell or prompt text the engine writes). An f-string or
  ``+`` that builds a ``SCOUT_*`` name from a prefix is a *dynamic prefix*, which
  ``env_registry.DYNAMIC_PREFIXES`` must explain.
* Shell (``engine/bin/scoutctl``, ``engine/deploy``, ``hooks``, ``scripts``, ``templates``; the commands in
  ``hooks/hooks.json``): a ``$SCOUT_*`` or ``${SCOUT_*}`` reference to a name the file doesn't assign, or reads
  with a non-empty default (``${SCOUT_X:-30}``, ``${SCOUT_X:=30}``), and a name the file exports. A
  ``SCOUT_*`` name a script assigns and reads itself, without exporting it, is a shell variable, not part of
  the environment. Only ``SCOUT_*`` names: other names a script reads are the host's.
* Run prompts (``phases``, ``commands``, ``skills``): a ``$SCOUT_*`` reference, which a run's shell expands.

``python -m scout.scripts.env_reference`` writes the page; ``--check`` exits 1 when it is stale;
``--where NAME`` lists every file that names a variable.
"""

from __future__ import annotations

import argparse
import ast
import json
import re
import sys
from collections import defaultdict
from collections.abc import Iterable, Iterator
from dataclasses import dataclass, field
from pathlib import Path

from scout import env_registry as reg

_SUMMARY = "Write or check the environment-variable reference page."
PLUGIN_ROOT = Path(__file__).resolve().parents[3]
REPO_ROOT = PLUGIN_ROOT.parent
PAGE = REPO_ROOT / "docs" / "reference" / "environment.md"

PYTHON_GLOBS = ("engine/scout/**/*.py", "templates/**/*.py", "scripts/**/*.py")
SHELL_GLOBS = (
    "engine/bin/scoutctl",
    "engine/deploy/**/*.sh",
    "hooks/*.sh",
    "scripts/**/*.sh",
    "templates/**/*.sh",
    "templates/**/*.sh.tmpl",
)
HOOKS_JSON = "hooks/hooks.json"
PROMPT_GLOBS = ("phases/**/*.md", "commands/**/*.md", "skills/**/*.md")

NAME_RE = re.compile(r"SCOUT_[A-Z0-9_]*[A-Z0-9]")
_DOLLAR_REF = re.compile(r"\$\{?[#!]?(SCOUT_[A-Z0-9_]*[A-Z0-9])(?![A-Za-z0-9_])")
_PREFIX_TAIL = re.compile(r"(?:^|\$\{?)SCOUT_[A-Z0-9_]*\Z")
_ENVIRON_METHODS = frozenset({"get", "pop", "setdefault"})


@dataclass
class Scan:
    """What the code does with environment variables. Paths are relative to ``plugin/``."""

    reads: dict[str, set[str]] = field(default_factory=lambda: defaultdict(set))
    """name -> the files that read it."""
    mentions: dict[str, set[str]] = field(default_factory=lambda: defaultdict(set))
    """``SCOUT_*`` name -> the files that name it without a read we can see (set for a child, a copied env)."""
    unresolved: set[tuple[str, str]] = field(default_factory=set)
    """(file, expression) of a Python environ read whose variable name can't be worked out."""
    prefixes: set[tuple[str, str]] = field(default_factory=set)
    """(file, prefix) of a ``SCOUT_*`` name built at run time."""

    def names(self) -> set[str]:
        return set(self.reads) | set(self.mentions)

    def files(self, name: str) -> set[str]:
        return self.reads.get(name, set()) | self.mentions.get(name, set())


def _files(root: Path, globs: Iterable[str]) -> Iterator[Path]:
    seen: set[Path] = set()
    for pattern in globs:
        for path in sorted(root.glob(pattern)):
            if path.is_file() and path not in seen:
                seen.add(path)
                yield path


# --- Python -------------------------------------------------------------------------------------------------


def _module_name(root: Path, path: Path) -> str | None:
    """``scout.kb.hook`` for ``engine/scout/kb/hook.py``; None outside the package."""
    try:
        rel = path.relative_to(root / "engine")
    except ValueError:
        return None
    parts = list(rel.with_suffix("").parts)
    if parts[-1] == "__init__":
        parts.pop()
    return ".".join(parts)


def _str_constants(nodes: list[ast.AST]) -> dict[str, set[str]]:
    """Every ``NAME = "text"`` anywhere in the file (module, class or function level): name -> its values."""
    out: dict[str, set[str]] = defaultdict(set)
    for node in nodes:
        if isinstance(node, (ast.Assign, ast.AnnAssign)) and isinstance(node.value, ast.Constant):
            if not isinstance(node.value.value, str):
                continue
            targets = node.targets if isinstance(node, ast.Assign) else [node.target]
            for target in targets:
                if isinstance(target, ast.Name):
                    out[target.id].add(node.value.value)
    return out


def _str_tuples(nodes: list[ast.AST]) -> dict[str, set[str]]:
    """``NAMES = ("A", "B")`` (or a list, set or ``frozenset({...})``) anywhere in the file: name -> the strings."""
    out: dict[str, set[str]] = defaultdict(set)
    for node in nodes:
        if isinstance(node, (ast.Assign, ast.AnnAssign)) and node.value is not None:
            values = _literal_strings(node.value)
            if values is None:
                continue
            targets = node.targets if isinstance(node, ast.Assign) else [node.target]
            for target in targets:
                if isinstance(target, ast.Name):
                    out[target.id] |= values
    return out


def _literal_strings(node: ast.expr) -> set[str] | None:
    """The strings of a literal tuple, list or set of strings (or ``frozenset``/``set``/``tuple`` of one)."""
    if (
        isinstance(node, ast.Call)
        and isinstance(node.func, ast.Name)
        and node.func.id in {"frozenset", "set", "tuple"}
        and len(node.args) == 1
    ):
        node = node.args[0]
    if isinstance(node, (ast.Tuple, ast.List, ast.Set)) and node.elts:
        if all(isinstance(e, ast.Constant) and isinstance(e.value, str) for e in node.elts):
            return {e.value for e in node.elts if isinstance(e, ast.Constant) and isinstance(e.value, str)}
    return None


def _import_aliases(nodes: list[ast.AST], module: str | None) -> dict[str, str]:
    """Local name -> the ``scout`` module it is bound to (``import scout.x as y``, ``from scout import x``)."""
    out: dict[str, str] = {}
    package = module.rsplit(".", 1)[0] if module else None
    for node in nodes:
        if isinstance(node, ast.Import):
            for alias in node.names:
                if alias.asname:
                    out[alias.asname] = alias.name
        elif isinstance(node, ast.ImportFrom):
            base = node.module or ""
            if node.level:
                if package is None:
                    continue
                anchor = package.split(".")
                anchor = anchor[: len(anchor) - (node.level - 1)] if node.level > 1 else anchor
                base = ".".join([*anchor, base]) if base else ".".join(anchor)
            for alias in node.names:
                out[alias.asname or alias.name] = f"{base}.{alias.name}" if base else alias.name
    return out


def _is_environ(node: ast.expr) -> bool:
    return (isinstance(node, ast.Attribute) and node.attr == "environ") or (
        isinstance(node, ast.Name) and node.id == "environ"
    )


def _not_names(nodes: list[ast.AST]) -> set[int]:
    """The ``id`` of every string that is prose or a Python name, not a variable: docstrings and ``__all__``."""
    out: set[int] = set()
    for node in nodes:
        if isinstance(node, (ast.Module, ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)) and node.body:
            first = node.body[0]
            if isinstance(first, ast.Expr) and isinstance(first.value, ast.Constant):
                out.add(id(first.value))
        if isinstance(node, ast.Assign) and any(isinstance(t, ast.Name) and t.id == "__all__" for t in node.targets):
            out |= {id(elt) for elt in ast.walk(node.value) if isinstance(elt, ast.Constant)}
    return out


def _loop_names(nodes: list[ast.AST], tuples: dict[str, set[str]]) -> dict[int, set[str]]:
    """The names a loop variable takes, for each use of it inside its own loop: ``for k in ("A", "B")`` and
    comprehensions over a literal tuple (or a name bound to one). Keyed by the ``id`` of the using ``Name``."""
    out: dict[int, set[str]] = {}

    def values_of(iterable: ast.expr) -> set[str] | None:
        values = _literal_strings(iterable)
        if values is None and isinstance(iterable, ast.Name):
            values = tuples.get(iterable.id)
        return values or None

    def bind(target: ast.expr, iterable: ast.expr, scope: Iterable[ast.AST]) -> None:
        values = values_of(iterable)
        if not isinstance(target, ast.Name) or values is None:
            return
        for part in scope:
            for node in ast.walk(part):
                if isinstance(node, ast.Name) and node.id == target.id and isinstance(node.ctx, ast.Load):
                    out[id(node)] = values

    for node in nodes:
        if isinstance(node, (ast.For, ast.AsyncFor)):
            bind(node.target, node.iter, [*node.body, *node.orelse])
        elif isinstance(node, (ast.ListComp, ast.SetComp, ast.GeneratorExp, ast.DictComp)):
            heads: list[ast.AST] = [node.key, node.value] if isinstance(node, ast.DictComp) else [node.elt]
            for i, gen in enumerate(node.generators):
                later = node.generators[i + 1 :]
                bind(gen.target, gen.iter, [*heads, *gen.ifs, *(g for g in later)])
    return out


def _environ_read(node: ast.AST) -> ast.expr | None:
    """The name expression of an environ read (``os.environ.get(X)``, ``os.getenv(X)``, ``os.environ[X]``,
    ``X in os.environ``); None when the node is no such read."""
    if isinstance(node, ast.Call) and node.args:
        func = node.func
        if isinstance(func, ast.Attribute) and func.attr in _ENVIRON_METHODS and _is_environ(func.value):
            return node.args[0]
        if (isinstance(func, ast.Attribute) and func.attr == "getenv") or (
            isinstance(func, ast.Name) and func.id == "getenv"
        ):
            return node.args[0]
    if isinstance(node, ast.Subscript) and _is_environ(node.value) and isinstance(node.ctx, ast.Load):
        return node.slice
    if isinstance(node, ast.Compare) and len(node.comparators) == 1 and _is_environ(node.comparators[0]):
        if isinstance(node.ops[0], (ast.In, ast.NotIn)):
            return node.left
    return None


def _scout_get(node: ast.AST) -> str | None:
    """A ``SCOUT_*`` name read from any mapping: ``env.get("SCOUT_X")`` or ``env["SCOUT_X"]`` (a copied env)."""
    key: ast.expr | None = None
    if isinstance(node, ast.Call) and node.args and isinstance(node.func, ast.Attribute) and node.func.attr == "get":
        key = node.args[0]
    elif isinstance(node, ast.Subscript) and isinstance(node.ctx, ast.Load):
        key = node.slice
    if isinstance(key, ast.Constant) and isinstance(key.value, str) and NAME_RE.fullmatch(key.value):
        return key.value
    return None


def _add_prefix(scan: Scan, rel: str, text: str) -> None:
    """Record the ``SCOUT_*`` name that ``text`` ends with, when a run-time value follows it."""
    if (match := _PREFIX_TAIL.search(text)) is not None:
        scan.prefixes.add((rel, match.group(0).lstrip("${")))


@dataclass
class _Source:
    rel: str
    module: str | None
    nodes: list[ast.AST]
    """Every node of the file, walked once."""
    constants: dict[str, set[str]]


def _python_sources(root: Path) -> list[_Source]:
    sources = []
    for path in _files(root, PYTHON_GLOBS):
        rel = path.relative_to(root).as_posix()
        nodes = list(ast.walk(ast.parse(path.read_text(encoding="utf-8"), filename=rel)))
        sources.append(_Source(rel, _module_name(root, path), nodes, _str_constants(nodes)))
    return sources


@dataclass
class _Resolver:
    """Works out the variable names an environ read's name expression can be, in one file."""

    local: dict[str, set[str]]
    loops: dict[int, set[str]]
    aliases: dict[str, str]
    constants: dict[str, dict[str, set[str]]]

    def __call__(self, expr: ast.expr) -> set[str] | None:
        if isinstance(expr, ast.Constant) and isinstance(expr.value, str):
            return {expr.value}
        if isinstance(expr, ast.Name):
            return self.loops.get(id(expr)) or self.local.get(expr.id) or None
        if isinstance(expr, ast.Attribute) and isinstance(expr.value, ast.Name):
            target = self.aliases.get(expr.value.id)
            if target is not None:
                return self.constants.get(target, {}).get(expr.attr) or None
        return None


def _scan_python(root: Path, scan: Scan) -> None:
    sources = _python_sources(root)
    # ``scout`` module -> its string constants, for ``module.NAME`` reads across modules.
    constants = {s.module: s.constants for s in sources if s.module is not None}
    for source in sources:
        rel, nodes = source.rel, source.nodes
        resolve = _Resolver(
            source.constants,
            _loop_names(nodes, _str_tuples(nodes)),
            _import_aliases(nodes, source.module),
            constants,
        )
        skip = _not_names(nodes)

        for node in nodes:
            if isinstance(node, ast.Constant) and isinstance(node.value, str) and id(node) not in skip:
                if NAME_RE.fullmatch(node.value):
                    scan.mentions[node.value].add(rel)
                for match in _DOLLAR_REF.finditer(node.value):
                    scan.reads[match.group(1)].add(rel)
            elif isinstance(node, ast.JoinedStr):
                for part in node.values[:-1]:
                    if isinstance(part, ast.Constant) and isinstance(part.value, str):
                        _add_prefix(scan, rel, part.value)
            elif isinstance(node, ast.BinOp) and isinstance(node.op, ast.Add):
                if isinstance(node.left, ast.Constant) and isinstance(node.left.value, str):
                    _add_prefix(scan, rel, node.left.value)
            expr = _environ_read(node)
            if expr is not None:
                names = resolve(expr)
                if names is None:
                    scan.unresolved.add((rel, ast.unparse(expr)))
                else:
                    for name in names:
                        scan.reads[name].add(rel)
                continue
            copied = _scout_get(node)
            if copied is not None:
                scan.reads[copied].add(rel)


# --- shell --------------------------------------------------------------------------------------------------


def _uncomment(text: str) -> str:
    return "\n".join(line for line in text.splitlines() if not line.lstrip().startswith("#"))


_ASSIGNMENT = re.compile(r"(?<![\w$.-])([A-Za-z_][A-Za-z0-9_]*)\+?=")
_EMBEDDED_PY_READ = re.compile(r"""(?:environ\.get|environ\[|getenv)\(?\s*["'](SCOUT_[A-Z0-9_]*[A-Z0-9])["']""")
_COMMAND_END = frozenset("\n;&|)}#")


def _skip_single(text: str, i: int) -> int:
    """Past the ``'`` that closes a single-quoted string whose body starts at ``i``."""
    close = text.find("'", i)
    return len(text) if close < 0 else close + 1


def _skip_double(text: str, i: int) -> int:
    """Past the ``"`` that closes a double-quoted string whose body starts at ``i``."""
    while i < len(text):
        c = text[i]
        if c == "\\":
            i += 2
        elif c == '"':
            return i + 1
        elif c == "$" and text[i + 1 : i + 2] in ("(", "{"):
            i = _skip_group(text, i + 2, ")" if text[i + 1] == "(" else "}")
        else:
            i += 1
    return i


def _skip_group(text: str, i: int, closer: str) -> int:
    """Past the ``closer`` that ends a ``$(...)``, ``${...}`` or ``(...)`` whose body starts at ``i``."""
    while i < len(text):
        c = text[i]
        if c == "\\":
            i += 2
        elif c == "'":
            i = _skip_single(text, i + 1)
        elif c == '"':
            i = _skip_double(text, i + 1)
        elif c == "$" and text[i + 1 : i + 2] in ("(", "{"):
            i = _skip_group(text, i + 2, ")" if text[i + 1] == "(" else "}")
        elif c == "(":
            i = _skip_group(text, i + 1, ")")
        elif c == closer:
            return i + 1
        else:
            i += 1
    return i


def _word_end(text: str, i: int) -> int:
    """The index just past the shell word starting at ``i`` (quotes, ``$(...)`` and ``${...}`` kept whole)."""
    while i < len(text):
        c = text[i]
        if c == "\\":
            i += 2
        elif c == "'":
            i = _skip_single(text, i + 1)
        elif c == '"':
            i = _skip_double(text, i + 1)
        elif c == "$" and text[i + 1 : i + 2] in ("(", "{"):
            i = _skip_group(text, i + 2, ")" if text[i + 1] == "(" else "}")
        elif c in " \t" or c in _COMMAND_END:
            return i
        else:
            i += 1
    return i


def _skip_blanks(text: str, i: int) -> int:
    while i < len(text) and text[i] in " \t":
        i += 1
    return i


def _assignments(text: str) -> tuple[set[str], set[str]]:
    """``SCOUT_*`` names assigned as shell variables, and ones given to a single command (``SCOUT_X=1 cmd``)."""
    local: set[str] = set()
    passed: set[str] = set()
    pos = 0
    while (match := _ASSIGNMENT.search(text, pos)) is not None:
        chain = [match.group(1)]
        end = _skip_blanks(text, _word_end(text, match.end()))
        while (follow := _ASSIGNMENT.match(text, end)) is not None:
            chain.append(follow.group(1))
            end = _skip_blanks(text, _word_end(text, follow.end()))
        target = local if end >= len(text) or text[end] in _COMMAND_END else passed
        target.update(name for name in chain if NAME_RE.fullmatch(name))
        pos = match.end()  # never skip text: a value the parse misreads can't hide later lines
    return local, passed


def shell_names(text: str) -> tuple[set[str], set[str]]:
    """The ``SCOUT_*`` names a shell script reads from its environment, and the ones it hands to programs it
    starts (exported, or given to one command) without reading them itself."""
    text = _uncomment(text)
    referenced = {m.group(1) for m in _DOLLAR_REF.finditer(text)}
    local, passed = _assignments(text)
    local |= set(re.findall(r"\bfor\s+(SCOUT_[A-Z0-9_]*[A-Z0-9])\s+in\b", text))
    local |= set(re.findall(r"\bread\b[^\n;|&]*?\b(SCOUT_[A-Z0-9_]*[A-Z0-9])\b", text))
    defaulted = set(re.findall(r"\$\{(SCOUT_[A-Z0-9_]*[A-Z0-9]):?[-=][^}]", text))
    exported = set(passed)
    for match in re.finditer(r"\bexport((?:[ \t]+-\w+)*(?:[ \t]+[A-Za-z_][A-Za-z0-9_]*(?:=\S*)?)+)", text):
        words = (word.split("=", 1)[0] for word in match.group(1).split())
        exported |= {word for word in words if NAME_RE.fullmatch(word)}
    reads = {name for name in referenced if name not in local or name in defaulted}
    reads |= set(_EMBEDDED_PY_READ.findall(text))
    return reads, exported - reads


def _hook_commands(path: Path) -> str:
    data = json.loads(path.read_text(encoding="utf-8"))
    commands: list[str] = []

    def walk(value: object) -> None:
        if isinstance(value, dict):
            command = value.get("command")
            if isinstance(command, str):
                commands.append(command)
            for item in value.values():
                walk(item)
        elif isinstance(value, list):
            for item in value:
                walk(item)

    walk(data.get("hooks", {}))
    return "\n".join(commands)


def _scan_shell(root: Path, scan: Scan) -> None:
    sources = [(p.relative_to(root).as_posix(), p.read_text(encoding="utf-8")) for p in _files(root, SHELL_GLOBS)]
    hooks = root / HOOKS_JSON
    if hooks.is_file():
        sources.append((HOOKS_JSON, _hook_commands(hooks)))
    for rel, text in sources:
        reads, exported = shell_names(text)
        for name in reads:
            scan.reads[name].add(rel)
        for name in exported:
            scan.mentions[name].add(rel)


def _scan_prompts(root: Path, scan: Scan) -> None:
    for path in _files(root, PROMPT_GLOBS):
        rel = path.relative_to(root).as_posix()
        for match in _DOLLAR_REF.finditer(path.read_text(encoding="utf-8")):
            scan.reads[match.group(1)].add(rel)


def scan(root: Path = PLUGIN_ROOT) -> Scan:
    """Every environment variable the plugin's code under ``root`` reads, names or builds."""
    result = Scan()
    _scan_python(root, result)
    _scan_shell(root, result)
    _scan_prompts(root, result)
    # An unresolved read the registry explains reads the names it says it can be.
    for (path, expr), dynamic in reg.DYNAMIC_READS.items():
        if (path, expr) in result.unresolved:
            for name in dynamic.names:
                result.reads[name].add(path)
    # A name read anywhere is a read; mentions keep only the files that don't read it.
    for name, files in list(result.mentions.items()):
        files -= result.reads.get(name, set())
        if not files:
            del result.mentions[name]
    return result


# --- the page -----------------------------------------------------------------------------------------------


def _cell(text: str) -> str:
    return text.replace("|", "\\|").replace("\n", " ")


def render() -> str:
    """``docs/reference/environment.md`` from ``scout.env_registry``."""
    lines = [
        "# Environment variables",
        "",
        "<!-- Generated by `python -m scout.scripts.env_reference` from `plugin/engine/scout/env_registry.py`.",
        "     Do not edit by hand: change the registry and run it again (from plugin/engine). -->",
        "",
        "Every environment variable Scout's engine, hooks, run scripts and run prompts read, generated from",
        "`plugin/engine/scout/env_registry.py`. `tests/unit/test_env_registry.py` fails when the code reads a",
        "variable that isn't listed here, or this page lists one nothing reads.",
        "",
        "Most of these are not settings. `scout-config.yaml` is where you configure Scout; a variable marked",
        "*user* is an override you may set, and the others are how Scout's own pieces hand values to each other.",
        "Setting one of those by hand changes what a run does in ways nothing checks.",
        "",
        "**Set by**",
        "",
    ]
    for key, meaning in reg.SETTERS.items():
        lines.append(f"- *{key}*: {meaning}")
    lines += [
        "",
        "To list every file that names a variable: `python -m scout.scripts.env_reference --where NAME`",
        "(from `plugin/engine`).",
        "",
        "## Scout's variables",
        "",
        "| Variable | Set by | Default | What it does | Read in |",
        "| --- | --- | --- | --- | --- |",
    ]
    for var in sorted(reg.REGISTRY, key=lambda v: v.name):
        where = "<br>".join(f"`{p}`" for p in var.where)
        lines.append(
            f"| `{var.name}` | {', '.join(var.set_by)} | {_cell(var.default)} | {_cell(var.description)} | {where} |"
        )
    lines += [
        "",
        "## Variables from the host",
        "",
        "Standard variables, or another program's, that Scout reads. You don't set these for Scout.",
        "",
        "| Variable | What Scout does with it |",
        "| --- | --- |",
    ]
    for name, use in sorted(reg.EXTERNAL.items()):
        lines.append(f"| `{name}` | {_cell(use)} |")
    lines += [
        "",
        "## Names the scan can't follow",
        "",
        "Reads whose variable name is worked out at run time, and the names they can be.",
        "",
        "| File | Expression | Why |",
        "| --- | --- | --- |",
    ]
    for (path, expr), dynamic in sorted(reg.DYNAMIC_READS.items()):
        names = ", ".join(f"`{name}`" for name in dynamic.names)
        lines.append(f"| `{path}` | `{expr}` | {_cell(dynamic.why)} Can be: {names}. |")
    for (path, prefix), why in sorted(reg.DYNAMIC_PREFIXES.items()):
        lines.append(f"| `{path}` | `{prefix}…` | {_cell(why)} |")
    lines += [
        "",
        "## Names that look like variables but aren't",
        "",
        "| Name | What it is |",
        "| --- | --- |",
    ]
    for name, what in sorted(reg.NOT_ENV.items()):
        lines.append(f"| `{name}` | {_cell(what)} |")
    lines.append("")
    return "\n".join(lines)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="python -m scout.scripts.env_reference", description=_SUMMARY)
    group = parser.add_mutually_exclusive_group()
    group.add_argument("--check", action="store_true", help="exit 1 when the page is not up to date")
    group.add_argument("--where", metavar="NAME", help="list every file that names the variable")
    parser.add_argument("--page", type=Path, default=PAGE, help=argparse.SUPPRESS)
    args = parser.parse_args(argv)
    if args.where:
        result = scan()
        files = sorted(result.files(args.where))
        if not files:
            print(f"{args.where}: no file under plugin/ names it", file=sys.stderr)
            return 1
        for path in files:
            kind = "reads" if path in result.reads.get(args.where, set()) else "names"
            print(f"{kind}\t{path}")
        return 0
    text = render()
    if args.check:
        current = args.page.read_text(encoding="utf-8") if args.page.is_file() else ""
        if current != text:
            print(
                f"{args.page} is out of date: run `python -m scout.scripts.env_reference` from plugin/engine",
                file=sys.stderr,
            )
            return 1
        return 0
    args.page.parent.mkdir(parents=True, exist_ok=True)
    args.page.write_text(text, encoding="utf-8")
    print(f"wrote {args.page}")
    return 0


if __name__ == "__main__":  # pragma: no cover
    raise SystemExit(main())
