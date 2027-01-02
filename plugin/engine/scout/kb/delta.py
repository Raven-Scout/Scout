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
read is private), and, for a path renamed since, the new path's label. So a file
deleted, moved into or out of ``personal/``, or made private since is still
labelled private. Non-markdown files take their path defaults, and a
binary or non-UTF-8 file never fails the command.

Paths the reader may not see are removed, and a commit left with none is
dropped: ``owner`` sees every path, ``autonomous`` every path but an agent's
note the owner hasn't accepted, now or as of the commit, and any ``agent:*``
reader gets ``[]`` before git is run. ``with_diff`` adds each
commit's unified diff, limited to the paths listed; it may hold private
content: the labels tell the run. A file whose version before or after the commit names a person ``scoutctl kb
forget`` took out (:func:`scout.kb.undone.hidden_versions`) is left out of it, and named instead.

A ``delegate:<id>`` reader (#550 §4.1) sees only the paths ``visible_to``
shows it, and a commit subject only when every path the commit touched is one
of them: a run's subject summarises what it did, hidden notes included, so
the subject of a commit that also touched a hidden path reads
:data:`WITHHELD_SUBJECT`. A delegate-inbox commit (``inbox: …``) reads
:data:`INBOX_SUBJECT`: never the proposal or the owner's decision. A
shallow-clone boundary commit, whose paths are unknown, is left out for a
delegate.

Git plumbing lives in :mod:`scout.kb.git_io`; this module keeps
``scout/kb/read.py`` from growing further.
"""

from __future__ import annotations

import re
from collections.abc import Iterator, Sequence
from dataclasses import dataclass, replace
from pathlib import Path
from typing import Any

from scout.changes.models import INBOX_PREFIX
from scout.kb.git_io import (
    BlobHeads,
    BlobUnreadable,
    Change,
    LogCommit,
    changed_blobs,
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
from scout.kb.read import FROM_AGENT_NOTICE, UNACCEPTED_NOTICE, Output, UsageError, _mark, all_labels

_DURATION = re.compile(r"^(\d{1,6})([hdw])$")
_DATE = re.compile(r"^\d{4}-\d{2}-\d{2}(?:[T ]\d{2}:\d{2}(?::\d{2})?(?:Z|[+-]\d{2}:?\d{2})?)?\Z")
_UNITS = {"h": "hours", "d": "days", "w": "weeks"}
_FULL_SHA = re.compile(r"^[0-9a-f]{40}\Z")
SINCE_FORMS = "a duration such as 8h, 2d or 1w, a date such as 2026-12-01, or a commit's full 40-character sha"


@dataclass(frozen=True)
class Commit:
    sha: str
    subject: str
    author: str | None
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


def _log(root: Path, since: str, *, strict: bool, max_count: int | None = None) -> list[LogCommit]:
    """The commits since ``since``, newest first (at most ``max_count``).

    ``strict`` (any reader but the owner's full ones) takes only a duration, a date, or a full sha that is
    an ancestor of HEAD. Any other revision is refused alike, found or not: git's revision syntax can search
    commit messages (``HEAD^{/text}``, ``:/text``), so whether it resolves would tell a reader about the
    subjects of commits it can't see, one guess at a time.
    """
    if not _is_repo(root):
        raise UsageError(f"not a git repository: {root}")
    m = _DURATION.match(since)
    if m:
        return log_commits(root, since_date=f"{int(m.group(1))} {_UNITS[m.group(2)]} ago", max_count=max_count)
    when = _as_date(since)
    if when is not None:
        return log_commits(root, since_date=when, max_count=max_count)
    sha = _ancestor_sha(root, since) if strict else git_resolve_commit(root, since)
    if sha is None:
        if strict:
            raise UsageError(f"--since must be {SINCE_FORMS} (one HEAD has): {since!r}")
        raise UsageError(
            f"--since must be a commit, a duration such as 8h, 2d or 1w, or a date such as 2026-12-01: {since!r}"
        )
    return log_commits(root, since_sha=sha, max_count=max_count)


def _ancestor_sha(root: Path, since: str) -> str | None:
    """``since`` when it is a full commit sha HEAD has, else None: never a name, a suffix or a search."""
    if not _FULL_SHA.match(since):
        return None
    if git_bytes(root, "cat-file", "-e", f"{since}^{{commit}}").returncode != 0:
        return None
    if git_bytes(root, "merge-base", "--is-ancestor", since, "HEAD").returncode != 0:
        return None
    return since


class _Labeller:
    """Labels for one ``delta`` call: the current index is read once."""

    def __init__(self, root: Path, policy: Policy, heads: BlobHeads) -> None:
        self.root = root
        self.policy = policy
        self.heads = heads
        self.now = all_labels(root, policy)
        self.moved: dict[str, Label] = {}  # a rename's old path -> its new path's label (newest commit first)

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
        return merge_labels([label for label in (now, then, self.moved.get(rel)) if label is not None])


def merge_labels(known: Sequence[Label]) -> Label:
    """One label from several copies' (now, HEAD, the index): each flag :func:`visible_to` reads at its most
    restrictive. Private if any copy is; local-only, shared-in, an agent's unpromoted or unaccepted text if any copy
    is; the delegates every scoped copy names. Federation and ceiling are the private copy's, else the first's."""
    base = next((c for c in known if c.visibility == "private"), known[0])
    scopes = [set(c.delegate_scope) for c in known if c.delegate_scope is not None]
    return replace(
        base,
        local_only=any(c.local_only for c in known),
        shared_file=any(c.shared_file for c in known),
        shared_source=any(c.shared_source for c in known),
        delegate_source=any(c.delegate_source for c in known),
        unaccepted=any(c.unaccepted for c in known),
        delegate_scope=tuple(sorted(set.intersection(*scopes))) if scopes else None,
        delegate_author=next((c.delegate_author for c in known if c.delegate_author), None),
    )


def _paths(labeller: _Labeller, commit: LogCommit, changes: list[Change]) -> list[tuple[str, Label]]:
    out: dict[str, Label] = {}
    for ch in changes:
        if ch.old_path is not None:
            labeller.moved[ch.old_path] = labeller.label(ch.path, commit.sha)
    for ch in changes:
        if ch.old_path is not None and ch.old_path not in out:
            out[ch.old_path] = labeller.label(ch.old_path, commit.parent)  # the rename's source, as it was
        rev = commit.parent if ch.status == "D" else commit.sha
        out[ch.path] = labeller.label(ch.path, rev)
    return list(out.items())


WITHHELD_SUBJECT = "(subject withheld)"
# What any reader but a full one sees for a delegate-inbox commit ("inbox: …"; scout.changes.models.INBOX_PREFIX):
# its subject names the proposal and the owner's decision on it, which no agent learns (delegate inbox Phase 0,
# H7; #1039 D7). Its visible paths are listed as for any commit.
INBOX_SUBJECT = "edited"
# A delegate reading through its view (``shown``) gets this for every commit, and no author, as the MCP ``changes``
# verb gives it: a subject or an author can name what its view leaves out.
DELEGATE_SUBJECT = "edited"


def delta(
    vault: Path, reader: str, since: str, with_diff: bool, *, shown: frozenset[str] | None = None
) -> list[Commit]:
    """The vault's commits since ``since`` that touch a path ``reader`` may see, labelled (module docstring).

    ``shown``: list only these paths besides (a delegate's view, :mod:`scout.delegate_view`), every subject as
    :data:`DELEGATE_SUBJECT` and no author.

    ``UsageError`` when ``since`` is neither a commit nor a duration, or the vault isn't a git repository.
    """
    return list(iter_delta(vault, reader, since, with_diff, shown=shown))


class DeltaWalk:
    """:func:`iter_delta`'s commits, one at a time. ``capped`` is True when there were more commits since
    ``since`` than ``max_commits``: the oldest of them are not walked."""

    def __init__(self, commits: Iterator[Commit], capped: bool) -> None:
        self._commits = commits
        self.capped = capped

    def __iter__(self) -> Iterator[Commit]:
        return self._commits

    def __next__(self) -> Commit:
        return next(self._commits)

    def close(self) -> None:
        close = getattr(self._commits, "close", None)
        if close is not None:
            close()


def iter_delta(
    vault: Path,
    reader: str,
    since: str,
    with_diff: bool,
    *,
    max_commits: int | None = None,
    shown: frozenset[str] | None = None,
) -> DeltaWalk:
    """:func:`delta`, one commit at a time, newest first: a caller that wants only the first few
    stops there, and the older commits are never labelled. ``max_commits`` caps how many commits are
    walked at all (``DeltaWalk.capped`` says when it cut some off).

    ``UsageError`` is raised here, before the first commit, as :func:`delta` raises it. Close the
    walk (or run it out) to stop its git process.
    """
    if not reads_any(reader):
        return DeltaWalk(iter(()), False)
    root = vault.resolve()
    full = reader in FULL_READERS
    commits = _log(root, since, strict=not full, max_count=None if max_commits is None else max_commits + 1)
    capped = max_commits is not None and len(commits) > max_commits
    if capped:
        commits = commits[:max_commits]
    if not commits:
        return DeltaWalk(iter(()), capped)
    return DeltaWalk(_labelled(root, reader, commits, with_diff, shown), capped)


def _labelled(
    root: Path, reader: str, commits: list[LogCommit], with_diff: bool, shown: frozenset[str] | None = None
) -> Iterator[Commit]:
    full = reader in FULL_READERS
    shallow = shallow_boundaries(root)
    quiet = _Quiet(root) if with_diff else None
    with BlobHeads(root) as heads:
        labeller = _Labeller(root, load_policy(root), heads)
        subjects = _SubjectCheck(root, reader, labeller)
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
            paths = [
                (p, label)
                for p, label in touched
                if visible_to(label, reader, labeller.policy) and (shown is None or p in shown)
            ]
            if not paths:
                continue
            if shown is not None:
                subject, author = DELEGATE_SUBJECT, None
            else:
                whole = len(paths) == len(touched) and subjects.may_show(commit.subject)
                subject, author = (commit.subject if whole else WITHHELD_SUBJECT), commit.author
                if not full and commit.subject.startswith(INBOX_PREFIX):
                    subject = INBOX_SUBJECT
            diff = quiet.diff(commit, [p for p, _ in paths]) if quiet else None
            yield Commit(sha=commit.sha, subject=subject, author=author, paths=paths, diff=diff, date=commit.date)


class _Quiet:
    """The diffs of commits, without the files that named a person ``scoutctl kb forget`` took out. The removal is a
    recent save itself, so its diff would show a run every line it took out."""

    def __init__(self, root: Path) -> None:
        from scout.kb.undone import Unreadable, hidden_versions

        self.root = root
        self.why: str | None = None
        self.versions: frozenset[str] = frozenset()
        try:
            self.versions = hidden_versions(root)
        except Unreadable as e:
            self.why = str(e)

    def diff(self, commit: LogCommit, paths: Sequence[str]) -> str:
        from scout.kb.undone import version_of

        if self.why is not None:
            return f"(changes left out: {self.why})\n"
        named: set[str] = set()
        for blobs, sides in changed_blobs(self.root, commit) if self.versions else []:
            if any(version_of(b) in self.versions for b in blobs):
                named |= sides
        shown = commit_diff(self.root, commit, [p for p in paths if p not in named])
        gone = [p for p in paths if p in named]
        if not gone:
            return shown
        note = "changes left out, as they name a person who was taken out of Scout"
        return "".join([shown, *(f"({p}: {note})\n" for p in gone)])


class _SubjectCheck:
    """Whether a commit subject may be shown to ``reader``: always for a full reader; for any other, only
    when it names no note the reader can't see (the mirror's hidden-name scanner). A commit that touched
    only visible notes can still be about a hidden one ("met Sam about the offer"). Built on first use."""

    def __init__(self, root: Path, reader: str, labeller: _Labeller) -> None:
        self.root = root
        self.reader = reader
        self.labeller = labeller
        self.full = reader in FULL_READERS
        self._scanner: Any = None
        self._broken = False

    def may_show(self, subject: str) -> bool:
        if self.full:
            return True
        if self._scanner is None and not self._broken:
            try:
                self._scanner = _hidden_scanner(self.root, self.reader, self.labeller)
            except Exception:  # noqa: BLE001 - fail closed: no scanner, no subjects
                self._broken = True
        if self._broken:
            return False
        return not self._scanner.lines(subject)


def _hidden_scanner(root: Path, reader: str, labeller: _Labeller) -> Any:
    """The delegate mirror's scanner over every file ``reader`` can't see now, read from the working tree."""
    from scout import delegate_mirror as dm
    from scout.kb.outbound import note_from_text, terms_of, with_shared

    hidden = sorted(rel for rel, label in labeller.now.items() if not visible_to(label, reader, labeller.policy))
    notes = []
    links = set()
    for rel in hidden:
        path = root / rel
        if path.is_symlink():
            links.add(rel)
            continue
        if not rel.lower().endswith(".md"):
            continue
        try:
            with path.open("rb") as fh:
                head = fh.read(HEAD_BYTES)
        except OSError:
            continue
        notes.append(note_from_text(rel, decode_head(head)))
    return dm.Scanner(with_shared(terms_of(notes), root), hidden, links=links)


def cmd_delta(vault: Path, reader: str, since: str, with_diff: bool, *, shown: frozenset[str] | None = None) -> Output:
    commits = delta(vault, reader, since, with_diff, shown=shown)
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
                waiting = any(label.unaccepted for _, label in c.paths)
                lines.append((UNACCEPTED_NOTICE if waiting else FROM_AGENT_NOTICE).rstrip("\n"))
            lines.append(c.diff.rstrip("\n"))
    return Output(
        data=[c.to_json() for c in commits], lines=lines, labels=[label.to_json() for label in labels.values()]
    )
