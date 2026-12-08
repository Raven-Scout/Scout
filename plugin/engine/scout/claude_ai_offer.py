"""Whether scheduled runs are offered the user's claude.ai connectors (spec 2026-12-08 §7).

Claude Code fetches the connectors a user adds at claude.ai only when it signs in with a
subscription login. A long-lived token from ``claude setup-token`` (``CLAUDE_CODE_OAUTH_TOKEN``,
which ``scoutctl auth setup-token`` / ``sign-in`` store for scheduled runs) gets none of them: the
Claude Code docs say so ("Use MCP servers from claude.ai"; "Generate a long-lived token"). So a
switch to the token turns every claude.ai connector dark at once, and the connector report used to
raise one CRITICAL per connector for connectors that are fine.

This module measures it instead of inferring it. At the end of each scheduled run the
``session-tool-log`` Stop hook reads the run's transcript, where Claude Code records what it offers
the model in ``deferred_tools_delta`` attachments: the tools (``addedNames``, ``readdedNames``) and
the MCP servers still connecting, needing auth or failed (``pendingMcpServers``,
``needsAuthMcpServers``, ``failedMcpServers``). A claude.ai connector shows up as
``mcp__claude_ai_<Server>__<tool>`` tools or as a ``claude.ai <Server>`` server. Measured on a live
vault on 2026-12-08: every scheduled run before the switch to a token was offered ~335 such tools;
every run after it, none.

``record`` keeps the latest run's count in ``.scout-logs/claude-ai-offer.json``, never the names. A
transcript without such an attachment (an older CLI, tool search turned off) is "not measured", never
zero. The runner's ``run-outcome.sh`` copies the count into the run's ledger row as
``claude_ai_tools``, beside ``sign_in`` (how the run signed in). ``connector_loss`` reads the newest
such row: one cause, so ``scoutctl health`` raises one finding and the connector report holds back
the per-connector alerts.
"""

from __future__ import annotations

import json
from collections.abc import Iterable, Iterator, Sequence
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path
from typing import TYPE_CHECKING, Any

from scout import claude_auth

if TYPE_CHECKING:
    from scout.health import OutcomeRow

OFFER_FILENAME = "claude-ai-offer.json"  # in .scout-logs/
SCHEMA_VERSION = 1
TOOL_PREFIX = "mcp__claude_ai_"
SERVER_PREFIX = "claude.ai "
# Connector roster keys of claude.ai connectors (``connector_log.classify`` of their tools).
CONNECTOR_KEY_PREFIX = "mcp:claude_ai_"
_DELTA = "deferred_tools_delta"
_SERVER_LISTS = ("pendingMcpServers", "needsAuthMcpServers", "failedMcpServers")
_TOOL_LISTS = ("addedNames", "readdedNames")


@dataclass(frozen=True)
class Offer:
    """What one scheduled run was offered. ``measured`` False: the transcript couldn't say."""

    session_id: str
    mode: str
    at: datetime
    measured: bool
    tools: int  # distinct mcp__claude_ai_* tools
    servers: int  # distinct "claude.ai <Name>" servers still connecting, needing auth or failed

    @property
    def none_offered(self) -> bool:
        return self.measured and self.tools == 0 and self.servers == 0

    def to_dict(self) -> dict[str, Any]:
        return {
            "schema_version": SCHEMA_VERSION,
            "session_id": self.session_id,
            "mode": self.mode,
            "at": claude_auth.iso_z(self.at),
            "measured": self.measured,
            "claude_ai_tools": self.tools,
            "claude_ai_servers": self.servers,
        }


def _strings(value: Any) -> Iterator[str]:
    if isinstance(value, list):
        yield from (v for v in value if isinstance(v, str))


def measure(rows: Iterable[dict[str, Any]]) -> tuple[bool, int, int]:
    """``(measured, claude.ai tools, claude.ai servers)`` over a transcript's rows."""
    measured = False
    tools: set[str] = set()
    servers: set[str] = set()
    for row in rows:
        att = row.get("attachment")
        if not isinstance(att, dict) or att.get("type") != _DELTA:
            continue
        measured = True
        for key in _TOOL_LISTS:
            tools.update(t for t in _strings(att.get(key)) if t.startswith(TOOL_PREFIX))
        for key in _SERVER_LISTS:
            servers.update(s for s in _strings(att.get(key)) if s.startswith(SERVER_PREFIX))
    return measured, len(tools), len(servers)


def delta_rows(transcript: Path) -> Iterator[dict[str, Any]]:
    """The transcript's ``deferred_tools_delta`` rows; other lines are skipped unparsed."""
    try:
        with transcript.open("r", encoding="utf-8", errors="replace") as f:
            for line in f:
                if _DELTA not in line:
                    continue
                try:
                    row = json.loads(line)
                except json.JSONDecodeError:
                    continue
                if isinstance(row, dict):
                    yield row
    except OSError:
        return


def offer_path(vault: Path) -> Path:
    return vault / ".scout-logs" / OFFER_FILENAME


def record(vault: Path, transcript: Path, *, session_id: str, mode: str, now: datetime | None = None) -> Offer | None:
    """Measure ``transcript`` and keep it as the latest run's offer. None when it couldn't be written."""
    from scout import safe_write

    measured, tools, servers = measure(delta_rows(transcript))
    offer = Offer(session_id, mode, now or datetime.now(UTC), measured, tools, servers)
    path = offer_path(vault)
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        safe_write.atomic_write_text(path, json.dumps(offer.to_dict(), sort_keys=True) + "\n")
    except (OSError, safe_write.UnsafeFileError):
        return None
    return offer


def read(vault: Path) -> Offer | None:
    """The latest run's offer, or None when there is none or it can't be read."""
    try:
        raw = json.loads(offer_path(vault).read_text(encoding="utf-8"))
        if not isinstance(raw, dict) or raw.get("schema_version") != SCHEMA_VERSION:
            return None
        at = datetime.fromisoformat(str(raw["at"]).replace("Z", "+00:00"))
        tools, servers, measured = raw["claude_ai_tools"], raw["claude_ai_servers"], raw["measured"]
        if not (isinstance(tools, int) and isinstance(servers, int) and isinstance(measured, bool)):
            return None
        return Offer(str(raw["session_id"]), str(raw["mode"]), at, measured, tools, servers)
    except (OSError, ValueError, KeyError, TypeError):
        return None


UNAVAILABLE = "connectors.unavailable"
OFF_BY_TOKEN = "connectors.off_by_token"


@dataclass(frozen=True)
class ConnectorLoss:
    """The newest run that says how it signed in got no claude.ai connector, and why.

    ``unavailable``: it signed in with the Claude login, which should bring them, and was offered 0.
    ``off_by_token``: it signed in with a long-lived token, which never brings them.
    """

    kind: str  # UNAVAILABLE | OFF_BY_TOKEN
    row: OutcomeRow


def connector_loss(rows: Sequence[OutcomeRow]) -> ConnectorLoss | None:
    """Read from the newest completed run (ok or failed) whose row records its sign-in.

    A login run counts only when it was measured at 0: an unmeasured one says nothing. A token run
    counts unless it was measured with some, which would mean the CLI changed and the token works.
    """
    newest = next((r for r in reversed(rows) if r.outcome in ("ok", "failed") and r.sign_in), None)
    if newest is None:
        return None
    if newest.sign_in == "login" and newest.claude_ai_tools == 0:
        return ConnectorLoss(UNAVAILABLE, newest)
    if newest.sign_in in ("token", "environment") and not newest.claude_ai_tools:
        return ConnectorLoss(OFF_BY_TOKEN, newest)
    return None
