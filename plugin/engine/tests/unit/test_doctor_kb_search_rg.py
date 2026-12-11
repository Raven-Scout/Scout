"""The doctor notes when scheduled runs have no ``rg`` binary, so ``kb search`` scans in Python (#926)."""

from __future__ import annotations

import plistlib
import stat
from pathlib import Path

from scout.scripts import bootstrap_doctor as doc


def _plist(home: Path, path: str | None) -> None:
    agents = home / "Library" / "LaunchAgents"
    agents.mkdir(parents=True, exist_ok=True)
    env = {"SCOUT_DATA_DIR": str(home / "vault")} | ({"PATH": path} if path is not None else {})
    with (agents / "com.scout.schedule-tick.plist").open("wb") as f:
        plistlib.dump({"ProgramArguments": ["/bin/true"], "EnvironmentVariables": env}, f)


def _fake_rg(folder: Path) -> Path:
    folder.mkdir(parents=True, exist_ok=True)
    rg = folder / "rg"
    rg.write_text("#!/bin/sh\nexit 0\n", encoding="utf-8")
    rg.chmod(rg.stat().st_mode | stat.S_IXUSR)
    return folder


def test_a_note_when_the_scheduled_path_has_no_rg(tmp_path: Path) -> None:
    _plist(tmp_path, str(tmp_path / "empty-bin"))
    (note,) = doc._check_kb_search_rg(home=tmp_path)
    assert note.startswith("kb search: no rg (ripgrep) binary on the PATH scheduled runs get")
    assert "brew install ripgrep" in note


def test_no_note_when_the_scheduled_path_has_rg(tmp_path: Path) -> None:
    _plist(tmp_path, f"{tmp_path / 'empty-bin'}:{_fake_rg(tmp_path / 'bin')}")
    assert doc._check_kb_search_rg(home=tmp_path) == []


def test_no_note_without_a_scheduled_path_to_judge(tmp_path: Path) -> None:
    """No plist, a plist without PATH, or one that won't parse: the shell's PATH says nothing about the runs'."""
    assert doc._check_kb_search_rg(home=tmp_path) == []
    _plist(tmp_path, None)
    assert doc._check_kb_search_rg(home=tmp_path) == []
    (tmp_path / "Library/LaunchAgents/com.scout.schedule-tick.plist").write_text("<plist", encoding="utf-8")
    assert doc._check_kb_search_rg(home=tmp_path) == []
