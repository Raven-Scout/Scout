"""Argument parsing for ``scoutctl kb usage``: ``--since`` and ``--page``."""

from __future__ import annotations

import re
from datetime import UTC, date, datetime, timedelta
from pathlib import Path

_DAYS_RE = re.compile(r"(\d+)d")
_SINCE_HELP = "--since takes <N>d (N >= 1) or an ISO date such as 2026-11-01"


def parse_since(text: str, now: datetime) -> datetime:
    """``<N>d`` days before ``now``, or an ISO date read as UTC midnight. ``UsageError`` otherwise."""
    from scout.kb.read import UsageError

    days = _DAYS_RE.fullmatch(text)
    if days is not None:
        n = int(days.group(1))
        if n < 1:
            raise UsageError(f"{_SINCE_HELP}, not {text!r}")
        try:
            return now - timedelta(days=n)
        except OverflowError:
            raise UsageError(f"--since {text!r} reaches back too far") from None
    try:
        return datetime.combine(date.fromisoformat(text), datetime.min.time(), tzinfo=UTC)
    except ValueError:
        raise UsageError(f"{_SINCE_HELP}, not {text!r}") from None


def vault_page(vault: Path, page: str) -> str:
    """``page`` (relative, ``./``-prefixed or absolute) as a vault-relative path. ``UsageError`` outside the vault."""
    from scout.kb.privacy import normalize_rel
    from scout.kb.read import UsageError

    try:
        return normalize_rel(vault, page)
    except ValueError:
        raise UsageError(f"--page must name a page inside the vault, not {page!r}") from None
