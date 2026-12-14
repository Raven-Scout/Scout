"""Match KB reads in a session transcript: the shared path and command matcher."""

from __future__ import annotations

import re
import shlex
from collections.abc import Sequence
from pathlib import Path

KB_CALL_RE = re.compile(r"\bkb\s+(read|search|entity|query|related)\b")
KB_READ_RE = re.compile(r"\bkb\s+(read|entity|related)\b")


def expand(raw: str) -> Path:
    """``raw`` as a path, a leading ``~`` or ``~user`` replaced by that home.

    A ``~name`` that is no user's home stays as typed: ``Path.expanduser`` raises RuntimeError for
    it, and a transcript is full of them (``head -n ~5``, an Office lock file ``~$report.docx``).
    So does one with a NUL in the name, for which the lookup raises ValueError.
    """
    p = Path(raw)
    try:
        return p.expanduser()
    except (RuntimeError, ValueError):
        return p


def vault_rel(raw: object, cwd: Path, roots: Sequence[Path]) -> str | None:
    """``raw`` as a path relative to the first of ``roots`` that contains it, else None."""
    from scout.kb.privacy import normalize_rel

    if not isinstance(raw, str) or not raw:
        return None
    p = expand(raw)
    target = p if p.is_absolute() else cwd / p
    for root in roots:
        try:
            return normalize_rel(root, target)
        except (ValueError, RuntimeError):
            # ValueError: outside this root, or no path at all (a NUL). RuntimeError: resolving
            # it runs into a symlink loop (Python 3.12 and older raise). Either way no page here.
            continue
    return None


def _tokens(command: str) -> list[str]:
    try:
        return shlex.split(command)
    except ValueError:
        return [t.strip("'\"") for t in command.split()]


def _repo_base(tokens: Sequence[str], cwd: Path) -> Path:
    """The directory ``--repo`` names (the last one), else ``cwd``; relative ones resolve from ``cwd``."""
    base = cwd
    for i, tok in enumerate(tokens):
        if tok == "--repo" and i + 1 < len(tokens):
            value = tokens[i + 1]
        elif tok.startswith("--repo="):
            value = tok[len("--repo=") :]
        else:
            continue
        p = expand(value)
        base = p if p.is_absolute() else cwd / p
    return base


def command_kb_paths(command: str, cwd: Path, roots: Sequence[Path]) -> list[str]:
    """The vault-relative KB note paths a ``kb read|entity|related`` command names, in order, once each."""
    from scout.kb.raw_read import is_kb_note_path

    if not KB_READ_RE.search(command):
        return []
    tokens = _tokens(command)
    base = _repo_base(tokens, cwd)
    found: list[str] = []
    for tok in tokens:
        rel = vault_rel(tok, base, roots)
        if rel is not None and is_kb_note_path(rel) and rel not in found:
            found.append(rel)
    return found
