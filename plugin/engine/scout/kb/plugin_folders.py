"""The folders Claude Code loads plugins from, outside its own plugin store: a scheduled run can't change them.

Claude Code copies most plugins into ``~/.claude/plugins``, which runs can't write (:mod:`scout.kb.hook_paths`). It
loads the rest in place, from wherever the owner keeps them, so those folders join the same protected list:

- a marketplace added from a folder or a file on this machine: its ``.claude-plugin/`` (or the file) and each plugin
  folder its list names by a relative path (bare names under ``metadata.pluginRoot`` too);
- the folders ``CLAUDE_CODE_PLUGIN_DIRS`` and ``CLAUDE_CODE_PLUGIN_SEED_DIR`` name, and a plugin store that
  ``CLAUDE_CODE_PLUGIN_CACHE_DIR`` moves, in the environment or in the settings' ``env``;
- what a link leads to, when it is in one of these, in an installed plugin's folder, or in the ``skills/``,
  ``commands/`` … folders beside the settings (:data:`CONFIG_PARTS`).

Each is protected as what it is on disk, and so is every name on the way that decides where it is: a link, or a folder
that is missing (:class:`Place`).

**A list that can't be read never means less protection.** An entry that can't be used, or a list that is missing or
damaged, protects its marketplace whole. What was last read well (:class:`Known`, an owner store runs can't write)
counts too when Claude Code's own list or a settings file can't be read, and when a plugin's folder can't be listed.
Lists that read well replace it: only the owner can have changed those.

**What runs write in stays theirs.** A folder that is, or holds, one of those (:class:`RunPlaces`: the vault, a home, a
temp folder …) is protected by what names a plugin's components (:data:`PLUGIN_PARTS`), and so is one a plugin's link
leads to inside the vault, a worktree or Claude Code's own records. A link that stands where Claude Code reads a
component (a skill, a folder of commands …) has its target protected whole. The doctor names each such link
(:attr:`Scan.on_links`), and the owner can mark it reviewed.
"""

from __future__ import annotations

import json
import os
import stat
import time
import unicodedata
from collections import deque
from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, TypeGuard

from scout import safe_write

SCHEMA = 2
MAX_JSON = 4 * 1024 * 1024
MAX_PATH = 1024  # macOS's PATH_MAX
MAX_NAME = 255
MAX_HOPS = 40
MAX_LISTED = 300  # more plugin folders than this in one marketplace: the marketplace is protected whole
MAX_PLACES = 1500  # sandbox-exec takes the profile as an argument, so the list can't grow without end
MAX_BYTES = 300_000  # of paths in the profile, the folders above each place included, for the same reason
MAX_NAMES = 40_000  # bytes of those paths with what two of them share counted once: the kernel's own limit is 65,535
MAX_TOTAL = 150_000  # files looked at in all of it, for links
MAX_SECONDS = 5.0  # for all of it: a folder on a slow disk or a network can take any time
HOOK_ENTRIES = 2_000  # in a hook, for the folders the last run's start didn't look at
HOOK_SECONDS = 0.5
LOCAL_KINDS = frozenset({"directory", "file", "local"})
PLUGIN_DIR = ".claude-plugin"
MARKETPLACE_FILE = "marketplace.json"
PLUGIN_DIRS_ENV = "CLAUDE_CODE_PLUGIN_DIRS"
SEED_DIRS_ENV = "CLAUDE_CODE_PLUGIN_SEED_DIR"
CACHE_DIR_ENV = "CLAUDE_CODE_PLUGIN_CACHE_DIR"
SETTINGS = ("settings.json", "settings.local.json")
STORE_DATA = "data"  # where plugins keep their own state, inside the store: runs write there
# What a plugin store holds but its data, for one that isn't under a protected ~/.claude.
STORE_PARTS = (
    "cache", "marketplaces", "mcpb", "synced", "installed_plugins.json", "known_marketplaces.json",
    "flagged-plugins.json",
)  # fmt: skip
# What a plugin folder's own components are read from by default, for a folder too broad to protect whole.
PLUGIN_PARTS = (
    PLUGIN_DIR, "hooks", "commands", "agents", "skills", "output-styles", "workflows", "themes", "monitors", "bin",
    "SKILL.md", ".mcp.json", ".lsp.json",
)  # fmt: skip
# What Claude Code reads beside a settings file, each of which may be, or hold, a link to somewhere else.
CONFIG_PARTS = ("skills", "commands", "agents", "hooks", "output-styles", "rules", "workflows", "themes", "CLAUDE.md")
# The folders Claude Code reads components from, in a plugin or beside a settings file.
COMPONENTS = frozenset(n.casefold() for n in (*PLUGIN_PARTS, *CONFIG_PARTS) if not n.endswith((".md", ".json")))
PLUGIN = "/"  # in ``at``, alone: a plugin's own folder, which no file name can be
# Folders in a home where many programs keep files of their own.
SHARED = (
    "Library", "Library/Caches", "Library/Application Support", ".cache", ".config", ".local", ".local/share",
    ".local/state",
)  # fmt: skip


