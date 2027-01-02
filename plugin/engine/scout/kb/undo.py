"""``scoutctl kb undo``: take back what one or more saves did to the notes, and keep every later edit.

A save is a commit of the vault, as ``scoutctl kb delta`` lists them. The owner names one save, or several (the app
groups the saves of one run), and may narrow the undo to some notes with ``--note``. Only files under
``knowledge-base/`` are undone: a run's logs, action items and brain files saved in the same commit stay.

The merge is the one ``scoutctl changes`` undoes a run's own changes with (:mod:`scout.changes.actions`): a positional
3-way merge per file, so lines edited elsewhere in the note since stay, and an edit to the same lines refuses. On top
of it, this module:

- **joins the saves of one note.** Saves that follow each other directly on a note are undone as one step, from
  the newest one's version to the version before the oldest. Saves with someone else's edit between them are undone
  one after the other, newest first. Nothing is written until every step is worked out;
- **is all or nothing.** A note that can't be undone (:data:`WHY`) refuses the whole call, and the answer says which
  notes and why, so the owner can leave them out. A note already back as it was is only reported;
- **never opens a note up.** Undoing the save that made a note private, or moved it to a private folder, would let
  more readers see it, so that is refused (:func:`_opens`);
- **takes a rename or a merge of notes back whole.** The save :mod:`scout.kb.rename` made
  (:data:`JOINT_TRAILER`) changed links outside ``knowledge-base/`` too, so all its files are undone. A note a merge
  made private goes back to what it was if nobody edited it since: that text is what its readers saw before the merge;
- **is one commit** through ``scripts/git-safe-commit.sh``, made while holding the vault's session lock, so it can't
  land in the middle of a run. If no commit lands, the files are put back. The undo is itself a save: undo it to get
  the change back.

Git can't tell who typed a line. A save commits a note as it stands, so what the owner typed in it while the run was
going, and hadn't saved, is in the run's save and goes back with it. The preview says so (:data:`SAVED_ALONG`).

A merge made no change of its own that can be told from what it joined, and the saves it joined are listed themselves,
so it is never undone: a note that only a merge among the named saves changed is refused (``merged-in``).

The commit also records the undo for later runs, in its trailers (:func:`trailers`): that it took a change back, and
the owner's reason if they gave one. :mod:`scout.kb.undone` reads them, so a run doesn't make the same change again.

It is the owner's: a scheduled run, or any other reader, is refused. The commit subject names no note.
"""

from __future__ import annotations

import datetime as dt
import difflib
import os
import re
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field
from pathlib import Path
from typing import TYPE_CHECKING, Any

from scout import delegate_apply as da
from scout.changes import actions
from scout.changes.actions import _ABSENT, ActionRefused, _Entries, _Op, _State, _Step
from scout.kb.name_uses import frontmatter_end, names_of, without_links
from scout.plural import count
from scout.repo_sync import RepoSyncError, headless_gate

if TYPE_CHECKING:
    from scout.kb.privacy import Label

SCHEMA_VERSION = 1
SCOPE = "knowledge-base/"
SUBJECT_PREFIX = "undo: "  # the app reads it as the owner's own undo (KBChangeSource)
JOINT_TRAILER = "Scout-Notes"  # on the save of `scoutctl kb rename` and `kb merge`: undone whole, links included
MAX_COMMITS = 200
MAX_DIFF_LINES = 400  # per note, in the answer
MAX_REASON = 300  # characters: one line in the commit message, read by every run
_SHA = re.compile(r"[0-9a-f]{7,64}")

# The record in the undo's commit message. ``taken-back``: the notes lost a change, which a run may not simply make
# again. ``put-back``: only earlier undos were undone, so the notes have their change again. ``Scout-Undo-Of`` names
# each earlier undo that this one undid; a sync may replay a commit under a new id, so a reader also looks at the note.
# ``Scout-Undo-With`` names each other save taken back together with a rename or a merge of notes: what that one changed
# in a note's links is told to later runs, and the rename's own link changes aren't.
TRAILER = "Scout-Undo"
TAKEN_BACK, PUT_BACK = "taken-back", "put-back"
_KIND_LINE = re.compile(rf"^{TRAILER}: ({TAKEN_BACK}|{PUT_BACK})$", re.MULTILINE)
_OF_LINE = re.compile(rf"^{TRAILER}-Of: ([0-9a-f]{{40,64}})$", re.MULTILINE)
_WITH_LINE = re.compile(rf"^{TRAILER}-With: ([0-9a-f]{{40,64}})$", re.MULTILINE)
_REASON_LINE = re.compile(rf"^{TRAILER}-Reason: (.+)$", re.MULTILINE)

# What no undo can tell apart, said wherever one is previewed (the app's sheet says it in its own words).
SAVED_ALONG = (
    "Anything you typed in these notes while the run was going was saved with it and goes back too: "
    "check the lines first."
)

