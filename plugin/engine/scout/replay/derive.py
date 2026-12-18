"""Turn a run's artifacts into replay events (design §Inputs a run already leaves).

The run's window and mode come from ``.scout-logs/run-events.jsonl``; its tool calls from the session
transcript (or an eval result's ``stream.jsonl``); what it wrote from the vault's git. Every event
says something the run did. Paths in events are vault-relative.
"""

from __future__ import annotations

import json
import re
from collections import Counter
from collections.abc import Sequence
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path
from typing import Any

from scout.replay import vault_diff
from scout.replay.events import ReplayEvent
from scout.replay.transcript import ToolUse, action_of, connector_of, parse_tool_uses, target_of, tool_label

EVAL_LABEL = "demo vault · invented data"
VAULT_LABEL = "your vault"  # never the vault's folder name: a replay is made to be shared
_WRITE_TOOLS = {"Write", "Edit", "MultiEdit", "NotebookEdit"}
_CONNECTORS = ("slack", "linear", "calendar", "github", "gmail", "granola", "drive", "notion", "jira")
_PREFETCH = re.compile(r"^(" + "|".join(_CONNECTORS) + r")[_-]pre[_-]?fetch$")
_TICKET = re.compile(r"^([A-Z][A-Z0-9]+)-\d+$")
_SLACK_S = 5.0  # a tool call this far outside the run's window is not the run's


def claim_class(tag: str, sources: int) -> str:
    """How a claim is counted on the end line: the run's marker, else by the sources its line cites."""
    if tag != "cited":
        return tag
    return "2+ sources" if sources >= 2 else "1 source"


@dataclass(frozen=True)
class RunWindow:
    run_id: str
    mode: str
    start: float
    end: float
    session_start: float | None
    session_end: float | None
    steps: tuple[tuple[str, float], ...]  # (step, start ts) of the run's other steps


def _ts(value: Any) -> float | None:
    try:
        return datetime.fromisoformat(str(value).replace("Z", "+00:00")).timestamp()
    except ValueError:
        return None


def _jsonl(path: Path) -> list[dict[str, Any]]:
    if not path.is_file():
        return []
    rows = []
    for line in path.read_text(encoding="utf-8", errors="replace").splitlines():
        try:
            row = json.loads(line)
        except json.JSONDecodeError:
            continue
        if isinstance(row, dict):
            rows.append(row)
    return rows


def run_windows(vault: Path) -> list[RunWindow]:
    """Every finished run in ``.scout-logs/run-events.jsonl`` (and its rotated copy), oldest first."""
    logs = vault / ".scout-logs"
    rows = _jsonl(logs / "run-events.jsonl.1") + _jsonl(logs / "run-events.jsonl")
    by_run: dict[str, list[dict[str, Any]]] = {}
    for row in rows:
        if row.get("run_id"):
            by_run.setdefault(str(row["run_id"]), []).append(row)
    windows = []
    for run_id, group in by_run.items():
        start = next((r for r in group if r.get("step") == "run" and r.get("event") == "start"), None)
        end = next((r for r in group if r.get("step") == "run" and r.get("event") == "end"), None)
        if not start or not end or _ts(start.get("ts")) is None or _ts(end.get("ts")) is None:
            continue
        session = {r.get("event"): _ts(r.get("ts")) for r in group if r.get("step") == "session"}
        steps = tuple(
            (str(r.get("step")), t)
            for r in group
            if r.get("event") == "start"
            and r.get("step") not in ("run", "session")
            and (t := _ts(r.get("ts"))) is not None
        )
        windows.append(
            RunWindow(
                run_id,
                str(start.get("mode") or end.get("mode") or "run"),
                _ts(start["ts"]) or 0.0,
                _ts(end["ts"]) or 0.0,
                session.get("start"),
                session.get("end"),
                steps,
            )
        )
    return sorted(windows, key=lambda w: w.start)


