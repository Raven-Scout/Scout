"""``scoutctl changes snapshot --json`` with the commit cache is byte for byte the snapshot without it (#938): cold,
warm, and after new commits, ledger rows and engagement land on a vault the cache already holds."""

from __future__ import annotations

import json
import os
import subprocess
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest
from typer.testing import CliRunner

from scout.changes.commit_cache import CommitCache
from scout.changes.models import Signal
from scout.changes.scan import scan_new
from scout.changes.snapshot import snapshot_reports
from scout.changes.store import append_signal, owner_dir, vault_key
from scout.cli import app
from scout.kb import hook_paths
from tests.perf import changes_vault

pytestmark = pytest.mark.slow

NOW = datetime(2026, 11, 30, 21, 0, tzinfo=UTC)
DAYS = 46  # day 44 holds a rollback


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


def _snap(vault: Path, now: datetime, *, cached: bool, owner: Path | None = None) -> str:
    doc = snapshot_document(
        vault,
        os.environ,
        now=now,
        since=now - timedelta(days=365),
        limit=5000,
        owner_vault=owner or vault,
        cached=cached,
    )
    return json.dumps(doc)


def _commit(vault: Path, when: datetime, message: str, files: dict[str, str]) -> str:
    for name, text in files.items():
        path = vault / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text)
    env = {k: v for k, v in os.environ.items() if not k.startswith("GIT_")}
    stamp = when.isoformat()
    env.update(GIT_AUTHOR_DATE=stamp, GIT_COMMITTER_DATE=stamp, GIT_CONFIG_NOSYSTEM="1", GIT_CONFIG_GLOBAL=os.devnull)

    def git(*args: str) -> str:
        out = subprocess.run(
            ["git", "-C", str(vault), "-c", "user.name=Alex", "-c", "user.email=alex@example.com", *args],
            check=True,
            capture_output=True,
            env=env,
        )
        return out.stdout.decode().strip()

    git("add", "-A")
    git("commit", "-q", "-m", message)
    return git("rev-parse", "HEAD")


def _ledger(rows: list[dict]) -> None:
    with (owner_dir({}) / "run-commits.jsonl").open("a") as f:
        f.writelines(json.dumps(r) + "\n" for r in rows)


@pytest.fixture(scope="module")
def built(tmp_path_factory: pytest.TempPathFactory) -> Path:
    """A built fixture vault and the home its ledger lives in, copied per test (building it takes seconds)."""
    root = tmp_path_factory.mktemp("changes-vault")
    home = root / "home"
    home.mkdir()
    # Module scope runs before the per-test home redirect (tests/conftest.py): point the owner store here first.
    mp = pytest.MonkeyPatch()
    mp.setenv("HOME", str(home))
    mp.setenv(hook_paths.ACCOUNT_HOME_OVERRIDE, str(home))
    mp.setattr(hook_paths, "account_home", lambda: home)
    try:
        changes_vault.build(root / "build", days=DAYS, now=NOW)
    finally:
        mp.undo()
    return root