# Why a note can't be undone: the code, and the sentence the CLI prints and the app shows.
WHY = {
    "edited-since": "The same lines were edited again after this save, or the note was moved or removed.",
    "unsaved-edits": "The note has edits that aren't saved to the vault's history yet.",
    "would-open-up": "Undoing this would let more readers see the note. Change its privacy by hand first.",
    "merged-in": "A merge of two versions of the vault brought this change in. Undo the save that made it instead.",
    "moved-across": "This save moved the file in or out of the knowledge base.",
    "not-a-plain-file": "It is a link or something else than a plain file.",
    "unreadable": "The vault's history of this note can't be read.",
}


@dataclass
class FileUndo:
    """What the undo does to one file. ``path`` is where the file ends up; ``old_path`` where it is now, when the
    undo moves it."""

    path: str
    action: str  # restored (a deleted file is back) | removed (an added file goes) | moved | edited
    old_path: str | None = None
    added: int = 0
    removed: int = 0
    diff: str | None = None  # None: not text
    diff_cut: bool = False

    def to_json(self) -> dict[str, Any]:
        return {
            "path": self.path,
            "old_path": self.old_path,
            "action": self.action,
            "added": self.added,
            "removed": self.removed,
            "diff": self.diff,
            "diff_cut": self.diff_cut,
        }


@dataclass
class Undo:
    """An undo worked out against the working tree. With ``refused`` rows nothing may be written."""

    commits: list[str]
    files: list[FileUndo] = field(default_factory=list)
    already: list[str] = field(default_factory=list)
    refused: list[tuple[str, str]] = field(default_factory=list)  # (path, a key of WHY)
    other_files: int = 0  # files of these saves outside knowledge-base/, which stay as they are
    commit: str | None = None  # the undo's own commit, once made
    ops: list[_Op] = field(default_factory=list)

    @property
    def undone(self) -> bool:
        return self.commit is not None

    def to_json(self) -> dict[str, Any]:
        return {
            "schema_version": SCHEMA_VERSION,
            "undone": self.undone,
            "commit": self.commit,
            "commits": self.commits,
            "files": [f.to_json() for f in self.files],
            "already": self.already,
            "refused": [{"path": p, "reason": why, "message": WHY[why]} for p, why in self.refused],
            "other_files": self.other_files,
        }

    def lines(self) -> list[str]:
        out = []
        for f in self.files:
            size = f" (+{f.added} -{f.removed} lines)" if f.action in ("edited", "moved") else ""
            what = {
                "restored": f"{f.path}: put back",
                "removed": f"{f.path}: removed, this save added it",
                "moved": f"{f.old_path}: moved back to {f.path}{size}",
                "edited": f"{f.path}: changes taken back{size}",
            }
            out.append(what[f.action])
        out += [f"{p}: already as it was before" for p in self.already]
        out += [f"{p}: can't be undone. {WHY[why]}" for p, why in self.refused]
        if self.files:
            out.append(SAVED_ALONG)
        if self.other_files:
            out.append(f"{count(self.other_files, 'file')} outside {SCOPE} in these saves: left as they are")
        return out


def _bad(message: str) -> RepoSyncError:
    return RepoSyncError("bad_arguments", f"refused: {message}")


# ----- which saves and notes ---------------------------------------------------------------------


def _in_history_order(vault: Path, names: Sequence[str]) -> list[str]:
    """The full shas of ``names``, each once, newest first as HEAD's history has them. Refused when one isn't a commit
    id of HEAD's history: never a branch, a search or a range."""
    if not names:
        raise _bad("name at least one save (a commit id from `scoutctl kb delta`)")
    if len(names) > MAX_COMMITS:
        raise _bad(f"at most {MAX_COMMITS} saves per call")
    found: set[str] = set()
    for name in names:
        full = None
        if _SHA.fullmatch(name):
            full = actions._git(vault, "rev-parse", "-q", "--verify", "--end-of-options", f"{name}^{{commit}}")
        sha = (full or "").strip()
        if not sha or not sha.startswith(name):  # a branch may be named like an id: git prefers the name
            raise _bad(f"{name!r} isn't the id of a save in this vault")
        if actions._git(vault, "merge-base", "--is-ancestor", sha, "HEAD") is None:
            raise _bad(f"{name} isn't in the history of the vault's current branch")
        found.add(sha)
    if len(found) == 1:
        return list(found)
    history = (actions._git(vault, "rev-list", "--topo-order", "HEAD", "--") or "").split()
    shas = [sha for sha in history if sha in found]
    if set(shas) != found:
        raise RepoSyncError("git_unreadable", "refused: the vault's history can't be read right now")
    return shas


def _note_arg(vault: Path, name: str) -> str:
    """A ``--note`` as a vault-relative path under ``knowledge-base/``. The file may be gone, so it isn't looked up."""
    path = Path(name)
    if path.is_absolute():
        try:
            path = path.relative_to(vault)
        except ValueError:
            raise _bad(f"--note {name}: not in this vault") from None
    rel = path.as_posix()
    if not rel.startswith(SCOPE) or ".." in path.parts:
        raise _bad(f"--note {name}: only files under {SCOPE} can be undone")
    return rel


