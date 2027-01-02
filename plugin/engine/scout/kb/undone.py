"""``scoutctl kb undone``: the note changes the owner took back with ``scoutctl kb undo`` that still stand.

A later run reads the same sources as the one whose change was undone, so nothing kept it from making the change
again. The undo's own commit is the record: its trailers (:func:`scout.kb.undo.trailers`) say that it took a change
back and why, and its diff, read backwards, is the change. Nothing else is stored, so the record can't be lost,
edited or out of step with the notes, and it travels with the vault.

Runs see it twice: ``scoutctl pre-session data`` puts it in ``session-context.json`` (``undone_changes``), and this
command prints it for some notes. What a run does with it is prose (*Changes … Undid* in
``phases/core/kb-management.md``): it doesn't make the same change again until there is new evidence, and new evidence
goes to the review queue.

**What still stands.** A change is no longer listed once it is back in the note, whoever put it there: the undo was
itself undone (its trailer names the first undo), or the note holds every line the change added and none it removed. A
note's own date fields (:data:`_STAMPS`) don't count, as every run changes them, and a change of nothing else is never
listed. For a rename or a merge of notes (``scoutctl kb rename``, ``kb merge``) only the notes renamed or merged are
listed: hundreds of others may have had nothing but a link changed. A link another save had changed, taken back in the
same undo, is listed. A change isn't listed either once its note is
gone. A note renamed since is followed to its new path, and one merged into another to the note that took in its text.
What an import of the owner's own notes had written is never listed: only the owner can import, so no run could make
that change again.

**A person taken out of the vault.** What an undo gave back stays in the history, and so does its reason, so
``scoutctl kb forget`` lists the undos that name the person (:data:`HIDDEN`: each by its time and its subject's hash,
which a sync that replays the commit keeps). It lists the earlier versions of files that name them there too, for
``scoutctl kb delta --diff``. For one of those only the note and the time are shown, never what the
change or the reason said.

**Who sees it.** Runs and the owner: any other reader gets nothing. A path the reader may not see is left out, and
each row carries the note's label, the private one of the versions before the undo, after it and now. ``reason`` is
labelled apart (``reason_visibility``): one reason covers every note of the undo, a private one included.
"""

from __future__ import annotations

import hashlib
import json
import re
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass
from pathlib import Path, PurePosixPath
from typing import TYPE_CHECKING, Any

from scout.changes import actions
from scout.changes.actions import _git, _Side, name_status
from scout.kb.name_uses import without_links
from scout.kb.undo import (
    JOINT_TRAILER,
    PUT_BACK,
    SCOPE,
    SUBJECT_PREFIX,
    TAKEN_BACK,
    TRAILER,
    FileUndo,
    _file,
    _joint,
    joint_status,
    read_trailers,
)

if TYPE_CHECKING:
    from scout.kb.delta import _Labeller
    from scout.kb.privacy import Label
    from scout.kb.read import Output

HIDDEN = ".scout-state/hidden-undos"  # one file for each removal, so taking one back never touches another's
MAX_UNDOS = 500  # undo commits looked at, newest first
_STAMPS = re.compile(
    r"^(?:last_updated|last_verified|verified_against|as_of|updated)\s*:|^\*\*Last (?:updated|verified):"
)


class Unreadable(Exception):
    """Git couldn't answer: never read as "nothing was undone"."""


@dataclass(frozen=True)
class Undone:
    """One note's change that was taken back. ``change`` is what the change had done to the note: ``edited``,
    ``added``, ``deleted`` or ``moved`` (to ``moved_to``). In ``diff``, ``+`` lines are what it had added and ``-``
    lines what it had removed; None for a file that isn't text."""

    path: str
    change: str
    moved_to: str | None
    commit: str
    undone_at: str
    reason: str | None
    diff: str | None
    diff_cut: bool
    label: Label
    reason_visibility: str

    def to_json(self) -> dict[str, Any]:
        return {
            "path": self.path,
            "visibility": self.label.visibility,
            "change": self.change,
            "moved_to": self.moved_to,
            "commit": self.commit[:12],
            "undone_at": self.undone_at,
            "reason": self.reason,
            "reason_visibility": self.reason_visibility if self.reason else None,
            "diff": self.diff,
            "diff_cut": self.diff_cut,
        }


