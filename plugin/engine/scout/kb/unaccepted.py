"""An agent's notes a reader can't see because the owner hasn't accepted them, for code that holds no label.

:func:`~scout.kb.privacy.visible_to` hides such a note (``Label.unaccepted``) from a scheduled run. Code that lists
files asks it. Two kinds of code can't: a report that holds only paths (:func:`unaccepted_paths`), and one that passes
on what another note links to, where a link that resolves to nothing would still name the hidden note
(:func:`unaccepted_keys`). Both are empty for a reader who sees every note, and for a vault with no
:data:`~scout.kb.privacy.FROM_AGENTS` folder, where nothing is read.
"""

from __future__ import annotations

import os
from collections.abc import Collection
from pathlib import Path

import yaml

from scout.kb.privacy import (
    FROM_AGENTS,
    Policy,
    classifier_block,
    label_file,
    load_frontmatter_yaml,
    load_policy,
    visible_to,
)
from scout.kb.wikilinks import frontmatter_head_info, norm_target, path_keys_for_md, split_target

_KB, _FOLDER = FROM_AGENTS.strip("/").split("/")


def agent_folders(vault: Path) -> list[str]:
    """The vault's :data:`~scout.kb.privacy.FROM_AGENTS` folder, in each letter case it is there in; usually none."""
    try:
        found = [e for e in os.scandir(vault / _KB) if e.name.casefold() == _FOLDER]
    except OSError:
        return []
    return [e.path for e in found if not e.is_symlink()]


def unaccepted_paths(vault: Path, reader: str, policy: Policy | None = None) -> frozenset[str]:
    """The vault-relative paths under :data:`~scout.kb.privacy.FROM_AGENTS` that ``reader`` can't see."""
    if reader == "owner":
        return frozenset()
    root = vault.resolve()
    out: set[str] = set()
    for top in agent_folders(root):
        for folder, _dirs, files in os.walk(top, followlinks=False):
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
            text = (root / rel).read_bytes().decode("utf-8", errors="replace")
        except OSError:
            text = ""
        props, names = frontmatter_head_info(text)
        heading = [props["title"]] if "title" in props else []
        keys |= path_keys_for_md(rel, [*names, *heading, *_declared_names(text)])
    return frozenset(keys)


def _declared_names(text: str) -> list[str]:
    """The names a note's frontmatter declares, as YAML reads them: a wrapped or escaped title comes out whole, which
    :func:`~scout.kb.wikilinks.frontmatter_head_info`, reading line by line, can't do. Empty when it doesn't parse."""
    block = classifier_block(text)
    try:
        fm = load_frontmatter_yaml("\n".join(block)) if block else None
    except yaml.YAMLError:
        return []
    if not isinstance(fm, dict):
        return []
    values = [fm.get(key) for key in ("name", "title", "aka", "aliases")]
    flat = [v for value in values for v in (value if isinstance(value, list) else [value])]
    return [str(v) for v in flat if v is not None]


def names_one(target: str, keys: Collection[str]) -> bool:
    """Whether ``target``, a link's text (``note#heading|alias``), names a note of :func:`unaccepted_keys`."""
    if not keys:
        return False
    name = split_target(target)
    return name in keys or norm_target(name) in keys