def _merges(vault: Path, commits: Sequence[str]) -> set[str]:
    """Those of ``commits`` with more than one parent."""
    raw = actions._git(vault, "rev-list", "--no-walk", "--min-parents=2", *commits, "--")
    if raw is None:
        raise RepoSyncError("git_unreadable", "refused: the vault's history can't be read right now")
    return set(raw.split())


def _merge_paths(vault: Path, sha: str) -> list[str]:
    """What the merge ``sha`` changed against its first parent, as ``kb delta`` lists it (a rename: both paths)."""
    raw = actions._git_bytes(vault, "diff-tree", "-r", "-z", "--name-only", "--no-renames", f"{sha}^1", sha, "--")
    if raw is None:
        raise RepoSyncError("git_unreadable", f"refused: the save {sha[:12]} can't be read")
    return [p for p in os.fsdecode(raw).split("\0") if p]


@dataclass(frozen=True)
class _Joint:
    """A rename or a merge of notes (:mod:`scout.kb.rename`), or the undo of one."""

    gone: str | None = None  # the note a merge took in
    kept: frozenset[str] = frozenset()  # the note it went into
    rename: bool = False  # the save of a `kb rename`: its two paths are one note, whatever other saves wrote in it


def _joint(vault: Path, sha: str) -> _Joint | None:
    """``sha`` as a joint save, or None. The trailer says it is one and the save has to look like it: at most one note
    removed and one added, a merged note's text in another note, and in files outside ``knowledge-base/`` only links
    changed."""
    raw = actions._git(vault, "log", "-1", f"--format=%(trailers:key={JOINT_TRAILER},valueonly)", sha, "--")
    verb = (raw or "").strip()
    if verb not in ("rename", "merge", "undo"):
        return None
    listed = actions._git_bytes(vault, "diff-tree", "-r", "-z", "--name-status", "--no-renames", f"{sha}^1", sha, "--")
    fields = os.fsdecode(listed or b"").split("\0")[:-1]
    rows = list(zip(fields[1::2], fields[::2], strict=False))
    by = {status: [path for path, s in rows if s == status] for status in "ADM"}
    if not rows or sum(map(len, by.values())) != len(rows) or not all(path.endswith(".md") for path, _s in rows):
        return None
    moved = by["A"] + by["D"]
    if len(by["A"]) > 1 or len(by["D"]) > 1 or not all(path.startswith(SCOPE) for path in moved):
        return None
    for path in by["M"]:
        if not path.startswith(SCOPE):
            old, new = _text_at(vault, f"{sha}^1", path), _text_at(vault, sha, path)
            if old is None or new is None or without_links(old) != without_links(new):
                return None
    if len(moved) != 1:
        return _Joint(rename=verb == "rename")
    alone, together = (f"{sha}^1", sha) if by["D"] else (sha, f"{sha}^1")
    text = _text_at(vault, alone, moved[0])
    said = None if text is None else _said(text[frontmatter_end(text) :])
    kept = [
        path
        for path in by["M"]
        if path.startswith(SCOPE) and said is not None and said <= _said(_text_at(vault, together, path) or "")
    ]
    if not kept:
        return None
    return _Joint(moved[0], frozenset(kept)) if by["D"] else _Joint()


def joint_status(vault: Path, sha: str) -> _Entries | None:
    """What a rename or merge of notes (or its undo) changed, as ``name_status`` lists it, with the renamed note's two
    paths as one rename. git pairs them only while enough of the text is the same, and in a short note the new name,
    heading and aliases are most of it. Two notes that don't name each other stay as git lists them: an undo of a merge
    together with a save that added a note removes one and brings the other back, and they aren't one note."""
    entries = actions.name_status(vault, sha)
    gone = [sides[0] for status, sides in entries or [] if status == "D"]
    new = [sides[0] for status, sides in entries or [] if status == "A"]
    if entries is None or len(gone) != 1 or len(new) != 1:
        return entries
    old, now = _text_at(vault, f"{sha}^1", gone[0]), _text_at(vault, sha, new[0])
    joint = _joint(vault, sha)
    sure = joint is not None and joint.rename
    if old is None or now is None or not _one_note(gone[0], old, new[0], now, sure=sure):
        return entries
    return [("R000", (gone[0], new[0])), *((status, sides) for status, sides in entries if status not in ("A", "D"))]


def _one_note(rel: str, text: str, other: str, other_text: str, *, sure: bool = False) -> bool:
    """Whether the two files are one note under two paths: the same ``name:``, or the same file name and no other
    ``name:``, or one's file name among the other's aliases, where ``kb rename`` keeps it; and, under the title, not a
    line on each side that the other lacks. A person and a project can share a file name, and two notes a ``name:``.
    ``sure``: a ``kb rename`` made one from the other, so the names are enough."""
    a, b = names_of(rel, text), names_of(other, other_text)
    same = a.name == b.name if a.name and b.name else a.stem.casefold() == b.stem.casefold()
    if not same and a.stem not in b.declared and b.stem not in a.declared:
        return False
    if sure:
        return True
    mine, others = _under_title(text), _under_title(other_text)
    return mine <= others or others <= mine


