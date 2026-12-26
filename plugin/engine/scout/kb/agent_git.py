"""Agents' research notes and git: a scheduled run's git prints none of their text before the owner accepts them.

``git show HEAD`` or ``git diff`` in the vault prints every file a commit changed, a new research note included. Two
things keep its text back:

- **The attribute** (:data:`PATTERN`): one line in the repository's own ``info/attributes`` has git say "Binary files
  differ" for the folder. That file is never committed, so no commit can undo it, and it goes before every
  ``.gitattributes``. ``scoutctl repo sync`` adds it before it replays the first commit that touches the folder
  (:func:`hide_before_replay`). It holds for the owner's git too: ``git diff --text`` shows the notes.
- **The read gate** (:mod:`scout.hooks.kb_read_gate`): what the attribute doesn't cover. A blob named by its id prints
  whatever the attributes say (:func:`prints_unaccepted`), and a repository without the line hides nothing
  (:func:`is_hidden`), not even a note the owner deleted (:func:`in_history`).
"""

from __future__ import annotations

import re
import subprocess
from collections.abc import Iterable
from pathlib import Path

from scout import safe_write
from scout.kb import git_read
from scout.kb.privacy import FROM_AGENTS, classify, decode_head, load_policy, under_from_agents, visible_to

FOLDER = f"{FROM_AGENTS}agnes/"
PATTERN = "/knowledge-base/from-agents/agnes/** -diff"


def _repo(vault: Path) -> tuple[Path, str] | None:
    """The common git folder of the vault's repository, and the vault's place below its top (``""`` for the top)."""
    home = vault.resolve()
    found = git_read.find_repo(home, None, None)
    if found is None:
        return None
    place = git_read.rel_to(found[0], home)
    return found[1], f"{place}/" if place else ""


def is_hidden(vault: Path) -> bool:
    """Whether git prints no text of a file in the folder. Git is asked, so a later line that undoes
    :data:`PATTERN` counts; False when git can't say."""
    repo = _repo(vault)
    if repo is None:
        return False
    common, place = repo
    answer = git_read.git_out(common, ["check-attr", "diff", "--", f"{place}{FOLDER}note.md"])
    return answer is not None and answer.endswith(": diff: unset")


def in_history(vault: Path) -> bool:
    """Whether any commit touched the folder, under any letter case: its notes, rejected ones included, are in the
    repository's history. True when git can't say."""
    repo = _repo(vault)
    if repo is None:
        return False
    common, place = repo
    folder = f":(top,icase){place}{FOLDER.rstrip('/')}"
    answer = git_read.git_out(common, ["rev-list", "-1", "--all", "--", folder])
    return answer is None or bool(answer)


def ensure_hidden(vault: Path) -> None:
    """Add :data:`PATTERN` to the ``info/attributes`` of the vault's common git folder, keeping what it holds.

    Nothing is written when the line is there and in force. A symlink in the file's place is refused, and so is a
    file with another line that undoes this one: that line is the owner's, so it isn't overruled."""
    from scout.repo_sync import RepoSyncError

    repo = _repo(vault)
    if repo is None:
        raise RepoSyncError("attributes_unsafe", "refused: this vault has no git repository to hide agents' notes in")
    attributes = repo[0] / "info" / "attributes"
    if attributes.is_symlink() or attributes.parent.is_symlink():
        raise RepoSyncError(
            "attributes_unsafe",
            f"refused: {attributes} is a symlink, so agents' notes can't be hidden from a run's git; "
            "replace it with a plain file, then sync",
        )
    try:
        data = attributes.read_bytes() if attributes.exists() else b""
        if PATTERN.encode() not in data.splitlines():
            data += b"\n" if data and not data.endswith(b"\n") else b""
            attributes.parent.mkdir(exist_ok=True)
            safe_write.atomic_write_bytes(attributes, data + f"{PATTERN}\n".encode())
    except OSError as e:
        raise RepoSyncError(
            "attributes_unsafe", f"refused: {attributes} can't be written ({e}), so agents' notes can't be hidden"
        ) from e
    if not is_hidden(vault):
        raise RepoSyncError(
            "attributes_undone",
            f"refused: git would print agents' notes to a scheduled run; remove the line in {attributes} that "
            f"undoes '{PATTERN}', then sync",
        )


def hide_before_replay(vault: Path, old: str, new: str) -> None:
    """:func:`ensure_hidden` when a commit after ``old``, up to ``new``, touches the folder."""
    from scout.repo_sync import git

    folder = f":(top,icase){FOLDER.rstrip('/')}"
    if git(vault, "rev-list", "-1", "--full-history", f"{old}..{new}", "--", folder).stdout.strip():
        ensure_hidden(vault)


def prints_unaccepted(vault: Path, words: Iterable[str], reader: str) -> bool:
    """Whether a ``git show`` or ``git diff`` given ``words`` prints a note ``reader`` can't see: one of them names a
    blob (its id, ``<a>..<b>``, ``^<id>``, a tag on it), which git prints whatever the attributes say. The blob is
    judged by its own text at each path it has had; one git can't place counts as such a note."""
    repo = _repo(vault)
    if repo is None:
        return False
    common, place = repo
    revs = [rev for word in words for rev in re.split(r"\.{2,3}", word.lstrip("^")) if rev and rev[0] not in "-:"]
    for rev in dict.fromkeys(revs):
        oid = git_read.git_out(common, ["rev-parse", "--verify", "-q", f"{rev}^{{blob}}"])
        if not oid:
            continue
        places = git_read.blob_paths(common, oid)
        if not places:
            return True
        rels = [p[len(place) :] for p in places if p.casefold().startswith(place.casefold())]
        notes = [rel for rel in rels if under_from_agents(rel)]
        if not notes:
            continue
        text = _blob_head(common, oid)
        policy = load_policy(vault)
        if any(not visible_to(classify(rel, text, policy, unreadable=text is None), reader, policy) for rel in notes):
            return True
    return False


def _blob_head(common: Path, oid: str) -> str | None:
    """A blob's text as the classifier reads a file's; None when git can't give it."""
    try:
        done = subprocess.run(
            ["git", f"--git-dir={common}", "cat-file", "blob", oid],
            env=git_read._SAFE_GIT_ENV, capture_output=True, timeout=git_read.GIT_TIMEOUT_S, check=False,
        )  # fmt: skip
    except (OSError, subprocess.SubprocessError):
        return None
    return decode_head(done.stdout) if done.returncode == 0 else None
