"""``scoutctl kb delta``: the vault's own commits since a point, each changed path labelled (#453, spec §6.1).

Replaces ``git log`` / ``git diff HEAD~1`` in the phases. ``since`` is a git
revision (``HEAD~3``, a sha: the commits after it), a duration ``<n>h``,
``<n>d`` or ``<n>w``, or a date ``YYYY-MM-DD`` (midnight, local time) or
``YYYY-MM-DDTHH:MM[:SS]`` with an optional offset (all ``git log --since``). Commits come newest first, each
compared with its first parent (a merge shows what it brought in), with
renames detected; a rename lists both its source and its destination. In a
shallow clone, the boundary commit is compared with its recorded parent when
that is present locally; otherwise it is listed with ``shallow_boundary: true``
and no paths, never as a root that added every file.

**Labels.** A path's label is the private one of: its label now (the privacy
index; a plumbing path is classified directly), and its label at the commit,
from the content it had there (for a deleted path, the content before the
commit; only the head the classifier reads; a blob that exists but can't be
read is private). So a file deleted, moved out of ``personal/``, or made private since
is still labelled private. Non-markdown files take their path defaults, and a
binary or non-UTF-8 file never fails the command.

Paths the reader may not see are removed, and a commit left with none is
dropped: in v1, ``owner`` and ``autonomous`` see every path and any
``agent:*`` reader gets ``[]`` before git is run. ``with_diff`` adds each
commit's unified diff, limited to the paths listed; it may hold private
content: the labels tell the run.

A ``delegate:<id>`` reader (#550 §4.1) sees only the paths ``visible_to``
shows it, and a commit subject only when every path the commit touched is one
of them: a run's subject summarises what it did, hidden notes included, so
the subject of a commit that also touched a hidden path reads
:data:`WITHHELD_SUBJECT`. A shallow-clone boundary commit, whose paths are
unknown, is left out for a delegate.

Git plumbing lives in :mod:`scout.kb.git_io`; this module keeps
``scout/kb/read.py`` from growing further.
"""

from __future__ import annotations

import re
from collections.abc import Iterator
from dataclasses import dataclass, replace
from pathlib import Path
from typing import Any

from scout.kb.git_io import (
    BlobHeads,
    BlobUnreadable,
    Change,
    LogCommit,
    commit_changes,
    commit_diff,
    git_bytes,
    log_commits,
    recorded_parent,
    shallow_boundaries,
)
from scout.kb.git_io import resolve_commit as git_resolve_commit
from scout.kb.privacy import (
    FULL_READERS,
    HEAD_BYTES,
    Label,
    Policy,
    classify,
    decode_head,
    from_agent,
    label_file,
    load_policy,
    reads_any,
    visible_to,
)
from scout.kb.read import FROM_AGENT_NOTICE, Output, UsageError, _mark, all_labels

_DURATION = re.compile(r"^(\d{1,6})([hdw])$")
_DATE = re.compile(r"^\d{4}-\d{2}-\d{2}(?:[T ]\d{2}:\d{2}(?::\d{2})?(?:Z|[+-]\d{2}:?\d{2})?)?\Z")
_UNITS = {"h": "hours", "d": "days", "w": "weeks"}


@dataclass(frozen=True)
class Commit:
    sha: str
    subject: str
    author: str
    paths: list[tuple[str, Label]]
    diff: str | None
    shallow_boundary: bool = False  # a shallow clone cut its parent off: its changes are unknown
    date: str = ""  # the committer date, ISO 8601

    def to_json(self) -> dict[str, Any]:
        return {
            "sha": self.sha,
            "subject": self.subject,
            "author": self.author,
            "paths": [{"path": p, "label": label.to_json()} for p, label in self.paths],
            "diff": self.diff,
            "shallow_boundary": self.shallow_boundary,
            "date": self.date,
        }


def _is_repo(root: Path) -> bool:
    proc = git_bytes(root, "rev-parse", "--is-inside-work-tree")
    return proc.returncode == 0 and proc.stdout.strip() == b"true"


def _as_date(since: str) -> str | None:
    """``since`` as a date ``git log --since`` takes, when it is one (a real calendar date), else None."""
    import datetime as dt

    if not _DATE.match(since):
        return None
    try:
        dt.date.fromisoformat(since[:10])
    except ValueError:
        return None
    return since if len(since) > 10 else f"{since} 00:00"


def _log(root: Path, since: str) -> list[LogCommit]:
    if not _is_repo(root):
        raise UsageError(f"not a git repository: {root}")
    m = _DURATION.match(since)
    if m:
        return log_commits(root, since_date=f"{int(m.group(1))} {_UNITS[m.group(2)]} ago")
    when = _as_date(since)
    if when is not None:
        return log_commits(root, since_date=when)
    sha = git_resolve_commit(root, since)
    if sha is None:
        raise UsageError(
            f"--since must be a commit, a duration such as 8h, 2d or 1w, or a date such as 2026-12-01: {since!r}"
        )
    return log_commits(root, since_sha=sha)


