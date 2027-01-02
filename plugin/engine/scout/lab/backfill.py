"""The ``Evidence:`` bullet of past findings, from git (``lab sources backfill``).

A ``research run`` entry written without one usually went into a commit that also changed the notes behind it. The
commit that added the entry's heading is found, and of the files it changed, those the thread's Evidence names are
the entry's notes. Nothing is guessed: the timeline must have been there before that commit, without the heading, and
the commit must have added no other run's heading to it and taken none out. One to :data:`MOST` notes are written; a
normal thread's private notes are left out first, and only counted. :func:`plan` reads; :func:`apply` writes the
bullet and nothing else, only where the timeline then reads back with it, and makes no commit.
"""

from __future__ import annotations

import re
from collections import Counter
from collections.abc import Iterator
from dataclasses import dataclass, field, replace
from pathlib import Path
from typing import Literal

from scout.errors import LabError
from scout.kb.git_io import git
from scout.kb.wikilinks import split_target
from scout.lab import ops, paths
from scout.lab.model import Thread
from scout.lab.parser import fenced, parse_timeline

MOST = 3
_TAG = "research run"
# Any line meant as an Evidence bullet, whether or not the parser reads it as one (fenced, ``*``).
_EVIDENCE_LINE = re.compile(r"\s*[-*]\s+(\*\*)?Evidence(\*\*)?:")


@dataclass(frozen=True)
class Match:
    slug: str
    stamp: str
    notes: tuple[str, ...]  # the link names to write, as the thread's Evidence rows spell them
    private: int  # private notes left out of a normal thread's entry
    state: Literal["write", "none", "many"]
    entry: tuple[str, ...] = field(default=(), repr=False)  # its lines when planned: an edited entry is skipped


@dataclass(frozen=True)
class _Entry:
    stamp: str
    lines: tuple[str, ...]  # the heading up to the next entry, without trailing blank lines
    has_evidence: bool
    insert_at: int  # the index, in the file's lines, the new bullet goes before


def _entries(text: str) -> Iterator[_Entry]:
    """The timeline's ``research run`` entries, placed in ``text.split("\\n")``."""
    lines = [line.rstrip("\r") for line in text.removeprefix("\ufeff").split("\n")]
    in_fence = fenced(lines)
    heads = [i for i, line in enumerate(lines) if not in_fence[i] and parse_timeline(line)]
    for start, end in zip(heads, [*heads[1:], len(lines)], strict=True):
        head = parse_timeline(lines[start])[0]
        if head.tag != _TAG:
            continue
        span = lines[start:end]
        while not span[-1].strip():
            span.pop()
        # The bullet goes after the last one above any other heading, and after the lines that one runs on to.
        inside = range(start + 1, start + len(span))
        stop = next((i for i in inside if not in_fence[i] and lines[i].startswith("#")), inside.stop)
        at = max((i for i in range(start + 1, stop) if not in_fence[i] and lines[i].startswith("- ")), default=start)
        at += 1
        while at < stop:
            line, indented = lines[at], lines[at].startswith((" ", "\t"))
            if in_fence[at]:
                if line.strip() and not indented:
                    break
            elif not line.strip():  # the bullet goes on past a blank line only into an indented one
                if not next((x for x in lines[at:stop] if x.strip()), "").startswith((" ", "\t")):
                    break
            at += 1
        has_evidence = any(_EVIDENCE_LINE.match(line) for line in span)
        yield _Entry(head.stamp, tuple(span), has_evidence, at)


def _read(path: Path) -> str:
    try:
        return path.read_bytes().decode("utf-8")
    except (OSError, UnicodeDecodeError) as exc:
        raise LabError(f"cannot read {path}: {exc.__class__.__name__}") from None


def _git(vault: Path, *args: str) -> str:
    proc = git(vault, *args, check=False)
    if proc.returncode != 0:
        raise LabError(f"cannot read the vault's git history (git {args[0]}): {proc.stderr.strip()}")
    return proc.stdout


def _headings(vault: Path, rev: str, rel: str) -> Counter[str] | None:
    """The stamps of the timeline's run headings at ``rev``, or None when it wasn't there."""
    if not _git(vault, "ls-tree", rev, "--", rel):
        return None
    return Counter(e.stamp for e in parse_timeline(_git(vault, "show", f"{rev}:{rel}")) if e.tag == _TAG)