def _under_title(text: str) -> set[str]:
    """What a note says beside its title, which a rename changes, whatever its links say."""
    from scout.kb.rename import _title  # it imports this module

    title = _title(text)
    body = text[frontmatter_end(text) :] if title is None else text[frontmatter_end(text) : title[0]] + text[title[1] :]
    return _said(body)


def _guessed(vault: Path, step: _Step, commits: Sequence[str]) -> bool:
    """Whether only git's likeness pairs the step's two paths. Two notes made from one template look alike, so what was
    written in one since must not move into the other."""
    if step.read == step.write or not step.read.endswith(".md") or not step.write.endswith(".md"):
        return False
    before, after = actions._blob(vault, step.before), actions._blob(vault, step.after)
    if before is None or after is None:
        return False
    old, new = (raw.decode("utf-8", errors="replace").replace("\r\n", "\n") for raw in (before, after))
    return not _one_note(step.write, old, step.read, new, sure=_only_renames(vault, step, commits))


def _only_renames(vault: Path, step: _Step, commits: Sequence[str]) -> bool:
    """Whether ``kb rename`` alone led from the step's older path to its newer one."""
    came: dict[str, str] = {}
    for sha in commits:
        joint = _joint(vault, sha)
        if joint is not None and joint.rename:
            for status, sides in joint_status(vault, sha) or []:
                if status[:1] == "R":
                    came.setdefault(sides[1], sides[0])  # newest save first
    path = step.read
    while path != step.write and path in came:
        path = came.pop(path)
    return path == step.write


def _text_at(vault: Path, commit: str, path: str) -> str | None:
    raw = actions._git_bytes(vault, "cat-file", "blob", f"{commit}:{path}")
    try:
        return None if raw is None else raw.decode("utf-8").removeprefix("\ufeff").replace("\r\n", "\n")
    except UnicodeDecodeError:
        return None


def _said(text: str) -> set[str]:
    """The lines of a note, whatever their heading level and whatever their links say."""
    return {row for line in without_links(text).split("\n") if (row := line.strip().lstrip("#").strip())}


# ----- one step per note -------------------------------------------------------------------------


class _Collected:
    """The steps of every save, newest first, joined where one save follows another directly on the same file."""

    def __init__(self) -> None:
        self.steps: list[_Step] = []

    def add(self, older: _Step) -> None:
        for i in range(len(self.steps) - 1, -1, -1):
            step = self.steps[i]
            if step.write == older.read and step.before == older.after:
                self.steps[i] = _Step(step.read, older.write, older.before, step.after)
                return
            if {step.read, step.write} & {older.read, older.write}:
                break  # another version stood there in between: undone after that step, never joined past it
        self.steps.append(older)


def _collect(vault: Path, undo: Undo, notes: Sequence[str]) -> list[_Step]:
    """Every step to undo, in the order to undo them. ``notes`` limits it to those files, followed back through the
    renames these saves made; one that none of them touched is refused."""
    wanted = set(notes)
    seen: set[str] = set()
    others: set[str] = set()
    across: list[str] = []
    merged: set[str] = set()
    collected = _Collected()
    merges = _merges(vault, undo.commits)

    def pick(entries: _Entries, joint: bool) -> list[str]:
        out: list[str] = []
        for _status, sides in entries:
            inside = [p for p in sides if joint or p.startswith(SCOPE)]
            if not inside:
                others.update(sides)
                continue
            if notes and not wanted & set(sides):
                continue
            seen.update(sides)
            wanted.update(sides)
            if len(inside) != len(sides):
                across.append(inside[0])
                continue
            out += sides
        return sorted(set(out))

    for sha in undo.commits:
        if sha in merges:
            for path in _merge_paths(vault, sha):
                (merged if path.startswith(SCOPE) else others).add(path)
            continue
        picked: list[str] = []
        joint = _joint(vault, sha) is not None

        def noted(entries: _Entries, into: list[str] = picked, joint: bool = joint) -> list[str]:
            into += pick(entries, joint)
            return into

        plan = actions._plan(vault, sha, noted, joint_status if joint else None)
        if isinstance(plan, str):
            if plan == "root-commit":
                raise RepoSyncError(
                    "first_save", f"refused: {sha[:12]} is the first save in the vault's history; undo it by hand"
                )
            if picked:
                undo.refused += [(p, "unreadable") for p in picked]
            elif actions.name_status(vault, sha) is None:
                raise RepoSyncError("git_unreadable", f"refused: the save {sha[:12]} can't be read")
            continue
        for step in plan.steps:
            collected.add(step)
    undo.refused += [(p, "moved-across") for p in across]
    merged -= seen  # the saves it joined are undone themselves
    undo.refused += [(p, "merged-in") for p in merged if not notes or p in wanted]
    undo.other_files = len(others)
    missing = [n for n in notes if n not in seen | merged]
    if missing:
        raise _bad(f"--note {missing[0]}: not changed by {'this save' if len(undo.commits) == 1 else 'these saves'}")
    return collected.steps


