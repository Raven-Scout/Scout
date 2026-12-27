"""Connected MCP servers that no connector reads — what setup offers as "Also connected" (spec §4.1).

No LLM: `claude mcp list`, minus servers the merged probe registry covers (shipped,
overlay and enabled custom-connector probes all land there), minus servers any
custom connector names (enabled or not), minus tooling servers.
"""

from __future__ import annotations

from collections.abc import Collection
from pathlib import Path
from typing import Any

from scout.scripts import connector_ready_made
from scout.scripts.connector_detect import _normalize, parse_mcp_list, server_slug, tool_server_slug
from scout.scripts.connector_probes import Probe, ProbeKind

SCHEMA_VERSION = 1

# Servers that are tooling for this machine or this app, not a source of the
# user's work. Matched against the words of the normalized display name.
TOOLING_WORDS = frozenset(
    {
        "browser",
        "chrome",
        "playwright",
        "puppeteer",
        "terminal",
        "shell",
        "session",
        "sessions",
        "sidebar",
        "window",
        "schedule",
        "scheduled",
        "scheduler",
        "cron",
        "visualize",
        "visualizer",
        "widget",
        "simulator",
        "preview",
        "registry",
        "computer",
    }
)


def is_tooling(name: str) -> bool:
    words = set(_normalize(name).split("_"))
    return bool(words & TOOLING_WORDS) or any(w.startswith("ccd") for w in words)


def covered_server_keys(registry: dict[str, Probe]) -> set[str]:
    """Normalized server keys any MCP probe in the registry reads."""
    keys: set[str] = set()
    for probe in registry.values():
        if probe.kind is not ProbeKind.MCP_TOOL:
            continue
        for tool in probe.tool_chain:
            slug = tool_server_slug(tool)
            if slug:
                keys.add(_normalize(slug))
    return keys


def custom_connector_servers(vault: Path) -> set[str]:
    """Every ``server`` a custom connector in the vault names, enabled or not.

    The merged registry only carries enabled custom connectors; a disabled one
    still covers its server (spec §4.1), so re-offering it would draft a duplicate.
    Read through #324's loader; every entry counts, including ones that fail
    validation, since they still name the server. Never raises.
    """
    from scout import custom_connectors as cc

    raw = cc.load(vault).raw
    return {body["server"] for body in raw.values() if isinstance(body, dict) and isinstance(body.get("server"), str)}


def custom_connector_tools(vault: Path) -> set[str]:
    """Every MCP tool a custom connector in the vault reads with, enabled or not. Never raises."""
    from scout import custom_connectors as cc

    return {t for body in cc.load(vault).raw.values() for t in connector_ready_made.tools_of(body)}


def _ready_made(name: str, custom_tools: Collection[str]) -> dict[str, Any] | None:
    """What Scout ships for this server and doesn't read yet; None when it ships nothing or reads it all."""
    ready = connector_ready_made.for_server(name)
    left = connector_ready_made.unread(ready, custom_tools) if ready else []
    if ready is None or not left:
        return None
    return {
        "name": ready.name,
        "connectors": [
            {"key": c.key, "display_name": c.display_name, "scans": c.scans, "looks_up": c.looks_up} for c in left
        ],
    }


def is_read(server_name: str, vault: Path) -> bool:
    """Whether custom connectors already read this server: all of it, where Scout ships definitions."""
    if connector_ready_made.for_server(server_name) is not None:
        return _ready_made(server_name, custom_connector_tools(vault)) is None
    return _normalize(server_name) in {_normalize(s) for s in custom_connector_servers(vault)}


def find_uncovered(
    mcp_list_output: str | None,
    *,
    registry: dict[str, Probe],
    custom_servers: Collection[str] = (),
    custom_tools: Collection[str] = (),
) -> dict[str, Any]:
    """``ready_made`` on a row says what Scout ships for that server and doesn't read yet (else null).

    Such a server stays listed until all of it is read: having added Outlook mail
    must not hide Teams.
    """
    if mcp_list_output is None:
        return {
            "schema_version": SCHEMA_VERSION,
            "servers": [],
            "error": "`claude mcp list` failed, timed out, or Claude Code is not installed",
        }
    covered = covered_server_keys(registry) | {_normalize(s) for s in custom_servers}
    servers: list[dict[str, Any]] = []
    for name, (status, line) in parse_mcp_list(mcp_list_output).items():
        ready_made = _ready_made(name, custom_tools)
        if (_normalize(name) in covered and ready_made is None) or is_tooling(name):
            continue
        servers.append(
            {
                "name": name,
                "slug": server_slug(name),
                "status": status.value,
                "evidence": line,
                "ready_made": ready_made,
            }
        )
    servers.sort(key=lambda s: s["name"].lower())
    return {"schema_version": SCHEMA_VERSION, "servers": servers, "error": None}
