"""The folders Claude Code loads plugins from, outside its own plugin store: a scheduled run can't change them.

Claude Code copies most plugins into ``~/.claude/plugins``, which runs can't write (:mod:`scout.kb.hook_paths`). It
loads the rest in place, from wherever the owner keeps them, so those folders join the same protected list:

- a marketplace added from a folder or a file on this machine: its ``.claude-plugin/`` and each plugin folder its
  ``marketplace.json`` lists by a relative path (bare names under ``metadata.pluginRoot`` too);
- an installed plugin whose folder in the store is a link, or holds links, to a folder outside it;
- a folder linked into a ``skills/`` folder: all of it when it is a plugin, else the ``.claude-plugin/`` that would
  make it one;
- the folders ``CLAUDE_CODE_PLUGIN_DIRS`` names, in the environment or in the settings' ``env``.

**A list that can't be read never means less protection.** A marketplace whose ``marketplace.json`` is missing or
damaged is protected whole. When the store's own list of marketplaces is missing or damaged, or a settings file is
damaged, the last lists read well count too (:func:`remember`, an owner store runs can't write). Lists that read well
replace them: only the owner can have changed those.

Links right inside a protected folder are followed: what they lead to is part of the plugin as well.

A folder that is, or holds, the vault or a home is never protected whole, which would stop every run: only what names
its plugins is (:data:`PLUGIN_PARTS`).
"""

from __future__ import annotations

import json
import os
from collections.abc import Iterable, Mapping, Sequence
from pathlib import Path
from typing import Any

from scout import safe_write

SCHEMA = 1
MAX_JSON = 4 * 1024 * 1024
MAX_ENTRIES = 2000
LOCAL_KINDS = frozenset({"directory", "file", "local"})
PLUGIN_DIR = ".claude-plugin"
PLUGIN_DIRS_ENV = "CLAUDE_CODE_PLUGIN_DIRS"
SETTINGS = ("settings.json", "settings.local.json")
# What a plugin folder's own components are read from by default, for a folder too broad to protect whole.
PLUGIN_PARTS = (PLUGIN_DIR, "hooks", "commands", "agents", "skills", ".mcp.json", ".lsp.json")

# {a Claude config folder: {a marketplace's folder: [its plugin folders]}}
Known = dict[str, dict[str, list[str]]]


def _read(path: str | Path) -> Any:
    """The JSON object in ``path``, or None when it is missing, too big, damaged or not an object."""
    try:
        with safe_write.open_read(path, follow_symlinks=True) as f:
            raw = f.read(MAX_JSON + 1)
        data = json.loads(raw) if len(raw) <= MAX_JSON else None
    except (OSError, ValueError, RecursionError):
        return None
    return data if isinstance(data, dict) else None


def _inside(path: str, folder: str) -> bool:
    path, folder = os.path.realpath(path).casefold(), os.path.realpath(folder).casefold()
    return path == folder or path.startswith(folder.rstrip("/") + "/")


def _absolute(path: Any, home: str) -> str | None:
    if not isinstance(path, str) or not path or "\0" in path:
        return None
    if path == "~" or path.startswith("~/"):
        path = home + path[1:]
    return os.path.normpath(path) if os.path.isabs(path) else None


def _marketplace_root(kind: Any, path: str) -> str:
    """The folder a local marketplace's relative paths start from: a ``file`` source names its marketplace.json."""
    if kind != "file":
        return path
    parent = os.path.dirname(path)
    return os.path.dirname(parent) if os.path.basename(parent) == PLUGIN_DIR else parent


def _local_marketplaces(entries: Any, store: str, home: str) -> list[str]:
    """The folders of the marketplaces in ``entries`` (known_marketplaces.json, or a settings file's
    ``extraKnownMarketplaces``) that are on this machine and outside Claude Code's own plugin store."""
    out: list[str] = []
    for entry in entries.values() if isinstance(entries, dict) else ():
        if not isinstance(entry, dict):
            continue
        source = entry.get("source")
        source = source if isinstance(source, dict) else {}
        kind = source.get("source")
        found = [_absolute(source.get("path"), home)] if kind in LOCAL_KINDS else []
        found.append(_absolute(entry.get("installLocation"), home))
        out += [_marketplace_root(kind, p) for p in found if p is not None and not _inside(p, store)]
    return list(dict.fromkeys(out))


