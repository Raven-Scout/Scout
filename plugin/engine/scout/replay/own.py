"""Replay a run of the owner's own vault.

What the run wrote is what its own commits changed, each against its own parent. Which commits those are comes from
the run-commit ledger (:mod:`scout.changes.run_commits`), where the broker's record is exact. A commit without such a
record is the run's when the ledger's best-effort record or the commit's own subject says so, and the replay says on
screen that this is a guess. An edit of the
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

from scout import jsonl_log, paths, run_steps
from scout.changes import run_commits, store
from scout.changes.scan import lane_of
from scout.replay import saved, vault_diff
from scout.replay.derive import RunWindow, Wrote, _jsonl, derive, runs_in
from scout.replay.events import ReplayEvent
from scout.replay.privacy import Gate, mask_home
from scout.replay.transcript import NO_RESULT, ToolUse, parse_tool_uses, transcript_of

VAULT_LABEL = "your vault"  # never the vault's folder name: a replay is made to be shared
_RUN_LANES = frozenset({"briefing", "consolidation", "dreaming", "research"})
_SESSION_ID = re.compile(r"[A-Za-z0-9][A-Za-z0-9_-]{0,63}")
_RUN_ID = re.compile(r"[\w.:-]{1,120}")
_RECENT = 8


def runs_of(vault: Path) -> list[tuple[str, RunWindow]]:
    """Every run the vault's log still holds, oldest first, whether or not it ended."""
    runs = runs_in(_log(vault, run_steps.FILENAME))
    named = [(run_id, w) for run_id, w in runs if isinstance(run_id, str) and _RUN_ID.fullmatch(run_id)]
    return sorted(named, key=lambda run: run[1].start)


def _log(vault: Path, name: str) -> list[dict[str, Any]]:
    """A log's rows, oldest first, with those of the file it was moved to when it was full."""
    path = paths.logs_dir(vault) / name
    return [row for file in (jsonl_log.rotated(path), path) if file.is_file() for row in _jsonl(file)]


def _wrote(vault: Path, window: RunWindow, others: list[RunWindow]) -> Wrote:
    """The commits the run made, and which of them no exact record gives to it."""
    if not window.worked:
        return Wrote([], [])
    mode = run_commits.mode_label(window.mode)
    lane = run_commits.mode_lane(window.mode)
    lanes = _RUN_LANES if lane == "run" else {lane}
    # The record names a commit's mode, not its run. Runs of one vault wait for each other; when two of a mode did
    # overlap (its lock was taken over), a commit of that time may be either's. A run with no end isn't counted: how
    # long it went on is unknown, and a commit without the broker's exact record is a guess anyway.
    twins = [o for o in others if o.worked and o.ended and run_commits.mode_label(o.mode) == mode]
    ledger = run_commits.read()
    key = store.vault_key(vault)
    gap = any(g.vault_key == key and window.start <= g.ts.timestamp() <= window.end for g in ledger.gaps)
    found = [
        (c, ledger.commits.get(c.full), any(int(o.start) <= c.ts <= o.end for o in twins))
        for c in vault_diff.commits_during(vault, window.start, window.end)
    ]
    # Once the broker recorded a commit of the run and missed none, one it doesn't know is somebody else's.
    complete = not gap and any(row and row.by == "broker" and row.mode == mode for _, row, _ in found)
    commits, guessed = [], set()
    for commit, row, shared in found:
        if row is not None and (row.by == "worktree" or row.mode not in (mode, "unknown")):
            continue  # the owner's, or another run's
        if row is None and complete:
            continue
        named = row is not None and row.mode == mode
        if not named and lane_of(commit.subject) not in lanes and not commit.subject.startswith(f"{window.mode} ["):
            continue
        if not named or shared or (row and row.by != "broker"):  # any other record of git's is best effort
            guessed.add(commit.full)
        commits.append(commit)
    return Wrote(commits, [vault_diff.step_of(vault, c.full) for c in commits], frozenset(guessed))


def _sessions(vault: Path, run_id: str, window: RunWindow) -> list[str]:
    """The run's session ids (a run that was tried again has several), as the logs name them."""
    first = datetime.fromtimestamp(window.start, UTC).date() - timedelta(days=1)
    days = (datetime.fromtimestamp(window.end, UTC).date() - first).days + 2
    names = [f"connector-calls-{first + timedelta(days=i)}.jsonl" for i in range(min(days, 10))]
    found = [
        str(row.get("session_id") or "")
        for name in (*names, "session-tokens.jsonl")
        for row in _log(vault, name)
        if row.get("run_id") == run_id
    ]
    return [s for s in dict.fromkeys(found) if _SESSION_ID.fullmatch(s)]