def _changed_with(vault: Path, timeline: Path, stamp: str) -> set[str]:
    """The files changed by the commit that added the entry; none when no commit can be said to have."""
    rel = timeline.relative_to(vault).as_posix()
    # -S finds the heading's text anywhere in the file, so each hit is checked, oldest first.
    log = _git(vault, "log", "--no-merges", "--format=%H %P", f"-S### {stamp} · {_TAG}", "--", rel)
    for commit in reversed(log.splitlines()):
        sha, *parents = commit.split()
        after = _headings(vault, sha, rel)
        if after is None or not after[stamp]:
            continue
        before = _headings(vault, parents[0], rel) if parents else None
        if before is not None and before[stamp]:
            continue
        if before is None or (after - before).total() > 1:  # new, renamed or imported, or several runs at once
            break
        if before - after:  # a run's heading went too: this one may be that heading corrected, not a new run
            break
        out = _git(vault, "show", "--name-only", "--format=", "-z", sha)
        return {name.lstrip("\n") for name in out.split("\0")}
    return set()


def _match(vault: Path, thread: Thread, names: ops._NoteNames, entry: _Entry, unclear: bool) -> Match:
    rows: dict[str, str] = {}  # the thread's Evidence: each note's path, and how its first row spells it
    for row in thread.evidence:
        path = names.notes.resolve(row.target)
        if path is not None:
            rows.setdefault(path, split_target(row.target))
    changed = set() if unclear else _changed_with(vault, paths.timeline_path(vault, thread.slug), entry.stamp)
    links = [link for path, link in rows.items() if path in changed]
    shown = [link for link in links if thread.visibility == "private" or not names.may_be_private(link)]
    state: Literal["write", "none", "many"] = "none" if not shown else "many" if len(shown) > MOST else "write"
    return Match(thread.slug, entry.stamp, tuple(shown), len(links) - len(shown), state, entry.lines)


def plan(vault: Path) -> list[Match]:
    """One :class:`Match` for each ``research run`` entry without an Evidence bullet, closed threads included."""
    if not (vault / ".git").exists():
        raise LabError(f"{vault} is not a git repository: there is no history to link past findings from")
    names = ops._NoteNames(vault)
    out: list[Match] = []
    for thread in ops._threads(vault):
        timeline = paths.timeline_path(vault, thread.slug)
        if not timeline.is_file():
            continue
        text = _read(timeline)
        entries = list(_entries(text))
        count = Counter(e.stamp for e in entries)  # under a shared heading, which commit added which is unclear
        for entry in entries:
            if entry.has_evidence:
                continue
            match = _match(vault, thread, names, entry, count[entry.stamp] > 1)
            if match.state == "write" and _with_evidence(text, match) is None:
                match = replace(match, notes=(), state="none")
            out.append(match)
    return out


def _only_added(old: str, new: str, stamp: str, bullet: str) -> bool:
    """Whether ``new`` reads as ``old`` does but for ``bullet``, now among the bullets of the entry at ``stamp``."""
    was, now = parse_timeline(old), parse_timeline(new)
    for before, after in zip(was, now, strict=False):
        if (before.stamp, before.tag) == (stamp, _TAG):
            if after.bullets.count(bullet) != 1:
                return False
            after.bullets.remove(bullet)
    return was == now


def _with_evidence(text: str, match: Match) -> str | None:
    """``text`` with the match's bullet added, or None when its entry is no longer as planned, or the bullet would
    not be read back (a code fence left open above it)."""
    found = [e for e in _entries(text) if e.stamp == match.stamp]
    if len(found) != 1 or found[0].lines != match.entry or found[0].has_evidence:
        return None
    at = found[0].insert_at
    lines = text.split("\n")
    said = f"Evidence: {ops._wikilinks(list(match.notes))}"
    bullet = f"- {said}"
    if at == len(lines):  # no final newline: the line above has no ending to copy, and keeps none after the bullet
        if "\r\n" in text:
            lines[-1] += "\r"
    elif lines[at - 1].endswith("\r"):
        bullet += "\r"
    lines.insert(at, bullet)
    new = "\n".join(lines)
    return new if _only_added(text, new, match.stamp, said) else None


def apply(vault: Path, matches: list[Match]) -> int:
    """Write the bullet of each ``write`` match whose entry is as planned; returns how many were written. Refused
    in a run."""
    ops.refuse_in_a_run("`lab sources backfill --apply`", vault=vault)
    written = 0
    with ops.lab_lock(vault):
        texts: dict[str, str] = {}
        for match in matches:
            if match.state != "write":
                continue
            timeline = paths.timeline_path(vault, match.slug)
            old = texts.get(match.slug)
            if old is None:
                if not timeline.is_file():
                    continue
                old = _read(timeline)
            new = _with_evidence(old, match)
            if new is not None:
                texts[match.slug] = new
                written += 1
        ops._write_files([(paths.timeline_path(vault, slug), text) for slug, text in texts.items()])
    return written
