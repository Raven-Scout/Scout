"""Turn a run into replay events (design §Inputs a run already leaves).

The run's window, mode and outcome come from ``.scout-logs/run-events.jsonl``; its connector calls from its recorded
session; what it wrote from its vault's git. Every event says something the run did, and paths in events are
vault-relative. :func:`derive` is for any run; :func:`derive_eval_result` reads one the eval harness made (a
recording that lacks something is refused rather than replayed as if nothing happened), and
:mod:`scout.replay.own` one of the owner's vault.
"""

from __future__ import annotations

import json
import re
from collections import Counter
from collections.abc import Iterable, Sequence
from dataclasses import dataclass, replace
from datetime import datetime
from pathlib import Path
from typing import Any

from scout.plural import count
from scout.replay import vault_diff
from scout.replay.events import ReplayEvent
from scout.replay.transcript import FAILED, UNCLEAR, ToolUse, calls_of, parse_tool_uses

EVAL_LABEL = "demo vault · invented data"
FIXTURE = "alex@example.com fixture"  # the harness's first commit in every vault it builds
_WRITE_TOOLS = {"Write", "Edit", "MultiEdit", "NotebookEdit"}
_TICKET = re.compile(r"^([A-Z][A-Z0-9]+)-\d+$")
_MODE = re.compile(r"[a-z0-9][a-z0-9-]{0,63}")
_STATUS = re.compile(r"[a-z0-9][a-z0-9_-]{0,63}")
# How a run ends that wasn't skipped. Any other word says why it was (scout_record_skip in scripts/scout-lock.sh).
_NOT_SKIPPED = frozenset({"ok", "failed", "error", "unknown", "unfinished"})
_UNFINISHED_S = 24 * 3600.0  # a run with no end was killed or is still going: for how long is a guess, on the long side


@dataclass(frozen=True)
class RunWindow:
    mode: str
    status: str  # "ok", or how the run or its session ended
    start: float  # when it got the vault's lock: before that, another run may still have been at work
    end: float
    asked: float = 0.0  # when it was started
    worked: bool = True  # False: it was skipped, or never got the lock
    ended: bool = True  # False: the log has no end for it, and ``end`` is a guess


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


def _word(value: Any, default: str, shape: re.Pattern[str] = _MODE) -> str:
    """A log's own word, when it is a plain one."""
    return value if isinstance(value, str) and shape.fullmatch(value) else default


def runs_in(rows: Iterable[dict[str, Any]]) -> list[tuple[Any, RunWindow]]:
    """(run id, window) of each run ``run-events.jsonl`` tells of, in the order they were started."""
    runs: list[dict[str, Any]] = []
    going: dict[str | None, dict[str, Any]] = {}
    for row in rows:
        run_id, what, ts = row.get("run_id"), (row.get("step"), row.get("event")), _ts(row.get("ts"))
        if ts is None or not isinstance(run_id, str | None):
            continue
        if what == ("run", "start"):  # a run that was queued starts again under its own id
            going[run_id] = {"id": run_id, "asked": ts, "mode": row.get("mode")}
            runs.append(going[run_id])
        elif (run := going.get(run_id)) is None:
            continue
        elif what == ("run", "end"):
            run |= {"end": ts, "status": row.get("status"), "mode": run["mode"] or row.get("mode")}
            del going[run_id]
        elif what[0] == "lock":
            run["lock"] = ts if what[1] == "end" and row.get("status") == "ok" else run.get("lock")
        elif what == ("session", "start"):
            run.setdefault("session", ts)
        elif what == ("session", "end"):
            run["outcome"] = row.get("status")
    return [(run["id"], _window(run)) for run in runs]


def _window(run: dict[str, Any]) -> RunWindow:
    waited = "lock" in run and run["lock"] is None
    ended = "end" in run
    status = _word(run.get("status"), "unknown", _STATUS) if ended else "unfinished"
    return RunWindow(
        mode=_word(run["mode"], "run"),
        status=status if status != "ok" else _word(run.get("outcome"), "unknown", _STATUS),
        start=run.get("lock") or run.get("session") or run["asked"],
        end=run["end"] if ended else run["asked"] + _UNFINISHED_S,
        asked=run["asked"],
        worked=not waited and status in _NOT_SKIPPED,
        ended=ended,
    )


def run_window(vault: Path) -> RunWindow:
    """The one finished run a harness vault holds, from when it was started: nothing else is in that vault."""
    log = vault / ".scout-logs" / "run-events.jsonl"
    runs = [window for _, window in runs_in(_jsonl(log) if log.is_file() else []) if window.ended]
    if len(runs) != 1:
        raise LookupError(f"expected one finished run in {log}, found {len(runs)}")
    return replace(runs[0], start=runs[0].asked)


