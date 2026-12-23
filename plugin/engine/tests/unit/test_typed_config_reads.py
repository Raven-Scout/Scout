"""The code reads scout-config.yaml only through keys the schema defines (#943).

In the spirit of #1059's environment-variable scan: every key the engine reads gets one type and one default in
``scout.typed_config.SCHEMA``, and these tests fail when code under ``scout/`` reads one it doesn't.

* A typed read (``cfg.get_int("budget.window_hours")``) must name a schema key; one built with an f-string must
  start with a schema section.
* A read of the raw merged dict (``load_config(v).get("budget")``, ``user_value("budget", v)``) must name a
  schema section or key at the top level. Those readers are what is left to move onto the typed view: the list
  below may only shrink. A new module that reads the raw dict fails here; read through ``typed_config.load()``.
"""

from __future__ import annotations

import ast
from dataclasses import dataclass, field
from pathlib import Path

import pytest

from scout import typed_config as tc

SCOUT = Path(tc.__file__).resolve().parent

_GETTERS = frozenset(
    {
        "get_int",
        "get_optional_int",
        "get_float",
        "get_bool",
        "get_str",
        "get_optional_str",
        "get_list",
        "get_optional_list",
        "get_mapping",
        "from_vault",
    }
)
# Module-level lookups of a key's schema entry or default (the line scanners, dataclass defaults).
_SCHEMA_LOOKUPS = frozenset({"int_default", "float_default", "bool_default"})
_RAW_READERS = frozenset({"load_config", "user_value", "vault_layer"})

# Modules that still read the raw merged dict from scout.config, each with its own defaults. Move one onto
# typed_config.load() and take it off this list (the test says when). Never add one.
NOT_YET_MOVED = frozenset(
    {
        "action_items/budget.py",
        "action_items/precommit.py",
        "agent_runtimes/consent.py",
        "agent_runtimes/resolve.py",
        "kb/backend.py",
        "kb/lint_config.py",
        "kb/structure.py",
        "lab/ops.py",
        "models.py",
        "planning/settings.py",
        "scripts/bootstrap.py",
        "scripts/pre_session_data.py",
        "scripts/self_update_run.py",
        "scripts/session_context_kb.py",
        "sessions/settings.py",
        "vault_maintenance.py",
    }
)


@dataclass
class Scan:
    typed: list[tuple[str, int, str]] = field(default_factory=list)  # (file, line, key)
    typed_prefixes: list[tuple[str, int, str]] = field(default_factory=list)  # f-string keys: their literal head
    raw: list[tuple[str, int, str]] = field(default_factory=list)  # top-level keys read off the raw dict
    raw_modules: set[str] = field(default_factory=set)
    unresolved: list[tuple[str, int]] = field(default_factory=list)  # a typed read whose key the scan can't read


def _scout_config_names(tree: ast.Module) -> tuple[set[str], set[str]]:
    """(names bound to scout.config's raw readers, names bound to the scout.config module) in one file."""
    funcs: set[str] = set()
    modules: set[str] = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.ImportFrom) and node.module == "scout.config":
            funcs |= {a.asname or a.name for a in node.names if a.name in _RAW_READERS}
        elif isinstance(node, ast.ImportFrom) and node.module == "scout":
            modules |= {a.asname or a.name for a in node.names if a.name == "config"}
        elif isinstance(node, ast.Import):
            modules |= {a.asname for a in node.names if a.name == "scout.config" and a.asname}
    return funcs, modules


def _is_raw_call(node: ast.AST, funcs: set[str], modules: set[str]) -> str | None:
    """The reader's name when ``node`` calls one of scout.config's raw readers."""
    if not isinstance(node, ast.Call):
        return None
    f = node.func
    if isinstance(f, ast.Name) and f.id in funcs:
        return f.id
    if isinstance(f, ast.Attribute) and f.attr in _RAW_READERS:
        if isinstance(f.value, ast.Name) and f.value.id in modules:
            return f.attr
        v = f.value  # scout.config.load_config(...) after a plain `import scout.config`
        if (
            isinstance(v, ast.Attribute)
            and v.attr == "config"
            and isinstance(v.value, ast.Name)
            and v.value.id == "scout"
        ):
            return f.attr
    return None


