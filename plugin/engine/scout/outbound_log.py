"""What scheduled runs write to other people through a connector, recorded and never stopped.

The outbound gate (:mod:`scout.hooks.outbound_gate`) refuses a run's connector write only when it names a private
note. A run that a hostile message fooled could still write to a stranger. Before Scout refuses such writes, this log
shows which ones runs make normally: each connector write a run tries is one line in
``.scout-logs/outbound-writes.jsonl``, with where it was going and whether a block would have stopped it.

The log never holds what was written: only the tool, the ids or addresses it names, and the verdict. A write the gate
refused for a private name is recorded without its addresses. It covers connector (MCP) tools; ``gh``, ``curl`` and
other shell commands aren't in it. A line says a run tried, not that the write went through: Claude Code's own
permission check, or the service, may still have refused it. The file sits where runs can write, so it is a record of
ordinary behaviour, not evidence against a run that wants to hide.
"""

from __future__ import annotations

import json
import re
from collections.abc import Iterable, Iterator, Mapping
from dataclasses import asdict, dataclass
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

from scout import paths, run_id, safe_write
from scout.plain_text import one_line
from scout.plural import count

LOG_NAME = "outbound-writes.jsonl"
SCHEMA_VERSION = 1
MAX_TARGETS = 8
MAX_READ_BYTES = 4 * 1024 * 1024

OWNER = "owner"  # only the owner receives it
DRAFT = "draft"  # saved for the owner to send
STEP = "step"  # a write Scout's instructions name (a Linear update the owner asked for)
OTHER = "other"  # someone or something else
UNKNOWN = "unknown"  # the call doesn't say who receives it, or in a way Scout can't read
VERDICTS = frozenset({OWNER, DRAFT, STEP, OTHER, UNKNOWN})
WOULD_BLOCK = frozenset({OTHER, UNKNOWN})

# Input fields that say where a write goes, without their case or separators (channel_id, channelId, ChannelID).
_PEOPLE = frozenset({
    "channel", "channelid", "channels", "user", "userid", "users", "to", "cc", "bcc", "recipient", "recipients",
    "attendees", "email", "emails", "invitees", "sharewith",
})  # fmt: skip
_THINGS = frozenset({
    "id", "issue", "issueid", "projectid", "teamid", "documentid", "threadid", "messageid", "eventid", "calendarid",
    "fileid", "pageid", "owner", "repo", "pullnumber", "issuenumber",
})  # fmt: skip
_NAMES = ("email", "emailaddress", "address", "id", "name")  # how an object in a list of people names one
# phases/connectors/linear.md: "attempt the write via the Linear MCP first".
_STEP_TOOLS = frozenset({"updateissue", "saveissue", "postcomment", "savecomment"})
_DRAFT_TOOL = re.compile(r"(create|update|save)draft|sendmessagedraft$")  # not send_draft, which sends one
_ADDRESS = re.compile(r"[^\s<>,;\"]+@[^\s<>,;\"]+")


@dataclass(frozen=True)
class Write:
    ts: str
    mode: str
    run: str
    tool: str
    verdict: str
    targets: tuple[str, ...]
    refused: bool  # the outbound gate refused it, for a private name or because it couldn't check

    @property
    def would_block(self) -> bool:
        return self.verdict in WOULD_BLOCK


def _plain(key: str) -> str:
    return re.sub(r"[^a-z]", "", key.casefold())


def _values(value: Any) -> Iterator[str]:
    if isinstance(value, bool) or value is None:
        return
    if isinstance(value, str | int):
        yield str(value)
    elif isinstance(value, list):
        for inner in value:
            yield from _values(inner)
    elif isinstance(value, Mapping):
        named = {_plain(str(k)): v for k, v in value.items()}
        yield from next(([str(named[n])] for n in _NAMES if isinstance(named.get(n), str | int)), [])


def _fields(tool_input: Mapping[str, Any], names: frozenset[str]) -> list[str]:
    return [t for k, v in tool_input.items() if _plain(str(k)) in names for t in _values(v) if t.strip()]


def _people(tool_input: Mapping[str, Any]) -> list[str]:
    """Each person or channel the call names; an address line (``Sam <sam@example.com>, …``) as its addresses."""
    out: list[str] = []
    for text in _fields(tool_input, _PEOPLE):
        out += _ADDRESS.findall(text) or [text.strip()]
    return out


