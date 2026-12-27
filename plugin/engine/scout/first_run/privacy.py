"""The one test of whether ``scoutctl try`` may read a file: every source asks it before using what a file says.

A file is private when it sits in a folder named Private (as the path is spelled, or once its links are followed), or
when its frontmatter says ``private: true``.
"""

from __future__ import annotations

import re
from pathlib import Path

from scout.first_run.model import MineContext
from scout.first_run.redact import RAW_MAX

_PRIVATE = re.compile(r"""^["']?private["']?\s*:\s*["']?(?:true|yes|on)\b""", re.IGNORECASE)
_FRONTMATTER_LINES = 200


def in_private(path: Path, ctx: MineContext) -> bool:
    """True for a path in (or itself) a folder named Private, as it is spelled or once its links are followed."""
    return _named_private(path, ctx) or _named_private(real(path), ctx)


def real(path: Path) -> Path:
    """``path`` with its links followed, or as it is when they can't be (a loop)."""
    try:
        return path.resolve()
    except (OSError, RuntimeError):
        return path


def _named_private(path: Path, ctx: MineContext) -> bool:
    for home in (ctx.home, ctx.home.resolve()):
        if path.is_relative_to(home):
            return any(part.lower() == "private" for part in path.relative_to(home).parts)
    return any(part.lower() == "private" for part in path.parts[2:])  # macOS keeps /tmp and /var under /private


def marked_private(text: str) -> bool:
    """Whether the text's frontmatter says ``private: true``."""
    lines = text.lstrip("\ufeff").splitlines()[:_FRONTMATTER_LINES]
    if not lines or lines[0].rstrip() != "---":
        return False
    for line in lines[1:]:
        if line.rstrip() in ("---", "..."):
            return False
        if _PRIVATE.match(line[:RAW_MAX]):
            return True
    return False


def is_private(path: Path, ctx: MineContext, text: str | None = None) -> bool:
    """Whether ``path`` (holding ``text``, when it has been read) must not be used."""
    return in_private(path, ctx) or (text is not None and marked_private(text))