@dataclass(frozen=True)
class Place:
    """One protected path. ``tree``: a folder and all in it, else this one name. ``link``: the name itself, never what
    it leads to."""

    path: str
    tree: bool
    link: bool = False


@dataclass(frozen=True)
class RunPlaces:
    """The folders runs write in, which no plugin may close to them. ``whole``: never protected whole, nor a folder
    that holds one. ``inside``: what a link leads to in one of these isn't either. ``files``: not even a single file."""

    whole: Sequence[Path] = ()
    inside: Sequence[Path] = ()
    files: Sequence[Path] = ()


@dataclass
class Known:
    """What was last read well."""

    markets: dict[str, dict[str, list[str]]] = field(default_factory=dict)  # {a store: {marketplace: plugin folders}}
    registries: list[str] = field(default_factory=list)  # the stores that had a list of marketplaces
    links: dict[str, list[Place]] = field(default_factory=dict)  # {a folder looked through: what it adds}


def _key(path: str) -> str:
    return unicodedata.normalize("NFC", path).casefold().rstrip("/")


def _under(path: str, folder: str) -> bool:
    """Whether ``path`` is ``folder`` or in it; both are keys."""
    return path == folder or path.startswith(folder + "/")


def _in_any(path: str, folders: Iterable[str]) -> bool:
    return any(_under(path, folder) for folder in folders)


def _in_tree(key: str, trees: set[str]) -> bool:
    """:func:`_in_any` for many folders."""
    return key in trees or any(key[:n] in trees for n, c in enumerate(key) if c == "/" and n)


def _is_component(at: Sequence[str]) -> bool:
    """Whether Claude Code reads what is at ``at`` (its names below a plugin's folder or a settings file's) as a
    component, as the folder of one or as a plugin's own folder: anything below a component's folder counts."""
    return tuple(at) == (PLUGIN,) or not COMPONENTS.isdisjoint(name.casefold() for name in at)


def _keys(paths: Iterable[Path | str]) -> list[str]:
    return list(dict.fromkeys(k for p in paths for k in (_key(os.path.realpath(p)), _key(os.path.abspath(p)))))


def _usable(path: Any) -> TypeGuard[str]:
    """Whether ``path`` can be a path at all, and one a sandbox profile can hold."""
    if not isinstance(path, str) or not path or len(path) > MAX_PATH:
        return False
    if any(ord(c) < 0x20 or c == "\x7f" for c in path) or any(len(p) > MAX_NAME for p in path.split("/")):
        return False
    try:
        path.encode()
    except UnicodeEncodeError:  # half of a surrogate pair
        return False
    return True


def _gone(path: str) -> bool:
    """Whether nothing is at ``path``. A path that can't be looked at isn't gone."""
    try:
        os.lstat(path)
    except (FileNotFoundError, NotADirectoryError):
        return True
    except OSError:
        return False
    return False


def _read(path: str) -> dict[str, Any] | None:
    """The JSON object in ``path``, or None when it is missing, too big, damaged or not an object."""
    try:
        with safe_write.open_read(path, follow_symlinks=True) as f:
            raw = f.read(MAX_JSON + 1)
        data = json.loads(raw) if len(raw) <= MAX_JSON else None
    except (OSError, ValueError, RecursionError):
        return None
    return data if isinstance(data, dict) else None


