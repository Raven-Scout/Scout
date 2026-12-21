"""Turn an eval-harness run into replay events (design §Inputs a run already leaves).

The run's window, mode and outcome come from ``.scout-logs/run-events.jsonl``; its connector calls from its recorded
session (``stream.jsonl``); what it wrote from its vault's git. Every event says something the run did, and a
recording that lacks one of these is refused rather than replayed as if nothing happened. Paths in events are
vault-relative.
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

from scout.plural import count
from scout.replay import vault_diff
from scout.replay.events import ReplayEvent
from scout.replay.transcript import FAILED, MAY_HAVE_FAILED, NO_RESULT, ToolUse, calls_of, parse_tool_uses

EVAL_LABEL = "demo vault · invented data"
FIXTURE = "alex@example.com fixture"  # the harness's first commit in every vault it builds
_WRITE_TOOLS = {"Write", "Edit", "MultiEdit", "NotebookEdit"}
_TICKET = re.compile(r"^([A-Z][A-Z0-9]+)-\d+$")
_MODE = re.compile(r"[a-z0-9][a-z0-9-]{0,39}")


@dataclass(frozen=True)
class RunWindow:
    mode: str
    status: str  # "ok", or how the run or its session ended
    start: float
    end: float


def _ts(value: Any) -> float | None:
    try:
        return datetime.fromisoformat(str(value).replace("Z", "+00:00")).timestamp()
    except (ValueError, OverflowError):
        return None


def _jsonl(path: Path) -> list[dict[str, Any]]:
    rows = []
    for line in path.read_text(encoding="utf-8", errors="replace").split("\n"):
        try:
            row = json.loads(line)
        except (ValueError, RecursionError):
            continue
        if isinstance(row, dict):
            rows.append(row)
    return rows


def _word(value: Any, default: str) -> str:
    """A log's own word, when it is a plain one."""
    return value if isinstance(value, str) and _MODE.fullmatch(value) else default


def run_window(vault: Path) -> RunWindow:
    """The one finished run a harness vault holds."""
    log = vault / ".scout-logs" / "run-events.jsonl"
    rows = _jsonl(log) if log.is_file() else []
    starts = [r for r in rows if r.get("step") == "run" and r.get("event") == "start" and _ts(r.get("ts")) is not None]
    ends = {r.get("run_id"): r for r in rows if r.get("step") == "run" and r.get("event") == "end"}
    finished = [(s, e) for s in starts if (e := ends.get(s.get("run_id"))) and _ts(e.get("ts")) is not None]
    if len(finished) != 1:
        raise LookupError(f"expected one finished run in {log}, found {len(finished)}")
    start, end = finished[0]
    session = [r for r in rows if r.get("run_id") == start.get("run_id") and r.get("step") == "session"]
    session_status = next((_word(r.get("status"), "unknown") for r in session if r.get("event") == "end"), "unknown")
    run_status = _word(end.get("status"), "unknown")
    return RunWindow(
        mode=_word(start.get("mode") or end.get("mode"), "run"),
        status=run_status if run_status != "ok" else session_status,
        start=_ts(start["ts"]) or 0.0,
        end=_ts(end["ts"]) or 0.0,
    )


def _last_write(uses: Sequence[ToolUse], suffix: str) -> float | None:
    """When the run last wrote the file; a write that failed wrote nothing."""
    hits = [
        u.ts
        for u in uses
        if u.name in _WRITE_TOOLS and not u.error and str(u.input.get("file_path", "")).endswith("/" + suffix)
    ]
    return hits[-1] if hits else None


