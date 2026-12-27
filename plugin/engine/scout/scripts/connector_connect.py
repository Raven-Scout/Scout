"""One step from "connected to Claude" to "Scout reads it": `connectors custom connect` (#321).

Drafts (or takes the ready-made definitions) and adds the result, for a caller that
offers a tool as a single button. Claude may have written the definitions, so show
the owner a ``dry_run`` first. The draft's own gate still applies: only tools
that read, each checked as in ``connector_draft``.
"""

from __future__ import annotations

import os
from collections.abc import Collection, Mapping
from pathlib import Path
from typing import Any

from scout.sandbox import broker
from scout.scripts import connector_draft, connector_uncovered
from scout.scripts import custom_connector_ops as ops

SCHEMA_VERSION = 1

EXIT_CODES = {
    **{k: v for k, v in connector_draft.EXIT_CODES.items() if k not in ("drafted", "already_read")},
    "added": 0,
    "unchanged": 0,
    "dry-run": 0,
    "needs_input": 2,
    "saved": 3,
    "busy": 4,
}


def connect(
    vault: Path,
    server_name: str,
    *,
    plugin_root: Path,
    plugin_version: str,
    claude_bin: str,
    only: Collection[str] = (),
    dry_run: bool = False,
    wait: bool = True,
    timeout: float = 120.0,
    runner: connector_draft.ClaudeRunner | None = None,
    env: Mapping[str, str] | None = None,
) -> dict[str, Any]:
    """Statuses beyond the draft's own:

    - ``added``: every connector is live.
    - ``saved``: all are saved, at least one waits for a review or the next upgrade (see its ``message``).
    - ``unchanged``: Scout already reads this server.
    - ``needs_input``: a definition needs a value only the user knows. Nothing was
      added; ask for it and use ``connectors custom add --input``.
    - ``busy``: a session holds the lock. ``connectors`` lists what was added before it.
    """
    try:
        return _connect(
            vault,
            server_name,
            plugin_root=plugin_root,
            plugin_version=plugin_version,
            claude_bin=claude_bin,
            only=only,
            dry_run=dry_run,
            wait=wait,
            timeout=timeout,
            runner=runner,
            env=os.environ if env is None else env,
        )
    except Exception as e:  # noqa: BLE001 — one JSON object whatever happens, as in custom_connector_ops
        return _out("error", server_name, message=f"unexpected error: {type(e).__name__}: {e}")


def _out(status: str, server_name: str, draft: dict[str, Any] | None = None, **fields: Any) -> dict[str, Any]:
    draft = draft or {}
    return {
        "schema_version": SCHEMA_VERSION,
        "status": status,
        "server": server_name,
        "source": draft.get("source"),
        "connectors": fields.get("connectors", []),
        "skipped": draft.get("skipped", []),
        "definitions": draft.get("definitions", []),
        "summary": draft.get("summary", []),
        "issues": fields.get("issues", draft.get("issues", [])),
        "message": fields.get("message", draft.get("message", "")),
    }


def _connect(
    vault: Path,
    server_name: str,
    *,
    plugin_root: Path,
    plugin_version: str,
    claude_bin: str,
    only: Collection[str],
    dry_run: bool,
    wait: bool,
    timeout: float,
    runner: connector_draft.ClaudeRunner | None,
    env: Mapping[str, str],
) -> dict[str, Any]:
    if why := broker.scheduled_caller(broker.owner_env(env), vault):
        return _out("error", server_name, message=f"refused: {why}. Only the owner may add a tool this way.")
    if (missing := ops._no_vault(vault)) is not None:
        return _out("error", server_name, message=missing.message)
    # A server with ready-made definitions can be read in part; the draft sorts that out.
    if connector_uncovered.is_read(server_name, vault):
        return _out("unchanged", server_name, message="Scout already reads this tool.")

    draft = connector_draft.draft(
        server_name, plugin_root=plugin_root, vault=vault, claude_bin=claude_bin, timeout=timeout, runner=runner
    )
    if draft["status"] == "already_read":
        return _out("unchanged", server_name, draft, message="Scout already reads what this account offers.")
    if draft["status"] != "drafted":
        return _out(draft["status"], server_name, draft)
    if only:
        unknown = sorted(set(only) - {d["key"] for d in draft["definitions"]})
        if unknown:
            issues = [{"path": f"connectors.{k}", "message": "not something this tool offers here"} for k in unknown]
            return _out("invalid", server_name, draft, issues=issues)
        for part in ("definitions", "summary"):
            draft[part] = [x for x in draft[part] if x["key"] in only]
    if dry_run:
        return _out("dry-run", server_name, draft)
    if any(d.get("needs_user_input") for d in draft["definitions"]):
        return _out("needs_input", server_name, draft)

    rows: list[dict[str, Any]] = []
    for definition in draft["definitions"]:
        result = ops.add(
            vault, definition, plugin_root=plugin_root, plugin_version=plugin_version, inputs={}, wait=wait
        )
        rows.append(
            {
                "key": definition["key"],
                "display_name": definition["display_name"],
                "status": result.status,
                "message": result.message,
            }
        )
        if result.status not in ("applied", "unchanged", "deferred", "conflict"):
            issues = [{"path": i.path, "message": i.message} for i in result.issues]
            return _out(result.status, server_name, draft, connectors=rows, issues=issues, message=result.message)
    waiting = [r for r in rows if r["status"] in ("deferred", "conflict")]
    if waiting:
        return _out("saved", server_name, draft, connectors=rows, message=waiting[0]["message"])
    return _out("added", server_name, draft, connectors=rows, message="Live: the next scheduled run reads it.")