def _is_list(market: str) -> bool:
    """Whether a marketplace is named by its list's file, not by its folder."""
    return market.casefold().endswith(".json") or os.path.isfile(market)


def _root(market: str) -> str:
    """The folder a marketplace's relative paths start from: for a file, the one two levels up (Claude Code's rule)."""
    return os.path.dirname(os.path.dirname(market)) if _is_list(market) else market


class Scan:
    """One look at everything Claude Code loads plugins from. ``configs`` are the Claude config folders, ``vault``'s own
    among them; ``homes`` what ``~`` may mean; ``saved`` what :func:`load` kept. ``quick`` (a hook, one per tool call)
    takes what a folder's links lead to from ``saved``, as the last run's start read it."""

    def __init__(
        self, configs: Iterable[Path], env: Mapping[str, str], *, homes: Sequence[Path], vault: Path | None = None,
        runs: RunPlaces | None = None, saved: Known | None = None, quick: bool = False,
    ) -> None:  # fmt: skip
        runs = runs or RunPlaces()
        self.saved, self.quick = saved or Known(), quick
        self.homes = [str(h) for h in homes]
        self.vault = os.path.abspath(vault) if vault is not None else None
        self._whole, self._inside, self._files = _keys(runs.whole), _keys(runs.inside), _keys(runs.files)
        self._own = _keys([vault / ".claude"]) if vault is not None else []
        self._shared = {_key(os.path.join(home, name)) for home in self.homes for name in SHARED}
        self.notes: list[str] = []
        self.on_links: list[str] = []  # what a link of the owner's means for where runs write
        self.known = Known()
        self._found: dict[Place, None] = {}
        self._left = HOOK_ENTRIES if quick else MAX_TOTAL
        self._short = False
        self._until = time.monotonic() + (HOOK_SECONDS if quick else MAX_SECONDS)
        self._added: dict[str, bool] = {}
        self._look(list(dict.fromkeys(os.path.abspath(c) for c in configs)), env)

    # -- what the lists say ------------------------------------------------------------------------------------

    def _look(self, configs: list[str], env: Mapping[str, str]) -> None:
        blocks: list[tuple[Mapping[str, Any], str | None]] = [(env, self.vault)]
        settings: dict[str, list[tuple[str, dict[str, Any] | None]]] = {}
        for config in configs:
            settings[config] = [(p, _read(p)) for p in (os.path.join(config, name) for name in SETTINGS)]
            blocks += [(b, None) for _p, data in settings[config] if isinstance(b := (data or {}).get("env"), dict)]
        named = {
            name: [p for block, base in blocks for p in self._named(name, block.get(name), base)]
            for name in (PLUGIN_DIRS_ENV, SEED_DIRS_ENV, CACHE_DIR_ENV)
        }
        for config in configs:  # first: these are small, and every session reads them
            for name in CONFIG_PARTS:
                self._add(os.path.join(config, name), own=False, at=(name,))
        for folder in named[PLUGIN_DIRS_ENV]:
            self._add(folder, at=(PLUGIN,))
        for folder in named[SEED_DIRS_ENV]:
            self._add(folder)
        for config in configs:
            base = self.vault if self.vault is not None and config == os.path.join(self.vault, ".claude") else None
            self._store(os.path.join(config, "plugins"), settings[config], base)
        for store in dict.fromkeys(named[CACHE_DIR_ENV]):
            for name in STORE_PARTS:
                self._add(os.path.join(store, name))
            self._store(store, [], None)

    def _named(self, name: str, value: Any, base: str | None) -> list[str]:
        """The folders a variable names."""
        if value is None or value == "":
            return []
        parts = value.split(os.pathsep) if isinstance(value, str) and name != CACHE_DIR_ENV else [value]
        out: list[str] = []
        for part in parts:
            found = self._absolute(part, base) if part != "" else []
            if part != "" and not found:
                self._note(f"{name} has a path that can't be used")
            out += found
        return out

    def _absolute(self, path: Any, base: str | None) -> list[str]:
        """``path`` as it may be meant: under each home for ``~/``, in ``base`` when it is relative."""
        if not _usable(path):
            return []
        if path == "~" or path.startswith("~/"):
            return [os.path.normpath(home + path[1:]) for home in self.homes]
        if os.path.isabs(path):
            return [os.path.normpath(path)]
        return [os.path.normpath(os.path.join(base, path))] if base is not None else []

    def _store(self, store: str, settings: list[tuple[str, dict[str, Any] | None]], base: str | None) -> None:
        """A plugin store's marketplaces, with those the settings beside it add, and its installed plugins."""
        path = os.path.join(store, "known_marketplaces.json")
        registry, had = _read(path), store in self.saved.registries
        unread = registry is None and (not _gone(path) or (had and os.path.isdir(store)))
        if registry is not None or (unread and had):
            self.known.registries.append(store)
        if unread:
            self._note(f"{path} can't be read")
        markets: dict[str, bool] = {}  # {marketplace: whether its entry was a good one}
        entries: list[tuple[Any, str]] = [(registry, path)] if registry is not None else []
        for name, data in settings:
            if data is not None:
                entries.append((data.get("extraKnownMarketplaces") or {}, name))
            elif not _gone(name):
                self._note(f"{name} can't be read")
                unread = True
        for listed, where in entries:
            good = self._marketplaces(listed, store, base, markets)
            if not good:
                self._note(f"{where} has a marketplace entry that can't be used")
                unread = True
        before = self.saved.markets.get(store, {})
        for market in before if unread else ():
            markets.setdefault(market, True)
        now = {market: self._marketplace(market, before.get(market, []), good) for market, good in markets.items()}
        if now:
            self.known.markets[store] = now
        for folder in self._installed(store):
            self._add(folder, own=not self._in_store(folder, store), at=(PLUGIN,))

    def _in_store(self, path: str, store: str) -> bool:
        """Whether ``path`` is in the store, where runs can't write already. Its data folder isn't: they can there."""
        key, root = _key(os.path.realpath(path)), _key(os.path.realpath(store))
        return _under(key, root) and not _under(key, f"{root}/{STORE_DATA}")

    def _marketplaces(self, entries: Any, store: str, base: str | None, out: dict[str, bool]) -> bool:
        """Adds to ``out`` the marketplaces in ``entries`` that are on this machine and outside the store. False when an
        entry can't be used."""
        if not isinstance(entries, dict):
            return False
        fine = True
        for entry in entries.values():
            source = entry.get("source") if isinstance(entry, dict) else None
            kind = source.get("source") if isinstance(source, dict) else None
            good = isinstance(kind, str)
            found: list[str] = []
            if isinstance(source, dict) and (not good or kind in LOCAL_KINDS):
                found = self._absolute(source.get("path"), base)
                good = good and bool(found)
            place = entry.get("installLocation") if isinstance(entry, dict) else None
            if place is not None:
                placed = self._absolute(place, base)
                good = good and bool(placed)
                found += placed
            for market in found:
                if not self._in_store(market, store):
                    out[market] = out.get(market, True) and good
            fine = fine and good
        return fine

    def _marketplace(self, market: str, before: list[str], good: bool) -> list[str]:
        """Protects one marketplace; its plugin folders, to keep. ``before`` are the ones kept for it."""
        root, listing = _root(market), market
        if not _is_list(market):
            listing = os.path.join(market, PLUGIN_DIR, MARKETPLACE_FILE)
            self._add(os.path.join(market, PLUGIN_DIR))
        else:
            self._add(market)
            if os.path.basename(os.path.dirname(market)) == PLUGIN_DIR:
                self._add(os.path.dirname(market))
        listed, whole = self._listed(root, listing)
        if listed is None or whole or not good:
            self._note(f"{listing} can't be read in full, so all of {root} is protected")
            self._add(root)
        if listed is None:
            listed = before
        elif len(listed) > MAX_LISTED:
            self._note(f"{listing} lists over {MAX_LISTED} plugins, so all of {root} is protected")
            self._add(root)
            listed = [p for p in listed if not _under(_key(p), _key(root))][:MAX_LISTED]
        for folder in listed:
            self._add(folder, at=(PLUGIN,))
        return listed

    def _listed(self, root: str, listing: str) -> tuple[list[str] | None, bool]:
        """The plugin folders a marketplace's list names by a relative path (None: the list can't be read), and whether
        an entry of it can't be used."""
        data = _read(listing)
        plugins = data.get("plugins") if data is not None else None
        if data is None or not isinstance(plugins, list):
            return None, True
        meta = data.get("metadata")
        base = meta.get("pluginRoot") if isinstance(meta, dict) else None
        odd = base is not None and not _usable(base)
        out: list[str] = []
        for entry in plugins:
            source = entry.get("source") if isinstance(entry, dict) else None
            if isinstance(source, dict) and isinstance(source.get("source"), str):
                if source["source"] not in LOCAL_KINDS:
                    continue  # fetched from elsewhere, into the store
                source = source.get("path")
            found = [os.path.join(root, source)] if _usable(source) else []
            if _usable(source) and _usable(base) and not source.startswith("."):
                found.append(os.path.join(root, base, source))
            found = [p for p in map(os.path.normpath, found) if _usable(p)]
            odd = odd or not found
            out += found
        return list(dict.fromkeys(out)), odd

    def _installed(self, store: str) -> list[str]:
        """Each installed plugin's folder: as installed_plugins.json records it, else each one kept from
        when that could be read."""
        path = os.path.join(store, "installed_plugins.json")
        data = _read(path)
        plugins = data.get("plugins") if data is not None else None
        out: list[str] = []
        fine = isinstance(plugins, dict)
        for value in plugins.values() if isinstance(plugins, dict) else ():
            for row in value if isinstance(value, list) else [value]:
                folder = row.get("installPath") if isinstance(row, dict) else None
                if _usable(folder) and os.path.isabs(folder):
                    out.append(os.path.normpath(folder))
                else:
                    fine = False
        if fine:
            return out
        if not _gone(path):
            self._note(f"{path} can't be read in full")
        cache = _key(os.path.join(store, "cache"))
        return out + [top for top in self.saved.links if _under(_key(top), cache)]

    # -- what is on disk ---------------------------------------------------------------------------------------

    def _note(self, text: str) -> None:
        if text not in self.notes:
            self.notes.append(text)

    def _note_link(self, text: str) -> None:
        if text not in self.on_links:
            self.on_links.append(text)

    def _add(self, top: str, *, own: bool = True, at: tuple[str, ...] = ()) -> None:
        """Protects ``top`` and what its links lead to; without ``own`` (it is protected already, or needs nothing of
        its own) only the latter. ``at``: the component folder it is, for one beside the settings, or ``(PLUGIN,)``."""
        if self._added.get(top) or (not own and (top in self._added or _gone(top))):
            return
        self._added[top] = own
        kept = self.saved.links.get(top)
        if self.quick and kept is not None:
            places = kept
        else:
            found, sure = self._follow(top, own, at)
            places = list(dict.fromkeys([*found, *(() if sure else kept or ())]))
        self.known.links[top] = places
        self._found.update(dict.fromkeys(places))

    def _over(self, top: str) -> bool:
        """Whether the files or the time for all of it are used up. Said once."""
        if self._left > 0 and time.monotonic() <= self._until:
            return False
        if not self._short:
            self._short = True
            self._note(f"looking through {top} took too many files or too long, so links may be missed")
        return True

    def _follow(self, top: str, own: bool, at: tuple[str, ...]) -> tuple[list[Place], bool]:
        """What to protect for ``top``, and whether all of it could be looked at."""
        out: dict[Place, None] = {}
        sure = True
        seen: set[str] = set()
        trees: set[str] = set()  # keys of the folders in ``out``, or looked through: runs can't write in any of them
        # (a path, whether it needs protecting itself, its names below the plugin or the settings, found by looking)
        queue: deque[tuple[str, bool, tuple[str, ...], bool]] = deque([(top, own, at, False)])
        while queue:
            path, own, at, found = queue.popleft()
            if found and self._over(top):
                sure = False
                continue
            end, names, ok = self._resolve(path)
            is_link = os.path.islink(path)
            sure = sure and ok
            if not _usable(end):
                self._note(f"{path} leads to a path that can't be used")
                continue
            for name in names:
                if _usable(name) and not self._holds_run_place(name) and not _in_tree(_key(name), trees):
                    out[Place(name, False, True)] = None
            key = _key(end)
            if _in_tree(key, trees):
                continue
            mode = self._mode(end)
            is_file = mode is not None and not stat.S_ISDIR(mode)
            own = own or is_link
            if is_file and is_link and _in_any(key, self._files):
                self._note_link(f"{path} leads to {end}, which runs write, so it isn't protected")
                continue
            in_run_place = is_link and not is_file and _in_any(key, self._inside)
            if own and not _in_any(key, self._own):
                if self._holds_run_place(end) or (in_run_place and not _is_component(at)):
                    if end not in seen:
                        seen.add(end)
                        self._note_link(f"{path} is or leads to {end}, where runs write, so only the parts that name "
                                        "plugins are protected")  # fmt: skip
                        for name in PLUGIN_PARTS:
                            part = os.path.join(end, name)
                            if _gone(part):
                                out[Place(part, True)] = None
                            else:
                                queue.append((part, True, (*at, name), False))
                    continue
                if in_run_place:
                    self._note_link(f"{path} leads to {end}, so runs can't write there")
                elif is_link and key in self._shared:
                    self._note_link(f"{path} leads to {end}, so runs can't write there, and a program that keeps its "
                                    "files in it may fail in a run")  # fmt: skip
            if own:
                out[Place(end, not is_file)] = None
            if is_file or mode is None:
                continue
            trees.add(key)
            sure = self._links_in(end, top, at, seen, queue) and sure
        return list(out), sure

    def _links_in(
        self, end: str, top: str, at: tuple[str, ...], seen: set[str],
        queue: deque[tuple[str, bool, tuple[str, ...], bool]],
    ) -> bool:  # fmt: skip
        """Adds every link in the folder ``end`` to ``queue``. False when some of it couldn't be looked at."""
        sure = True
        folders = deque([(end, at)])
        while folders:
            folder, here = folders.popleft()
            if folder in seen:
                continue
            if self._over(top):
                return False
            seen.add(folder)
            try:
                with os.scandir(folder) as entries:
                    for entry in entries:
                        self._left -= 1
                        if self._left <= 0:
                            break
                        if entry.is_symlink():
                            queue.append((entry.path, True, (*here, entry.name), True))
                        elif entry.name != ".git" and entry.is_dir(follow_symlinks=False):
                            folders.append((entry.path, (*here, entry.name)))
            except (FileNotFoundError, NotADirectoryError):
                continue
            except OSError:
                self._note(f"{folder} can't be listed, so links in it may be missed")
                sure = False
        return not self._over(top) and sure

    def _mode(self, path: str) -> int | None:
        try:
            return os.lstat(path).st_mode
        except OSError:
            return None

    def _holds_run_place(self, path: str) -> bool:
        key = _key(path)
        return any(_under(place, key) for place in self._whole)

    def _resolve(self, path: str) -> tuple[str, list[str], bool]:
        """Where ``path`` leads; the names on the way that decide it (each link, by where it really is, and each missing
        folder); and whether every step could be looked at."""
        at, hops = "/", 0
        names: list[str] = []
        todo = path.split("/")[::-1]
        while todo:
            part = todo.pop()
            if part in ("", "."):
                continue
            if part == "..":
                at = os.path.dirname(at)
                continue
            here = os.path.join(at, part)
            try:
                target = os.readlink(here) if stat.S_ISLNK(os.lstat(here).st_mode) else None
            except (FileNotFoundError, NotADirectoryError):
                names.append(here)
                for rest in reversed(todo):
                    here = os.path.normpath(os.path.join(here, rest))
                    names.append(here)
                return here, names, True
            except OSError:
                return os.path.normpath(os.path.join(here, *reversed(todo))), names, False
            if target is None:
                at = here
                continue
            if at != "/":  # the links at the top (/tmp, /var) are the system's
                names.append(here)
            hops += 1
            if hops > MAX_HOPS:  # a loop leads nowhere
                return here, names, True
            if target.startswith("/"):
                at = "/"
            todo += target.split("/")[::-1]
        return at, names, True

    def places(self) -> list[Place]:
        """Everything to protect, without what is inside a folder that is protected anyway."""
        trees = {_key(p.path) for p in self._found if p.tree}
        out: list[Place] = []
        for place in self._found:
            key = _key(place.path)
            if _in_tree(os.path.dirname(key) if place.tree else key, trees):
                continue
            out.append(place)
        out.sort(key=lambda p: (not p.tree, p.link))  # folders, then files, then names
        fit = _that_fit(out)
        if fit < len(out):
            self._note(f"there are too many plugin folders and links to protect them all: {len(out) - fit} left out")
            kept = set(out[:fit])  # and only what fits is kept for next time, so the list stays one that can be read
            self.known.links = {top: [p for p in places if p in kept] for top, places in self.known.links.items()}
        return out[:fit]


