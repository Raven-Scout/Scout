"""Resuming a scheduled run that died after its first commit, instead of starting it again from the top (#937).

A run that fails midway has often already committed part of its work. Started again from the top, it would redo that
work; not started again, the rest is lost until the next slot. So when an attempt fails and the run has commits, the
retry wrapper (``claude-with-retry.sh``) asks ``scoutctl run-failure resume``, after ``scoutctl run-failure judge``
(:mod:`scout.run_failure`) has given the attempt's verdict:

- **resume**: run the session once more, with its own prompt plus a note the wrapper writes, which names those commits
  by sha and says not to redo them. At most once a run (:data:`MAX_RESUMES`), and it may take the run one attempt past
  the retry cap;
- **stop**: the run has commits and was resumed already. It is not started again from the top, which would redo them;
- **none**: no opinion (no commits, resuming off, retries off, a failure another attempt can't get past, or an
  attempt that ended before its session, unless the broker's record shows commits of the run's own). The
  verdict decides alone, exactly as without this module.

:func:`decide` is pure: its inputs are the verdict, the run's commit count, whether those commits are surely its own,
and how often it was resumed, so a scheduler that finds a dead run later can ask the same question (#1181).

**Whose commits.** The run's own, from the run-commit ledger (:func:`scout.changes.run_commits.broker_commits`): what
its broker committed, which only the broker records. A run with no broker (no tightened profile, a commit the broker
couldn't name) falls back to a time window on the vault's history, from the first attempt's start until now, which can
take in the owner's commits, the app's or a rebase's: the note then says so (:attr:`Commits.exact`).

Nothing here puts a commit's subject anywhere: the note names shas and points to ``scoutctl kb delta``, which labels
what the run may read.
"""

from __future__ import annotations

import enum
import re
import subprocess
import time
from dataclasses import dataclass
from pathlib import Path

from scout.plural import count
from scout.run_failure import Verdict

MAX_RESUMES = 1  # a run is resumed at most once
# Someone stopped the attempt: HUP, INT, KILL, TERM (#1076 ends a run on HUP/INT/TERM). Never resumed.
SIGNAL_EXITS = frozenset({129, 130, 137, 143})
# Verdicts another attempt can't get past, whatever the run committed (scout.run_failure): a login that was rejected
# (Claude's, or another CLI's that couldn't sign in), a limit, the budget, the run's timeout, no engine, and what no
# session gets past (the turn cap, no credit, a prompt too long, a bad model).
_NOT_RESUMABLE_WHY = frozenset(
    {"ok", "login_rejected", "runtime_login", "usage_limit", "budget", "timeout", "no_engine", "permanent"}
)
# A run on a model server on this machine that stopped on a line its server printed and isn't retried (a 401, a
# limit): the same server answers the same way at once, so it isn't resumed either. One that is retried is.
_LOCAL_SERVER_WHY = "local_server"
# A failure the verdict doesn't retry, but that a run with commits is resumed from: a crash nothing names, and a
# network error that isn't the CLI's own line.
_RESUMABLE_STOPS = frozenset({"unknown", "network"})
# The attempt ended before a session began (the sign-in race, the organization's settings, the start timeout), so
# commits that only landed meanwhile are somebody else's: the run starts over, and the schedule may offer its slot
# again (schedule_tick.REOFFER_FAILURES), which it doesn't for a resumed run.
_NO_SESSION_WHY = frozenset({"auth_race", "org_settings", "start_timeout"})
RESUME_STEP = "resume"  # the run-events.jsonl step a resume or a stop is recorded as
MAX_LISTED_COMMITS = 30  # shas the note lists; kb delta shows them all
MAX_COMMIT_COUNT = 999  # the most commits any line or row says
_GIT_TIMEOUT_S = 20
_SHA_RE = re.compile(r"[0-9a-f]{40}|[0-9a-f]{64}")
_CLASS_RE = re.compile(r"[a-z][a-z_]{0,40}")