@dataclass(frozen=True)
class _UndoCommit:
    sha: str
    parent: str
    at: str  # the author date: a sync that replays the commit keeps it
    kind: str
    of: tuple[str, ...]
    reason: str | None
    joint: bool  # it took back a rename or a merge of notes, links in other notes included
    key: str = ""  # names the undo in :data:`HIDDEN`
    beside: tuple[str, ...] = ()  # with ``joint``: the saves it took back that were no rename or merge


def _undo_commits(vault: Path) -> list[_UndoCommit]:
    """The commits ``kb undo`` made, newest first."""
    if _git(vault, "rev-parse", "--verify", "-q", "HEAD") is None:
        if _git(vault, "rev-parse", "--git-dir") is None:
            raise Unreadable("the vault's history can't be read")
        return []  # no save yet
    raw = _git(
        vault, "log", "-z", "--basic-regexp", f"--grep=^{TRAILER}: ", f"--max-count={MAX_UNDOS}",
        "--format=%H%x1f%P%x1f%aI%x1f%B", "HEAD", "--",
    )  # fmt: skip
    if raw is None:
        raise Unreadable("the vault's history can't be read")
    out = []
    for record in raw.split("\0"):
        fields = record.split("\x1f", 3)
        if len(fields) != 4 or not fields[3].startswith(SUBJECT_PREFIX):
            continue
        found = read_trailers(fields[3])
        parents = fields[1].split()
        if found is not None and parents:
            joint = f"\n{JOINT_TRAILER}: " in fields[3]
            key = key_of(fields[2], fields[3])
            sha, at = fields[0].strip(), fields[2]
            out.append(_UndoCommit(sha, parents[0], at, found.kind, found.of, found.reason, joint, key, found.beside))
    return out


def key_of(at: str, message: str) -> str:
    """What names an undo in :data:`HIDDEN`: its author date (``%aI``) and its subject's hash."""
    return f"{at} {hashlib.sha256(message.split(chr(10), 1)[0].encode()).hexdigest()[:12]}"


def hidden(vault: Path) -> frozenset[str]:
    """The keys of the undos in :data:`HIDDEN`. :class:`Unreadable` when a file can't be read: never "none"."""
    return _listed(vault, "undos")


def hidden_versions(vault: Path) -> frozenset[str]:
    """The versions of files in :data:`HIDDEN`, as :func:`version_of` names them; it raises as :func:`hidden` does."""
    return _listed(vault, "versions")


def version_of(blob: str) -> str:
    """What names one version of a file in :data:`HIDDEN`: the start of git's hash of it, the same in every save."""
    return blob[:16]


def _listed(vault: Path, kind: str) -> frozenset[str]:
    out: set[str] = set()
    name = HIDDEN
    try:
        for path in sorted((vault / HIDDEN).iterdir()):
            if path.suffix != ".json":
                continue
            name = f"{HIDDEN}/{path.name}"
            keys = json.loads(path.read_text(encoding="utf-8"))[kind]
            if not isinstance(keys, list) or not all(isinstance(k, str) for k in keys):
                raise ValueError
            out |= set(keys)
    except FileNotFoundError:
        return frozenset()
    except (OSError, ValueError, KeyError, TypeError) as e:
        raise Unreadable(
            f"{name} can't be read. It says which earlier changes name a person you took out. Put it back with "
            f"`git checkout -- {name}`, or delete it if runs may be shown those changes"
        ) from e
    return frozenset(out)


def naming(vault: Path, names: Callable[[str], bool]) -> list[str]:
    """The keys of the undos whose reason, notes or change ``names`` says yes to."""
    out = []
    for undo in _undo_commits(vault):
        if undo.kind == PUT_BACK:
            continue
        said = [undo.reason or ""]
        for change in _changes(vault, undo):
            with_it, without = actions._blob(vault, change.with_it), actions._blob(vault, change.without)
            if with_it is None or without is None:
                raise Unreadable("a note's earlier version can't be read")
            shown = _file(_kind(change), change.path, without, with_it, None).diff or ""
            said += [change.path, change.left_at, *(line[1:] for line in shown.split("\n")), shown]
        if any(map(names, said)):
            out.append(undo.key)
    return out


@dataclass(frozen=True)
class _Change:
    """The undone change of one file, read from the undo's commit: the note was at ``path`` before the change and
    after the undo (None before: the change added it), and the change left it at ``left_at``."""

    status: str
    path: str
    left_at: str
    with_it: _Side | None  # the file with the change: the undo's parent's
    without: _Side | None  # and without: the undo's own