def _that_fit(places: Sequence[Place]) -> int:
    """How many of ``places``, from the first, a profile can hold: each adds its path and the folders above it."""
    size = names = 0
    above: set[str] = set()
    for n, place in enumerate(places[:MAX_PLACES]):
        path = place.path
        while path != "/" and path not in above:
            above.add(path)
            size += len(path.encode())
            names += len(os.path.basename(path).encode()) + 1
            path = os.path.dirname(path)
        if size > MAX_BYTES or names > MAX_NAMES:
            return n
    return min(len(places), MAX_PLACES)


# -- the owner's store of what was last read ---------------------------------------------------------------------


def _parse(data: Any) -> Known:
    """One vault's part of what :func:`save` wrote, or nothing when it isn't that."""
    out = Known()

    def part(name: str) -> dict[str, Any]:
        value = data.get(name) if isinstance(data, dict) else None
        return value if isinstance(value, dict) else {}

    def path(value: Any) -> bool:
        return _usable(value) and os.path.isabs(value)

    for store, markets in part("markets").items():
        if isinstance(markets, dict):
            out.markets[store] = {
                m: [p for p in listed if path(p)]
                for m, listed in markets.items()
                if path(m) and isinstance(listed, list)
            }
    out.registries = list(part("registries"))
    for top, rows in part("links").items():
        if isinstance(rows, dict):
            out.links[top] = [
                Place(p, kind == "tree", kind == "link")
                for p, kind in rows.items()
                if path(p) and kind in ("tree", "file", "link")
            ]
    return out