class Action(enum.StrEnum):
    RESUME = "resume"  # run the session again, from its commits
    STOP = "stop"  # no further attempt: it would redo the commits
    NONE = "none"  # the verdict decides alone


@dataclass(frozen=True)
class Decision:
    action: Action
    reason: str  # resume | resumed_once | no_commits | resume_off | retries_off | not_resumable | no_session
    why: str


@dataclass(frozen=True)
class Commits:
    """The run's commits, oldest first, as full shas. ``exact``: its broker's record names them all; otherwise they
    are the commits that landed in the vault while it ran, some maybe not its own."""

    shas: tuple[str, ...]
    exact: bool


def resumable(verdict: Verdict, exit_code: int) -> bool:
    """Whether a run that failed this way, with commits, may be continued from them."""
    if exit_code == 0 or exit_code in SIGNAL_EXITS or verdict.why in _NOT_RESUMABLE_WHY:
        return False
    if verdict.why == _LOCAL_SERVER_WHY and not verdict.retry:
        return False
    return verdict.retry or verdict.failure_class in _RESUMABLE_STOPS


def decide(
    verdict: Verdict,
    *,
    exit_code: int,
    commits: int | None,
    resumed: int = 0,
    max_attempts: int,
    exact: bool = False,
    enabled: bool = True,
) -> Decision:
    """What follows a failed attempt, as far as the run's commits go.

    ``commits``: the run's commits so far, None when they couldn't be counted. ``resumed``: how often the run was
    resumed already. ``max_attempts``: the wrapper's cap; 1 means retries are off, and so is resuming. ``exact``: the
    commits are the run's own (:attr:`Commits.exact`).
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
    if verdict.why in _NO_SESSION_WHY and not exact:
        return Decision(
            Action.NONE, "no_session", "the attempt ended before its session, so the commits aren't its own"
        )
    return Decision(Action.RESUME, "resume", f"{count(min(commits, MAX_COMMIT_COUNT), 'commit')} before it stopped")


def _plausible_start(started: int, until: int) -> bool:
    # git's approxidate never errors: an unparseable or tiny --since silently means "now" (run-outcome.sh's
    # measure_commits checks the same bound for the same reason, #237).
    return 1_000_000_000 < started <= until


def _git(vault: Path, *args: str) -> str | None:
    try:
        out = subprocess.run(
            ["git", "-C", str(vault), *args], capture_output=True, text=True, timeout=_GIT_TIMEOUT_S, check=False
        )
    except (OSError, subprocess.SubprocessError):
        return None
    return out.stdout if out.returncode == 0 else None


def commits_since(vault: Path, started: int, *, until: int | None = None) -> tuple[str, ...] | None:
    """The commits in ``vault`` between ``started`` and ``until`` (epoch seconds), oldest first, as full shas; None
    when they can't be counted (no git, no repo, an implausible start)."""
    end = until if until is not None else int(time.time())
    if not _plausible_start(started, end) or not vault.is_dir():
        return None
    out = _git(vault, "log", "--reverse", f"--since=@{started}", f"--until=@{end}", "--format=%H")
    if out is None:
        return None
    return tuple(s for s in out.split() if _SHA_RE.fullmatch(s))


def run_commits(vault: Path, started: int, broker_run: str = "") -> Commits | None:
    """The run's commits: its broker's exact record when there is one
    (:func:`scout.changes.run_commits.broker_commits`), else the window since ``started``. None when neither can say."""
    from scout.changes import run_commits as ledger

    try:
        exact = ledger.broker_commits(vault, broker_run)
    except Exception:  # noqa: BLE001 - an unreadable ledger is no record: the window, worded as such
        exact = None
    if exact is not None:
        return Commits(exact, True)
    window = commits_since(vault, started)
    return None if window is None else Commits(window, False)


def since_of(vault: Path, commits: Commits) -> str:
    """What ``scoutctl kb delta --since`` takes to show these commits: the oldest one's parent, as a full sha (its
    ``--since`` is the commits after it). "" when it has none, or git can't say."""
    if not commits.shas:
        return ""
    out = _git(vault, "rev-parse", "--verify", "--quiet", f"{commits.shas[0]}^")
    sha = (out or "").strip()
    return sha if _SHA_RE.fullmatch(sha) else ""


