"""Resuming a scheduled run that died after its first commit, instead of starting it again from the top (#937).

A run that fails midway has often already committed part of its work. Started again from the top, it would redo that
work; not started again, the rest is lost until the next slot. So when an attempt fails and the run's window already
has commits, the retry wrapper (``claude-with-retry.sh``) asks ``scoutctl run-failure resume``, after
``scoutctl run-failure judge`` (:mod:`scout.run_failure`) has given the attempt's verdict:

- **resume**: run the session once more, with its own prompt plus a note that lists those commits and says not to
  redo them (:func:`resume_prompt`). At most once a run (:data:`MAX_RESUMES`), and it may take the run one attempt past
  the retry cap;
- **stop**: the run has commits and was resumed already. It is not started again from the top, which would redo them;
- **none**: no opinion (no commits, resuming off, retries off, or a failure another attempt can't fix). The verdict
  decides alone, exactly as without this module.

:func:`decide` is pure: its inputs are the verdict, the run's commit count and how often it was resumed, so a
scheduler that finds a dead run later can ask the same question (#1181).

"Commits in the run's window" is a time window on the vault's history (``git log --since/--until``), from when the
run's agent call started until now. A commit something else makes in that window is listed too; the prompt tells the
run to read the commits before going on.
"""

from __future__ import annotations

import enum
import subprocess
import time
from collections.abc import Sequence
from dataclasses import dataclass
from pathlib import Path

from scout.plural import count
from scout.run_failure import Verdict

MAX_RESUMES = 1  # a run is resumed at most once
# Someone stopped the attempt: HUP, INT, KILL, TERM (#1076 ends a run on HUP/INT/TERM). Never resumed.
SIGNAL_EXITS = frozenset({129, 130, 137, 143})
# Verdicts another attempt can't get past, whatever the run committed (scout.run_failure.claude_rules).
_NOT_RESUMABLE_WHY = frozenset({"ok", "login_rejected", "usage_limit", "budget", "timeout", "no_engine"})
# A failure the verdict doesn't retry, but that a run with commits is resumed from: a crash nothing names, and a
# network error that isn't the CLI's own line.
_RESUMABLE_STOPS = frozenset({"unknown", "network"})
RESUME_STEP = "resume"  # the run-events.jsonl step a resume or a stop is recorded as
MAX_LISTED_COMMITS = 30
_GIT_TIMEOUT_S = 20


class Action(enum.StrEnum):
    RESUME = "resume"  # run the session again, from its commits
    STOP = "stop"  # no further attempt: it would redo the commits
    NONE = "none"  # the verdict decides alone


@dataclass(frozen=True)
class Decision:
    action: Action
    reason: str  # resume | resumed_once | no_commits | resume_off | retries_off | not_resumable
    why: str


def resumable(verdict: Verdict, exit_code: int) -> bool:
    """Whether a run that failed this way, with commits, may be continued from them."""
    if exit_code == 0 or exit_code in SIGNAL_EXITS or verdict.why in _NOT_RESUMABLE_WHY:
        return False
    return verdict.retry or verdict.failure_class in _RESUMABLE_STOPS


def decide(
    verdict: Verdict,
    *,
    exit_code: int,
    commits: int | None,
    resumed: int = 0,
    max_attempts: int,
    enabled: bool = True,
) -> Decision:
    """What follows a failed attempt, as far as the run's commits go.

    ``commits``: the commits in the run's window so far, None when they couldn't be counted. ``resumed``: how often
    the run was resumed already. ``max_attempts``: the wrapper's cap; 1 means retries are off, and so is resuming.
    """
    if not enabled:
        return Decision(Action.NONE, "resume_off", "resuming is off (SCOUT_RETRY_RESUME=0)")
    if not commits:
        return Decision(Action.NONE, "no_commits", "the run made no commits to continue from")
    if max_attempts <= 1:
        return Decision(Action.NONE, "retries_off", "retries are off (SCOUT_RETRY_MAX=1 or SCOUT_RETRY_DISABLE=1)")
    if not resumable(verdict, exit_code):
        return Decision(Action.NONE, "not_resumable", "another attempt can't get past this failure")
    if resumed >= MAX_RESUMES:
        return Decision(Action.STOP, "resumed_once", "the run was resumed once already")
    return Decision(Action.RESUME, "resume", f"{count(commits, 'commit')} made before it stopped")


