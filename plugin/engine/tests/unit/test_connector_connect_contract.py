"""`connectors uncovered` and `custom connect --dry-run` are a contract with the app's "Your other tools" (#321).

``tests/fixtures/contract/connector-connect.json`` is the only copy; the app's tests read it from their bundle
(#944). Set ``SCOUT_REGEN_CONTRACT=1`` to rewrite it from the throwaway vault below, never by hand, and update what
``apps/macos/ScoutTests/Engine/ToolConnectTests.swift`` expects in the same commit.

The file holds one document per state: ``uncovered``, the dry runs ``ready_made`` (an account without Teams),
``drafted`` (Claude wrote it, and it needs a value), ``needs_auth`` and ``unchanged``, and ``added``, what
``custom add`` says for the drafted definition the owner agreed to.
"""

from __future__ import annotations

import json
import os
from pathlib import Path

from scout.scripts import custom_connector_ops as ops

from .test_connector_ready_made import (
    CRM,
    MAIN_TOOLS,
    MCP_LIST,
    OTHER,
    PLUGIN,
    Account,
    _connect,
    _the_owner,  # noqa: F401 — an autouse fixture
    cu,
    vault,  # noqa: F401 — a fixture
)

# Read at import: tests/conftest.py scrubs SCOUT_* from the environment before each test runs.
REGEN = os.environ.get("SCOUT_REGEN_CONTRACT") == "1"
CANONICAL = Path(__file__).resolve().parents[1] / "fixtures" / "contract" / "connector-connect.json"
LISTING = MCP_LIST + (
    f"{OTHER}: https://mcp.example.com/suite - ✔ Connected\n"
    "claude.ai Example Notes: https://mcp.example.com/notes - ! Needs authentication\n"
)
SUMMARY = [{"key": "crm", "scans": "accounts changed since the last run", "looks_up": "a customer you mention"}]


def _documents(vault: Path) -> dict:  # noqa: F811
    crm = {**CRM, "needs_user_input": ["workspace_id"], "notes": "Use workspace {{INPUT_WORKSPACE_ID}}."}
    drafting = Account(draft={"definitions": [crm], "summary": SUMMARY})
    drafted = _connect(vault, drafting, server=OTHER, dry_run=True)
    doc = {
        "uncovered": cu.find_uncovered(LISTING, registry={}, custom_servers=[], custom_tools=set()),
        "ready_made": _connect(vault, Account(absent=["chat_message_search"]), dry_run=True),
        "drafted": drafted,
        "needs_auth": _connect(vault, Account(failing=MAIN_TOOLS), dry_run=True),
    }
    # The app sends back exactly the definition it was given.
    doc["added"] = ops.add(
        vault, drafted["definitions"][0], plugin_root=PLUGIN, plugin_version="0.0.0", inputs={"workspace_id": "W1"}
    ).to_json()
    doc["unchanged"] = _connect(vault, drafting, server=OTHER, dry_run=True)
    return doc


def test_connector_connect_matches_the_shared_fixture(vault):  # noqa: F811
    text = json.dumps(_documents(vault), indent=2, sort_keys=True, ensure_ascii=False) + "\n"
    assert str(vault) not in text
    if REGEN:
        CANONICAL.write_text(text, encoding="utf-8")
    assert CANONICAL.read_text(encoding="utf-8") == text, "regenerate it with SCOUT_REGEN_CONTRACT=1 (never by hand)"


def test_the_fixture_covers_what_the_app_shows(vault):  # noqa: F811
    doc = _documents(vault)
    assert [s["status"] for s in doc["uncovered"]["servers"]] == ["needs_auth", "connected", "connected"]
    assert {k: doc[k]["status"] for k in ("ready_made", "drafted", "needs_auth", "added", "unchanged")} == {
        "ready_made": "dry-run",
        "drafted": "dry-run",
        "needs_auth": "needs_auth",
        "added": "applied",
        "unchanged": "unchanged",
    }
    assert [s["reason"] for s in doc["ready_made"]["skipped"]] == ["not_offered"]
    assert doc["drafted"]["definitions"][0]["needs_user_input"] == ["workspace_id"]
