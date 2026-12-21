"""Replay a run of the owner's own vault.

What the run wrote is what its own commits changed, each against its own parent. Which commits those are comes from
the run-commit ledger (:mod:`scout.changes.run_commits`), where the broker's record is exact. For a commit that has no
such record, the subject the run gave it decides, and the replay says on screen that this is a guess. An edit of the
owner's that was still uncommitted when the run committed the same file is in the run's commit, and can't be told
apart.

Only what may leave the vault is shown (:mod:`scout.replay.privacy`).
"""

from __future__ import annotations

import re
from collections.abc import Iterator
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

from scout.changes import run_commits, store
from scout.changes.scan import lane_of
from scout.replay import vault_diff
from scout.replay.derive import RunWindow, Wrote, _jsonl, derive, finished_runs
from scout.replay.events import ReplayEvent
from scout.replay.privacy import Gate, mask_home
from scout.replay.transcript import ToolUse, parse_tool_uses

VAULT_LABEL = "your vault"  # never the vault's folder name: a replay is made to be shared
_RUN_LANES = frozenset({"briefing", "consolidation", "dreaming", "research"})
_SESSION_ID = re.compile(r"[A-Za-z0-9][A-Za-z0-9_-]{0,63}")
_RUN_ID = re.compile(r"[\w.:-]{1,120}")
_RECENT = 8


def runs_of(vault: Path) -> list[tuple[str, RunWindow]]:
    """Every finished run the vault's log still holds, oldest first."""
    logs = vault / ".scout-logs"
    rows = [r for name in ("run-events.jsonl.1", "run-events.jsonl") for r in _rows(logs / name)]
    named = [(run_id, w) for run_id, w in finished_runs(rows) if isinstance(run_id, str) and _RUN_ID.fullmatch(run_id)]
    return sorted(named, key=lambda run: run[1].start)


def _rows(path: Path) -> list[dict[str, Any]]:
    return _jsonl(path) if path.is_file() else []


def _wrote(vault: Path, window: RunWindow, others: list[RunWindow]) -> Wrote:
    """The commits the run made, and which of them only their subject vouches for."""
    lane = run_commits.mode_lane(window.mode)
    lanes = _RUN_LANES if lane == "run" else {lane}
    # Runs of one vault wait for each other; if two of a kind did overlap, their record doesn't say which made what.
    shared = any(
        o.start <= window.end and window.start <= o.end and run_commits.mode_lane(o.mode) == lane for o in others
    )
    ledger = run_commits.read()
    key = store.vault_key(vault)
    gap = any(g.vault_key == key and window.start <= g.ts.timestamp() <= window.end for g in ledger.gaps)
    commits = []
    exact: set[str] = set()
    guessed: set[str] = set()
    for commit in vault_diff.commits_during(vault, window.start, window.end):
        row = ledger.commits.get(commit.full)
        if row is not None and row.by == "worktree":
            continue  # the owner's
        if row is not None and row.by == "broker" and row.mode != "unknown":
            if row.mode != run_commits.mode_label(window.mode):
                continue  # another run's
            (guessed if shared else exact).add(commit.full)
        elif lane_of(commit.subject) in lanes or commit.subject.startswith(f"{window.mode} ["):
            guessed.add(commit.full)
        else:
            continue
        commits.append(commit)
    if exact and not gap:  # the record is complete, so a commit it lacks is somebody else's
        commits = [c for c in commits if c.full in exact]
        guessed = set()
    return Wrote(commits, [vault_diff.step_of(vault, c.full) for c in commits], frozenset(guessed))


def _sessions(vault: Path, run_id: str, window: RunWindow) -> list[str]:
    """The run's session ids (a run that was tried again has several), as the logs name them."""
    logs = vault / ".scout-logs"
    first = datetime.fromtimestamp(window.start, UTC).date() - timedelta(days=1)
    days = (datetime.fromtimestamp(window.end, UTC).date() - first).days + 2
    names = [f"connector-calls-{first + timedelta(days=i)}.jsonl" for i in range(min(days, 10))]
    found = [
        str(row.get("session_id") or "")
        for name in (*names, "session-tokens.jsonl.1", "session-tokens.jsonl")
        for row in _rows(logs / name)
        if row.get("run_id") == run_id
    ]
    return [s for s in dict.fromkeys(found) if _SESSION_ID.fullmatch(s)]


def _transcripts(folder: Path, session: str) -> Iterator[Path]:
    """A session's transcript and its subagents'."""
    main = folder / f"{session}.jsonl"
    if main.is_file():
        yield main
    yield from sorted((folder / session / "subagents").glob("*.jsonl"))


def _uses(vault: Path, run_id: str, window: RunWindow, home: Path | None) -> tuple[list[ToolUse], str]:
    """The run's tool uses, and how much of its session they come from: ``all``, ``some`` or ``none``."""
    from scout.scripts.run_cost import projects_dir, transcript_dirs

    folders = transcript_dirs(vault, projects_dir(home))
    sessions = _sessions(vault, run_id, window)
    lines: list[str] = []
    whole = 0
    for session in sessions:
        files = [path for folder in folders for path in _transcripts(folder, session)]
        whole += any(path.name == f"{session}.jsonl" for path in files)
        for path in files:
            lines += path.read_text(encoding="utf-8", errors="replace").split("\n")
    uses = parse_tool_uses(lines)
    # A session the owner resumed later goes on in the same file. What has no time can't be placed in the run.
    inside = [u for u in uses if u.ts is not None and window.start <= u.ts <= window.end]
    inside.sort(key=lambda u: u.ts or 0.0)
    if not whole:
        return inside, "some" if inside else "none"
    return inside, "all" if whole == len(sessions) and all(u.ts is not None for u in uses) else "some"


def derive_own_run(vault: Path, run_id: str | None = None, *, home: Path | None = None) -> list[ReplayEvent]:
    """Replay events for the vault's latest finished run that made a commit, or for ``run_id``."""
    from scout.config import resolve_timezone

    if not (vault / ".git").exists():
        raise LookupError(f"{vault} is not a Scout vault with a git history")
    vault_diff.check_history(vault)
    runs = runs_of(vault)
    if not runs:
        raise LookupError(f"{vault} has no finished run in its log")
    zone = resolve_timezone(vault)
    wanted = [(r, w) for r, w in reversed(runs) if run_id in (None, r)]
    if not wanted:
        started = {r: datetime.fromtimestamp(w.start, zone).strftime("%Y-%m-%d %H:%M") for r, w in runs[-_RECENT:]}
        recent = "\n".join(f"  {r}  {started[r]}  {w.mode}" for r, w in reversed(runs[-_RECENT:]))
        raise LookupError(f"no finished run has that id. The latest ones:\n{recent}")
    for found, window in wanted:
        wrote = _wrote(vault, window, [w for r, w in runs if r != found])
        if not wrote.commits and run_id is None:
            continue
        uses, known = _uses(vault, found, window, home)
        gate = Gate.open(vault, [c.full for c in wrote.commits])
        day = datetime.fromtimestamp(window.start, zone).date().isoformat()
        events = derive(uses, vault, window, wrote=wrote, day=day, label=VAULT_LABEL, shows=gate, reads_known=known)
        return [ReplayEvent(e.t, e.kind, _masked(e.data)) for e in events]
    raise LookupError("no finished run in the log made a commit")


def _masked(data: dict[str, Any]) -> dict[str, Any]:
    return {key: mask_home(value) if isinstance(value, str) else value for key, value in data.items()}