# ----- working it out ----------------------------------------------------------------------------


class _Tree:
    """The working tree with the steps worked out so far applied, and nothing written."""

    def __init__(self, vault: Path) -> None:
        self.vault = vault
        self.first: dict[str, _State] = {}
        self.now: dict[str, _State] = {}

    def read(self, rel: str) -> _State:
        if rel not in self.now:
            self.first[rel] = self.now[rel] = actions._current(self.vault / rel)
        return self.now[rel]

    def apply(self, ops: Sequence[_Op]) -> bool:
        """Whether every op still fits; none is applied when one doesn't."""
        if any(self.read(op.path) != op.expect for op in ops):
            return False
        for op in ops:
            self.now[op.path] = _ABSENT if op.data is None else ("file", op.data, op.mode)
        return True

    def ops(self) -> list[_Op]:
        """One write per path whose content differs from what is on disk."""
        out = []
        for rel in sorted(self.now):
            kind, data, bits = self.now[rel]
            if self.now[rel] == self.first[rel]:
                continue
            out.append(_Op(rel, data if kind == "file" else None, bits or 0o644, expect=self.first[rel]))
        return out


def _dirty(vault: Path, paths: Sequence[str]) -> set[str] | None:
    """Those of ``paths`` with uncommitted edits, staged or not; None when git can't say."""
    raw = actions._git_bytes(
        vault, "--literal-pathspecs", "status", "--porcelain", "-z", "--no-renames", "--untracked-files=all", "--",
        *paths,
    )  # fmt: skip
    return None if raw is None else {rec[3:] for rec in os.fsdecode(raw).split("\0") if len(rec) > 3}


def _is_back(vault: Path, step: _Step, tree: _Tree) -> bool:
    """Whether the file already is as it was before the step's saves, by hand or by an earlier undo."""
    if step.before is None:
        return tree.read(step.read)[0] == "absent"
    if step.read != step.write and tree.read(step.read)[0] != "absent":
        return False
    kind, data, _bits = tree.read(step.write)
    before = actions._blob(vault, step.before)
    if kind != "file" or before is None:
        return False
    if data == before:
        return True
    after = actions._blob(vault, step.after)
    if step.after is None or step.read != step.write or after is None:
        return False
    if any(map(actions._binary, (data, before, after))):
        return False
    return actions._merge(vault, data, after, before) == data  # edited since, and none of the saves' lines are left


def _lives_on(vault: Path, step: _Step, tree: _Tree, commits: Sequence[str]) -> bool:
    """Whether the note these saves added, or removed and an undo put back, is gone only because it was renamed, moved
    or merged into another since: what it said is still there under another name. Undoing them would then do nothing,
    or bring a second copy."""
    blob = step.after if step.before is None else step.before
    if (step.before is None) == (step.after is None) or blob is None:
        return False
    tree.read(step.read)
    if tree.first[step.read][0] != "absent":
        return False
    raw = actions._blob(vault, blob)
    text = None if raw is None else raw.decode("utf-8", errors="replace").replace("\r\n", "\n")
    wrote = set() if text is None else _said(text[frontmatter_end(text) :]) - {""}
    todo, seen = [(step.read, False)], set()
    while todo:
        path, merged = todo.pop()
        if path in seen:
            continue
        seen.add(path)
        kind, data, _bits = actions._current(vault / path)
        if kind != "absent":  # after a merge the note was there before: only the lines tell
            if not merged or data is None or wrote & _said(data.decode("utf-8", errors="replace")):
                return True
            continue
        sha = actions._git(
            vault,
            "--literal-pathspecs",
            "log",
            "-1",
            "--format=%H",
            "--no-renames",
            "--diff-filter=D",
            "HEAD",
            "--",
            path,
        )
        if not (sha := (sha or "").strip()) or sha in commits:
            continue
        joint = _joint(vault, sha)
        if joint is not None and joint.gone == path:
            todo += [(kept, True) for kept in joint.kept]
            continue
        entries = (joint_status if joint is not None else actions.name_status)(vault, sha)
        todo += [(sides[1], merged) for _s, sides in entries or [] if len(sides) == 2 and sides[0] == path]
    return False


def _label_opens(vault: Path, step: _Step, now: _State, then: _State) -> bool:
    """Whether the undone file would be readable by someone its present version isn't."""
    from scout.kb.privacy import classify, decode_head, load_policy

    if now[0] != "file" or then[0] != "file":
        return False
    policy = load_policy(vault)

    def label(rel: str, data: bytes) -> Label:
        return classify(rel, decode_head(data) if rel.lower().endswith(".md") else None, policy)

    return _opens(label(step.read, now[1]), label(step.write, then[1]))