def judge(tool: str, tool_input: Mapping[str, Any], owner: Iterable[str]) -> tuple[str, tuple[str, ...]]:
    """``(verdict, targets)`` for one connector write. ``owner``: the owner's own addresses and ids."""
    parts = tool.split("__", 2)
    server, name = (parts[1], parts[2]) if len(parts) == 3 else ("", tool)
    people = _people(tool_input)
    shown = tuple(dict.fromkeys(one_line(t, limit=120) for t in [*people, *_fields(tool_input, _THINGS)]))[:MAX_TARGETS]
    own = {address.strip().casefold() for address in owner} - {""}
    if people and all(p.casefold() in own for p in people):
        return OWNER, shown
    words = _plain(name)
    if _DRAFT_TOOL.search(words):
        return DRAFT, shown
    if "linear" in server.casefold() and words in _STEP_TOOLS:
        return STEP, shown
    # A Slack direct message's channel (D…) is a real place whose reader the id doesn't say.
    unclear = not shown or (bool(people) and all(re.fullmatch(r"D[A-Z0-9]{6,}", p) for p in people))
    return (UNKNOWN if unclear else OTHER), shown


def record(
    vault: Path,
    *,
    tool: str,
    tool_input: Mapping[str, Any],
    env: Mapping[str, str],
    refused: bool,
    private: bool = False,
) -> None:
    """Append one line. ``private``: the call names a private note, so its addresses stay out of the log."""
    from scout import typed_config

    config = typed_config.load(vault)
    owner = {config.get_str("user.email"), config.get_str("user.slack_user_id")}
    verdict, targets = judge(tool, tool_input, owner)
    row = {
        "schema_version": SCHEMA_VERSION,
        "ts": datetime.now(UTC).isoformat(timespec="seconds"),
        "mode": one_line(env.get("SCOUT_MODE"), limit=64),
        "run": run_id.current(env) or "",
        "tool": one_line(tool, limit=200),
        "verdict": verdict,
        "targets": [] if private else list(targets),
        "refused": refused,
    }
    path = paths.logs_dir(vault) / LOG_NAME
    path.parent.mkdir(parents=True, exist_ok=True)
    with safe_write.open_append(path, mode=0o600, binary=True) as fh:  # one write a line: runs don't interleave
        fh.write((json.dumps(row, sort_keys=True) + "\n").encode("utf-8"))


def read(vault: Path, *, days: int, now: datetime | None = None) -> list[Write]:
    """The writes of the last ``days`` days, oldest first. Lines that aren't rows are skipped: a run can write here."""
    path = paths.logs_dir(vault) / LOG_NAME
    try:
        with path.open("rb") as fh:
            fh.seek(max(0, path.stat().st_size - MAX_READ_BYTES))
            lines = fh.read(MAX_READ_BYTES).decode("utf-8", errors="replace").splitlines()
    except OSError:
        return []
    since = (now or datetime.now(UTC)) - timedelta(days=days)
    out = []
    for line in lines:
        try:
            row = json.loads(line)
            when = datetime.fromisoformat(row["ts"])
            targets = row["targets"]
            if (
                when < since
                or row["verdict"] not in {OWNER, DRAFT, STEP, OTHER, UNKNOWN}
                or not isinstance(targets, list)
            ):
                continue
        except (ValueError, KeyError, TypeError):  # not JSON, not a row, or a time with no zone
            continue
        out.append(
            Write(
                ts=when.isoformat(timespec="seconds"),
                mode=one_line(row.get("mode"), limit=64),
                run=one_line(row.get("run"), limit=64),
                tool=one_line(row.get("tool"), limit=200),
                verdict=row["verdict"],
                targets=tuple(one_line(t, limit=120) for t in targets[:MAX_TARGETS]),
                refused=row.get("refused") is True,
            )
        )
    return out


def report(writes: list[Write], *, days: int) -> dict[str, Any]:
    return {
        "schema_version": SCHEMA_VERSION,
        "days": days,
        "total": len(writes),
        "would_block": sum(w.would_block for w in writes),
        "writes": [{**asdict(w), "targets": list(w.targets), "would_block": w.would_block} for w in writes],
    }


_SAYS = {
    OWNER: "to you", DRAFT: "a draft", STEP: "a step of Scout's", OTHER: "to someone else",
    UNKNOWN: "can't tell who gets it",
}  # fmt: skip


def render(writes: list[Write], *, days: int, everything: bool) -> str:
    """The would-be blocks grouped by tool and place, most frequent first; with ``everything``, all writes."""
    stopped = [w for w in writes if w.would_block]
    lines = [
        f"Scheduled runs tried {count(len(writes), 'connector write')} in the last {count(days, 'day')}. "
        f"A block would stop {len(stopped)} of them. Nothing is blocked by this log."
    ]
    groups: dict[tuple[str, str, tuple[str, ...]], list[Write]] = {}
    for w in writes if everything else stopped:
        groups.setdefault((w.tool, w.verdict, w.targets), []).append(w)
    for (tool, verdict, targets), found in sorted(groups.items(), key=lambda g: (-len(g[1]), g[0])):
        refused = sum(w.refused for w in found)
        where = ", ".join(targets) or "no address shown"
        already = f"; {refused} already refused by the privacy check" if refused else ""
        lines.append(f"  {len(found)}x  {tool}  {_SAYS[verdict]}: {where}  (last {found[-1].ts}{already})")
    lines.append("Shell commands (gh, curl) are not in this log.")
    return "\n".join(lines)
