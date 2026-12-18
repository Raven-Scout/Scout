"""PROTOTYPE (spike, not for merge): the kernel refuses a run's reads of the vault's notes.

Spec ``docs/superpowers/specs/2026-12-17-sandbox-vault-read-denial-design.md``. Today the read gate is a hook that
parses each shell command; here the run's sandbox profile denies the reads themselves, whatever program makes them,
and ``scoutctl kb read`` asks the run broker (:mod:`scout.sandbox.broker`, verb ``kb_read``), which reads outside the
sandbox with the run's own reader and privacy labels.

What the rules say, appended after the run's profile (last match wins):

- no ``file-read-data`` under the note trees (:data:`NOTE_TREES`, plus the index file :data:`NOTE_FILES`): no
  ``cat``, ``open()``, listing or search, and the kernel then refuses a hard link to a note as well;
- no ``file-read-data`` in the vault's git dir: its objects hold every note's text and history;
- no ``file-write-unlink`` under the note trees and on every folder above them up to ``/``: a note, a folder of notes
  or the vault itself can't be renamed out from under the rule and read at its new name;
- with ``agent`` (the agent CLI's own executable, resolved), each of those denies spares that one process, so its
  in-process file tools (Read, Edit, Write) keep working, and no process inside may exec it: a shell can't start a
  second copy and so become it. Only the launcher (``sandbox-exec``) and the agent itself may.

Writes stay as the run's profile has them: a run may still create and overwrite notes in place.
"""

from __future__ import annotations

import os
from collections.abc import Mapping
from pathlib import Path

from scout.sandbox import profile as sbx
from scout.sandbox.backend import SANDBOX_EXEC

NOTE_TREES: tuple[str, ...] = ("knowledge-base", "knowledge_base", "action-items/context")
NOTE_FILES: tuple[str, ...] = ("knowledge-base.md",)
LAUNCHER = str(SANDBOX_EXEC)


def _forms(path: Path, env: Mapping[str, str]) -> list[str]:
    return sbx._forms(str(path), env)


def _filter(kind: str, path: str) -> str:
    return f"({kind} {sbx._quote(path)})"


def _rule(action: str, op: str, filters: list[str], agent: str | None) -> str:
    if not filters:
        return ""
    if agent is None:
        return f"({action} {op}\n  " + "\n  ".join(filters) + ")"
    spared = _filter("process-path", agent)
    return "\n".join(f"({action} {op} (require-all {f} (require-not {spared})))" for f in filters)


def rules(vault: Path, env: Mapping[str, str] | None = None, *, agent: Path | None = None) -> str:
    """The SBPL that denies note reads in ``vault`` (see the module doc). ``agent`` is spared, when given."""
    env = os.environ if env is None else env
    spared = os.path.realpath(agent) if agent is not None else None
    trees = [f for rel in NOTE_TREES for f in _forms(vault / rel, env)]
    files = [f for rel in NOTE_FILES for f in _forms(vault / rel, env)]
    gitdirs = [f for g in [vault / ".git", *sbx._git_dirs(vault)] for f in _forms(g, env)]
    ancestors: list[str] = []
    for tree in trees:
        parent = os.path.dirname(tree.rstrip("/"))
        while parent and parent != "/":
            if parent not in ancestors:
                ancestors.append(parent)
            parent = os.path.dirname(parent)
    for path in [*trees, *files, *gitdirs, *ancestors]:
        sbx._check_path(path)
    reads = [_filter("subpath", t) for t in dict.fromkeys(trees + gitdirs)] + [
        _filter("literal", f) for f in dict.fromkeys(files)
    ]
    unlinks = (
        [_filter("subpath", t) for t in dict.fromkeys(trees)]
        + [_filter("literal", f) for f in dict.fromkeys(files)]
        + [_filter("literal", a) for a in ancestors]
    )
    parts = [
        ";; PROTOTYPE note-read denial (scout.sandbox.note_reads; spec 2026-12-17). Generated: don't edit.",
        _rule("deny", "file-read-data", reads, spared),
        _rule("deny", "file-write-unlink", unlinks, spared),
    ]
    if spared is not None:
        parts.append(
            f"(deny process-exec (require-all {_filter('literal', spared)}"
            f" (require-not {_filter('process-path', LAUNCHER)})"
            f" (require-not {_filter('process-path', spared)})))"
        )
    return "\n".join(p for p in parts if p) + "\n"


def with_rules(base: str, vault: Path, env: Mapping[str, str] | None = None, *, agent: Path | None = None) -> str:
    """``base`` (the run's profile) with :func:`rules` appended last, where they win."""
    return base.rstrip("\n") + "\n" + rules(vault, env, agent=agent)
