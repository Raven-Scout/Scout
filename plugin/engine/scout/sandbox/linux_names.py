"""Protected names a Linux run left in the note folders: found after the run, and moved out (spec 2026-12-22 §6.4).

macOS refuses ``.claude/``, ``.mcp.json`` or a repository's ``.git`` in any folder. A Linux view can't refuse a name
(:mod:`scout.sandbox.linux_view`), so a run can create ``notes/x/.claude/skills/…``, which a later session of the
owner's would load. The hook layer still refuses it up front; this is what the kernel did there on macOS.

- :func:`before_run`, before the view is built: what is there is the owner's, and is kept in the owner's state. After
  a run whose clean-up never happened (killed, power cut), what that record doesn't have is moved out first: mounting
  it read-only would keep it.
- :func:`start`, right before claude starts, marks the clean-up as owed.
- :func:`after_run`, with the post-run integrity check and before the run's lock is released, moves out what is new.

Nothing is deleted: a name goes to a quarantine folder in the owner's state, which no run can write. A repository the
owner makes in a note folder *while* a run is going can't be told from the run's, so its ``.git`` is moved too, and the
log says where. The same goes for one made between a run that was killed and the next launch, which does the killed
run's clean-up.
"""

from __future__ import annotations

import json
import os
import shutil
from collections.abc import Mapping
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path

from scout import safe_write
from scout.sandbox import linux_view
from scout.sandbox.profile import ProfileError

STATE_NAME = "note-folder-names.json"
QUARANTINE = "quarantine"


@dataclass(frozen=True)
class Moved:
    rel: str  # where it was, relative to the vault
    to: str  # where it is now; "" when it couldn't be moved
    why: str = ""

    def line(self) -> str:
        if self.to:
            return f"integrity check: moved {self.rel}, which this run left in a note folder, to {self.to}"
        return f"integrity check: couldn't move {self.rel}, which this run left in a note folder: {self.why}"


def _store(env: Mapping[str, str]) -> Path:
    return Path(env.get("HOME") or Path.home()) / ".local" / "state" / "scout"


def _load(env: Mapping[str, str]) -> dict[str, dict]:
    try:
        data = json.loads((_store(env) / STATE_NAME).read_text(encoding="utf-8"))
    except (OSError, ValueError, RecursionError):
        return {}
    return {k: v for k, v in data.items() if isinstance(v, dict)} if isinstance(data, dict) else {}


def _save(vault: Path, row: Mapping[str, object], env: Mapping[str, str]) -> None:
    store = _store(env)
    store.mkdir(parents=True, exist_ok=True)
    safe_write.atomic_write_text(store / STATE_NAME, json.dumps({**_load(env), os.path.realpath(vault): row}) + "\n")


def _kind(path: str) -> str:
    """What the name is: a link counts with where it leads, so one pointed somewhere else is a new one."""
    if os.path.islink(path):
        return f"link {os.readlink(path)}"
    return "folder" if os.path.isdir(path) else "file"


def found(vault: Path, env: Mapping[str, str]) -> dict[str, str]:
    """The protected names in the folders a run writes: path relative to the vault -> what it is."""
    root = os.path.realpath(vault)
    folders = linux_view.writable_folders(vault, env)
    return {os.path.relpath(p, root): _kind(p) for p in linux_view.nested_names(folders, links=True)}


def _move_new(vault: Path, known: Mapping[str, str], env: Mapping[str, str]) -> list[Moved]:
    root = os.path.realpath(vault)
    stamp = datetime.now(UTC).strftime("%Y%m%dT%H%M%S.%fZ")
    out: list[Moved] = []
    for i, (rel, kind) in enumerate(sorted(found(vault, env).items())):
        if known.get(rel) == kind:
            continue
        # Its own folder and a name that starts nothing: the quarantine is never a place these are read from.
        dest = _store(env) / QUARANTINE / f"{stamp}-{i}" / (os.path.basename(rel).lstrip(".") + ".moved")
        try:
            dest.parent.mkdir(parents=True, mode=0o700)
            shutil.move(os.path.join(root, rel), dest)
            safe_write.atomic_write_text(dest.parent / "from.txt", f"{os.path.join(root, rel)}\n")
        except (OSError, shutil.Error) as e:
            out.append(Moved(rel, "", str(e)))
        else:
            out.append(Moved(rel, str(dest)))
    return out


def before_run(vault: Path, env: Mapping[str, str]) -> list[Moved]:
    """Settle what an interrupted run left, then keep what is there as the owner's. :class:`ProfileError` when what a
    run left can't be moved, or a folder can't be looked through: the run is skipped, as for any view that can't be
    trusted."""
    row = _load(env).get(os.path.realpath(vault), {})
    known = row.get("names")
    moved: list[Moved] = []
    if row.get("owed") and isinstance(known, dict):
        moved = _move_new(vault, known, env)
        if stuck := [m for m in moved if not m.to]:
            raise ProfileError(f"an earlier run left {stuck[0].rel} in a note folder and it can't be moved")
    _save(vault, {"owed": False, "names": found(vault, env)}, env)
    return moved


def start(vault: Path, env: Mapping[str, str]) -> None:
    """The session is about to start: from now on a new name is the run's."""
    row = _load(env).get(os.path.realpath(vault), {})
    _save(vault, {**row, "owed": True}, env)


def after_run(vault: Path, env: Mapping[str, str]) -> list[Moved]:
    """Move out what the run left. Nothing to do when no run of a view was started."""
    row = _load(env).get(os.path.realpath(vault), {})
    known = row.get("names")
    if not row.get("owed") or not isinstance(known, dict):
        return []
    moved = _move_new(vault, known, env)
    if all(m.to for m in moved):  # else the next run's launch tries again
        _save(vault, {**row, "owed": False}, env)
    return moved