def derive(uses: Sequence[ToolUse], vault: Path, window: RunWindow, *, base: str, day: str) -> list[ReplayEvent]:
    """The run's events, from the vault as it was at ``base`` to the vault as the run left it."""
    start, end = window.start, window.end
    timed: list[tuple[float, int, ReplayEvent]] = []

    def add(ts: float, kind: str, data: dict[str, Any]) -> None:
        timed.append((ts, len(timed), ReplayEvent(round(min(max(ts, start), end) - start, 1), kind, data)))

    reads: Counter[str] = Counter()
    errors: Counter[str] = Counter()
    trackers: set[str] = set()
    data: dict[str, Any]
    last: ReplayEvent | None = None
    for use in uses:
        for call in calls_of(use):
            errors[call.error] += 1
            if call.kind == "read" and not call.error:
                reads[call.connector] += 1
                if m := _TICKET.match(call.what):
                    trackers.add(m.group(1))
            data = {"connector": call.connector, "what": call.what, **({"error": call.error} if call.error else {})}
            if last and last.kind == call.kind and {k: v for k, v in last.data.items() if k != "n"} == data:
                last.data["n"] = int(last.data.get("n", 1)) + 1
                continue
            add(use.ts or start, call.kind, data)
            last = timed[-1][2]

    commits = vault_diff.commits_between(vault, base)
    written = commits[-1].ts if commits else end  # when a file's own write isn't in the session (a script made it)
    claims = vault_diff.claims_added(vault, base, trackers=frozenset(trackers))
    for claim in claims:
        data = {"tag": claim.tag, "text": claim.text, "note": claim.note, "sources": claim.sources}
        add(_last_write(uses, claim.note + ".md") or written, "claim", data)
    queue = vault_diff.queue_added(vault, base)
    for entry in queue:
        data = {"text": entry.text, **({"tag": entry.tag} if entry.tag else {})}
        add(_last_write(uses, "knowledge-base/review-queue.md") or written, "queue", data)
    compared = vault_diff.item_changes(vault, day, base)
    changes, carried = ([], 0) if isinstance(compared, str) else compared
    for change in changes:
        data = {"change": change.change, "priority": change.priority, "title": change.title}
        add(_last_write(uses, f"action-items/action-items-{day}.md") or written, "item", data)
    for commit in commits:
        data = {"sha": commit.sha, "subject": commit.subject, "files": commit.files, "insertions": commit.insertions}
        add(commit.ts, "commit", data)

    changed = Counter(c.change for c in changes)
    items = {"new": changed["new"], "done": changed["done"], "moved": changed["moved"], "carried": carried}
    totals = {
        "status": window.status,
        "duration_s": round(end - start),
        "connectors": len(reads),
        "reads": sum(reads.values()),
        "failed": errors[FAILED],
        "unclear": errors[NO_RESULT] + errors[MAY_HAVE_FAILED],
        "claims": len(claims),
        "marked": dict(sorted(Counter(c.tag for c in claims if c.tag != "cited").items())),
        "queue": len(queue),
        "items": compared if isinstance(compared, str) else items,
        "commits": len(commits),
    }
    head = ReplayEvent(0.0, "run", {"mode": window.mode, "date": day, "label": EVAL_LABEL})
    events = [e for _, _, e in sorted(timed, key=lambda x: (x[0], x[1]))]
    return [head, *events, ReplayEvent(round(end - start, 1), "end", totals)]


def _harness_sample(result_dir: Path) -> tuple[str, str]:
    """(the day the sample was run as, its vault's fixture commit), for a folder the eval harness made.

    Only such a folder holds invented data, so only that may be recorded: the harness's own ``meta.json``, and a
    vault whose history starts at the harness's fixture commit.
    """
    refusal = LookupError(f"{result_dir} is not a sample from the eval harness")
    try:
        meta = json.loads((result_dir / "meta.json").read_text(encoding="utf-8", errors="replace"))
    except (OSError, ValueError):
        raise refusal from None
    if not isinstance(meta, dict) or not all(isinstance(meta.get(k), str) for k in ("scenario", "arm", "today")):
        raise refusal
    vault = result_dir / "vault"
    if not (vault / ".git").is_dir() or not re.fullmatch(r"\d{4}-\d{2}-\d{2}", meta["today"]):
        raise refusal
    roots = vault_diff._git(vault, "rev-list", "--max-parents=0", "HEAD").split()
    author = [vault_diff._git(vault, "show", "-s", "--no-show-signature", "--format=%ae %s", r).strip() for r in roots]
    if author != [FIXTURE]:
        raise refusal
    return meta["today"], roots[0]


def derive_eval_result(result_dir: Path) -> list[ReplayEvent]:
    """Replay events for one eval-harness sample (``.eval-results/<scenario>-…``)."""
    day, base = _harness_sample(result_dir)
    vault = result_dir / "vault"
    window = run_window(vault)
    if left := vault_diff.uncommitted(vault):
        raise LookupError(
            f"the run left {count(len(left), 'file')} uncommitted in {vault}, so what it wrote is unclear"
        )
    # git keeps whole seconds
    if any(not int(window.start) <= c.ts <= window.end for c in vault_diff.commits_between(vault, base)):
        raise LookupError(f"{vault} has a commit made outside the run, which can't be told from the run's own")
    stream = result_dir / "stream.jsonl"
    lines = stream.read_text(encoding="utf-8", errors="replace").split("\n") if stream.is_file() else []
    uses = parse_tool_uses(lines)
    if not uses:
        raise LookupError(f"no recorded session in {stream}, so what the run read is unknown")
    if any(u.ts is None for u in uses):
        raise LookupError(f"{stream} doesn't say when each call was made")
    return derive(uses, vault, window, base=base, day=day)
