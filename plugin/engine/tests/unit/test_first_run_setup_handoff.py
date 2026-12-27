"""`scoutctl setup` finishes a folder `scoutctl try` started, keeping try's files."""

from __future__ import annotations

import subprocess
from datetime import UTC, datetime, timedelta, timezone
from pathlib import Path

from scout.first_run import write as try_write
from scout.first_run.claude import Briefing, Entry
from scout.first_run.model import Item, SourceReport
from scout.scripts import bootstrap
from scout.scripts.bootstrap import BootstrapConfig, install
from scout.scripts.bootstrap_auto import AutoAction, detect

PLUGIN = Path(__file__).resolve().parents[3]
NOW = datetime(2026, 12, 18, 12, 0, tzinfo=UTC)
TZ = timezone(timedelta(hours=1), "CET")


def _cfg(vault: Path) -> BootstrapConfig:
    return BootstrapConfig(
        vault=vault,
        plugin_root=PLUGIN,
        instance_name="TestScout",
        instance_name_lower="testscout",
        user_name="Test User",
        user_email="test@example.com",
        timezone="America/New_York",
        platform="macos",
        plugin_version="0.4.0",
        enabled_connectors=set(),
        connector_inputs={},
        skip_jobs=True,
    )


def _try_write(vault: Path) -> None:
    item = Item(
        project="example-org/app",
        kind="todo",
        text="Fix the retry loop",
        ref="app/src/x.py:12",
        at=NOW - timedelta(days=1),
        path="/x/g1",
        id="g1",
    )
    briefing = Briefing(
        focus=[Entry("Fix the retry loop", "It fails on timeout.", ("g1",))],
        todo=[],
        watching=[],
        summaries={"example-org/app": "The app."},
        by="claude",
    )
    reports = [SourceReport("git", [], {"repos": 1, "items": 1})]
    try_write.write_vault(vault, briefing, [item], reports, now=NOW, tz=TZ, engine_version="9.9.9")


def _snapshot(vault: Path) -> dict[str, bytes]:
    out: dict[str, bytes] = {}
    for sub in ("action-items", "knowledge-base/work/projects"):
        for p in (vault / sub).rglob("*.md"):
            out[str(p.relative_to(vault))] = p.read_bytes()
    return out


def test_install_keeps_try_seeds_and_drops_marker(tmp_path: Path) -> None:
    vault = tmp_path / "Scout"
    _try_write(vault)
    before = _snapshot(vault)
    assert any(k.startswith("action-items/action-items-") for k in before)
    assert "knowledge-base/work/projects/projects.md" in before
    assert len(before) >= 3  # daily file, projects.md, at least one project page
    assert detect(vault).action is AutoAction.INSTALL

    install(_cfg(vault))

    assert not (vault / bootstrap.TRY_MARKER).exists()
    assert (vault / "scout-config.yaml").exists()
    after = _snapshot(vault)
    for rel, data in before.items():
        assert after[rel] == data, f"{rel} was overwritten by install"
    assert detect(vault).action is AutoAction.UPGRADE
    tracked = subprocess.run(["git", "ls-files"], cwd=vault, capture_output=True, text=True, check=True).stdout
    assert ".scout-try.json" not in tracked.split("\n")


def test_interrupted_install_of_a_try_folder_resumes_and_drops_the_marker(tmp_path: Path) -> None:
    vault = tmp_path / "Scout"
    _try_write(vault)
    (vault / ".scout-state").mkdir()
    (vault / ".scout-state" / "install-incomplete").write_text("")
    before = _snapshot(vault)
    assert detect(vault).action is AutoAction.INSTALL  # resuming an interrupted install
    install(_cfg(vault))
    assert not (vault / bootstrap.TRY_MARKER).exists()
    assert not (vault / ".scout-state" / "install-incomplete").exists()
    after = _snapshot(vault)
    assert all(after[rel] == data for rel, data in before.items())


def test_marker_constants_match() -> None:
    assert bootstrap.TRY_MARKER == try_write.MARKER == ".scout-try.json"
