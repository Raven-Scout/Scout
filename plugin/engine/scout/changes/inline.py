"""``inline-comment`` engagement rows, derived from git on every read and never written anywhere.

The owner leaves a comment in a vault file by adding a line with ``//==<<`` or ``scout: user:``, then commits it in
an interactive session. Git already holds that fact, so a reader asks git instead of trusting a log a run could write.
One row per interactive commit, however many marker lines it adds. A commit the run-commit ledger says a run made is
never interactive, whatever its subject says (:func:`scout.changes.scan.lane_of`), so a run can't forge the owner's
feedback by committing marker lines under an unprefixed subject. Nor is a delegate-inbox commit (``inbox: …``, the
``inbox`` lane): an agent's text the owner accepted is the agent's words, not the owner's comment.

Two git calls keep this cheap on a vault with thousands of run commits a year: a listing of the window's commits over
Markdown files (no diffs), then the ``-U0`` diffs of just the interactive ones. With a commit cache
(scout.changes.commit_cache) a commit's diff is read once: whether it adds a marker never changes, while which lane it
is in is read from the ledger every time. Diffs are read as text with no textconv or external diff, so the vault's own
(run-writable) ``.gitattributes`` can't change what a commit is remembered to have added. :class:`InlineSource`
lists a vault once for several windows ending at the same time (``scoutctl changes snapshot`` asks for two). A
timeout is said on stderr once per process ("inline comments not counted: git timed out"), never silently read as no
comments.

A commit counts by its author time, inside a listing of committer times a day wider each side, so a listing of a wider
window holds every commit a narrower one would whenever a commit's committer time is not earlier than its author time
(git sets it so; only a forged date breaks it)."""

from __future__ import annotations

import sys
from datetime import datetime, timedelta
from pathlib import Path
from typing import TYPE_CHECKING

from scout.changes.models import Signal
from scout.changes.scan import _git_timed, _Runs, lane_of

if TYPE_CHECKING:
    from scout.changes.commit_cache import CommitCache

MARKERS = ("//==<<", "scout: user:")
# The owner's comments live in vault notes: git reads Markdown files only.
PATHSPEC = ("*.md",)
# Commits per diff call, so a big window stays under ARG_MAX and the timeout.
DIFF_CHUNK = 200
TIMEOUT_WARNING = "inline comments not counted: git timed out"
_RS, _US = "\x1e", "\x1f"
# git's own date filters use the committer date; the exact author-date window is applied below.
_SLACK = timedelta(days=1)
_warned = False


def _adds_marker(patch: str) -> bool:
    """True when a ``-U0`` patch has an added content line holding a marker (never a ``+++`` file header)."""
    in_hunk = False
    for line in patch.split("\n"):
        if line.startswith("diff --git "):
            in_hunk = False
        elif line.startswith("@@"):
            in_hunk = True
        elif in_hunk and line.startswith("+") and any(m in line for m in MARKERS):
            return True
    return False


def _timed_out() -> list[Signal]:
    global _warned
    if not _warned:
        _warned = True
        print(TIMEOUT_WARNING, file=sys.stderr)
    return []


def inline_comments(
    vault: Path,
    *,
    since: datetime,
    now: datetime,
    runs: _Runs | None = None,
    cache: CommitCache | None = None,
) -> list[Signal]:
    """One ``inline-comment`` signal (surface ``kb``, ref = the commit sha, ts = its author time) per
    interactive-lane commit in ``[since, now]`` that adds a marker line to a Markdown file. ``[]`` when git can't be
    read (warned on stderr once when it timed out). ``runs`` is the run-commit ledger, read here when not given;
    ``cache`` keeps each commit's marker check (the answer is the same without it)."""
    found = _marked(vault, since=since, now=now, runs=runs, cache=cache)
    return [] if found is None else _within(found, since, now)


def _within(found: list[Signal], since: datetime, now: datetime) -> list[Signal]:
    return [s for s in found if since <= s.ts <= now]