def _changes(vault: Path, undo: _UndoCommit) -> list[_Change]:
    entries = (joint_status if undo.joint and _joint(vault, undo.sha) else name_status)(vault, undo.sha)
    if entries is None:
        raise Unreadable("an undo's commit can't be read")
    inside = [(status[:1], sides) for status, sides in entries if all(p.startswith(SCOPE) for p in sides)]
    if not inside:
        return []
    sides = actions._sides(vault, undo.parent, undo.sha, [p for _, pair in inside for p in pair])
    if sides is None:
        return []  # a link or a submodule: `kb undo` never puts one back
    with_it, without = sides
    return [_Change(s, pair[-1], pair[0], with_it.get(pair[0]), without.get(pair[-1])) for s, pair in inside]


def _kind(change: _Change) -> str:
    if change.with_it is None:
        return "deleted"
    if change.without is None:
        return "added"
    return "moved" if change.left_at != change.path else "edited"


def _lines(data: bytes) -> set[str]:
    rows = (line.strip() for line in data.decode("utf-8", errors="replace").splitlines())
    return {line for line in rows if line and not _STAMPS.match(line)}


def _says_something(change: _Change, with_it: bytes, without: bytes) -> bool:
    """False for an edit that only moved the note's dates."""
    if _kind(change) != "edited" or actions._binary(with_it) or actions._binary(without):
        return True
    return _lines(with_it) != _lines(without)


def _only_links(with_it: bytes, without: bytes) -> bool:
    """Whether the change left the text as it was and only pointed links elsewhere."""
    if any(map(actions._binary, (with_it, without))):
        return False
    old, new = (b.decode("utf-8", errors="replace").replace("\r\n", "\n") for b in (without, with_it))
    return without_links(old) == without_links(new)


def _imported(change: _Change, with_it: bytes, without: bytes) -> bool:
    """Whether the change was an import's: a copy just as it writes them, or a picture it brought along."""
    from scout.kb.import_notes import IMPORTED, _intact

    kind, note = _kind(change), change.left_at.lower().endswith(".md")
    if kind == "added":  # a copy of a copy, made elsewhere, isn't an import's
        return change.left_at.startswith("/".join(IMPORTED) + "/") and (not note or _intact(with_it))
    # An import that moves a copy also writes it anew; anyone else who moves one leaves it as it was.
    return kind in ("edited", "moved") and note and with_it != without and _intact(with_it)


def _is_back(now: bytes, with_it: bytes, without: bytes) -> bool:
    """Whether the note holds the change again: every line it added, and none it removed."""
    if now == with_it:
        return True
    if any(map(actions._binary, (now, with_it, without))):
        return False
    here, added, removed = _lines(now), _lines(with_it) - _lines(without), _lines(without) - _lines(with_it)
    return bool(added or removed) and added <= here and not removed & here


