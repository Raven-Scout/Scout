"""An agent's notes a reader can't see because the owner hasn't accepted them, for code that holds no label.

:func:`~scout.kb.privacy.visible_to` hides such a note (``Label.unaccepted``) from a scheduled run. Code that lists
files asks it. Two kinds of code can't: a report that holds only paths (:func:`unaccepted_paths`), and one that passes
on what another note links to, where a link that resolves to nothing would still name the hidden note
(:func:`unaccepted_keys`). Both are empty for a reader who sees every note, and for a vault with no
:data:`~scout.kb.privacy.FROM_AGENTS` folder, where nothing is read. A folder that can't be listed is never taken for
an empty one: they raise :class:`Unlistable`, and :func:`may_hold_unaccepted`, the read gate's question, says yes.
"""

from __future__ import annotations

import os
from collections.abc import Collection
from pathlib import Path

import yaml

from scout import safe_write
from scout.errors import KBError
from scout.kb.privacy import (
    FROM_AGENTS,
    Policy,
    classifier_block,
    label_file,
    load_frontmatter_yaml,
    load_policy,
    protective_fields,
    visible_to,
)
from scout.kb.wikilinks import frontmatter_head_info, norm_target, path_keys_for_md, split_target

_KB, _FOLDER = FROM_AGENTS.strip("/").split("/")


_PC_CASE_SENSITIVE = 11  # macOS <unistd.h>; Python's os.pathconf_names doesn't have it


class Unlistable(KBError):
    """The agents' folder is there and this process may not list it, so which notes to hide is unknown."""


def agent_folders(vault: Path) -> list[str]:
    """The vault's :data:`~scout.kb.privacy.FROM_AGENTS` folder, in each letter case it is there in; usually none.

    Where the KB can't be listed (a run's sandbox may refuse that), the folder counts as there unless its own name
    is missing on a disk that ignores letter case."""
    kb = vault / _KB
    try:
        found = [e for e in os.scandir(kb) if e.name.casefold() == _FOLDER]
    except PermissionError:
        folder = kb / _FOLDER
        return [] if folder.is_symlink() or (not os.path.lexists(folder) and _ignores_case(kb)) else [str(folder)]
    except OSError:
        return []
    return [e.path for e in found if not e.is_symlink()]


def _ignores_case(folder: Path) -> bool:
    try:
        return os.pathconf(folder, _PC_CASE_SENSITIVE) == 0
    except (OSError, ValueError):
        return False


def _unlistable(e: OSError) -> None:
    if isinstance(e, PermissionError):
        raise Unlistable("the agents' notes in this vault can't be listed, so none can be hidden") from None


def may_hold_unaccepted(vault: Path, reader: str, below: str = "") -> bool:
    """Whether the vault-relative folder ``below`` (``""``: the vault) holds a note ``reader`` can't see, or may:
    where the agents' folder can't be listed, any folder that reaches it counts."""
    top = f"{below.strip('/')}/".casefold() if below else ""
    try:
        return any(p.casefold().startswith(top) for p in unaccepted_paths(vault, reader))
    except Unlistable:
        return FROM_AGENTS.startswith(top) or top.startswith(FROM_AGENTS)


def unaccepted_paths(vault: Path, reader: str, policy: Policy | None = None) -> frozenset[str]:
    """The vault-relative paths under :data:`~scout.kb.privacy.FROM_AGENTS` that ``reader`` can't see.
    :class:`Unlistable` when a folder there can't be listed."""
    if reader == "owner":
        return frozenset()
    root = vault.resolve()
    out: set[str] = set()
    for top in agent_folders(root):
        for folder, _dirs, files in os.walk(top, onerror=_unlistable, followlinks=False):
            for name in files:
                rel = (Path(folder) / name).relative_to(root).as_posix()
                policy = policy or load_policy(root)
                label = label_file(root, rel, policy)
                if label.unaccepted and not visible_to(label, reader, policy):
                    out.add(rel)
    return frozenset(out)


def unaccepted_keys(vault: Path, reader: str, policy: Policy | None = None) -> frozenset[str]:
    """Every spelling a link can name one of those notes by: its path, its file name, its frontmatter names."""
    root = vault.resolve()
    keys: set[str] = set()
    for rel in unaccepted_paths(root, reader, policy):
        if not rel.lower().endswith(".md"):
            continue
        try:
            with safe_write.open_read(root / rel, follow_symlinks=True) as fh:
                text = fh.read().decode("utf-8", errors="replace")
        except OSError:
            text = ""
        props, names = frontmatter_head_info(text)
        heading = [props["title"]] if "title" in props else []
        keys |= path_keys_for_md(rel, [*names, *heading, *_declared_names(text)])
    return frozenset(keys)


_NAMING = ("name", "title", "aka", "aliases")


def _declared_names(text: str) -> list[str]:
    """The names a note's frontmatter declares, as YAML reads them: a wrapped or escaped title comes out whole, which
    :func:`~scout.kb.wikilinks.frontmatter_head_info`, reading line by line, can't do. From a header that doesn't
    load, the ones it can still be read for (:func:`~scout.kb.privacy.protective_fields`)."""
    block = classifier_block(text)
    try:
        fm = load_frontmatter_yaml("\n".join(block)) if block is not None else protective_fields(text, _NAMING)
    except yaml.YAMLError:
        fm = protective_fields(text, _NAMING)
    if not isinstance(fm, dict):  # it loads, but not as a map
        fm = protective_fields(text, _NAMING)
    values = [fm.get(key) for key in _NAMING]
    flat = [v for value in values for v in (value if isinstance(value, list) else [value])]
    # A list or map is no name, and one built of aliases can be huge written out.
    return [str(v) for v in flat if v is not None and not isinstance(v, (list, dict, set, tuple))]


def names_one(target: str, keys: Collection[str]) -> bool:
    """Whether ``target``, a link's text (``note#heading|alias``), names a note of :func:`unaccepted_keys`."""
    if not keys:
        return False
    name = split_target(target)
    return name in keys or norm_target(name) in keys
