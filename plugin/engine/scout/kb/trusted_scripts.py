"""Whether a script a run's interpreter runs (``python3 x.py``) is Scout's own, which the KB read gate trusts as it
trusts ``scoutctl``: what such a script reads isn't in the command, and Scout's own scripts read the KB by design
(``knowledge-base/ontology/parser.py``, ``scripts/kb-shard-log.py``).

A script is Scout's own when it is

- a file of the plugin the engine ships in, or of ``$CLAUDE_PLUGIN_ROOT``, outside any virtualenv or package folder
  in it (those hold other people's code): a run can't write there (:func:`scout.kb.hook_paths.engine_roots`); or
- a vault copy of a file the plugin installs (``scoutctl bootstrap``: a file the plugin's ``templates/`` holds under
  the same path), unchanged: the same bytes as the plugin's template, or as the render bootstrap last wrote
  (``.scout-state/last-rendered/<path>``, :mod:`scout.scripts.vault_drift`), for a vault an older engine upgraded.

A copy the run edited, or any other script, is not: the gate judges its operands and records the run of it. Nor is
a vault copy with a module beside it that the plugin didn't put there and that the script would import
(``scripts/json.py`` beside a script that imports json, or any standard-library name, which any import may pull in):
Python looks in the script's own folder first, so that module would run in place of the one the script means. The
vault's own scripts beside it, under names nothing imports, don't take its trust.
Whether the run is one a trusted script may be run in (`python3 <script> args`, nothing that picks other code) is
:func:`scout.kb.live_run._bare_run`'s call; the gate still records each trusted run.
"""

from __future__ import annotations

import os
from collections.abc import Mapping
from pathlib import Path

# Folders in the plugin that hold code that isn't Scout's: a script there may print any file it's handed.
_THIRD_PARTY = frozenset({".venv", "venv", "site-packages", "dist-packages", "node_modules", ".tox", ".eggs"})
_MAX_BYTES = 4 * 1024 * 1024
_RENDERED = Path(".scout-state") / "last-rendered"
# What Python imports from a folder on sys.path, besides a package folder (one with an __init__).
_MODULES = frozenset({".py", ".pyc", ".pyo", ".so", ".pyd", ".pth", ".zip", ".egg"})


def plugin_roots(env: Mapping[str, str]) -> list[Path]:
    """The plugin the running engine ships in (``<plugin>/engine/scout``), and ``$CLAUDE_PLUGIN_ROOT``."""
    import scout

    roots = [Path(scout.__file__).resolve().parent.parents[1]]
    given = env.get("CLAUDE_PLUGIN_ROOT")
    if given:
        roots.append(Path(given).resolve())
    return roots


def _bytes(path: Path) -> bytes | None:
    try:
        if not path.is_file() or path.stat().st_size > _MAX_BYTES:
            return None
        return path.read_bytes()
    except OSError:
        return None


def trusted_script(path: str | os.PathLike[str], vault: Path, env: Mapping[str, str]) -> bool:
    """Whether ``path`` (absolute, as resolved) is a script of Scout's own (see the module's docstring)."""
    try:
        real = Path(path).resolve()
    except (OSError, RuntimeError):
        return False
    if not real.is_file():
        return False
    roots = plugin_roots(env)
    for root in roots:
        if real.is_relative_to(root):
            return not _THIRD_PARTY.intersection(real.relative_to(root).parts)
    try:
        home = vault.resolve()
    except (OSError, RuntimeError):
        return False
    if not real.is_relative_to(home):
        return False
    rel = real.relative_to(home)
    live = _bytes(real)
    if live is None:
        return False
    shipped = [_bytes(root / "templates" / rel) for root in roots]
    if not any(t is not None for t in shipped):
        return False  # not a file the plugin installs
    if not (live in shipped or _bytes(home / _RENDERED / rel) == live):
        return False
    return not _foreign_modules(real.parent, home, roots, _import_names(live))


def _import_names(source: bytes) -> set[str] | None:
    """The top-level module names a script imports (``import a.b`` -> ``a``, ``from .x import y`` -> ``x``/``y``),
    or None when it can't tell: it doesn't parse, or it imports by a name it builds (``__import__``, importlib)."""
    import ast

    try:
        tree = ast.parse(source)
    except (SyntaxError, ValueError):
        return None
    names: set[str] = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            names |= {a.name.split(".")[0] for a in node.names}
        elif isinstance(node, ast.ImportFrom):
            if node.module:  # `from a.b import c`, `from .x import y`: a, x
                names.add(node.module.split(".")[0])
            else:  # `from . import y`: y, a module of the script's folder
                names |= {a.name for a in node.names}
        elif isinstance(node, ast.Name) and node.id in ("__import__", "importlib", "runpy"):
            return None
        elif isinstance(node, ast.Attribute) and node.attr in ("import_module", "run_path", "run_module"):
            return None
    return names


def _foreign_modules(folder: Path, vault: Path, roots: list[Path], imports: set[str] | None) -> bool:
    """Whether ``folder`` (in the vault) holds a module or package the plugin didn't install there that the
    script would import in place of the one it means: one it imports by name, or a standard-library name (any
    import may pull one in), or ``sitecustomize``/``usercustomize``. With ``imports`` None, any foreign module."""
    import sys

    shadows = None if imports is None else imports | set(sys.stdlib_module_names) | {"sitecustomize", "usercustomize"}
    try:
        entries = list(folder.iterdir())
    except OSError:
        return True  # a folder it can't list may hold anything
    for entry in entries:
        try:
            package = entry.is_dir() and any((entry / f"__init__{x}").exists() for x in (".py", ".pyc"))
            module = entry.suffix in _MODULES and not entry.is_dir()
        except OSError:
            return True
        if not (package or module):
            continue
        name = entry.name if package else entry.name.split(".")[0]
        if shadows is not None and name not in shadows:
            continue  # nothing the script imports would find it
        rel = entry.relative_to(vault)
        if not any((root / "templates" / rel).exists() for root in roots):
            return True
    return False
