"""`scoutctl connectors tools --json` and `connectors enable … --json` are a contract with the app's Settings.

``tests/fixtures/contract/connector-tools.json`` is the only copy; the app's tests read it from their bundle (#944).
Set ``SCOUT_REGEN_CONTRACT=1`` to rewrite it from the vault below, never by hand, and update what
``apps/macos/ScoutTests/Engine/ConnectorToolsTests.swift`` expects in the same commit.

- ``tools``: ``connectors tools --json``.
- ``applied`` and ``invalid``: ``connectors enable`` that worked, and one with an unknown name.
"""

from __future__ import annotations

import json
import os
from pathlib import Path

from scout import __version__
from scout.scripts.bootstrap import BootstrapConfig, install
from scout.scripts.connector_detect import Detection, DetectStatus
from scout.scripts.shipped_connector_ops import change, tools

# Read at import: tests/conftest.py scrubs SCOUT_* from the environment before each test runs.
REGEN = os.environ.get("SCOUT_REGEN_CONTRACT") == "1"
CANONICAL = Path(__file__).resolve().parents[1] / "fixtures" / "contract" / "connector-tools.json"
PLUGIN = Path(__file__).parents[3]


def _build(vault: Path) -> dict:
    install(
        BootstrapConfig(
            vault=vault,
            plugin_root=PLUGIN,
            instance_name="Scout",
            instance_name_lower="scout",
            user_name="Alex",
            user_email="alex@example.com",
            timezone="America/New_York",
            platform="macos",
            plugin_version=__version__,
            enabled_connectors={"calendar", "slack"},
            connector_inputs={"user_slack_id": "U0123456789"},
        )
    )
    states = {
        "calendar": DetectStatus.CONNECTED,
        "slack": DetectStatus.NEEDS_AUTH,
        "email": DetectStatus.CONNECTED,
        "linear": DetectStatus.NOT_CONNECTED,
        "github": DetectStatus.UNAVAILABLE,
    }
    where = {"plugin_root": PLUGIN, "plugin_version": __version__}
    listed = tools(vault, detections={k: Detection(k, s, [], "") for k, s in states.items()}, **where)
    applied = change(vault, on={"email"}, env={}, **where).to_json()
    invalid = change(vault, on={"nope"}, env={}, **where).to_json()
    return {"tools": listed, "applied": applied, "invalid": invalid}


def test_connector_tools_contract(tmp_path: Path) -> None:
    text = json.dumps(_build(tmp_path / "Scout"), indent=2) + "\n"
    if REGEN:
        CANONICAL.write_text(text, encoding="utf-8")
    assert CANONICAL.read_text(encoding="utf-8") == text