class _Reading:
    """One look at the vault: its labels, and the renames since each undo, are worked out once."""

    def __init__(self, vault: Path, labeller: _Labeller) -> None:
        self.vault = vault
        self.labeller = labeller
        self._renamed: dict[str, dict[str, str]] = {}
        self._joints: dict[str, list[str]] = {}
        self._steps: dict[str, tuple[str | None, list[str], list[str], list[str]]] = {}
        self._apart: dict[str, frozenset[str]] = {}

    def is_file(self, rel: str) -> bool:
        path = self.vault / rel
        return path.is_file() and not path.is_symlink()

    def now(self, undo: _UndoCommit, path: str) -> str | None:
        """Where the note at ``path`` stands now, after any rename saved since the undo; None when it is gone."""
        if self.is_file(path):
            return path
        if undo.sha not in self._renamed:
            raw = _git(
                self.vault, "diff-tree", "-r", "-z", "-M", "--diff-filter=R", "--name-status", undo.sha, "HEAD", "--"
            )
            if raw is None:
                raise Unreadable("the vault's history can't be read")
            fields = raw.split("\0")  # status, old, new; then the empty rest
            self._renamed[undo.sha] = {fields[i + 1]: fields[i + 2] for i in range(0, len(fields) - 2, 3)}
        new = self._renamed[undo.sha].get(path) or self._followed(undo, path)
        return new if new is not None and self.is_file(new) else None

    def _followed(self, undo: _UndoCommit, path: str) -> str | None:
        """Where the renames and merges of notes since the undo took the note at ``path``; None when one can't say."""
        if undo.sha not in self._joints:
            raw = _git(
                self.vault, "log", "--reverse", "--topo-order", "--basic-regexp", f"--grep=^{JOINT_TRAILER}: ",
                "--format=%H", f"{undo.sha}..HEAD", "--",
            )  # fmt: skip
            if raw is None:
                raise Unreadable("the vault's history can't be read")
            self._joints[undo.sha] = raw.split()
        been = {path}
        for sha in self._joints[undo.sha]:
            gone, kept, added, removed = self._step(sha)
            if gone == path:
                if len(kept) != 1:
                    return None
                (path,) = kept
                been.add(path)
                continue
            if len(added) == 1 and (removed == [path] or (not removed and added[0] in been)):  # a merge undone, too
                path = added[0]
                been.add(path)
        return path

    def _step(self, sha: str) -> tuple[str | None, list[str], list[str], list[str]]:
        """A joint save, read once: the note that went and where to, and every path it added and removed."""
        if sha not in self._steps:
            joint = _joint(self.vault, sha)
            sides = [(status[:1], paths) for status, paths in name_status(self.vault, sha) or []] if joint else []
            self._steps[sha] = (
                joint.gone if joint else None,
                list(joint.kept) if joint else [],
                [p[-1] for s, p in sides if s in "AR"],
                [p[0] for s, p in sides if s in "DR"],
            )
        return self._steps[sha]

    def edited_apart(self, undo: _UndoCommit) -> frozenset[str]:
        """The files changed by the saves ``undo`` took back that were no rename or merge of notes."""
        if undo.sha not in self._apart:
            self._apart[undo.sha] = frozenset(
                path for sha in undo.beside for _, sides in name_status(self.vault, sha) or [] for path in sides
            )
        return self._apart[undo.sha]

    def label(self, undo: _UndoCommit, change: _Change, here: str | None) -> Label:
        """The most private of the note's labels: before the undo, after it, and now (at ``here``)."""
        from scout.kb.delta import merge_labels

        known = []
        if change.with_it is not None:
            known.append(self.labeller.label(change.left_at, undo.parent))
        if change.without is not None:
            known.append(self.labeller.label(change.path, undo.sha))
        if here is not None and here not in (change.left_at, change.path):
            known.append(self.labeller.label(here, "HEAD"))
        return merge_labels(known)


def _standing(reading: _Reading, undo: _UndoCommit, change: _Change) -> tuple[str, FileUndo] | None:
    """Where the note is now and the change as a diff, while the change is still undone; else None."""
    vault, kind = reading.vault, _kind(change)
    with_it, without = actions._blob(vault, change.with_it), actions._blob(vault, change.without)
    if with_it is None or without is None:
        raise Unreadable("a note's earlier version can't be read")
    if not _says_something(change, with_it, without) or _imported(change, with_it, without):
        return None
    if undo.joint and kind == "edited" and _only_links(with_it, without):
        if change.path not in reading.edited_apart(undo):
            return None
    if kind == "added":
        here: str | None = change.left_at
    else:
        here = reading.now(undo, change.path)
    if here is None or (kind == "moved" and here == change.left_at):
        return None  # gone, or moved there again
    if kind in ("added", "edited") and reading.is_file(here):
        if _is_back((vault / here).read_bytes(), with_it, without):
            return None
    return here, _file(kind, here, without, with_it, None)  # the undo read backwards


def _given_back(vault: Path, commits: Sequence[_UndoCommit]) -> dict[str, set[str]]:
    """Each undo that a later one undid -> the notes whose change that gave back."""
    out: dict[str, set[str]] = {}
    for undo in commits:
        for sha in undo.of:
            touched = {p for c in _changes(vault, undo) for p in (c.path, c.left_at)}
            out.setdefault(sha, set()).update(touched)
    return out


def _only_gave_back(vault: Path, undo: _UndoCommit, by_sha: Mapping[str, _UndoCommit]) -> set[str]:
    """For an undo that named saves and earlier undos together: the notes the earlier undos were about."""
    earlier = [by_sha[sha] for sha in undo.of if sha in by_sha]
    return {p for one in earlier for c in _changes(vault, one) for p in (c.path, c.left_at)}