def _opens(before: Label, after: Label) -> bool:
    """Whether ``after`` admits a reader ``before`` didn't, by any field :func:`scout.kb.privacy.visible_to` or
    sharing reads."""
    from scout.kb.privacy import scope_widens

    if before.visibility == "private" and after.visibility != "private":
        return True
    if any(
        getattr(before, held) and not getattr(after, held)
        for held in ("local_only", "shared_source", "delegate_source", "unaccepted")
    ):
        return True
    if before.delegate_scope is not None and (
        after.delegate_scope is None or set(after.delegate_scope) - set(before.delegate_scope)
    ):
        return True
    return scope_widens(before.federation_scope, after.federation_scope) or scope_widens(
        before.federation_scope_declared, after.federation_scope_declared
    )


def _was_so(vault: Path, sha: str, joint: _Joint, step: _Step) -> bool:
    """Whether the kept note's privacy before the merge ``sha`` is what its text had then: all the merge narrowed came
    from the note it took in, which goes back to its own file."""
    from scout.kb.privacy import classify, decode_head, load_policy, scope_widens
    from scout.kb.rename import _shared_by

    before, after = actions._blob(vault, step.before), actions._blob(vault, step.after)
    taken = actions._git_bytes(vault, "cat-file", "blob", f"{sha}^1:{joint.gone}")
    if joint.gone is None or step.read != step.write or step.write not in joint.kept:
        return False
    if before is None or after is None or taken is None:
        return False
    policy = load_policy(vault)
    was, now = (classify(step.write, decode_head(data), policy) for data in (before, after))
    other = classify(joint.gone, decode_head(taken), policy)
    if now.visibility == "private" and "private" not in (was.visibility, other.visibility):
        return False
    if any(
        getattr(now, held) and not getattr(was, held) and not getattr(other, held)
        for held in ("local_only", "shared_source", "delegate_source", "unaccepted")
    ):
        return False
    if now.delegate_scope is not None:
        both = [set(label.delegate_scope) for label in (was, other) if label.delegate_scope is not None]
        if not both or set.intersection(*both) - set(now.delegate_scope):
            return False
    return not scope_widens(
        now.federation_scope, _shared_by(was.federation_scope, other.federation_scope)
    ) and not scope_widens(
        now.federation_scope_declared, _shared_by(was.federation_scope_declared, other.federation_scope_declared)
    )


def _work_out(vault: Path, undo: Undo, steps: Sequence[_Step]) -> None:
    paths = sorted({p for s in steps for p in (s.read, s.write)})
    if not paths:
        return
    dirty = _dirty(vault, paths)
    if dirty is None:
        raise RepoSyncError("git_unreadable", "refused: git can't say which notes have unsaved edits")
    tree = _Tree(vault)
    stopped: set[str] = set()  # the files of a refused step: an older step on them isn't tried
    done: list[_Step] = []
    joint = _joint(vault, undo.commits[0]) if len(undo.commits) == 1 else None

    def refuse(step: _Step, why: str) -> None:
        if step.read not in stopped:
            undo.refused.append((step.read, why))
        stopped.update((step.read, step.write))

    for step in steps:
        ends = {step.read, step.write}
        if ends & stopped:
            stopped |= ends
        elif step.before is None and step.after is None:  # these saves made it and removed it again
            continue
        elif not all(actions._inside(vault, p) for p in ends):
            refuse(step, "not-a-plain-file")
        elif ends & dirty:
            refuse(step, "unsaved-edits")
        elif step.after is not None and step.after.mode == actions._LINK_MODE:
            refuse(step, "not-a-plain-file")
        elif step.before == step.after and step.read == step.write:
            undo.already.append(step.write)
        elif _lives_on(vault, step, tree, undo.commits):
            refuse(step, "edited-since")
        elif _is_back(vault, step, tree):
            undo.already.append(step.write if step.before is not None else step.read)
        else:
            was, saved = tree.read(step.read), dict(tree.now)
            if was[1] != actions._blob(vault, step.after) and _guessed(vault, step, undo.commits):
                refuse(step, "edited-since")
                continue
            ops = actions._undo_step(vault, step, tree.read)
            if isinstance(ops, str):
                refuse(step, "unreadable" if ops == "git-unreadable" else "edited-since")
            elif not tree.apply(ops):
                refuse(step, "edited-since")
            elif _label_opens(vault, step, was, tree.read(step.write)) and not (
                joint and was[1] == actions._blob(vault, step.after) and _was_so(vault, undo.commits[0], joint, step)
            ):
                tree.now = {rel: saved.get(rel, tree.first[rel]) for rel in tree.now}
                refuse(step, "would-open-up")
            else:
                done.append(step)
    undo.ops = tree.ops()
    undo.files = _describe(tree, done)
    named = {f.path for f in undo.files} | {p for p, _ in undo.refused}
    undo.already = sorted(set(undo.already) - named)
    undo.refused.sort()