def record(vault: Path | None, *, event: str, failure_class: str, why: str, attempt: int, commits: int | None) -> bool:
    """A start and an end row of step ``resume`` in run-events.jsonl (#941), stamped with the run's id. ``event``:
    ``resume`` (written as the resumed attempt starts) or ``stop``."""
    from scout import run_steps

    now = run_steps.now_ms()
    tags = {
        "attempt": attempt,
        "action": event,
        "failure_class": failure_class if _CLASS_RE.fullmatch(failure_class) else "unknown",
        "why": why if _CLASS_RE.fullmatch(why) else "unknown",
        "commits": None if commits is None else min(max(commits, 0), MAX_COMMIT_COUNT),
    }
    started = run_steps.emit(vault, run_steps.EVENT_START, RESUME_STEP, now, **tags)
    ended = run_steps.emit(vault, run_steps.EVENT_END, RESUME_STEP, now, status="ok", duration_ms=0, **tags)
    return started and ended


# --- the record run-outcome.sh reads: in the owner's state folder, which no session can write -------------------------

_RESUME_SUFFIX = ".resume.json"


def _resume_name(vault: Path, log: Path) -> str:
    from scout import run_failure

    return run_failure._file_name(vault, log).removesuffix(".json") + _RESUME_SUFFIX


def remember(vault: Path, log: Path, commits: int, *, now: int | None = None) -> bool:
    """Keep "this run was resumed from ``commits`` commits" beside the wrapper's verdict (scout.run_failure.store_path),
    for run-outcome.sh. Written by the wrapper as the resumed attempt starts; False when it can't be."""
    import json

    from scout import run_failure, safe_write

    entry = {
        "schema": run_failure.STORE_SCHEMA,
        "at": int(time.time()) if now is None else now,
        "log": log.name,
        "commits": min(max(commits, 0), MAX_COMMIT_COUNT),
    }
    try:
        base, parts = run_failure._store_folder()
        with safe_write.nofollow_dir(base, parts, create=True, mode=0o700) as fd:
            if fd is None:  # pragma: no cover - create=True makes it or raises
                return False
            data = (json.dumps(entry) + "\n").encode()
            safe_write.atomic_write_bytes_at(fd, _resume_name(vault, log), data, mode=0o600)
    except (OSError, RuntimeError):
        return False
    return True


def recalled(vault: Path, log: Path, *, started: int, now: int | None = None) -> int | None:
    """How many commits this run was resumed from, by the wrapper's record; None when it wasn't (or the record is
    another run's: another log, or from before ``started``)."""
    import json

    from scout import run_failure, safe_write

    try:
        base, parts = run_failure._store_folder()
        with safe_write.nofollow_dir(base, parts) as fd:
            if fd is None:
                return None
            with safe_write.open_read(_resume_name(vault, log), dir_fd=fd) as f:
                data = json.loads(f.read().decode("utf-8"))
    except (OSError, RuntimeError, ValueError):
        return None
    if not isinstance(data, dict) or data.get("schema") != run_failure.STORE_SCHEMA or data.get("log") != log.name:
        return None
    at, commits = data.get("at"), data.get("commits")
    latest = (int(time.time()) if now is None else now) + 60
    if not isinstance(at, int) or not isinstance(commits, int) or isinstance(at, bool) or isinstance(commits, bool):
        return None
    if not 0 < started <= at <= latest or commits < 1:
        return None
    return min(commits, MAX_COMMIT_COUNT)


__all__ = [
    "MAX_COMMIT_COUNT",
    "MAX_LISTED_COMMITS",
    "MAX_RESUMES",
    "RESUME_STEP",
    "SIGNAL_EXITS",
    "Action",
    "Commits",
    "Decision",
    "commits_since",
    "decide",
    "recalled",
    "record",
    "remember",
    "resumable",
    "run_commits",
    "since_of",
]
