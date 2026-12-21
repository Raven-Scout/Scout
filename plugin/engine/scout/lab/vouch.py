"""Owner comments in the Lab, verified when they are read (review of #831).

Only the owner steers the Lab: a comment by any author but ``scout`` is what a research run answers first and acts
on. A scheduled run can't write one through Scout (:func:`scout.lab.ops.refuse_in_a_run`, and its hook denies the
commands by name), but it edits the lab's front pages with its file tools too, so a line attributed to the owner can
still appear in a file. Nothing here changes a file to undo that (a post-run guard that removed such lines was
reverted: it could remove the wrong one). The engine checks each comment against the owner's record instead, when
it reads it, and an owner comment the record doesn't vouch for is plain text.

**The record.** :func:`scout.lab.ops.comment` appends one row here for every comment by any author but ``scout``,
before it writes the comment, outside runs only: ``lab-owner-acts.jsonl`` in the run brokers' owner folder
(``~/.local/state/scout/run-brokers/``, under the account's home from the account database, never ``$HOME``: a run
can't point the reader at a store of its own). No run can write that folder, in the hook layer or the kernel
profile (:data:`scout.kb.hook_paths.OWNER_STATE_NAMES`), and :func:`record` refuses in a scheduled run as well.
Each row holds the comment's :func:`key`, a hash of the thread's slug, the anchor the comment sits under (``thread``,
a QID or an EID), its author, its stamp and its whitespace-collapsed text, exactly the fields the parser reads back.
The plain slug, anchor, author and stamp are kept beside it to debug with, and so is a hash of the vault's real path,
which isn't matched on (a moved vault keeps its comments verified). The text itself isn't stored.

**Reading.** :func:`annotate` sets :attr:`scout.lab.model.Comment.verified` on a parsed thread: each top-level
comment by the owner is verified while the record holds a row for its key, and as many identical comments (the
same anchor, author, stamp and text) are verified as the record has rows for them, in file order, so a copy of a
vouched comment is not. So a comment copied under another question, moved to another thread, or edited is not
verified, nor is any reply by an author other than ``scout`` (the owner's path only writes top-level comments).
Scout's own comments are ``None``: they are never steering.

**What this doesn't cover** (the residuals):

- The record is per Mac: an owner comment written through the app or the CLI on another clone of the vault reads as
  unverified here.
- A comment the owner types by hand in an editor (or the app's KB editor) has no row: it is unverified, and
  ``scoutctl doctor`` asks the owner to post it again through the app or ``scoutctl lab comment`` and delete the
  hand-typed line (the new comment gets a new stamp, so the old line stays unverified).
- A run that rewords the question or experiment line an owner comment sits under keeps the comment verified (the
  anchor is the ID, not the line's text), and a ``status:`` a run changes by hand isn't covered by this piece.
- Nothing notices a deletion: a run can remove a verified owner comment, or Scout's reply to one (which makes the
  comment unanswered again, repeating the owner's own words), and the record can't tell.
- A comment the owner deleted can be replayed: its row stays, so a run that pastes the same line back (same anchor,
  author, stamp and text) has it read as verified again. There is no engine verb that deletes a comment to write a
  tombstone from: the owner deletes by editing the page, by hand or with the KB browser's edit, delete and rename of a
  Lab page, none of which calls the engine. A tombstone needs those paths to go through the engine first.
- Renaming a thread's slug (its folder and front page) unverifies its comments: the slug is in the key.
- Slug reuse: the rows outlive the thread. After a thread's folder is deleted or renamed, a new thread with the same
  slug and the same comment lines (anchor, author, stamp and text) reads the old rows as verified.
"""

from __future__ import annotations

import fcntl
import hashlib
import json
import os
import stat
from collections import Counter
from collections.abc import Mapping
from dataclasses import dataclass, field
from datetime import UTC, datetime
from pathlib import Path

from scout import safe_write
from scout.errors import LabError
from scout.kb import hook_paths
from scout.lab.model import RESERVED_HANDLE, Thread

STORE_NAME = "lab-owner-acts.jsonl"
_KEY_VERSION = "v1"


# The folders from the account's home down to the record: every one is opened without following a link
# (scout.safe_write.nofollow_dir), so a run that planted a link at a missing one can't take the record elsewhere.
STORE_PARTS: tuple[str, ...] = (".local", "state", "scout", hook_paths.RUN_BROKERS_NAME)


def store_path(name: str = STORE_NAME) -> Path:
    """The owner's record: under the account's home (:func:`scout.kb.hook_paths.account_home`), whatever ``HOME``
    says, in the run brokers' owner folder, which both run layers protect. ``name`` picks the record: the Lab's
    by default; the questions keep theirs beside it (:mod:`scout.questions.vouch`)."""
    return hook_paths.account_home().joinpath(*STORE_PARTS, name)


def key(slug: str, anchor: str, author: str, stamp: str | None, text: str) -> str:
    """A comment's identity: the thread, the anchor it sits under, its author, stamp and whitespace-collapsed text
    (what :func:`scout.lab.writer.add_comment` writes and the parser reads back), hashed."""
    raw = "\0".join((_KEY_VERSION, slug, anchor, author, (stamp or "").strip(), " ".join(text.split())))
    return hashlib.sha256(raw.encode("utf-8")).hexdigest()


def _vault_key(vault: Path) -> str:
    return hashlib.sha256(os.path.realpath(vault).encode("utf-8")).hexdigest()[:16]