def undone(vault: Path, reader: str, paths: Sequence[str] = ()) -> list[Undone]:
    """The undone changes that still stand, newest undo first; of ``paths`` alone (notes or folders) when given.

    :class:`Unreadable` when git can't say. Empty, with nothing read, for any reader but the owner and their runs."""
    from scout.kb.delta import _Labeller
    from scout.kb.git_io import BlobHeads
    from scout.kb.privacy import FULL_READERS, load_policy, visible_to

    if reader not in FULL_READERS:
        return []
    vault = vault.resolve()
    commits = _undo_commits(vault)
    if not any(c.kind == TAKEN_BACK for c in commits):
        return []  # the usual case: no label is read
    if not actions._at_top(vault):
        raise Unreadable(f"{vault} isn't the top folder of a git repository")
    policy, by_sha, back = load_policy(vault), {c.sha: c for c in commits}, _given_back(vault, commits)
    quiet = hidden(vault)
    out: list[Undone] = []
    with BlobHeads(vault) as heads:
        reading = _Reading(vault, _Labeller(vault, policy, heads))
        for undo in commits:
            if undo.kind == PUT_BACK:
                continue
            settled = back.get(undo.sha, set()) | _only_gave_back(vault, undo, by_sha)
            rows, private = [], False
            for change in _changes(vault, undo):
                found = None if settled & {change.path, change.left_at} else _standing(reading, undo, change)
                label = reading.label(undo, change, found[0] if found else None)
                private = private or label.visibility == "private"
                if undo.key in quiet and found is not None:
                    if _kind(change) not in ("edited", "deleted"):
                        continue  # its path may be all that is left of the name
                    found = found[0], FileUndo(found[0], found[1].action)
                if found is not None and visible_to(label, reader, policy) and _named(paths, found[0], change):
                    rows.append((change, *found, label))
            out += [
                Undone(
                    path=here,
                    change=_kind(change),
                    moved_to=change.left_at if _kind(change) == "moved" else None,
                    commit=undo.sha,
                    undone_at=undo.at,
                    reason=None if undo.key in quiet else undo.reason,
                    diff=shown.diff,
                    diff_cut=shown.diff_cut,
                    label=label,
                    reason_visibility="private" if private else "normal",
                )
                for change, here, shown, label in rows
            ]
    return out


def _named(paths: Sequence[str], here: str, change: _Change) -> bool:
    """Whether the change is of one of ``paths``: the note, or a folder it is or was in. All, when none is given."""
    if not paths:
        return True
    return any(p == want or p.startswith(f"{want}/") for want in paths for p in (here, change.path, change.left_at))


def _path_arg(vault: Path, name: str) -> str:
    """A path argument, vault-relative. The note may be gone, so it isn't looked up."""
    from scout.kb.read import UsageError

    path = PurePosixPath(name)
    if path.is_absolute():
        root = next((r for r in (vault, vault.resolve()) if path.is_relative_to(r)), None)
        if root is None:
            raise UsageError(f"{name}: not in this vault")
        path = path.relative_to(root)
    if ".." in path.parts:
        raise UsageError(f"{name}: not a path in the vault")
    return "" if path == PurePosixPath(".") else path.as_posix()


def cmd_undone(vault: Path, reader: str, paths: Sequence[str]) -> Output:
    """``scoutctl kb undone``'s result. Exit 1 when git can't say, so a run never takes that for "none"."""
    from scout.kb.read import Output, _mark

    wanted = [_path_arg(vault, p) for p in paths]
    try:
        rows = undone(vault, reader, () if "" in wanted else wanted)
    except Unreadable as e:
        return Output(data={"error": str(e)}, lines=[f"error: {e}"], code=1)
    lines = []
    for r in rows:
        did = f"moved to {r.moved_to}" if r.change == "moved" else r.change
        lines += [f"{_mark(r.label)}{r.path}: {did}, undone {r.undone_at[:16].replace('T', ' ')} ({r.commit[:12]})"]
        if r.reason:
            lines.append(f"  why: {r.reason}")
        lines += [f"  {line}" for line in (r.diff or "").splitlines()]
        if r.diff_cut:
            lines.append("  (the rest of the change isn't shown)")
    if not rows:
        lines = ["No undone changes" + (" to these notes." if paths else ".")]
    return Output(data=[r.to_json() for r in rows], lines=lines, labels=[r.label.to_json() for r in rows])