def _times(uses: Sequence[ToolUse], window: RunWindow, calls: Sequence[dict[str, Any]]) -> list[float]:
    """A time for every use: its own timestamp, else anchored on the stub calls log, else interpolated."""
    lo = window.session_start or window.start
    hi = window.session_end or window.end
    anchors: dict[int, float] = {u.seq: u.ts for u in uses if u.ts is not None}
    if not anchors and calls:
        connector_uses = [u for u in uses if connector_of(u)]
        for use, row in zip(connector_uses, calls, strict=False):
            if isinstance(row.get("ts"), (int, float)):
                anchors[use.seq] = float(row["ts"])
    points = sorted([(-1, lo), *anchors.items(), (len(uses), hi)])
    out = []
    for use in uses:
        if use.seq in anchors:
            out.append(min(max(anchors[use.seq], lo), hi))
            continue
        before = max((p for p in points if p[0] < use.seq), default=points[0])
        after = min((p for p in points if p[0] > use.seq), default=points[-1])
        span = after[0] - before[0] or 1
        out.append(before[1] + (after[1] - before[1]) * (use.seq - before[0]) / span)
    return out


def _last_write(uses: Sequence[ToolUse], times: Sequence[float], suffix: str) -> float | None:
    hits = [
        t
        for u, t in zip(uses, times, strict=True)
        if u.name in _WRITE_TOOLS and str(u.input.get("file_path", "")).endswith(suffix)
    ]
    return hits[-1] if hits else None


def derive(
    uses: Sequence[ToolUse],
    vault: Path,
    window: RunWindow,
    *,
    label: str,
    calls: Sequence[dict[str, Any]] = (),
    day: str | None = None,
) -> list[ReplayEvent]:
    start, end = window.start, window.end
    day = day or datetime.fromtimestamp(start).date().isoformat()
    base = vault_diff.commit_before(vault, start)
    if base is None:
        raise LookupError("the vault has no commits")
    # A call stamped outside the run belongs to another session sharing the transcript folder.
    uses = [u for u in uses if u.ts is None or start - _SLACK_S <= u.ts <= end + _SLACK_S]
    times = _times(uses, window, calls)
    timed: list[tuple[float, int, ReplayEvent]] = []

    def add(ts: float, kind: str, data: dict[str, Any]) -> None:
        timed.append((ts, len(timed), ReplayEvent(round(min(max(ts, start), end) - start, 1), kind, data)))

    reads: Counter[str] = Counter()
    for step, ts in window.steps:
        if prefetch := _PREFETCH.match(step):
            add(ts, "read", {"connector": prefetch.group(1), "what": "pre-fetch", "error": False})
            reads[prefetch.group(1)] += 1

    trackers: set[str] = set()
    last: ReplayEvent | None = None
    for use, ts in zip(uses, times, strict=True):
        connector = connector_of(use)
        kind = action_of(use) if connector else None
        if connector is None or kind is None:
            continue  # not a connector, or a tool whose name doesn't say whether it reads or sends
        what = tool_label(use.name) if kind == "send" and use.name != "Bash" else target_of(use)
        data = {"connector": connector, "what": what, "error": use.is_error}
        if kind == "read" and not use.is_error:
            reads[connector] += 1
            trackers |= {m.group(1) for v in use.input.values() if isinstance(v, str) and (m := _TICKET.match(v))}
        if last is not None and last.kind == kind and {k: v for k, v in last.data.items() if k != "n"} == data:
            last.data["n"] = int(last.data.get("n", 1)) + 1
            continue
        add(ts, kind, data)
        last = timed[-1][2]

    commits = [c for c in vault_diff.commits_between(vault, base) if c.ts <= end + 60]
    head = commits[-1].sha if commits else base
    fallback = commits[-1].ts if commits else end

    claims = vault_diff.claims_added(vault, base, head, trackers=frozenset(trackers))
    for claim in claims:
        ts = _last_write(uses, times, claim.note + ".md") or fallback
        add(ts, "claim", {"tag": claim.tag, "text": claim.text, "note": claim.note, "sources": claim.sources})
    queue = vault_diff.queue_added(vault, base, head)
    for entry in queue:
        data = {"text": entry.text, **({"tag": entry.tag} if entry.tag else {})}
        add(_last_write(uses, times, "knowledge-base/review-queue.md") or fallback, "queue", data)
    changes, carried = vault_diff.item_changes(vault, day, base, head)
    items_at = _last_write(uses, times, f"action-items/action-items-{day}.md") or fallback
    for change in changes:
        add(items_at, "item", {"change": change.change, "priority": change.priority, "title": change.title})
    for commit in commits:
        add(
            commit.ts,
            "commit",
            {"sha": commit.sha, "subject": commit.subject, "files": commit.files, "insertions": commit.insertions},
        )

    events = [e for _, _, e in sorted(timed, key=lambda x: (x[0], x[1]))]
    tags = Counter(claim_class(c.tag, c.sources) for c in claims)
    changed = Counter(c.change for c in changes)
    head_event = ReplayEvent(0.0, "run", {"mode": window.mode, "date": day, "label": label})
    end_event = ReplayEvent(
        round(end - start, 1),
        "end",
        {
            "duration_s": round(end - start),
            "connectors": len(reads),
            "reads": sum(reads.values()),
            "claims": dict(sorted(tags.items())),
            "queue": len(queue),
            "items": {"new": changed["new"], "done": changed["done"], "moved": changed["moved"], "carried": carried},
            "commits": len(commits),
        },
    )
    return [head_event, *events, end_event]