def _plausible_start(started: int, until: int) -> bool:
    # git's approxidate never errors: an unparseable or tiny --since silently means "now" (run-outcome.sh's
    # measure_commits checks the same bound for the same reason, #237).
    return 1_000_000_000 < started <= until


def commits_since(vault: Path, started: int, *, until: int | None = None) -> list[tuple[str, str]] | None:
    """The commits in ``vault`` between ``started`` and ``until`` (epoch seconds), newest first, as (short sha,
    subject); None when they can't be counted (no git, no repo, an implausible start)."""
    end = until if until is not None else int(time.time())
    if not _plausible_start(started, end) or not vault.is_dir():
        return None
    try:
        out = subprocess.run(
            ["git", "-C", str(vault), "log", f"--since=@{started}", f"--until=@{end}", "--format=%h%x09%s"],
            capture_output=True,
            text=True,
            timeout=_GIT_TIMEOUT_S,
            check=False,
        )
    except (OSError, subprocess.SubprocessError):
        return None
    if out.returncode != 0:
        return None
    rows: list[tuple[str, str]] = []
    for line in out.stdout.splitlines():
        sha, _, subject = line.partition("\t")
        if sha:
            rows.append((sha, subject.strip()))
    return rows


def resume_prompt(prompt: str, commits: Sequence[tuple[str, str]], cause: str) -> str:
    """The run's own prompt, then a note: an earlier attempt stopped after these commits; don't redo them.

    Appended, never prepended: a runner's prompt may open with a command the CLI reads first.
    """
    listed = [f"- {sha} {subject}"[:200] for sha, subject in commits[:MAX_LISTED_COMMITS]]
    if len(commits) > MAX_LISTED_COMMITS:
        listed.append(f"- … and {count(len(commits) - MAX_LISTED_COMMITS, 'older commit')}")
    return (
        f"{prompt.rstrip()}\n\n"
        "---\n"
        "RESUMING THIS RUN. An earlier attempt of this same run stopped before it finished "
        f"(cause: {cause}) after it had already made these commits:\n"
        + "\n".join(listed)
        + "\n\nThat work is done. Do not redo, revert or re-commit it. Read those commits first "
        "(`git show --stat <sha>`) to see how far the run got, then carry on with only what is left. "
        "If they show the run's work is already complete, finish the run's usual wrap-up without new "
        "commits, and do not send a message the earlier attempt already sent.\n"
    )


def record(vault: Path | None, verdict: Verdict, d: Decision, *, attempt: int, commits: int | None) -> bool:
    """A start and an end row of step ``resume`` in run-events.jsonl (#941), stamped with the run's id."""
    from scout import run_steps

    now = run_steps.now_ms()
    tags = {
        "attempt": attempt,
        "action": str(d.action),
        "reason": d.reason,
        "failure_class": verdict.failure_class,
        "why": verdict.why,
        "commits": commits,
    }
    started = run_steps.emit(vault, run_steps.EVENT_START, RESUME_STEP, now, **tags)
    ended = run_steps.emit(vault, run_steps.EVENT_END, RESUME_STEP, now, status="ok", duration_ms=0, **tags)
    return started and ended


__all__ = [
    "MAX_LISTED_COMMITS",
    "MAX_RESUMES",
    "RESUME_STEP",
    "SIGNAL_EXITS",
    "Action",
    "Decision",
    "commits_since",
    "decide",
    "record",
    "resumable",
    "resume_prompt",
]