def _describe(tree: _Tree, steps: Sequence[_Step]) -> list[FileUndo]:
    """What the undo does to each file, for the owner to read before they say yes."""
    moves: dict[str, str] = {}  # where a file ends up -> where it is now
    for step in steps:
        start = moves.pop(step.read, step.read)
        if step.before is not None and step.after is not None:
            moves[step.write] = start
    changed = {rel for rel in tree.now if tree.now[rel] != tree.first[rel]}
    out = []
    for new, old in moves.items():
        if new != old and {new, old} <= changed and tree.now[old][0] == "absent" and tree.first[new][0] == "absent":
            out.append(_file("moved", new, tree.first[old][1], tree.now[new][1], old))
            changed -= {new, old}
    for rel in changed:
        first, now = tree.first[rel], tree.now[rel]
        action = "restored" if first[0] == "absent" else "removed" if now[0] == "absent" else "edited"
        out.append(_file(action, rel, first[1], now[1], None))
    return sorted(out, key=lambda f: f.path)


def _file(action: str, path: str, old: bytes, new: bytes, old_path: str | None) -> FileUndo:
    row = FileUndo(path, action, old_path)
    try:
        if actions._binary(old) or actions._binary(new):
            return row
        before, after = old.decode("utf-8"), new.decode("utf-8")
    except UnicodeDecodeError:
        return row
    lines = list(difflib.unified_diff(_rows(before), _rows(after), lineterm=""))[2:]
    row.added = sum(1 for line in lines if line.startswith("+"))
    row.removed = sum(1 for line in lines if line.startswith("-"))
    row.diff_cut = len(lines) > MAX_DIFF_LINES
    row.diff = "\n".join(lines[:MAX_DIFF_LINES])
    return row


def _rows(text: str) -> list[str]:
    rows = text.split("\n")
    if not rows[-1]:
        return rows[:-1]
    return [*rows[:-1], f"{rows[-1]}\n\\ No newline at end of file"]


def preview(vault: Path, commits: Sequence[str], notes: Sequence[str] = ()) -> Undo:
    """The undo of ``commits`` (of ``notes`` alone, when given) as the vault is now. Writes nothing."""
    vault = vault.resolve()
    if not actions._at_top(vault):
        raise RepoSyncError("git_unreadable", f"refused: {vault} isn't the top folder of a git repository")
    undo = Undo(_in_history_order(vault, commits))
    _work_out(vault, undo, _collect(vault, undo, [_note_arg(vault, n) for n in notes]))
    return undo


# ----- doing it ----------------------------------------------------------------------------------


def ignored(vault: Path, ops: Sequence[_Op]) -> list[str]:
    """The files ``ops`` would add that the vault's ``.gitignore`` covers: written, they would be in no save."""
    new = [op.path for op in ops if op.data is not None and op.expect[0] == "absent"]
    if not new:
        return []
    out = da.git(vault, "check-ignore", "--no-index", "-z", "--stdin", input="\0".join(new) + "\0", check=False)
    if out.returncode not in (0, 1):
        raise RepoSyncError("git_unreadable", "refused: git can't say which files the vault ignores")
    return sorted(p for p in out.stdout.split("\0") if p)


@dataclass(frozen=True)
class Trailers:
    """What an undo's commit message records."""

    kind: str
    of: tuple[str, ...] = ()
    reason: str | None = None
    beside: tuple[str, ...] = ()  # the other saves taken back with a rename or a merge of notes


def trailers(record: Trailers) -> str:
    lines = [f"{TRAILER}: {record.kind}", *(f"{TRAILER}-Of: {sha}" for sha in record.of)]
    return "\n".join([*lines, *([f"{TRAILER}-Reason: {record.reason}"] if record.reason else [])])


def read_trailers(message: str) -> Trailers | None:
    """The record in a commit message, None when it has none."""
    kind, reason = _KIND_LINE.search(message), _REASON_LINE.search(message)
    if kind is None:
        return None
    said = reason[1].strip() if reason else None
    return Trailers(kind[1], tuple(_OF_LINE.findall(message)), said, tuple(_WITH_LINE.findall(message)))


def without_reason(message: str) -> str:
    """A commit message as it may leave this computer: one reason covers every note of the undo, and may be about one
    that stays home (Local-Only). Every line that reads as a reason goes, whoever wrote the commit."""
    return re.sub(rf"^{TRAILER}-Reason:.*\n?", "", message, flags=re.MULTILINE)


def clean_reason(text: str | None) -> str | None:
    """The owner's reason as one line, None when it says nothing. Refused past :data:`MAX_REASON` characters."""
    line = " ".join("".join(c if c.isprintable() else " " for c in text or "").split())
    if len(line) > MAX_REASON:
        raise _bad(f"--reason is {len(line)} characters long; at most {MAX_REASON}")
    return line or None


def _record(vault: Path, undo: Undo, reason: str | None) -> Trailers:
    """What this undo is to later runs, from what the named saves were. Taking back again what earlier undos had given
    back keeps the reason it was first undone for, unless the owner gives a new one."""
    raw = actions._git(vault, "log", "--no-walk=unsorted", "-z", "--format=%H%x1f%B", *undo.commits, "--")
    if raw is None:
        raise RepoSyncError("git_unreadable", "refused: the vault's history can't be read right now")
    of: list[str] = []
    gave_back: list[Trailers] = []
    for row in raw.split("\0"):
        sha, _, message = row.partition("\x1f")
        found = read_trailers(message) if message.startswith(SUBJECT_PREFIX) else None
        if found is not None and found.kind == TAKEN_BACK:
            of.append(sha.strip())
        elif found is not None:
            gave_back.append(found)
    if reason is None and len(gave_back) == len(undo.commits):
        reason = _first_reason(vault, gave_back)
    return Trailers(PUT_BACK if len(of) == len(undo.commits) else TAKEN_BACK, tuple(of), reason)