def _vaults(store: Path) -> dict[str, Any]:
    data = _read(str(store))
    vaults = data.get("vaults") if data is not None and data.get("schema") == SCHEMA else None
    return vaults if isinstance(vaults, dict) else {}


def load(store: Path, vault: Path | None) -> Known:
    """What :func:`save` last wrote for ``vault``'s runs; nothing when it is missing or damaged."""
    return _parse(_vaults(store).get(os.path.abspath(vault) if vault is not None else ""))


def save(store: Path, vault: Path | None, known: Known, *, home: Path) -> None:
    """Write ``known`` to ``store`` for ``vault``'s runs, with no link followed below ``home`` (the account's). Other
    vaults' stay, but for one that is gone. Raises OSError."""
    try:
        base, parts = home, store.parent.relative_to(home).parts
    except ValueError:
        base, parts = store.parent, ()  # $SCOUT_STATE_DIR
    vaults = {v: kept for v, kept in _vaults(store).items() if v == "" or not _gone(v)}
    vaults[os.path.abspath(vault) if vault is not None else ""] = {
        "markets": known.markets,
        "registries": dict.fromkeys(known.registries, True),
        "links": {
            top: {p.path: "tree" if p.tree else "link" if p.link else "file" for p in places}
            for top, places in known.links.items()
        },
    }
    text = json.dumps({"schema": SCHEMA, "vaults": vaults}, indent=1, sort_keys=True) + "\n"
    with safe_write.nofollow_dir(base, parts, create=True) as fd:
        if fd is not None:
            safe_write.atomic_write_bytes_at(fd, store.name, text.encode(), mode=0o600)