def _key_arg(node: ast.Call) -> ast.expr | None:
    """The key a getter or schema lookup is given: its first argument, or ``key=``."""
    if node.args:
        return node.args[0]
    return next((k.value for k in node.keywords if k.arg == "key"), None)


def _is_by_key(node: ast.expr) -> bool:
    """``BY_KEY``, or ``<module>.BY_KEY``."""
    return (isinstance(node, ast.Name) and node.id == "BY_KEY") or (
        isinstance(node, ast.Attribute) and node.attr == "BY_KEY"
    )


def _literal_head(node: ast.expr) -> str | None:
    if isinstance(node, ast.JoinedStr) and node.values and isinstance(node.values[0], ast.Constant):
        head = node.values[0].value
        return head if isinstance(head, str) else None
    return None


def _record(result: Scan, rel: str, key: ast.expr | None, line: int) -> None:
    if isinstance(key, ast.Constant) and isinstance(key.value, str):
        result.typed.append((rel, line, key.value))
    elif key is not None and (head := _literal_head(key)) is not None:
        result.typed_prefixes.append((rel, line, head))
    else:
        result.unresolved.append((rel, line))


def scan(root: Path = SCOUT) -> Scan:
    result = Scan()
    for path in sorted(root.rglob("*.py")):
        rel = path.relative_to(root).as_posix()
        if rel in {"config.py", "typed_config.py"}:
            continue
        tree = ast.parse(path.read_text(encoding="utf-8"), filename=rel)
        funcs, modules = _scout_config_names(tree)
        bound: set[str] = set()  # names assigned a raw reader's dict, anywhere in the file
        for node in ast.walk(tree):
            if isinstance(node, ast.Assign) and _is_raw_call(node.value, funcs, modules) == "load_config":
                bound |= {t.id for t in node.targets if isinstance(t, ast.Name)}
        for node in ast.walk(tree):
            reader = _is_raw_call(node, funcs, modules)
            if reader:
                result.raw_modules.add(rel)
                assert isinstance(node, ast.Call)
                if reader == "user_value" and node.args and isinstance(node.args[0], ast.Constant):
                    result.raw.append((rel, node.lineno, str(node.args[0].value)))
            if not isinstance(node, ast.Call | ast.Subscript):
                continue

            f = node.func if isinstance(node, ast.Call) else None
            if isinstance(f, ast.Name) and f.id in _SCHEMA_LOOKUPS:
                assert isinstance(node, ast.Call)
                _record(result, rel, _key_arg(node), node.lineno)
            elif isinstance(node, ast.Subscript) and _is_by_key(node.value):
                _record(result, rel, node.slice, node.lineno)
            elif isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute):
                attr, receiver, args = node.func.attr, node.func.value, node.args
                if attr in _GETTERS | _SCHEMA_LOOKUPS:
                    _record(result, rel, _key_arg(node), node.lineno)
                elif attr == "get" and _is_by_key(receiver):
                    _record(result, rel, _key_arg(node), node.lineno)
                elif attr == "get" and args and isinstance(args[0], ast.Constant):
                    if _is_raw_call(receiver, funcs, modules) == "load_config" or (
                        isinstance(receiver, ast.Name) and receiver.id in bound
                    ):
                        result.raw.append((rel, node.lineno, str(args[0].value)))
            elif isinstance(node, ast.Subscript) and isinstance(node.slice, ast.Constant):
                v = node.value
                if _is_raw_call(v, funcs, modules) == "load_config" or (isinstance(v, ast.Name) and v.id in bound):
                    result.raw.append((rel, node.lineno, str(node.slice.value)))
    return result


@pytest.fixture(scope="module")
def tree() -> Scan:
    return scan()


def _top_level_names() -> set[str]:
    keys = [s.key for s in tc.SCHEMA] + [a for s in tc.SCHEMA for a in s.aliases] + sorted(tc.OPEN_SECTIONS)
    return {k.split(".")[0] for k in keys}


def test_every_typed_read_names_a_key_the_schema_defines(tree: Scan) -> None:
    assert tree.typed, "the scan found no typed reads: has the getter API changed?"
    bad = [f"  {f}:{line}: {key}" for f, line, key in tree.typed if key not in tc.BY_KEY]
    assert not bad, "Code reads config keys scout/typed_config.py's SCHEMA doesn't define. Add each there:\n" + (
        "\n".join(bad)
    )