def derive_eval_result(result_dir: Path) -> list[ReplayEvent]:
    """Replay events for one eval-harness sample (``.eval-results/<scenario>-…``)."""
    vault = result_dir / "vault"
    windows = run_windows(vault)
    if not windows:
        raise LookupError(f"no finished run in {result_dir}")
    stream = result_dir / "stream.jsonl"
    uses = (
        parse_tool_uses(stream.read_text(encoding="utf-8", errors="replace").splitlines()) if stream.is_file() else []
    )
    try:
        meta = json.loads((result_dir / "meta.json").read_text(encoding="utf-8", errors="replace"))
    except (OSError, ValueError):
        meta = {}
    today = meta.get("today") if isinstance(meta, dict) else None
    return derive(
        uses,
        vault,
        windows[-1],
        label=EVAL_LABEL,
        calls=_jsonl(result_dir / "calls.jsonl"),
        day=today if isinstance(today, str) and re.fullmatch(r"\d{4}-\d{2}-\d{2}", today) else None,
    )


def _uses(path: Path) -> list[ToolUse]:
    return parse_tool_uses(path.read_text(encoding="utf-8", errors="replace").splitlines())


def _started_inside(folder: Path, window: RunWindow) -> list[ToolUse]:
    """With no session id logged: the tool uses of the one transcript whose first call falls inside the run.

    An interactive session in the same folder started earlier and never qualifies. Two candidates,
    or none, give no tool calls at all: the replay then shows what git shows, and nothing it can't.
    """
    found = []
    for path in folder.glob("*.jsonl"):
        if not window.start - 60 <= path.stat().st_mtime <= window.end + 600:
            continue
        uses = _uses(path)
        first = min((u.ts for u in uses if u.ts is not None), default=None)
        if first is not None and window.start - _SLACK_S <= first <= window.end:
            found.append(uses)
    return found[0] if len(found) == 1 else []


def _transcript_dir(vault: Path, home: Path) -> Path:
    return home / ".claude" / "projects" / re.sub(r"[^A-Za-z0-9]", "-", str(vault.resolve()))


def derive_latest_run(vault: Path, run_id: str | None = None, *, home: Path | None = None) -> list[ReplayEvent]:
    """Replay events for the vault's latest finished run that made a commit (or ``run_id``)."""
    home = home or Path.home()
    windows = [w for w in run_windows(vault) if run_id is None or w.run_id == run_id]
    for window in reversed(windows):
        base = vault_diff.commit_before(vault, window.start)
        if base is None or not any(c.ts <= window.end + 60 for c in vault_diff.commits_between(vault, base)):
            continue
        sessions = [
            str(r["session_id"])
            for f in sorted((vault / ".scout-logs").glob("connector-calls-*.jsonl"))
            for r in _jsonl(f)
            if r.get("run_id") == window.run_id and r.get("session_id")
        ]
        folder = _transcript_dir(vault, home)
        named = folder / f"{sessions[0]}.jsonl" if sessions else None
        if named is not None and named.is_file():
            uses = _uses(named)
        else:
            uses = _started_inside(folder, window)
        return derive(uses, vault, window, label=VAULT_LABEL)
    raise LookupError("no finished run with a commit")