def _transcripts(folder: Path, session: str) -> Iterator[Path]:
    """A session's transcript and its subagents', those a workflow started (``subagents/workflows/<run>/``) too."""
    main = folder / f"{session}.jsonl"
    if main.is_file():
        yield main
    yield from sorted((folder / session / "subagents").rglob("agent-*.jsonl"))


def _notes(folder: Path, session: str) -> Iterator[Path]:
    """What Claude Code keeps beside each subagent's transcript: one alone says that the transcript is gone."""
    yield from (folder / session / "subagents").rglob("agent-*.meta.json")


def _uses(vault: Path, run_id: str, window: RunWindow, home: Path | None) -> tuple[list[ToolUse], str]:
    """The run's tool uses, and how much of its session they come from: ``all``, ``some`` or ``none``."""
    from scout.scripts.run_cost import projects_dir, transcript_dirs

    folders = transcript_dirs(vault, projects_dir(home))
    sessions = _sessions(vault, run_id, window)
    lines: list[str] = []
    expected = {f"{session}.jsonl" for session in sessions}  # the transcripts there should be, by name
    there: set[str] = set()
    whole = True
    for session in sessions:
        for folder in folders:
            expected |= {f"{note.name.split('.', 1)[0]}.jsonl" for note in _notes(folder, session)}
            for path in _transcripts(folder, session):
                text = path.read_text(encoding="utf-8", errors="replace").split("\n")
                lines += text
                complete, started = transcript_of(text)
                whole = whole and complete
                expected |= started
                there |= {path.name, path.parent.name}  # a workflow is named by its folder
    uses = parse_tool_uses(lines)
    # A session the owner resumed later goes on in the same file. What has no time can't be placed in the run.
    inside = [u for u in uses if u.ts is not None and window.start <= u.ts <= window.end]
    inside.sort(key=lambda u: u.ts or 0.0)
    if not inside and not (there and whole):
        return inside, "none"
    whole = whole and expected <= there and all(u.ts is not None and u.error != NO_RESULT for u in uses)
    return inside, "all" if whole else "some"


def derive_own_run(
    vault: Path, run_id: str | None = None, *, home: Path | None = None, names: bool = True
) -> list[ReplayEvent]:
    """Replay events for the vault's latest finished run that made a commit, or for ``run_id``. One that was skipped
    or only waited its turn is never picked by itself. Without ``names`` the list of runs an unknown id prints shows
    each run's kind as a saved replay does."""
    from scout.config import resolve_timezone

    if not (vault / ".git").exists():
        raise LookupError(f"{vault} is not a Scout vault with a git history")
    vault_diff.check_history(vault)
    runs = runs_of(vault)
    finished = [(r, w) for r, w in runs if w.ended]
    if not finished:
        raise LookupError(f"{vault} has no finished run in its log")
    zone = resolve_timezone(vault)
    wanted = [(r, w) for r, w in reversed(finished) if run_id in (None, r)]
    if not wanted and any(r == run_id for r, _ in runs):
        raise LookupError(f"run {run_id} didn't finish: its log has no end, so there is nothing to replay")
    if not wanted:
        started = {r: datetime.fromtimestamp(w.start, zone).strftime("%Y-%m-%d %H:%M") for r, w in finished[-_RECENT:]}
        kinds = {r: w.mode if names else saved.mode_name(w.mode) for r, w in finished[-_RECENT:]}
        recent = "\n".join(f"  {r}  {started[r]}  {kinds[r]}" for r, w in reversed(finished[-_RECENT:]))
        raise LookupError(f"no finished run has that id. The latest ones:\n{recent}")
    for found, window in wanted:
        wrote = _wrote(vault, window, [w for r, w in runs if r != found])
        if not wrote.commits and run_id is None:
            continue
        uses, known = _uses(vault, found, window, home) if window.worked else ([], "all")
        gate = Gate.open(vault, [c.full for c in wrote.commits])
        day = datetime.fromtimestamp(window.start, zone).date().isoformat()
        events = derive(uses, vault, window, wrote=wrote, day=day, label=VAULT_LABEL, shows=gate, reads_known=known)
        return [ReplayEvent(e.t, e.kind, _masked(e.data)) for e in events]
    raise LookupError("no finished run in the log made a commit")


def _masked(data: dict[str, Any]) -> dict[str, Any]:
    return {key: mask_home(value) if isinstance(value, str) else value for key, value in data.items()}