def _listed(root: str) -> list[str] | None:
    """The plugin folders ``root``'s marketplace.json lists by a relative path, or None when it can't be read."""
    data = _read(os.path.join(root, PLUGIN_DIR, "marketplace.json"))
    plugins = data.get("plugins") if data is not None else None
    if not isinstance(plugins, list):
        return None
    meta = data.get("metadata")
    base = meta.get("pluginRoot") if isinstance(meta, dict) else None
    base = base if isinstance(base, str) else ""
    out: list[str] = []
    for entry in plugins:
        source = entry.get("source") if isinstance(entry, dict) else None
        if isinstance(source, dict) and source.get("source") in LOCAL_KINDS:
            source = source.get("path")
        if not isinstance(source, str) or "\0" in source or "\0" in base:
            continue
        out.append(os.path.normpath(os.path.join(root, source)))
        if base and not source.startswith("."):
            out.append(os.path.normpath(os.path.join(root, base, source)))
    return list(dict.fromkeys(out))


def _links(folder: str) -> list[str]:
    """The links right inside ``folder``."""
    try:
        with os.scandir(folder) as entries:
            return sorted(e.path for n, e in enumerate(entries) if n < MAX_ENTRIES and e.is_symlink())
    except OSError:
        return []


def _installed(store: str) -> list[str]:
    """Each installed plugin's folder: as installed_plugins.json records it, else every one in the store's cache."""
    data = _read(os.path.join(store, "installed_plugins.json"))
    plugins = data.get("plugins") if data is not None else None
    if isinstance(plugins, dict):
        rows = [r for v in plugins.values() for r in (v if isinstance(v, list) else [v]) if isinstance(r, dict)]
        return [p for r in rows if isinstance(p := r.get("installPath"), str) and os.path.isabs(p)]
    level = [os.path.join(store, "cache")]
    for _ in range(3):  # cache/<marketplace>/<plugin>/<version>
        below: list[str] = []
        for folder in level:
            try:
                below += [os.path.join(folder, n) for n in sorted(os.listdir(folder))[:MAX_ENTRIES]]
            except OSError:
                continue
        level = below
    return level


def _in_place(store: str) -> list[str]:
    """The folders outside the store that installed plugins load from, through a link or a recorded path."""
    out: list[str] = []
    for folder in _installed(store):
        out += [os.path.realpath(p) for p in (folder, *_links(folder)) if not _inside(p, store)]
    return out


def _linked_skills(skills: str) -> list[str]:
    out = [os.path.realpath(skills)] if os.path.islink(skills) else []
    for link in _links(skills):
        target = os.path.realpath(link)
        part = os.path.join(target, PLUGIN_DIR)
        out.append(target if os.path.lexists(os.path.join(part, "plugin.json")) else part)
    return out


def _named(value: Any, home: str) -> list[str]:
    """The folders a ``CLAUDE_CODE_PLUGIN_DIRS`` value names."""
    return [p for part in str(value or "").split(os.pathsep) if (p := _absolute(part, home)) is not None]


def _known(config: str, home: str, saved: Mapping[str, Sequence[str]]) -> dict[str, list[str] | None]:
    """``config``'s local marketplaces, each with its plugin folders (None: its list can't be read). The ``saved``
    ones count too when the store's own list is missing or damaged, or a settings file is damaged."""
    store = os.path.join(config, "plugins")
    registry = _read(os.path.join(store, "known_marketplaces.json"))
    roots = _local_marketplaces(registry, store, home)
    unread = registry is None
    for name in SETTINGS:
        path = os.path.join(config, name)
        settings = _read(path)
        if settings is None:
            unread = unread or os.path.lexists(path)
        else:
            roots += _local_marketplaces(settings.get("extraKnownMarketplaces"), store, home)
    if unread:
        roots += list(saved)
    return {root: _listed(root) for root in dict.fromkeys(roots)}


