"""``scout_id``: the id a note keeps when it is renamed or moved.

A vault path changes with the note's name, so a store keyed by path would take a renamed note for a new one. A note a
store may hold therefore carries a ULID in its frontmatter, put there once by ``scoutctl memory sync --add-ids`` and
never changed after. It says nothing about the note.

Writing it is the only change memory stores ever make in a vault. It is asked for by name, made between runs (the
vault's session lock), only in notes with no uncommitted edit, one line each, and committed through the vault's own
commit helper.
"""

from __future__ import annotations

import functools
import re
from collections.abc import Sequence
from pathlib import Path
from typing import Any

import yaml

from scout import delegate_apply as da
from scout.ids import new_ulid
from scout.kb.privacy import classifier_block, load_frontmatter_yaml
from scout.plural import count
from scout.repo_sync import git
from scout.safe_write import atomic_write_bytes

KEY = "scout_id"
_ULID = re.compile(r"[0-7][0-9A-HJKMNP-TV-Z]{25}")
BATCH = 200  # notes per commit: a first run over a large vault stays inside the commit helper's time limit


def frontmatter(text: str) -> dict[str, Any] | None:
    """The note's frontmatter: ``{}`` when it has none, None when it doesn't parse to fields."""
    block = classifier_block(text)
    if block is None:
        return None if text.removeprefix("\ufeff").startswith("---") else {}
    try:
        data = load_frontmatter_yaml("\n".join(block))
    except (yaml.YAMLError, ValueError, RecursionError):
        return None
    return data if isinstance(data, dict) else ({} if data is None else None)


def id_of(fm: dict[str, Any]) -> str | None:
    """The note's id, or None when it has none that Scout could have made."""
    value = fm.get(KEY)
    return value if isinstance(value, str) and _ULID.fullmatch(value) else None


def with_id(text: str, scout_id: str) -> str | None:
    """``text`` with one ``scout_id`` line added at the end of its frontmatter (made if it has none), or None when
    that can't be done without changing anything else."""
    before = frontmatter(text)
    if before is None or KEY in before or text.startswith("\ufeff"):
        return None
    eol = "\r\n" if "\r\n" in text.split("\n", 1)[0] + "\n" else "\n"
    line = f"{KEY}: {scout_id}{eol}"
    if classifier_block(text) is None:
        out = f"---{eol}{line}---{eol}{eol}{text}"
    else:
        lines = text.splitlines(keepends=True)
        end = next(i for i, raw in enumerate(lines) if i and raw.rstrip() == "---")
        out = "".join([*lines[:end], line, *lines[end:]])
    return out if frontmatter(out) == {**before, KEY: scout_id} else None


def _edited(vault: Path) -> set[str]:
    """Every path with a change git knows of that HEAD doesn't hold."""
    out = git(vault, "status", "--porcelain=v1", "-z", "--no-renames", "--untracked-files=no").stdout
    return {entry[3:] for entry in out.split("\0") if entry}


def _still(vault: Path, rel: str, data: bytes) -> bool:
    return da._read_plain(vault, rel) == data


def add(vault: Path, rels: Sequence[str]) -> tuple[list[str], dict[str, str]]:
    """Give each of ``rels`` an id and commit it: the notes changed, and why each other one wasn't."""
    changed: list[str] = []
    skipped: dict[str, str] = {}
    with da._session(vault, "adding ids"):
        edited = _edited(vault)
        for start in range(0, len(rels), BATCH):
            saved: dict[Path, bytes | None] = {}
            for rel in rels[start : start + BATCH]:
                data = da._read_plain(vault, rel)
                if data is None:
                    skipped[rel] = "not a plain file"
                    continue
                if rel in edited:
                    skipped[rel] = "has edits that aren't committed"
                    continue
                try:
                    text = with_id(data.decode("utf-8"), new_ulid())
                except UnicodeDecodeError:
                    text = None
                if text is None:
                    skipped[rel] = "its frontmatter can't take a scout_id line"
                    continue
                unmoved = functools.partial(_still, vault, rel, data)  # an editor may save between the two
                if atomic_write_bytes(vault / rel, text.encode("utf-8"), before_rename=unmoved):
                    saved[vault / rel] = data
                else:
                    skipped[rel] = "was edited just now"
            if not saved:
                continue
            message = f"memory: give {count(len(saved), 'note')} a scout_id"
            da._commit_change(vault, message, saved, da._default_commit)
            changed += [str(p.relative_to(vault)) for p in saved]
    return changed, skipped
