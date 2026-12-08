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

The hook counts while it replays the transcript's tool calls (one read), and ``record`` keeps the
count in ``.scout-logs/claude-ai-offer.json`` under the run's log name (``SCOUT_RUN_LOG``, which
``claude-with-retry.sh`` sets), so two runs at once never trade counts. Never the names. A
transcript without such an attachment (an older CLI, tool search turned off) is "not measured",
never zero, unless the run called a claude.ai tool itself: that call counts as offered. The
runner's ``run-outcome.sh`` copies its own run's entry into the ledger row as ``claude_ai_tools``
and ``claude_ai_servers``, beside ``sign_in`` (how the run signed in).
``connector_loss`` reads the newest such row: one cause, so ``scoutctl health`` raises one finding
and the connector report holds back the per-connector alerts. It needs evidence the user has
claude.ai connectors at all (an earlier run offered some, or calls to one in the connector-call
log), so a user without any is never told to fix them.
"""

from __future__ import annotations

import json
import re
from collections.abc import Iterable, Iterator, Sequence
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import TYPE_CHECKING, Any

from scout import claude_auth

if TYPE_CHECKING:
    from scout.health import OutcomeRow

OFFER_FILENAME = "claude-ai-offer.json"  # in .scout-logs/
SCHEMA_VERSION = 1
# The runs the file keeps (newest first): enough for the runs that can overlap one another.
KEEP_RUNS = 16
# The run's log name, from the retry wrapper; the same name the runner passes run-outcome.sh.
RUN_LOG_ENV = "SCOUT_RUN_LOG"
TOOL_PREFIX = "mcp__claude_ai_"
SERVER_PREFIX = "claude.ai "
# Connector roster keys of claude.ai connectors (``connector_log.classify`` of their tools).
CONNECTOR_KEY_PREFIX = "mcp:claude_ai_"
# How old the newest run may be and still speak for runs (a later one may not record its sign-in).
LOSS_MAX_AGE = timedelta(days=7)
_DELTA = "deferred_tools_delta"
_SERVER_LISTS = ("pendingMcpServers", "needsAuthMcpServers", "failedMcpServers")
_TOOL_LISTS = ("addedNames", "readdedNames")
_RUN_LOG_RE = re.compile(r"[A-Za-z0-9][A-Za-z0-9._-]{0,120}\.log")


@dataclass(frozen=True)
class Offer:
    """What one scheduled run was offered. ``measured`` False: the transcript couldn't say."""

    session_id: str
    mode: str
    at: datetime
    measured: bool
    tools: int  # distinct mcp__claude_ai_* tools
    servers: int  # distinct "claude.ai <Name>" servers still connecting, needing auth or failed
    run_log: str | None = None  # the run's log name, when the wrapper said

    @property
    def none_offered(self) -> bool:
        return self.measured and self.tools == 0 and self.servers == 0

    def to_dict(self) -> dict[str, Any]:
        return {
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


class Counter:
    """Counts the claude.ai tools and servers in transcript rows as another pass reads them."""

    def __init__(self) -> None:
        self.measured = False
        self._tools: set[str] = set()
        self._servers: set[str] = set()

    def see(self, row: dict[str, Any]) -> None:
        att = row.get("attachment")
        if not isinstance(att, dict) or att.get("type") != _DELTA:
            return
        self.measured = True
        for key in _TOOL_LISTS:
            self._tools.update(t for t in _strings(att.get(key)) if t.startswith(TOOL_PREFIX))
        for key in _SERVER_LISTS:
            self._servers.update(s for s in _strings(att.get(key)) if s.startswith(SERVER_PREFIX))

    def saw_calls(self, tool_names: Iterable[str]) -> None:
        """The run's own tool calls: a claude.ai tool it called was offered, deferred or not.

        Claude Code loads some tools directly instead of deferring them (few connectors, tool search
        partly off), and those never show in a ``deferred_tools_delta``. A call to one is the proof.
        """
        called = {n for n in tool_names if n.startswith(TOOL_PREFIX)}
        if called:
            self.measured = True
            self._tools.update(called)

    def watch(self, rows: Iterable[dict[str, Any]]) -> Iterator[dict[str, Any]]:
        """``rows`` unchanged, each counted on the way through."""
        for row in rows:
            self.see(row)
            yield row

    def result(self) -> tuple[bool, int, int]:
        """``(measured, claude.ai tools, claude.ai servers)``."""
        return self.measured, len(self._tools), len(self._servers)


def measure(rows: Iterable[dict[str, Any]]) -> tuple[bool, int, int]:
    """``(measured, claude.ai tools, claude.ai servers)`` over a transcript's rows."""
    counter = Counter()
    for _ in counter.watch(rows):
        pass
    return counter.result()


def offer_path(vault: Path) -> Path:
    return vault / ".scout-logs" / OFFER_FILENAME


def _runs(vault: Path) -> dict[str, Any]:
    try:
        raw = json.loads(offer_path(vault).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    runs = raw.get("runs") if isinstance(raw, dict) and raw.get("schema_version") == SCHEMA_VERSION else None
    return runs if isinstance(runs, dict) else {}


def record(
    vault: Path,
    counted: Counter,
    *,
    session_id: str,
    mode: str,
    run_log: str | None,
    now: datetime | None = None,
) -> Offer:
    """The run's offer, kept under ``run_log`` (the newest ``KEEP_RUNS`` runs) when that names a run log.

    Without a run log (an older wrapper, a run started by hand) nothing can find it, so nothing is
    written; a write that fails is skipped the same way. Hooks never fail the run.
    """
    from scout import safe_write

    measured, tools, servers = counted.result()
    name = run_log if run_log and _RUN_LOG_RE.fullmatch(run_log) else None
    offer = Offer(session_id, mode, now or datetime.now(UTC), measured, tools, servers, name)
    if name is None:
        return offer
    runs = {k: v for k, v in _runs(vault).items() if k != name and isinstance(v, dict)}
    newest = sorted(runs.items(), key=lambda kv: str(kv[1].get("at", "")), reverse=True)[: KEEP_RUNS - 1]
    doc = {"schema_version": SCHEMA_VERSION, "runs": {name: offer.to_dict(), **dict(newest)}}
    path = offer_path(vault)
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        safe_write.atomic_write_text(path, json.dumps(doc, sort_keys=True) + "\n")
    except (OSError, safe_write.UnsafeFileError):
        pass
    return offer


def read(vault: Path, run_log: str) -> Offer | None:
    """The offer kept for ``run_log``, or None when there is none or it can't be read."""
    raw = _runs(vault).get(run_log)
    try:
        if not isinstance(raw, dict):
            return None
        at = datetime.fromisoformat(str(raw["at"]).replace("Z", "+00:00"))
        tools, servers, measured = raw["claude_ai_tools"], raw["claude_ai_servers"], raw["measured"]
        if not (isinstance(tools, int) and isinstance(servers, int) and isinstance(measured, bool)):
            return None
        return Offer(str(raw["session_id"]), str(raw["mode"]), at, measured, tools, servers, run_log)
    except (ValueError, KeyError, TypeError):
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


def _offered(row: OutcomeRow) -> int:
    return (row.claude_ai_tools or 0) + (row.claude_ai_servers or 0)


def _called_one(vault: Path, *, now: datetime) -> bool:
    """A claude.ai connector was called in the connector-call log's 30 days (it keeps no more)."""
    from scout import connector_calls
    from scout.config import resolve_timezone

    log_dir = vault / ".scout-logs"
    # The day files are named by the vault's own day (scout.config.today), not UTC's.
    day = now.astimezone(resolve_timezone(vault)).date()
    for back in range(connector_calls.RETAIN_DAYS + 1):
        path = connector_calls.day_path(log_dir, (day - timedelta(days=back)).isoformat())
        try:
            with path.open("r", encoding="utf-8", errors="replace") as f:
                for line in f:
                    if CONNECTOR_KEY_PREFIX not in line:
                        continue
                    try:
                        row = json.loads(line)
                    except ValueError:
                        continue
                    if isinstance(row, dict) and str(row.get("connector", "")).startswith(CONNECTOR_KEY_PREFIX):
                        return True
        except OSError:
            continue
    return False


def has_claude_ai_connectors(rows: Sequence[OutcomeRow], *, vault: Path, now: datetime) -> bool:
    """Evidence the user has claude.ai connectors: a run was offered some, or one was called lately."""
    return any(_offered(r) > 0 for r in rows) or _called_one(vault, now=now)


def connector_loss(rows: Sequence[OutcomeRow], *, vault: Path, now: datetime) -> ConnectorLoss | None:
    """Read from the newest completed run (ok or failed) whose row records its sign-in.

    Only a run of the last ``LOSS_MAX_AGE`` speaks. A login run counts only when it finished ok and
    was measured with none: an unmeasured one says nothing, and a failed one may have died before
    Claude Code fetched the connectors. A token run counts unless it was measured with some,
    which would mean the CLI changed and the token works. Either needs evidence the user has
    claude.ai connectors at all (``has_claude_ai_connectors``): a fresh install, or a user who never
    added one, is offered none and has nothing to fix.
    """
    newest = next((r for r in reversed(rows) if r.outcome in ("ok", "failed") and r.sign_in), None)
    if newest is None or now - newest.finished_at > LOSS_MAX_AGE:
        return None
    if (
        newest.sign_in == "login"
        and newest.outcome == "ok"
        and newest.claude_ai_tools is not None
        and not _offered(newest)
    ):
        kind = UNAVAILABLE
    elif newest.sign_in in ("token", "environment") and _offered(newest) == 0:
        kind = OFF_BY_TOKEN
    else:
        return None
    return ConnectorLoss(kind, newest) if has_claude_ai_connectors(rows, vault=vault, now=now) else None