class InlineSource:
    """:func:`inline_comments` of one vault for windows ending at ``now``: git is listed once, for the widest window
    asked so far (``floor`` at the least), and a narrower window is that listing's commits in its range."""

    def __init__(
        self,
        vault: Path,
        *,
        now: datetime,
        floor: datetime | None = None,
        runs: _Runs | None = None,
        cache: CommitCache | None = None,
    ) -> None:
        self.vault, self.now, self.floor, self.runs, self.cache = vault, now, floor, runs, cache
        self._since: datetime | None = None
        self._found: list[Signal] | None = None

    def share_ledger(self, vault: Path, runs: _Runs) -> None:
        """Read the lanes from ``runs`` (a report's own ledger read) when it is this vault's and none was given."""
        if self.runs is None and vault == self.vault:
            self.runs = runs

    def comments(self, *, since: datetime, now: datetime) -> list[Signal]:
        if now != self.now:
            return inline_comments(self.vault, since=since, now=now, runs=self.runs, cache=self.cache)
        if self._since is None or since < self._since:
            self._since = since if self.floor is None else min(since, self.floor)
            self._found = _marked(self.vault, since=self._since, now=now, runs=self.runs, cache=self.cache)
        return [] if self._found is None else _within(self._found, since, now)


def _marked(
    vault: Path, *, since: datetime, now: datetime, runs: _Runs | None, cache: CommitCache | None
) -> list[Signal] | None:
    """The window's inline comments, in git's listing order; None when git timed out (said on stderr) and ``[]``
    when it couldn't be read otherwise."""
    from scout.changes.commit_cache import MISSING
    from scout.changes.scan import failures

    listing, timed_out = _git_timed(
        vault,
        "log",
        "--no-merges",
        f"--since={(since - _SLACK).isoformat()}",
        f"--until={(now + _SLACK).isoformat()}",
        f"--format={_RS}%H{_US}%aI{_US}%s",
        "--",
        *PATHSPEC,
    )
    if timed_out:
        _timed_out()
        return None
    stamps: dict[str, datetime] = {}
    ledger: _Runs | None = runs
    for rec in (listing or "").split(_RS):
        try:
            sha, stamp, subject = rec.strip("\n").split(_US, 2)
            ts = datetime.fromisoformat(stamp)
        except ValueError:  # the empty lead record, or one that doesn't parse
            continue
        if not (since <= ts <= now and lane_of(subject) == "interactive"):
            continue
        # The ledger only ever moves a commit out of the interactive lane, so it is read for these commits alone.
        if ledger is None:
            ledger = _Runs(vault)
        if lane_of(subject, ledger.get(sha)) == "interactive":
            stamps[sha] = ts
    marks: dict[str, bool] = {}
    for sha in stamps:
        got = cache.get("inline", sha) if cache is not None else MISSING
        if isinstance(got, bool):
            marks[sha] = got
    shas = [sha for sha in stamps if sha not in marks]
    for i in range(0, len(shas), DIFF_CHUNK):
        chunk = shas[i : i + DIFF_CHUNK]
        before = failures()
        raw, timed_out = _git_timed(
            vault,
            "log",
            "--no-walk=unsorted",
            "-G//==<<|scout: user:",
            f"--format={_RS}%H",
            "-p",
            "--no-ext-diff",
            "--no-textconv",
            "--text",
            "-U0",
            *chunk,
            "--",
            *PATHSPEC,
        )
        if timed_out:
            _timed_out()
            return None
        for rec in (raw or "").split(_RS):
            sha, _, patch = rec.partition("\n")
            if sha in stamps and _adds_marker(patch):
                marks[sha] = True
        for sha in chunk:
            marks.setdefault(sha, False)
            if cache is not None and failures() == before:
                cache.put("inline", sha, marks[sha])
    return [Signal(ts=ts, kind="inline-comment", surface="kb", ref=sha) for sha, ts in stamps.items() if marks[sha]]


def merge_inline(signals: list[Signal], extra: list[Signal]) -> list[Signal]:
    """``signals`` plus each of ``extra`` whose ``(kind, ref)`` they don't already hold, so a stored row for the same
    commit never counts twice."""
    held = {(s.kind, s.ref) for s in signals}
    return [*signals, *(s for s in extra if (s.kind, s.ref) not in held)]