def folders(
    configs: Iterable[Path], env: Mapping[str, str], *, home: Path, keep_open: Sequence[Path], saved: Known
) -> list[str]:
    """Every folder (or file, among :data:`PLUGIN_PARTS`) to protect, each a whole tree. ``configs`` are the Claude
    config folders, the vault's own among them; ``keep_open`` the vault and the homes; ``saved`` what
    :func:`remember` kept."""
    found: list[str] = _named(env.get(PLUGIN_DIRS_ENV), str(home))
    for config in map(str, configs):
        before = saved.get(config, {})
        for root, listed in _known(config, str(home), before).items():
            found.append(os.path.join(root, PLUGIN_DIR))
            found += [root, *before.get(root, ())] if listed is None else listed
        found += _in_place(os.path.join(config, "plugins"))
        found += _linked_skills(os.path.join(config, "skills"))
        for name in SETTINGS:
            block = (_read(os.path.join(config, name)) or {}).get("env")
            if isinstance(block, dict):
                found += _named(block.get(PLUGIN_DIRS_ENV), str(home))
    trees = _narrow(found, keep_open)
    linked: list[str] = []
    for path in trees:
        for folder in (path, os.path.join(path, PLUGIN_DIR), os.path.join(path, "hooks")):
            linked += [target for link in _links(folder) if not _inside(target := os.path.realpath(link), path)]
    return list(dict.fromkeys([*trees, *_narrow(linked, keep_open)]))


def _narrow(paths: Iterable[str], keep_open: Sequence[Path]) -> list[str]:
    """``paths``, with :data:`PLUGIN_PARTS` in place of one that is or holds a folder in ``keep_open``."""
    out: list[str] = []
    for path in dict.fromkeys(paths):
        broad = any(_inside(str(p), path) for p in keep_open)
        out += [os.path.join(path, part) for part in PLUGIN_PARTS] if broad else [path]
    return out


def _parse(data: Any) -> Known:
    """What :func:`remember` wrote, or nothing when it isn't that."""
    configs = data.get("configs") if isinstance(data, dict) and data.get("schema") == SCHEMA else None
    out: Known = {}
    for config, roots in configs.items() if isinstance(configs, dict) else ():
        if isinstance(roots, dict):
            out[config] = {
                root: [p for p in listed if isinstance(p, str) and os.path.isabs(p)]
                for root, listed in roots.items()
                if os.path.isabs(root) and isinstance(listed, list)
            }
    return out


def remember(configs: Iterable[Path], *, home: Path, saved: Known) -> Known:
    """``saved`` brought up to date with what each config folder lists now (:func:`_known`). A marketplace whose own
    list can't be read keeps the plugin folders saved for it. A config folder that is gone is dropped."""
    out = {config: {r: list(p) for r, p in roots.items()} for config, roots in saved.items() if os.path.isdir(config)}
    for config in map(str, configs):
        before = saved.get(config, {})
        now = _known(config, str(home), before)
        out[config] = {r: list(before.get(r, ())) if p is None else p for r, p in now.items()}
    return {config: roots for config, roots in out.items() if roots}


def load(store: Path) -> Known:
    """What :func:`save` last wrote; nothing when it is missing or damaged."""
    return _parse(_read(store))


def save(store: Path, known: Known, *, home: Path) -> None:
    """Write ``known`` to ``store``, with no link followed below ``home`` (the account's). Raises OSError."""
    try:
        base, parts = home, store.parent.relative_to(home).parts
    except ValueError:
        base, parts = store.parent, ()  # $SCOUT_STATE_DIR
    data = json.dumps({"schema": SCHEMA, "configs": known}, indent=2, sort_keys=True) + "\n"
    with safe_write.nofollow_dir(base, parts, create=True) as fd:
        if fd is not None:
            safe_write.atomic_write_bytes_at(fd, store.name, data.encode(), mode=0o600)