def record(
    vault: Path,
    slug: str,
    anchor: str,
    author: str,
    stamp: str,
    text: str,
    env: Mapping[str, str] | None = None,
) -> None:
    """Vouch for an owner comment about to be written (:func:`scout.lab.ops.comment`, outside runs only).

    Every folder from the account's home down is opened without following a link and made 0700 when missing
    (:func:`scout.safe_write.nofollow_dir`), and the record itself is opened in the last one without following a link
    (:func:`scout.safe_write.open_append_at`, mode 0600): a link planted anywhere on the way is refused, never
    followed. Appended under an exclusive ``flock``, synced to disk; a store whose last line has no newline gets one
    first. Raises :class:`LabError` in a scheduled run, or when the row can't be written: then the comment isn't
    written either."""
    from scout.lab.ops import refuse_in_a_run

    refuse_in_a_run(f"vouching for a comment by {author!r}", env, vault)
    row = {
        "at": datetime.now(UTC).isoformat(),
        "slug": slug,
        "anchor": anchor,
        "author": author,
        "stamp": stamp.strip(),
        "key": key(slug, anchor, author, stamp, text),
        "vault": _vault_key(vault),
    }
    append_row(row)


def append_row(row: Mapping[str, object], name: str = STORE_NAME, what: str = "comment") -> None:
    """Append ``row`` to the owner's record ``name`` (:func:`record`'s write, with no run check of its own: the
    caller refuses a run first). Raises :class:`LabError` when it can't be written."""
    path = store_path(name)
    try:
        with (
            safe_write.nofollow_dir(hook_paths.account_home(), STORE_PARTS, create=True) as folder,
            safe_write.open_append_at(_must(folder), name, mode=0o600) as fh,
        ):
            fcntl.flock(fh.fileno(), fcntl.LOCK_EX)
            try:
                fh.write(("\n" if _torn_tail(fh.fileno()) else "") + json.dumps(row, sort_keys=True) + "\n")
                fh.flush()
                os.fsync(fh.fileno())
            finally:
                fcntl.flock(fh.fileno(), fcntl.LOCK_UN)
    except OSError as exc:
        raise LabError(
            f"cannot record the owner's {what} in {path} ({exc.__class__.__name__}: {exc.strerror}); "
            "nothing was written"
        ) from None


def _must(fd: int | None) -> int:
    if fd is None:  # nofollow_dir with create makes every folder, or raises
        raise FileNotFoundError("the owner's state folder")
    return fd


def _torn_tail(fd: int) -> bool:
    """Whether the open file is non-empty and its last byte isn't a newline."""
    size = os.fstat(fd).st_size
    return size > 0 and os.pread(fd, 1, size - 1) != b"\n"


@dataclass
class Vouches:
    """The record as read: how many rows vouch for each key, and why it couldn't be read (None when it could)."""

    counts: Counter[str] = field(default_factory=Counter)
    error: str | None = None


def load(name: str = STORE_NAME) -> Vouches:
    """Read the owner's record. A missing record vouches for nothing; one that can't be read, or can't be trusted,
    vouches for nothing and says why (``error``), so every owner comment reads as unverified until it is fixed.

    Can't be trusted (defence in depth; both run layers already deny writes there): a folder on the way is a link or
    not a folder (each opened with ``O_NOFOLLOW``, :func:`scout.safe_write.nofollow_dir`), the record's own name is a
    link, or the opened file isn't a regular file, isn't owned by this user, is writable by group or others, or is a
    hard link (another name for it, anywhere on the volume, could rewrite it). Damage hides no row: every complete
    JSON object in the file counts (:func:`scout.sandbox.broker._json_objects`)."""
    from scout.sandbox.broker import _json_objects

    path = store_path(name)
    out = Vouches()
    flags = os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0) | getattr(os, "O_NONBLOCK", 0)
    try:
        with safe_write.nofollow_dir(hook_paths.account_home(), STORE_PARTS) as folder:
            if folder is None:
                return out
            fd = os.open(name, flags, dir_fd=folder)
    except FileNotFoundError:
        return out
    except safe_write.UnsafeFileError as exc:
        out.error = f"{path} can't be trusted: {exc.filename} is {exc.why}"
        return out
    except OSError as exc:
        out.error = f"{path} can't be read ({exc.__class__.__name__})"
        return out
    try:
        with os.fdopen(fd, "rb") as fh:
            st = os.fstat(fh.fileno())
            if not stat.S_ISREG(st.st_mode):
                out.error = f"{path} isn't a regular file"
            elif st.st_uid != os.getuid():
                out.error = f"{path} isn't owned by this user"
            elif st.st_mode & 0o022:
                out.error = f"{path} is writable by others (mode {stat.S_IMODE(st.st_mode):o})"
            elif st.st_nlink > 1:  # as record() refuses one (scout.safe_write): another name can rewrite it
                out.error = f"{path} is a hard link"
            if out.error:
                return out
            data = fh.read()
    except OSError as exc:
        out.error = f"{path} can't be read ({exc.__class__.__name__})"
        return out
    for line in data.decode("utf-8", errors="replace").splitlines():
        for row in _json_objects(line):
            k = row.get("key")
            if isinstance(k, str):
                out.counts[k] += 1
    return out


def annotate(thread: Thread, vouches: Vouches | None = None) -> Thread:
    """Set ``verified`` on every comment and reply of ``thread`` (in place; returns it): ``True`` or ``False`` for an
    author other than ``scout``, ``None`` for Scout's own. ``vouches`` defaults to :func:`load`."""
    left = Counter((vouches if vouches is not None else load()).counts)
    for anchor, comments in thread.comment_holders():
        for c in comments:
            if c.author == RESERVED_HANDLE:
                c.verified = None
            else:
                k = key(thread.slug, anchor, c.author, c.stamp, c.text)
                c.verified = left[k] > 0
                if c.verified:
                    left[k] -= 1
            for r in c.replies:
                r.verified = None if r.author == RESERVED_HANDLE else False
    return thread