def _last_write(uses: Sequence[ToolUse], suffix: str) -> float | None:
    """When the run last wrote the file; a write that failed wrote nothing."""
    hits = [
        u.ts
        for u in uses
        if u.name in _WRITE_TOOLS and not u.error and str(u.input.get("file_path", "")).endswith("/" + suffix)
    ]
    return hits[-1] if hits else None


@dataclass(frozen=True)
class Wrote:
    """What a run wrote: its commits, and the steps whose changes are the run's."""

    commits: Sequence[vault_diff.Commit]
    steps: Sequence[vault_diff.Step]
    guessed: frozenset[str] = frozenset()  # the commits (whole SHAs) that no exact record gives to this run


def derive(
    uses: Sequence[ToolUse],
    vault: Path,
    window: RunWindow,
    *,
    wrote: Wrote,
    day: str,
    label: str,
    shows: vault_diff.Shows = vault_diff.EVERYTHING,
    reads_known: str = "all",
) -> list[ReplayEvent]:
    """The run's events. ``reads_known`` says how much of its session is left to read:
    ``all``, ``some`` or ``none``."""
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
            what = call.what if shows.text_ok(call.what) else "a call"
            data = {"connector": call.connector, "what": what, **({"error": call.error} if call.error else {})}
            if last and last.kind == call.kind and {k: v for k, v in last.data.items() if k != "n"} == data:
                last.data["n"] = int(last.data.get("n", 1)) + 1
                continue
            add(use.ts or start, call.kind, data)
            last = timed[-1][2]

    commits = wrote.commits
    written = commits[-1].ts if commits else end  # when a file's own write isn't in the session (a script made it)
    claims = vault_diff.claims_added(vault, wrote.steps, trackers=frozenset(trackers), shows=shows)
    for claim in claims:
        data = {"tag": claim.tag, "text": claim.text, "note": claim.note, "sources": claim.sources}
        add(_last_write(uses, claim.note + ".md") or written, "claim", data)
    queue = vault_diff.queue_added(vault, wrote.steps, shows=shows)
    for entry in queue:
        data = {"text": entry.text, **({"tag": entry.tag} if entry.tag else {})}
        add(_last_write(uses, "knowledge-base/review-queue.md") or written, "queue", data)
    compared = vault_diff.item_changes(vault, day, wrote.steps, shows=shows)
    changes, carried = ([], 0) if isinstance(compared, str) else compared
    for change in changes:
        data = {"change": change.change, "priority": change.priority, "title": change.title}
        add(_last_write(uses, change.path) or written, "item", data)
    for commit in commits:
        data = {"sha": commit.sha, "subject": vault_diff.shown_subject(commit, shows)}
        if data["subject"] == commit.subject:  # neutral words keep the size of the change to themselves, too
            data |= {"files": commit.files, "insertions": commit.insertions}
        if commit.full in wrote.guessed:
            data["guess"] = True
        add(commit.ts, "commit", data)

    changed = Counter(c.change for c in changes)
    items = {"new": changed["new"], "done": changed["done"], "moved": changed["moved"], "carried": carried}
    totals = {
        "status": window.status,
        "duration_s": round(end - start),
        "connectors": len(reads),
        "reads": sum(reads.values()),
        "failed": errors[FAILED],
        "unclear": sum(errors[e] for e in UNCLEAR),
        "claims": len(claims),
        "marked": dict(sorted(Counter(c.tag for c in claims if c.tag != "cited").items())),
        "queue": len(queue),
        "items": compared if isinstance(compared, str) else items,
        "commits": len(commits),
    }
    head = ReplayEvent(0.0, "run", {"mode": window.mode, "date": day, "label": label})
    if reads_known != "all":
        totals["reads_known"] = reads_known
    if wrote.guessed:
        totals["guess"] = len(wrote.guessed)
        head.data["guess"] = "all" if len(wrote.guessed) == len(commits) else "some"
    if shows.left_out:
        totals["left_out"] = True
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
    except (OSError, ValueError, RecursionError):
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
    commits = vault_diff.commits_between(vault, base)
    if any(not int(window.start) <= c.ts <= window.end for c in commits):
        raise LookupError(f"{vault} has a commit made outside the run, which can't be told from the run's own")
    stream = result_dir / "stream.jsonl"
    lines = stream.read_text(encoding="utf-8", errors="replace").split("\n") if stream.is_file() else []
    uses = parse_tool_uses(lines)
    if not uses:
        raise LookupError(f"no recorded session in {stream}, so what the run read is unknown")
    if any(u.ts is None for u in uses):
        raise LookupError(f"{stream} doesn't say when each call was made")
    return derive(uses, vault, window, wrote=Wrote(commits, [(base, "HEAD")]), day=day, label=EVAL_LABEL)