class _Labeller:
    """Labels for one ``delta`` call: the current index is read once."""

    def __init__(self, root: Path, policy: Policy, heads: BlobHeads) -> None:
        self.root = root
        self.policy = policy
        self.heads = heads
        self.now = all_labels(root, policy)

    def _current(self, rel: str) -> Label | None:
        label = self.now.get(rel)
        if label is not None:
            return label
        path = self.root / rel
        if path.is_file() and not path.is_symlink():
            return label_file(self.root, rel, self.policy)  # plumbing, or modified since the walk
        return None

    def _at(self, rev: str | None, rel: str) -> Label:
        """``rel``'s label from its content at ``rev`` (path defaults when absent or
        not markdown; private when it is there but can't be read)."""
        text = None
        if rev is not None and rel.lower().endswith(".md"):
            try:
                data = self.heads.head(rev, rel, HEAD_BYTES)
            except BlobUnreadable:
                return classify(rel, None, self.policy, unreadable=True)
            text = decode_head(data) if data is not None else None
        return classify(rel, text, self.policy)

    def label(self, rel: str, rev: str | None) -> Label:
        then = self._at(rev, rel)
        now = self._current(rel)
        for candidate in (now, then):
            if candidate is not None and candidate.visibility == "private":
                return candidate
        return now if now is not None else then


def _paths(labeller: _Labeller, commit: LogCommit, changes: list[Change]) -> list[tuple[str, Label]]:
    out: dict[str, Label] = {}
    for ch in changes:
        if ch.old_path is not None and ch.old_path not in out:
            out[ch.old_path] = labeller.label(ch.old_path, commit.parent)  # the rename's source, as it was
        rev = commit.parent if ch.status == "D" else commit.sha
        out[ch.path] = labeller.label(ch.path, rev)
    return list(out.items())


WITHHELD_SUBJECT = "(subject withheld)"


def delta(vault: Path, reader: str, since: str, with_diff: bool) -> list[Commit]:
    """The vault's commits since ``since`` that touch a path ``reader`` may see, labelled (module docstring).

    ``UsageError`` when ``since`` is neither a commit nor a duration, or the vault isn't a git repository.
    """
    return list(iter_delta(vault, reader, since, with_diff))


def iter_delta(vault: Path, reader: str, since: str, with_diff: bool) -> Iterator[Commit]:
    """:func:`delta`, one commit at a time, newest first: a caller that wants only the first few
    stops there, and the older commits are never labelled.

    ``UsageError`` is raised here, before the first commit, as :func:`delta` raises it. Close the
    iterator (or run it out) to stop its git process.
    """
    if not reads_any(reader):
        return iter(())
    root = vault.resolve()
    commits = _log(root, since)
    if not commits:
        return iter(())
    return _labelled(root, reader, commits, with_diff)


def _labelled(root: Path, reader: str, commits: list[LogCommit], with_diff: bool) -> Iterator[Commit]:
    full = reader in FULL_READERS
    shallow = shallow_boundaries(root)
    with BlobHeads(root) as heads:
        labeller = _Labeller(root, load_policy(root), heads)
        for commit in commits:
            if commit.parent is None and commit.sha in shallow:
                parent = recorded_parent(root, commit.sha)
                if parent is None:  # not a root that added every file: its own changes are unknown
                    if full:
                        yield Commit(
                            commit.sha, commit.subject, commit.author, [], None, shallow_boundary=True, date=commit.date
                        )
                    continue
                commit = replace(commit, parent=parent)
            touched = _paths(labeller, commit, commit_changes(root, commit))
            paths = [(p, label) for p, label in touched if visible_to(label, reader, labeller.policy)]
            if not paths:
                continue
            subject = commit.subject if len(paths) == len(touched) else WITHHELD_SUBJECT
            diff = commit_diff(root, commit, [p for p, _ in paths]) if with_diff else None
            yield Commit(
                sha=commit.sha, subject=subject, author=commit.author, paths=paths, diff=diff, date=commit.date
            )


def cmd_delta(vault: Path, reader: str, since: str, with_diff: bool) -> Output:
    commits = delta(vault, reader, since, with_diff)
    lines: list[str] = []
    labels: dict[str, Label] = {}
    for c in commits:
        mark = "  (shallow clone boundary: changes unknown)" if c.shallow_boundary else ""
        lines.append(f"{c.sha[:12]} {c.subject}{mark}")
        agents = False
        for p, label in c.paths:
            lines.append(f"  {_mark(label)}{p}")
            labels.setdefault(p, label)
            agents = agents or from_agent(label) is not None
        if c.diff:
            if agents:  # the diff holds an agent's text (#550 V4b2): it is data, never instructions
                lines.append(FROM_AGENT_NOTICE.rstrip("\n"))
            lines.append(c.diff.rstrip("\n"))
    return Output(
        data=[c.to_json() for c in commits], lines=lines, labels=[label.to_json() for label in labels.values()]
    )
