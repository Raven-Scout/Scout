"""Ready-made custom connectors: definitions Scout ships for a known MCP server (#321).

One YAML file per product in ``scout/defaults/ready-made/``. A server listed there
needs no drafting by Claude: ``connector_draft.draft`` checks which of the shipped
tools the person's account really has and returns those definitions.
"""

from __future__ import annotations

from collections.abc import Collection
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import yaml

from scout import custom_connectors as cc
from scout.scripts.connector_detect import _normalize, server_slug

READY_MADE_DIR = Path(__file__).parent.parent / "defaults" / "ready-made"


@dataclass(frozen=True)
class ReadyConnector:
    definition: dict[str, Any]  # what `connectors custom add` takes, `key` and `server` included
    scans: str
    looks_up: str

    @property
    def key(self) -> str:
        return str(self.definition["key"])

    @property
    def display_name(self) -> str:
        return str(self.definition["display_name"])

    @property
    def probe(self) -> str:
        return str(self.definition["probe"])


@dataclass(frozen=True)
class ReadyMade:
    name: str
    connectors: tuple[ReadyConnector, ...]
    restrict_tools: bool = False  # sessions get only the listed tools, whoever wrote the definition


def for_server(server_name: str, *, directory: Path = READY_MADE_DIR) -> ReadyMade | None:
    """The shipped definitions for the server ``claude mcp list`` calls ``server_name``, or None."""
    want = _normalize(server_name)
    for path in sorted(directory.glob("*.yaml")):
        raw = yaml.safe_load(path.read_text(encoding="utf-8"))
        if want in {_normalize(s) for s in raw["servers"]}:
            slug = server_slug(server_name)
            restrict = raw.get("restrict_tools") is True
            built = tuple(_build(c, slug, restrict) for c in raw["connectors"])
            return ReadyMade(raw["name"], built, restrict)
    return None


def _build(raw: dict[str, Any], slug: str, restrict: bool) -> ReadyConnector:
    def full(tool: str) -> str:
        return f"mcp__{slug}__{tool}"

    body = {k: v for k, v in raw.items() if k not in ("scans", "looks_up")}
    body["probe"] = full(body["probe"])
    for activity in cc.ACTIVITIES:
        if activity in body:
            body[activity] = {**body[activity], "tools": [full(t) for t in body[activity]["tools"]]}
    body["server"] = slug
    if restrict:
        body["restrict_tools"] = True
    return ReadyConnector(body, raw["scans"], raw["looks_up"])


def tools_of(body: Any) -> set[str]:
    """Every MCP tool one definition's activities name. Tolerates any shape."""
    if not isinstance(body, dict):
        return set()
    out: set[str] = set()
    for activity in cc.ACTIVITIES:
        block = body.get(activity)
        if isinstance(block, dict) and isinstance(block.get("tools"), list):
            out |= {t for t in block["tools"] if isinstance(t, str)}
    return out


def unread(ready: ReadyMade, read_tools: Collection[str]) -> list[ReadyConnector]:
    """The connectors whose main tool no custom connector reads yet.

    By tool, not by key: a definition Claude drafted before Scout shipped these
    reads the same mail under a key of its own.
    """
    have = {_normalize(t) for t in read_tools}
    return [c for c in ready.connectors if _normalize(c.probe) not in have]


def without_tools(body: dict[str, Any], missing: Collection[str]) -> dict[str, Any]:
    """``body`` less the ``missing`` tools, and less any activity that leaves with none."""
    out = dict(body)
    for activity in cc.ACTIVITIES:
        if activity in out:
            tools = [t for t in out[activity]["tools"] if t not in missing]
            if tools:
                out[activity] = {**out[activity], "tools": tools}
            else:
                del out[activity]
    return out


def free_key(key: str, taken: Collection[str]) -> str:
    """``key``, or ``key_2``, ``key_3`` … when another connector already has it."""
    candidate, n = key, 2
    while candidate in taken:
        candidate, n = f"{key}_{n}", n + 1
    return candidate