def _first_reason(vault: Path, gave_back: Sequence[Trailers]) -> str | None:
    """The one reason of the undos that ``gave_back`` undid; None with several, when one can't be read, or when it
    names a person ``kb forget`` took out."""
    from scout.kb import undone

    try:
        quiet = undone.hidden(vault)
    except undone.Unreadable:
        return None
    reasons = set()
    for sha in {sha for record in gave_back for sha in record.of}:
        at, _, message = (actions._git(vault, "log", "-1", "--format=%aI%x1f%B", sha, "--") or "").partition("\x1f")
        first = read_trailers(message)
        reasons.add(first.reason if first and undone.key_of(at.strip(), message) not in quiet else None)
    return reasons.pop() if len(reasons) == 1 else None


def _message(undo: Undo, record: Trailers) -> str:
    shown = ", ".join(sha[:7] for sha in undo.commits[:3])
    more = len(undo.commits) - 3
    saves = f"save{'s' if len(undo.commits) > 1 else ''} {shown}" + (f" and {more} more" if more > 0 else "")
    subject = f"{SUBJECT_PREFIX}took back changes to {count(len(undo.files), 'note')} ({saves})"
    return f"{subject}\n\n{trailers(record)}"


def commit_ops(vault: Path, ops: Sequence[_Op], message: str, commit: da.Committer) -> str:
    """Write ``ops`` and commit them as one save. When no commit lands, everything is put back as it was."""
    if covered := ignored(vault, ops):
        raise RepoSyncError(
            "ignored", f"refused: the vault's .gitignore covers {', '.join(covered)}, so it can't be saved"
        )
    head = da._head(vault)
    paths = [op.path for op in ops]
    try:
        actions._write(vault, ops)
    except ActionRefused as e:
        raise RepoSyncError(
            "note_changed", "refused: a note was edited just now; nothing was changed. Look at it, then try again"
        ) from e
    except OSError as e:
        raise RepoSyncError("write_failed", f"refused: the notes can't be written ({e}); nothing was changed") from e
    try:
        return commit(vault, message, paths)
    except BaseException as e:
        why = str(e.__cause__ or e) or type(e).__name__  # the commit script's own words
        if da._head(vault) != head:
            raise RepoSyncError(
                "commit_unclear", f"refused: the commit didn't report ({why}); check git log -1 and git status"
            ) from e
        da.git(vault, "reset", "-q", "--", *paths, check=False)  # unstage: a run must not commit it as its own
        try:
            actions._write(vault, [_reverse(op) for op in ops])
        except (ActionRefused, OSError) as failed:
            raise RepoSyncError(
                "commit_unclear",
                f"refused: no commit landed ({why}), and the notes couldn't be put back; check git status and git diff",
            ) from failed
        raise RepoSyncError("commit_failed", f"refused: no commit landed ({why}); the notes were put back") from e


def _reverse(op: _Op) -> _Op:
    kind, data, bits = op.expect
    left: _State = _ABSENT if op.data is None else ("file", op.data, op.mode)
    return _Op(op.path, data if kind == "file" else None, bits or 0o644, expect=left)


def undo(
    vault: Path,
    commits: Sequence[str],
    notes: Sequence[str] = (),
    *,
    reason: str | None = None,
    env: Mapping[str, str] | None = None,
    commit: da.Committer | None = None,
) -> Undo:
    """:func:`preview`, then written and committed unless a note was refused or nothing is left to undo. ``reason``
    is the owner's, kept in the commit for later runs."""
    from scout.repo_research import _git_busy

    headless_gate(os.environ if env is None else env, "Undoing a change to the notes")
    reason = clean_reason(reason)
    vault = vault.resolve()
    with da._session(vault, "kb undo"):
        if _git_busy(vault):
            raise RepoSyncError(
                "git_busy",
                "refused: the vault is on no branch, or in the middle of a merge, rebase, cherry-pick or revert; "
                "finish that first. Nothing was changed",
            )
        out = preview(vault, commits, notes)
        if out.ops and not out.refused:
            actions._sweep(vault, [op.path for op in out.ops], now=dt.datetime.now(dt.UTC))
            message = _message(out, _record(vault, out, reason))
            others = [sha for sha in out.commits if _joint(vault, sha) is None]
            if len(others) < len(out.commits):  # so undoing this puts every link back too
                message += "".join(f"\n{TRAILER}-With: {sha}" for sha in others) + f"\n{JOINT_TRAILER}: undo"
            out.commit = commit_ops(vault, out.ops, message, commit or da._default_commit)
    return out