def test_every_built_typed_read_starts_with_a_schema_section(tree: Scan) -> None:
    bad = [f"  {f}:{line}: {head}…" for f, line, head in tree.typed_prefixes if head.rstrip(".") not in tc.SECTIONS]
    assert not bad, "A config key built at run time must start with a section SCHEMA defines:\n" + "\n".join(bad)


def test_every_typed_read_spells_its_key_so_the_scan_can_check_it(tree: Scan) -> None:
    bad = [f"  {f}:{line}" for f, line in tree.unresolved]
    assert not bad, "Spell config keys as a literal, or an f-string that starts with its section:\n" + "\n".join(bad)


def test_every_raw_read_names_a_top_level_key_the_schema_defines(tree: Scan) -> None:
    known = _top_level_names()
    bad = [f"  {f}:{line}: {key}" for f, line, key in tree.raw if key not in known]
    assert not bad, (
        "Code reads top-level scout-config.yaml keys scout/typed_config.py's SCHEMA doesn't define. Define them "
        "there (and read them through typed_config.load()):\n" + "\n".join(bad)
    )


def test_no_new_module_reads_the_raw_dict(tree: Scan) -> None:
    new = sorted(tree.raw_modules - NOT_YET_MOVED)
    assert not new, (
        "These modules read scout-config.yaml through scout.config's raw dict. Read it through "
        f"scout.typed_config.load() instead, which gives each key one type and one default: {new}"
    )


def test_the_not_yet_moved_list_only_shrinks(tree: Scan) -> None:
    moved = sorted(NOT_YET_MOVED - tree.raw_modules)
    assert not moved, f"These no longer read the raw dict: take them off NOT_YET_MOVED: {moved}"


# ----- what the scan counts, on small trees -----------------------------------------------------------------------


def _scan_text(tmp_path: Path, text: str) -> Scan:
    (tmp_path / "m.py").write_text(text, encoding="utf-8")
    return scan(tmp_path)


def test_the_scan_follows_the_ways_the_raw_dict_is_read(tmp_path: Path) -> None:
    got = _scan_text(
        tmp_path,
        "from scout.config import load_config, user_value\n"
        "from scout import config as scout_config\n"
        "def f(v):\n"
        "    a = load_config(v).get('one')\n"
        "    cfg = scout_config.load_config(v)\n"
        "    b = cfg.get('two')\n"
        "    c = cfg['three']\n"
        "    d = user_value('four', v)\n",
    )
    assert sorted(k for _f, _l, k in got.raw) == ["four", "one", "three", "two"]
    assert got.raw_modules == {"m.py"}


def test_the_scan_reads_typed_keys_and_their_built_heads(tmp_path: Path) -> None:
    got = _scan_text(tmp_path, "def f(cfg, n):\n    cfg.get_int('a.b')\n    cfg.get_int(f'a.c.{n}')\n")
    assert [k for _f, _l, k in got.typed] == ["a.b"]
    assert [h for _f, _l, h in got.typed_prefixes] == ["a.c."]


def test_the_scan_reads_keyword_keys_schema_lookups_and_a_plain_import(tmp_path: Path) -> None:
    got = _scan_text(
        tmp_path,
        "import scout.config\n"
        "from scout import typed_config as tc\n"
        "def f(cfg, v):\n"
        "    cfg.get_int(key='a.b')\n"
        "    tc.BY_KEY.get('c.d')\n"
        "    tc.BY_KEY['e.f']\n"
        "    tc.int_default('g.h')\n"
        "    cfg.get_int()\n"
        "    scout.config.load_config(v).get('top')\n",
    )
    assert sorted(k for _f, _l, k in got.typed) == ["a.b", "c.d", "e.f", "g.h"]
    assert len(got.unresolved) == 1
    assert [k for _f, _l, k in got.raw] == ["top"] and got.raw_modules == {"m.py"}


def test_another_modules_load_config_is_not_the_raw_dict(tmp_path: Path) -> None:
    got = _scan_text(tmp_path, "from scout.scripts.budget_check import load_config\nload_config(p).get('x')\n")
    assert got.raw == [] and got.raw_modules == set()
