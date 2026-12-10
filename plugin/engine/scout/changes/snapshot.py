"""``scoutctl changes snapshot --json``: the three documents the app's Changes tab reads, built in one process (#938).

``changes`` and ``engagement`` are what ``changes --json`` and ``engagement --json`` give, and the ``digest`` is built
from those two rather than read again. What each commit alone says is kept between calls in the owner store
(scout.changes.commit_cache), so a call works out only the commits that are new since the last one, and the vault's
inline comments are listed once for both reports. The cache never changes a byte of the document: ``cached=False``
builds it the long way, and the tests hold the two equal."""

from __future__ import annotations

from collections.abc import Mapping
from datetime import datetime, timedelta
from pathlib import Path
from typing import Any

from scout.changes.models import SCHEMA_VERSION


def snapshot_document(
    vault: Path,
    env: Mapping[str, str],
    *,
    now: datetime,
    since: datetime,
    limit: int,
    owner_vault: Path,
    cached: bool = True,
) -> dict[str, Any]:
    """The snapshot for ``vault``. ``owner_vault`` is the installed vault (owner rows and engagement are keyed to
    it). ``cached=False`` reads and writes no commit cache and lists inline comments once per report."""
    from scout.changes.commit_cache import CommitCache
    from scout.changes.digest import build_digest
    from scout.changes.inline import InlineSource
    from scout.changes.report import changes_report, engagement_report
    from scout.changes.settings import read_settings
    from scout.changes.verdicts import BASELINE_DAYS
    from scout.config import resolve_timezone

    tz = resolve_timezone(vault)
    cache = CommitCache.open(vault, env) if cached else None
    inline = None
    if cached:
        # The oldest inline comment changes_report can ask for: a baseline before the oldest change it evaluates.
        floor = since - timedelta(days=read_settings(env).review_days + 2 + BASELINE_DAYS + 1)
        inline = InlineSource(vault, now=now, floor=floor, cache=cache)
    changes = changes_report(
        vault, now=now, since=since, env=env, tz=tz, limit=limit, owner_vault=owner_vault, cache=cache, inline=inline
    )
    # Engagement is keyed to the installed vault, as `engagement --json` reads it (this one when there is none).
    home = owner_vault if owner_vault.is_dir() else vault
    same = home.resolve() == vault.resolve()
    engagement = engagement_report(
        home,
        env,
        now=now,
        since=since,
        tz=resolve_timezone(home),
        cache=cache if same else None,
        inline=inline if same else None,
    )
    digest = build_digest(vault, env, now=now, tz=tz, owner_vault=owner_vault, changes=changes, engagement=engagement)
    if cache is not None:
        cache.save()
    return {"schema_version": SCHEMA_VERSION, "changes": changes, "engagement": engagement, "digest": digest}


__all__ = ["snapshot_document"]