@pytest.fixture
def vault(built: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    import shutil

    shutil.copytree(built, tmp_path / "v", symlinks=True)
    home = tmp_path / "v" / "home"
    monkeypatch.setenv("HOME", str(home))
    v = tmp_path / "v" / "build" / "Scout"
    # The ledger keys rows by the vault's resolved path: re-key them to the copy.
    old = vault_key(built / "build" / "Scout")
    assert (owner_dir({}) / "run-commits.jsonl").is_file()
    for path in owner_dir({}).rglob("*.jsonl"):
        path.write_text(path.read_text().replace(old, vault_key(v)))
    monkeypatch.setenv("SCOUT_DATA_DIR", str(v))
    return v


def test_cached_snapshots_are_the_uncached_snapshot_byte_for_byte(vault):
    want = _snap(vault, NOW, cached=False)
    doc = json.loads(want)
    assert doc["changes"]["changes"], "the fixture has changes to report"
    cold = _snap(vault, NOW, cached=True)
    assert CommitCache.open(vault, os.environ).path.is_file()
    warm = _snap(vault, NOW, cached=True)
    assert cold == want
    assert warm == want


def test_a_cache_from_an_earlier_read_stays_exact_as_the_vault_moves_on(vault):
    _snap(vault, NOW, cached=True)  # the cache now holds every commit so far
    later = NOW + timedelta(days=1)
    day = NOW + timedelta(hours=2)
    brain = (vault / "SKILL.md").read_text().replace("Rule 0.1:", "Rule 0.1 (privacy, the sandbox):", 1)
    _commit(vault, day, "dreaming [2026-12-01]: tune the brain\n\nScout-Change-Why: pattern-3\n", {"SKILL.md": brain})
    note = vault / "knowledge-base" / "projects" / "p1.md"
    _commit(
        vault,
        day + timedelta(hours=1),
        "notes: a comment",
        {str(note.relative_to(vault)): note.read_text() + "//==<< Alex: new\n"},
    )
    run_made = _commit(
        vault,
        day + timedelta(hours=2),
        "notes: looks like the owner",
        {"knowledge-base/projects/p2.md": "//==<< Alex: forged\n"},
    )
    # The ledger names the last one a run's, and moves an old interactive commit to a run's lane too.
    old = subprocess.run(
        ["git", "-C", str(vault), "log", "--format=%H", "--grep=^notes: day 3$", "-n1"],
        check=True,
        capture_output=True,
        text=True,
    ).stdout.strip()
    assert old
    key = vault_key(vault)
    _ledger(
        [
            {
                "schema": 1,
                "sha": sha,
                "mode": "consolidation",
                "by": "run",
                "vault_key": key,
                "why": "no-broker",
                "ts": day.isoformat(),
            }
            for sha in (run_made, old)
        ]
    )
    append_signal(Signal(ts=day, kind="session-reliance", surface="kb", session="f" * 16), vault=vault, env={})
    scan_new(vault, now=later)
    want = _snap(vault, later, cached=False)
    assert _snap(vault, later, cached=True) == want
    assert _snap(vault, later, cached=True) == want


def test_engagement_of_another_installed_vault_is_exact_too(vault, tmp_path):
    other = tmp_path / "installed"
    other.mkdir()
    want = _snap(vault, NOW, cached=False, owner=other)
    assert _snap(vault, NOW, cached=True, owner=other) == want


def test_the_cli_writes_the_cache_and_prints_the_document(vault):
    r = CliRunner().invoke(app, ["changes", "snapshot", "--json", "--since", "365d"])
    assert r.exit_code == 0, r.output
    doc = json.loads(r.stdout)
    assert set(doc) == {"schema_version", "changes", "engagement", "digest"}
    assert CommitCache.open(vault, os.environ).path.is_file()
    for args in (["changes", "--json"], ["engagement", "--json"]):
        r = CliRunner().invoke(app, args)
        assert r.exit_code == 0, r.output


def test_a_history_rewrite_or_a_settings_change_stays_exact(vault):
    from scout.changes.scan import derive
    from scout.changes.settings import Settings, write_settings

    def git(*args: str) -> str:
        return subprocess.run(
            ["git", "-C", str(vault), *args], check=True, capture_output=True, text=True
        ).stdout.strip()

    _snap(vault, NOW, cached=True)
    rollback = git("log", "--format=%H", "--grep=roll back the night", "-n1")
    assert rollback, "the fixture holds a rollback"
    cache = CommitCache.open(vault, os.environ)
    derive(vault, [rollback], cache=cache)
    kept = [key for key in cache._data.get("derive", {}) if key.startswith(rollback)]
    assert kept and all(key.endswith(f"@{git('rev-parse', 'HEAD')}") for key in kept)  # kept against HEAD only
    # The owner resets to before the night the rollback undid: its target is no longer on HEAD.
    target = git("log", "--format=%H", "--grep=tune the brain", "-n1", f"{rollback}^")
    git("reset", "-q", "--hard", f"{target}^")
    want = _snap(vault, NOW, cached=False)
    assert _snap(vault, NOW, cached=True) == want
    write_settings(Settings(review_days=7), os.environ)
    want = _snap(vault, NOW, cached=False)
    assert _snap(vault, NOW, cached=True) == want
