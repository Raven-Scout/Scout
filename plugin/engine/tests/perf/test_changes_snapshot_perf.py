"""Budget test for the reads the Mac app polls, on a fixture vault shaped like a mature install (#938).

``scoutctl changes snapshot --json`` re-derived a year of history from git on every read, about 1,000 git processes
on a busy vault, and the app asks for it every five minutes. With the commit cache (scout.changes.commit_cache) a
read works out only the commits that are new since the last one. CI asserts the work, not the clock:

- the cached snapshot is byte for byte the uncached one, cold and warm;
- a cold cached read starts fewer git processes than the uncached read, and a warm one a small fixed number (the
  repository's own state, the ledger's git windows, the rollbacks a governance verdict re-checks), not one per
  commit.

The wall-clock ceilings are generous and only catch a gross slowdown on a slow runner. ``runs --json`` and
``diagnostics --json`` (also polled or opened by the app) get a ceiling on the same vault.

Measured on an M-series Mac under load, on a 365-day copy of this fixture (2,248 commits): before #938 81-86 s and
1,013-1,109 git processes per read; after, 8.6 s cold (224) and 2.0-3.5 s warm (46). The uncached path alone, with
one batched ``git diff-tree`` for the governance check, went to 15.4 s (308)."""

from __future__ import annotations

import json
import os
import subprocess
import time
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

import pytest
from typer.testing import CliRunner

from scout.changes import scan
from scout.changes.snapshot import snapshot_reports
from scout.cli import app
from tests.perf import changes_vault

pytestmark = pytest.mark.perf

NOW = datetime(2026, 11, 30, 21, 0, tzinfo=UTC)
DAYS = 120
UNCACHED_CEILING_S = 240.0
COLD_CEILING_S = 120.0
WARM_CEILING_S = 45.0
# Warm: one call each for the repository's state and listings, two per ledger window (12 in the fixture), and a few
# per rollback in the window. Never one per commit (the fixture has ~850).
WARM_GIT_CALLS = 60
OTHER_CEILING_S = 60.0


def snapshot_document(vault: Path, env, *, now: datetime, since: datetime, limit: int, owner_vault: Path, cached: bool):
    """The whole ``changes snapshot --json`` document, built as the CLI builds it."""
    from scout.changes.digest import build_digest
    from scout.changes.models import SCHEMA_VERSION
    from scout.config import resolve_timezone

    changes, engagement = snapshot_reports(
        vault, env, now=now, since=since, limit=limit, owner_vault=owner_vault, cached=cached
    )
    digest = build_digest(
        vault, env, now=now, tz=resolve_timezone(vault), owner_vault=owner_vault, changes=changes, engagement=engagement
    )
    return {"schema_version": SCHEMA_VERSION, "changes": changes, "engagement": engagement, "digest": digest}


@pytest.fixture
def vault(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    v, _ = changes_vault.build(tmp_path, days=DAYS, now=NOW)
    monkeypatch.setenv("SCOUT_DATA_DIR", str(v))
    return v


def test_changes_snapshot_budget(vault: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    calls = 0
    real_run = subprocess.run

    def counting_run(args: Any, *a: Any, **k: Any) -> Any:
        nonlocal calls
        if isinstance(args, list) and args[:1] == ["git"]:
            calls += 1
        return real_run(args, *a, **k)

    monkeypatch.setattr(scan.subprocess, "run", counting_run)

    def read(*, cached: bool) -> tuple[str, float, int]:
        nonlocal calls
        calls = 0
        start = time.perf_counter()
        doc = snapshot_document(
            vault, os.environ, now=NOW, since=NOW - timedelta(days=365), limit=5000, owner_vault=vault, cached=cached
        )
        return json.dumps(doc), time.perf_counter() - start, calls

    want, uncached_s, uncached_calls = read(cached=False)
    cold, cold_s, cold_calls = read(cached=True)
    warm, warm_s, warm_calls = read(cached=True)
    print(
        f"\nchanges snapshot, {DAYS} days: uncached {uncached_s:.2f}s/{uncached_calls} git, "
        f"cold {cold_s:.2f}s/{cold_calls} git, warm {warm_s:.2f}s/{warm_calls} git"
    )
    assert json.loads(want)["changes"]["changes"]
    assert cold == want
    assert warm == want
    assert cold_calls < uncached_calls
    assert warm_calls <= WARM_GIT_CALLS
    assert uncached_s < UNCACHED_CEILING_S
    assert cold_s < COLD_CEILING_S
    assert warm_s < WARM_CEILING_S


@pytest.mark.parametrize("args", [["runs", "--json"], ["diagnostics", "--json", "--no-jobs"]])
def test_other_polled_reads_budget(vault: Path, args: list[str]) -> None:
    start = time.perf_counter()
    result = CliRunner().invoke(app, args)
    took = time.perf_counter() - start
    assert result.exit_code == 0, result.output
    json.loads(result.stdout)
    print(f"\n{' '.join(args)}, {DAYS}-day vault: {took:.2f}s")
    assert took < OTHER_CEILING_S
