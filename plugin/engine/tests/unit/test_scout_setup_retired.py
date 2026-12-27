"""/scout-setup is retired to a stub, and nothing else in plugin/ sends anyone to it."""

from __future__ import annotations

import subprocess
from pathlib import Path

from scout.paths import SETUP_HINT

PLUGIN = Path(__file__).resolve().parents[3]
STUB = PLUGIN / "commands" / "scout-setup.md"


def test_the_stub_runs_no_install() -> None:
    text = STUB.read_text(encoding="utf-8")
    assert text.startswith("---\nname: scout-setup\ndescription: Retired")
    for forbidden in ("bootstrap install", "bootstrap auto", "install-venv.sh"):
        assert forbidden not in text, forbidden
    for route in ("Scout.app", "scoutctl setup", "/scout-update", "install.sh", "raven-scout.github.io/Scout"):
        assert route in text, route


def test_nothing_else_in_plugin_sends_people_to_scout_setup() -> None:
    excluded = ("CHANGELOG.md", "changelog.d", "commands/scout-setup.md", "engine/tests")
    out = subprocess.run(
        ["git", "grep", "-nE", "/scout-setup([^.a-z-]|$)", "--", ".", *(f":!{path}" for path in excluded)],
        cwd=PLUGIN,
        capture_output=True,
        text=True,
        check=False,
    )
    assert out.returncode == 1, out.stdout + out.stderr  # 1 = searched, found nothing


def test_setup_hint_names_both_ways_to_set_up() -> None:
    assert SETUP_HINT == "open Scout.app or run `scoutctl setup`"
