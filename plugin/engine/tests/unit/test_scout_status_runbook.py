"""/scout-status finds the vault and Scout's scheduled jobs, whatever the instance is called.

The jobs are always `com.scout.schedule-tick` and `com.scout.heartbeat`; the runbook used to look for
the instance's name, so a renamed Scout showed no jobs. These tests run the runbook's own bash blocks
against a temporary HOME and stub commands.
"""

from __future__ import annotations

import re
import subprocess
from pathlib import Path

import pytest

from scout.scripts import install_cron

RUNBOOK = Path(__file__).resolve().parents[3] / "commands" / "scout-status.md"


def _text() -> str:
    return RUNBOOK.read_text(encoding="utf-8")


def _block(containing: str) -> str:
    blocks = [b for b in re.findall(r"```bash\n(.*?)```", _text(), re.S) if containing in b]
    assert len(blocks) == 1, f"{len(blocks)} bash blocks contain {containing!r}"
    return blocks[0]


def _stub(folder: Path, name: str, body: str) -> None:
    folder.mkdir(exist_ok=True)
    (folder / name).write_text(f"#!/bin/sh\n{body}\n", encoding="utf-8")
    (folder / name).chmod(0o755)


def _run(block: str, home: Path, **env: str) -> list[str]:
    proc = subprocess.run(
        ["bash", "-c", block],
        env={"HOME": str(home), "PATH": f"{home / 'stub-bin'}:/usr/bin:/bin", **env},
        cwd=home,
        capture_output=True,
        text=True,
        timeout=30,
        check=False,
    )
    return proc.stdout.splitlines()


def test_a_renamed_instance_shows_its_macos_jobs(tmp_path: Path) -> None:
    _stub(
        tmp_path / "stub-bin",
        "launchctl",
        r"printf 'PID\tStatus\tLabel\n-\t0\tcom.scout.schedule-tick\n412\t1\tcom.scout.heartbeat\n"
        r"-\t0\tcom.scout.whatsapp-bridge\n77\t0\tcom.example.jarvis\n'",
    )
    rows = _run(_block("launchctl list"), tmp_path, INSTANCE_NAME="Jarvis")
    assert [row.split("\t")[2] for row in rows] == ["com.scout.schedule-tick", "com.scout.heartbeat"]


@pytest.mark.parametrize("installed", [True, False])
def test_linux_jobs_come_from_the_managed_crontab_block(tmp_path: Path, installed: bool) -> None:
    # A line of the user's own outside the block is not one of Scout's jobs.
    table = "0 3 * * * /usr/local/bin/scoutctl schedule tick\n"
    if installed:
        table += install_cron._render_block(tmp_path, tmp_path / "Scout")
    (tmp_path / "table").write_text(table, encoding="utf-8")
    _stub(tmp_path / "stub-bin", "crontab", f"cat '{tmp_path / 'table'}'")
    assert _run(_block('print "heartbeat"'), tmp_path) == (["schedule-tick", "heartbeat"] if installed else [])


def test_a_vault_in_another_folder_is_found(tmp_path: Path) -> None:
    vault = tmp_path / "Documents" / "Jarvis"
    vault.mkdir(parents=True)
    (vault / "scout-config.yaml").write_text("instance: {name: Jarvis}\n", encoding="utf-8")
    (tmp_path / ".local").mkdir()
    _stub(tmp_path / ".local" / "bin", "scoutctl", f"echo '{vault}'")
    assert _run(_block("kb vault"), tmp_path) == [f"FOUND:{vault}/scout-config.yaml"]


def test_no_vault_anywhere_finds_nothing(tmp_path: Path) -> None:
    assert _run(_block("kb vault"), tmp_path) == []


def test_every_suggested_fix_exists() -> None:
    text = _text()
    assert "Reconfigure" not in text
    assert "INSTANCE_LOWER" not in text
    assert "install-cron --force" not in text  # install-cron has no --force; install-all does
    assert "scoutctl schedule install-all --force" in text


def test_config_keys_match_what_setup_writes() -> None:
    text = _text()
    assert "`instance.name`" in text
    assert "`connectors.enabled`" in text
    for never_written in ("schedule.briefing", "`instance_name`", "`scout_dir`"):
        assert never_written not in text, never_written
