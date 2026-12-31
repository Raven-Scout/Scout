"""The owner accepts or rejects the research notes an Agnes agent saved: ``scoutctl inbox review research``.

:mod:`scout.repo_research` brings each note home unaccepted, as ``<date>-<32 hex characters>.md`` in its ``FOLDER``,
where no scheduled run can read it. Here the owner decides:

- :func:`accept` takes the text the owner was shown, known by its hash, and no other. It adds ``accepted_at`` to the
  note's frontmatter and names the file after its title, in one commit. Nothing else in the file changes. From then on
  runs read it, so it is refused while it holds one of the owner's own markers (an instruction to runs, or
  ``scout: user:``): in a run's eyes the owner would have written it. It is also refused while its frontmatter holds
  more than the fields Agnes writes (:func:`_header`), since the list doesn't show the owner the rest.
- :func:`reject` removes the note in a commit. Git history keeps it.

A note nobody decides on stays where it is, unread by runs: nothing expires, and nothing asks again.

A note is known by the 32 characters in its file name, never by what its frontmatter says, and it waits exactly while
:func:`scout.kb.unaccepted.unaccepted_paths` keeps it from a run. Both steps are the owner's, between runs. No commit
subject names a title: a run may read the vault's git log.
"""

from __future__ import annotations

import contextlib
import datetime as dt
import hmac
import itertools
import os
import re
import secrets
import shlex
import unicodedata
from collections.abc import Iterator, Mapping, Sequence
from dataclasses import asdict, dataclass, field
from pathlib import Path
from typing import Any

import yaml

from scout import delegate_apply as da
from scout import delegate_inbox as di
from scout import delegate_markup as markup
from scout import repo_research as research
from scout.delegate_review import _sha, _split, shown
from scout.kb.agent_git import FOLDER
from scout.kb.privacy import FROM_AGENTS, HEAD_BYTES, classifier_block, decode_head, holds_unaccepted, note_facts
from scout.kb.unaccepted import Unlistable, unaccepted_paths
from scout.repo_sync import RepoSyncError, cat_blob, headless_gate

MAX_SLUG = 60
# The frontmatter Agnes writes: each field, and what it may hold. Any text where the review shows the owner the value.
_SHOWN = re.compile(r".*", re.DOTALL)
FIELDS = {
    "title": _SHOWN,
    "type": re.compile("agent-research"),
    "source": re.compile("delegate:agnes"),
    "visibility": re.compile("private"),
    "agent_name": _SHOWN,
    "agnes_run": _SHOWN,
    "note_id": re.compile("[0-9a-f]{32}"),
    "created_at": _SHOWN,
    "accepted_at": re.compile("(?:null|~)?", re.IGNORECASE),  # empty: nobody has accepted it
}
# The header's YAML tokens, a letter each, and the one order they may come in: ``name: value`` pairs, a value or none.
_LETTERS: dict[type[yaml.Token], str] = {
    yaml.StreamStartToken: "(",
    yaml.BlockMappingStartToken: "{",
    yaml.KeyToken: "K",
    yaml.ValueToken: "V",
    yaml.BlockEndToken: "}",
    yaml.StreamEndToken: ")",
}
_PLAIN_HEADER = re.compile(r"\(\{(?:KsVs?)+\}\)")  # s: a scalar, plain or in quotes
_ID = re.compile(r"[0-9a-f]{32}")
UNREADABLE = "This file can't be read, so Scout can't show it. Check its permissions."
_STAMP_LINE = re.compile(r"accepted_at\s*:")
_STAMP = re.compile(rb"accepted_at: \d{4}-\d\d-\d\dT\d\d:\d\d:\d\dZ\r?\n")  # as :func:`_stamped` writes it
_A_STAMP = b"accepted_at: 2000-01-01T00:00:00Z\r\n"  # one of them, to complete one that was cut short
# The file :func:`_create` writes an accepted copy to, and the one that file itself is written through.
_TMP_NAME = r"\.[0-9]{4}-[0-9]{2}-[0-9]{2}-[a-z0-9-]+\.[0-9a-f]{8}\.tmp"
_TMP = re.compile(rf"{_TMP_NAME}|\.{_TMP_NAME}\.[a-z0-9_]{{8}}\.tmp")
HIDDEN = "This note's own file is gone, and Scout can't show what an accept or reject left of it. Check: "


@dataclass
class ResearchItem:
    """A research note that waits for the owner. Its text fields are an agent's, as :func:`shown` makes them plain."""

    note_id: str
    path: str
    title: str
    agent_name: str = ""
    agnes_run: str = ""
    created_at: str = ""
    text: str = ""  # without the frontmatter, or the whole file when that doesn't parse
    sha256: str = ""  # of the file this was made from, for accept's ``previewed``

    def to_json(self) -> dict[str, Any]:
        return asdict(self)


@dataclass
class ResearchDecision:
    outcome: str  # accepted | rejected
    note_id: str
    path: str  # where the note is now, or where it was when it was rejected
    commit: str | None = None
    notes: list[str] = field(default_factory=list)

    def to_json(self) -> dict[str, Any]:
        return asdict(self)


def _note_id(rel: str) -> str:
    return rel.removesuffix(".md")[-32:]


_ASIDE = re.compile(r"\.(.+)\.[0-9a-f]{8}\.md")


def _unaccepted(vault: Path) -> dict[str, list[str]]:
    """Every waiting note's path, with the hidden names beside it (:func:`_take_away`) that an accept or reject
    stopped part-way may have left: the note can be under one of them alone. Not one that git has only as an accepted
    note: a hidden name turning up beside that doesn't make the note wait again. Refused where a folder can't be
    listed: which notes wait is unknown then."""
    found: dict[str, list[str]] = {}
    try:
        unaccepted = unaccepted_paths(vault, "autonomous")
    except Unlistable as e:
        raise RepoSyncError(
            "notes_unlistable",
            f"refused: the agents' folder {FROM_AGENTS} can't be listed, or a folder in it; check the permissions, "
            "then try again",
        ) from e
    for rel in sorted(unaccepted):
        folder, _, name = rel.rpartition("/")
        aside = _ASIDE.fullmatch(name)
        note = f"{folder}/{aside.group(1)}.md" if aside else rel
        if note not in unaccepted and os.path.lexists(vault / note):
            continue  # accepted already: the hidden file beside it is another one
        if research._NAME.fullmatch(note):
            found.setdefault(note, []).extend([rel] if aside else [])
    gone = [note for note in found if note not in unaccepted]
    decided = {note for note in gone if not _in_head(vault, note) and _accepted_in_git(vault, note)}
    return {note: found[note] for note in sorted(found) if note not in decided}


def _notes_beside(vault: Path, note: str, *, hidden: bool = False) -> Iterator[tuple[str, bytes]]:
    """The other notes in ``note``'s folder, by path, with their bytes; no link or unreadable one, and only with
    ``hidden`` those under a name :func:`_take_away` moves a file to."""
    folder = note.rpartition("/")[0]
    for name in sorted(os.listdir(vault / folder)):
        rel = f"{folder}/{name}"
        if (
            not name.endswith(".md")
            or rel == note
            or (name.startswith(".") and not (hidden and _ASIDE.fullmatch(name)))
        ):
            continue
        with contextlib.suppress(OSError):
            data = da._read_plain(vault, rel, links=os.lstat(vault / rel).st_nlink)
            if data is not None:
                yield rel, data


def _claims(data: bytes, note_id: str) -> bool:
    """Whether a file's frontmatter gives ``note_id`` as its own. Each value is read as text, so an id of digits
    stays one."""
    block = classifier_block(decode_head(data)) if note_id.encode() in data else None
    if block is None:
        return False
    try:
        fields = yaml.load("\n".join(block), Loader=yaml.BaseLoader)
    except (yaml.YAMLError, ValueError, OverflowError, RecursionError):  # an escape for no character, or deep nesting
        return False
    return isinstance(fields, dict) and fields.get("note_id") == note_id


def _in_head(vault: Path, rel: str) -> bool:
    return da.git(vault, "cat-file", "-e", f"HEAD:./{rel}", check=False).returncode == 0


def _unmarked(rel: str, data: bytes) -> bool:
    """Whether an agent's note is still hidden from runs."""
    return holds_unaccepted(rel, note_facts(decode_head(data)))


def _accepted_in_git(vault: Path, note: str) -> bool:
    """Whether git has an accepted note with ``note``'s id in the same folder."""
    return any(
        _claims(data, _note_id(note)) and not _unmarked(rel, data) and _in_head(vault, rel)
        for rel, data in _notes_beside(vault, note)
    )


def _source(vault: Path, note: str, asides: list[str]) -> tuple[str, int] | None:
    """The file a note is read from without the session lock, with its number of names: the note, whose only other
    names are hidden ones beside it, or its one hidden name while the note's own name is free. None when that isn't
    a plain file (:func:`delegate_apply._plain`)."""
    try:
        if not os.path.lexists(vault / note):
            return (asides[0], 1) if len(asides) == 1 and da._plain(vault, asides[0]) else None
        st = os.lstat(vault / note)
        links = 1 + sum(os.path.samestat(os.lstat(vault / aside), st) for aside in asides)
    except OSError:
        return None
    return (note, links) if da._plain(vault, note, links=links) else None


def waiting_paths(vault: Path) -> list[str]:
    """The research notes that wait for the owner, by path alone: what a run's count is made from."""
    vault = vault.resolve()
    return [
        note
        for note, asides in _unaccepted(vault).items()
        if _source(vault, note, asides) or (asides and not os.path.lexists(vault / note))
    ]


def _line(value: object) -> str:
    """A frontmatter value as one line of plain text, so a title can't pass for more of the list. Empty for a list or
    a mapping, which is never written out: a few nested aliases can make it any length."""
    if not isinstance(value, str | int | float | dt.date):  # a bool is an int, and a datetime a date
        return ""
    try:
        text = str(value)
    except ValueError:  # an integer of more digits than Python prints
        return ""
    return shown(text).replace("\n", "\\u{000A}")


def _created(value: object) -> str:
    if isinstance(value, dt.datetime):
        when = value if value.tzinfo else value.replace(tzinfo=dt.UTC)
        with contextlib.suppress(OverflowError, ValueError):  # the first or last day there is, in another zone
            return di._stamp(when.astimezone(dt.UTC))
    return _line(value)


def _item(rel: str, data: bytes) -> ResearchItem:
    whole = data.decode("utf-8", errors="replace")
    try:
        fm, body = _split(whole)
    except RepoSyncError:
        return ResearchItem(_note_id(rel), rel, Path(rel).name, text=shown(whole.strip("\n")), sha256=_sha(data))
    return ResearchItem(
        note_id=_note_id(rel),
        path=rel,
        title=_line(fm.get("title")) or Path(rel).name,
        agent_name=_line(fm.get("agent_name")),
        agnes_run=_line(fm.get("agnes_run")),
        created_at=_created(fm.get("created_at")),
        text=shown(body.strip("\n")),
        sha256=_sha(data),
    )


def waiting(vault: Path, *, env: Mapping[str, str] | None = None) -> list[ResearchItem]:
    """The research notes that wait for the owner, newest first. The owner only: the text is an agent's."""
    headless_gate(os.environ if env is None else env, "Reviewing the research an agent saved")
    vault = vault.resolve()
    items = []
    for rel, asides in _unaccepted(vault).items():
        source = _source(vault, rel, asides)
        if source is None:
            if asides and not os.path.lexists(vault / rel):  # with none, it was decided just now
                items.append(ResearchItem(_note_id(rel), rel, Path(rel).name, text=HIDDEN + ", ".join(asides)))
            continue
        try:
            data = da._read_plain(vault, source[0], links=source[1])
        except OSError:
            items.append(ResearchItem(_note_id(rel), rel, Path(rel).name, text=UNREADABLE))
            continue
        if data is not None:
            items.append(_item(rel, data))
    # By the date in the file name first: created_at is the agent's word.
    return sorted(items, key=lambda i: (Path(i.path).name[:10], i.created_at, i.path), reverse=True)


# ----- deciding --------------------------------------------------------------------------------


def _checked_id(note_id: str, what: str) -> None:
    if not _ID.fullmatch(note_id):
        raise RepoSyncError(
            "bad_arguments", f"refused: inbox review {what} takes a research note's id, 32 characters of 0-9 and a-f"
        )


def _find(vault: Path, note_id: str) -> tuple[str, bytes]:
    """The one waiting note with this id, a plain file and the same as HEAD has it: its path and bytes."""
    found = [rel for rel in _unaccepted(vault) if _note_id(rel) == note_id]
    if not found:
        raise RepoSyncError("not_waiting", f"refused: no research note {note_id} waits for you")
    if len(found) > 1:
        raise RepoSyncError("ambiguous", f"refused: {len(found)} notes have the id {note_id}: {', '.join(found)}")
    rel = found[0]
    _remove_temporary(vault)
    _tidy(vault, rel)
    try:
        data = da._read_plain(vault, rel)  # before the comparison with HEAD, so a later edit is never taken for it
    except OSError as e:
        raise RepoSyncError(
            "note_unreadable", f"refused: {rel} can't be read; check its permissions, then try again"
        ) from e
    if data is None:
        raise RepoSyncError("note_unsafe", f"refused: {rel} isn't a plain file; left alone")
    if not _in_head(vault, rel):
        if da.git(vault, "log", "-1", "--format=%H", "HEAD", "--", f":(literal){rel}", check=False).stdout:
            raise RepoSyncError(
                "dirty",
                f"refused: {rel} isn't in git any more; it may have been accepted or rejected already, so "
                "check that before you delete this file. Scout leaves it where it is",
            )
        raise RepoSyncError("dirty", f"refused: {rel} isn't in git yet; commit it first, then try again")
    if not da._clean(vault, rel):
        raise RepoSyncError("dirty", f"refused: {rel} has edits not committed yet; commit or discard them first")
    return rel, data


def _around_stamp(text: str, body: str) -> tuple[str, str, str]:
    """What stands before and after the ``accepted_at`` line of the accepted note, and that line's ending."""
    lines = text.removesuffix(body).splitlines(keepends=True)  # the opening fence, the frontmatter, the closing fence
    kept = [line for line in lines[:-1] if not _STAMP_LINE.match(line)]  # an empty one, or the field would be twice
    return "".join(kept), lines[-1] + body, "\r\n" if lines[0].endswith("\r\n") else "\n"


def _around(data: bytes) -> tuple[bytes, bytes] | None:
    """:func:`_around_stamp` for a file's bytes. None when it doesn't parse: it can't be accepted as it is."""
    try:
        text = data.decode("utf-8")
        before, after, _ending = _around_stamp(text, _split(text)[1])
    except (UnicodeDecodeError, RepoSyncError):
        return None
    return before.encode(), after.encode()


def _only_stamped(copy: bytes, before: bytes, after: bytes) -> bool:
    """Whether ``copy`` is ``before``, a time of acceptance and ``after``."""
    if not (copy.startswith(before) and copy.endswith(after)):
        return False
    return _STAMP.fullmatch(copy[len(before) : len(copy) - len(after)]) is not None


def _starts(note: bytes, data: bytes) -> bool:
    """Whether ``data`` is ``note`` or its start, as it is or with a time of acceptance, itself whole or cut short."""
    if note.startswith(data):
        return True
    around = _around(note)
    if around is None or not data.startswith(around[0]):
        return around is not None and around[0].startswith(data)
    rest = data[len(around[0]) :]
    if stamp := _STAMP.match(rest):
        return around[1].startswith(rest[stamp.end() :])
    return _STAMP.fullmatch(rest + _A_STAMP[len(rest) :]) is not None


def _accepted_before(vault: Path, other: str, note_id: str) -> bool:
    """Whether the committed copy ``other`` is a note accepted earlier, not a copy that an accept stopped part-way
    left. An accept takes the waiting note out of git in the commit that adds the accepted one; a copy left behind was
    committed while the note was still in git. False when git can't tell."""
    path = f":(literal){other}"
    log = ("log", "-1", "--topo-order", "--no-renames", "--diff-filter=A", "--format=%H", "HEAD", "--", path)
    added = da.git(vault, *log, check=False).stdout.strip()
    if not added:
        return False
    tree = da.git(vault, "ls-tree", "-z", "--name-only", f"{added}:./{FOLDER.rstrip('/')}", check=False)
    names = [f"{FOLDER}{name}" for name in tree.stdout.split("\0")]
    return tree.returncode == 0 and not any(research._NAME.fullmatch(n) and _note_id(n) == note_id for n in names)


def _copies(vault: Path, rel: str, data: bytes, *, rejecting: bool = False) -> dict[str, bytes]:
    """The accepted copies of the note ``rel`` that an accept stopped part-way left: files git doesn't have, each
    ``data`` with a time of acceptance and no other change. One may be under a hidden name, when :func:`_remove_copies`
    was stopped. Refused when there is one that may be more than that: with this note's id but another text or a
    second name, or in git already; a reject passes over one in git from an earlier accept (:func:`_accepted_before`).
    The caller holds the session lock."""
    around = _around(data)
    found: dict[str, bytes] = {}
    for other, copy in _notes_beside(vault, rel, hidden=True):
        ours = around is not None and _only_stamped(copy, *around)
        if not ours and not _claims(copy, _note_id(rel)):
            continue
        committed = _in_head(vault, other)
        own = f"{FOLDER}{aside.group(1)}.md" if (aside := _ASIDE.fullmatch(Path(other).name)) else other
        if not ours and _unmarked(other, copy) and (committed or research._NAME.fullmatch(own)):
            continue  # a note of its own that runs can't read, whatever id it gives
        if rejecting and committed and _accepted_before(vault, other, _note_id(rel)):
            continue
        if committed or da.git(vault, "ls-files", "--", other).stdout:
            why = "is an accepted copy of this note and is in git already; keep one of the two, commit that"
        elif not ours or not da._plain(vault, other):
            why = "has this note's id and may hold an edit of it; keep what you need from it, remove it"
        else:
            found[other] = copy
            continue
        raise RepoSyncError("dirty", f"refused: {other} {why}, then try again; nothing was changed")
    return found


def _remove_copies(vault: Path, copies: Mapping[str, bytes]) -> None:
    """Remove the files of :func:`_copies` (:func:`_take_away`); one saved since stays, and that is refused."""
    for rel, data in copies.items():
        try:
            _take_away(vault, vault / rel, data)
            if os.path.lexists(vault / rel):
                raise RepoSyncError("dirty", f"refused: {rel} was saved just now; look at it, then try again")
        except OSError as e:
            raise RepoSyncError("write_failed", f"refused: {rel} can't be removed ({e}); the note still waits") from e


def preview(vault: Path, note_id: str, *, env: Mapping[str, str] | None = None) -> ResearchItem:
    """The waiting note with this id, to show the owner before they accept it. Writes nothing but what :func:`_tidy`
    and :func:`_remove_temporary` remove, and refuses what accept would for :func:`_copies`."""
    _checked_id(note_id, "research-accept")
    headless_gate(os.environ if env is None else env, "Reviewing the research an agent saved")
    vault = vault.resolve()
    with da._session(vault, "inbox review research-accept"):
        rel, data = _find(vault, note_id)
        _copies(vault, rel, data)
        return _item(rel, data)


def _on_a_branch(vault: Path) -> None:
    if research._git_busy(vault):
        raise RepoSyncError(
            "git_busy",
            "refused: the vault is on no branch, or in the middle of a merge, rebase, cherry-pick or revert; finish "
            "that first. Nothing was changed",
        )


def _unreadable(rel: str, why: str = "its frontmatter doesn't parse") -> RepoSyncError:
    return RepoSyncError(
        "note_unreadable",
        f"refused: {rel} can't be marked accepted, because {why}; fix it by hand and commit, or reject it",
    )


def _header(rel: str, text: str) -> dict[str, str]:
    """The note's frontmatter, field by field as written, when it is the plain list of :data:`FIELDS` Agnes writes.

    Anything else is refused (``odd_header``): the owner is shown the title, the agent, the run and the date, so any
    other words in it would reach runs unread. Judged on YAML's tokens, before any value is built.
    """
    block = classifier_block(text)
    if block is None:
        raise _unreadable(rel)
    source = "\n".join(block)
    try:
        tokens = list(yaml.scan(source, Loader=yaml.SafeLoader))
    except (yaml.YAMLError, ValueError, OverflowError) as e:  # the last two: an escape for no character
        raise _unreadable(rel) from e
    if _comment(source, tokens):
        raise _odd_header(rel, "a comment")
    if not _PLAIN_HEADER.fullmatch("".join(map(_letter, tokens))):
        raise _odd_header(rel, "more than plain `field: value` lines")
    fields: dict[str, str] = {}
    name = ""
    for before, token in itertools.pairwise(tokens):
        if not isinstance(token, yaml.ScalarToken):
            continue
        if isinstance(before, yaml.ValueToken):
            fields[name] = token.value
            continue
        name = token.value
        if name not in FIELDS:
            raise _odd_header(rel, f"a field named {_line(name)[:80]}")
        if name in fields:
            raise _odd_header(rel, f"{name} twice")
        fields[name] = ""
    for name, value in fields.items():
        if not FIELDS[name].fullmatch(value):
            raise _odd_header(rel, f"another value of {name} than Agnes gives it")
    return fields


def _odd_header(rel: str, what: str) -> RepoSyncError:
    return RepoSyncError(
        "odd_header",
        f"refused: the frontmatter of {rel} holds {what}. Agnes doesn't write that, and the review doesn't show it as "
        "it is written; put it right and commit, then accept the note, or reject it",
    )


def _letter(token: yaml.Token) -> str:
    if isinstance(token, yaml.ScalarToken):
        return "s" if token.style not in ("|", ">") else "?"  # a block's first line can hold a comment in the token
    return _LETTERS.get(type(token), "?")


def _comment(source: str, tokens: Sequence[yaml.Token]) -> bool:
    """Whether ``source`` holds a comment: YAML gives one no token, so it is what stands between the tokens."""
    at = 0
    for token in tokens:
        if token.start_mark is None or token.end_mark is None:
            return True  # a token that can't be placed can hide one; the scanner always gives both marks
        if source[at : token.start_mark.index].strip():
            return True
        at = max(at, token.end_mark.index)
    return bool(source[at:].strip())


def _refuse_other_readings(rel: str, header: Mapping[str, str], fm: Mapping[str, Any]) -> None:
    """Refuse frontmatter whose values aren't the text it is written as: the list shows a number, a date or a boolean
    as Python prints it. And, whatever :func:`_header` made of it, one with other fields than those it checked."""
    if set(fm) != set(header):
        raise _odd_header(rel, "other fields than it seems to")
    for name in ("title", "agent_name", "agnes_run", "created_at"):
        kinds = (str, dt.date) if name == "created_at" else (str,)  # a datetime is a date
        if header.get(name) and not isinstance(fm[name], kinds):
            raise _odd_header(rel, f"{name} that isn't text (put it in quotes)")


def _stamped(rel: str, data: bytes, when: dt.datetime) -> tuple[bytes, str]:
    """The note with ``accepted_at`` as its frontmatter's last line and no other change, and its title. Refused when
    it doesn't read back as the same note, accepted."""
    try:
        text = data.decode("utf-8")
        header = _header(rel, text)
        fm, body = _split(text)
    except UnicodeDecodeError as e:
        raise _unreadable(rel, "it isn't UTF-8 text") from e
    except RepoSyncError as e:
        raise (_unreadable(rel) if e.code == "note_changed" else e) from e
    _refuse_other_readings(rel, header, fm)
    _refuse_markers(rel, [text, *header.values()])
    before, rest, ending = _around_stamp(text, body)
    new = f"{before}accepted_at: {di._stamp(when.astimezone(dt.UTC))}{ending}{rest}"
    out = new.encode("utf-8")
    try:
        after, new_body = _split(new)
    except RepoSyncError as e:
        raise _unreadable(rel, "marking it would make another change to its frontmatter") from e
    if classifier_block(decode_head(out)) is None:
        raise _unreadable(rel, f"its frontmatter is longer than the {HEAD_BYTES // 1024} KB Scout reads")
    same = {**after, "accepted_at": None} == {**fm, "accepted_at": None} and new_body == body
    if not same or holds_unaccepted(rel, note_facts(decode_head(out))):
        raise _unreadable(rel, "marking it would make another change to its frontmatter")
    return out, header.get("title", "")


def _refuse_markers(rel: str, texts: Sequence[str]) -> None:
    """``texts``: the file as written, and its fields as YAML reads them (an escape can spell a marker)."""
    kind = next(filter(None, map(markup.owner_marker, texts)), None)
    if kind:
        raise RepoSyncError(
            "owner_marker",
            f"refused: {rel} holds {markup.name(kind)}, which a run would take for your own words; edit the note "
            "and commit it first, then accept it",
        )


def _slug(title: str, note_id: str) -> str:
    """``title`` for a file name; the start of the id when nothing of it is left, or when what is left is itself the
    shape of an id: the file would have the name of a waiting note."""
    plain = unicodedata.normalize("NFKD", title).encode("ascii", "ignore").decode("ascii").lower()
    slug = re.sub(r"[^a-z0-9]+", "-", plain).strip("-")[:MAX_SLUG].rstrip("-")
    return note_id[:8] if not slug or _ID.fullmatch(slug) else slug


def _free_name(vault: Path, rel: str, slug: str) -> str:
    """``rel``'s folder and date with ``slug``, and ``-2``, ``-3``… while a file there, or one git tracks there, has the
    name in any case. Refused when git ignores the name."""
    old = Path(rel)
    tracked = da.git(vault, "ls-files", "-z", "--", f"{old.parent.as_posix()}/").stdout.split("\0")
    taken = {name.casefold() for name in (*os.listdir(vault / old.parent), *(Path(p).name for p in tracked))}
    stem, n = f"{old.name[:10]}-{slug}", 1
    name = f"{stem}.md"
    while name.casefold() in taken:
        n += 1
        name = f"{stem}-{n}.md"
    new = (old.parent / name).as_posix()
    if da.git(vault, "check-ignore", "-q", "--", new, check=False).returncode == 0:
        raise RepoSyncError(
            "name_ignored",
            f"refused: git ignores the name the accepted note would get, {new}, so it couldn't be committed; change "
            "the ignore rule or the note's title. Nothing was changed",
        )
    return new


@contextlib.contextmanager
def _put_back_on_failure(
    vault: Path, saved: Mapping[Path, bytes | None], left: Mapping[Path, bytes | None], what: str
) -> Iterator[None]:
    """Around a step that turns the files of ``saved`` into ``left`` (None: no file) and commits them: whatever stops
    it, Ctrl-C included, they are put back (:func:`_put_back`). Not after a refusal inside it: that has put them
    back, or left them for the owner to check."""
    head = da._head(vault)
    try:
        yield
    except RepoSyncError:
        raise
    except BaseException as e:
        if not _put_back(vault, saved, left, head):
            rels = " and ".join(
                _rel(vault, path) + ("" if os.path.lexists(path) else " (not there now)") for path in saved
            )
            raise RepoSyncError(
                "commit_unclear",
                f"refused: this stopped part-way ({str(e) or type(e).__name__}), and the files couldn't be put back; "
                f"an edit made meanwhile is kept. Check {rels} (git log -1, git status, git diff)",
            ) from e
        if isinstance(e, OSError):
            raise RepoSyncError("write_failed", f"refused: {what} ({e}); nothing was changed") from e
        raise


def _put_back(
    vault: Path, saved: Mapping[Path, bytes | None], left: Mapping[Path, bytes | None], head: str | None
) -> bool:
    """Whether every file is as it was in ``saved``. Nothing is restored once HEAD has moved, or while a file holds
    neither that nor what the step left: someone has edited it since."""
    if da._head(vault) != head:
        return False
    try:
        rels = [_rel(vault, path) for path in saved]
        da.git(vault, "reset", "-q", "--", *rels, check=False)
        if da.git(vault, "diff", "--cached", "--quiet", "--", *rels, check=False).returncode != 0:
            return False
        changed = [path for path in saved if not _holds(vault, path, saved[path])]
        if not all(_holds(vault, path, left[path]) for path in changed):
            return False
        for path in sorted(changed, key=lambda path: saved[path] is None):  # the note itself, then its copy
            data = saved[path]
            if data is None:
                path.unlink(missing_ok=True)
            else:
                da._write_bytes(path, data)
    except OSError:
        return False
    return True


def _holds(vault: Path, path: Path, data: bytes | None) -> bool:
    return not os.path.lexists(path) if data is None else da._read_plain(vault, _rel(vault, path)) == data


def _rel(vault: Path, path: Path) -> str:
    return path.relative_to(vault).as_posix()


def _asides(note: Path) -> list[Path]:
    """The files beside ``note`` under the names :func:`_take_away` moves it to."""
    shape = re.compile(rf"\.{re.escape(note.stem)}\.[0-9a-f]{{8}}\.md")
    return sorted(path for path in note.parent.iterdir() if shape.fullmatch(path.name))


def _tidy(vault: Path, rel: str) -> None:
    """Undo what an accept or reject stopped part-way left beside the note: its one hidden name gives the note its
    name back when that is free, and a second name of the note is removed. Another file left there may hold an edit
    of the note: it stays, and that is refused. The caller holds the session lock."""
    note = vault / rel
    try:
        asides = _asides(note)
        if not os.path.lexists(note) and len(asides) == 1 and da._plain(vault, _rel(vault, asides[0])):
            _name_back(asides[0], note)
            asides = _asides(note)
        others = []
        for aside in asides:
            if os.path.lexists(note) and os.path.samestat(os.lstat(aside), os.lstat(note)):
                aside.unlink()
            else:
                others.append(_rel(vault, aside))
    except OSError as e:
        raise RepoSyncError(
            "note_unreadable", f"refused: the files beside {rel} can't be checked ({e}); nothing was changed"
        ) from e
    if others:
        raise RepoSyncError(
            "dirty",
            f"refused: {', '.join(others)} is left beside {rel} by an accept or reject that stopped part-way and may "
            "hold an edit of it, so nothing was changed; keep what you need from it, remove it, then try again",
        )


def _real_folder(vault: Path) -> bool:
    """Whether the notes' folder is in the vault itself: no symlink on the way to it."""
    steps = [vault / FOLDER, *(vault / FOLDER).parents]
    return all(step.is_dir() and not step.is_symlink() for step in steps[: steps.index(vault)])


def _note_texts(vault: Path) -> Iterator[bytes]:
    """What the notes in the folder hold, and what HEAD has for those that are gone or were edited."""
    yield from (data for _rel, data in _notes_beside(vault, FOLDER, hidden=True))
    diff = ("diff", "--name-only", "-z", "--no-renames", "--relative", "HEAD", "--", FOLDER)
    for rel in da.git(vault, *diff, check=False).stdout.split("\0"):
        if rel.endswith(".md"):
            with contextlib.suppress(RepoSyncError):  # new since HEAD
                yield cat_blob(vault, f"HEAD:./{rel}")


def _remove_temporary(vault: Path) -> None:
    """Remove the temporary files an accept stopped part-way left (:func:`_create`): regular files under its own
    names, none that git has, and only one that is empty or whose text a note holds too (:func:`_starts`). The caller
    holds the session lock, so no accept is writing one."""
    if not _real_folder(vault):
        return
    names: list[str] = []
    with contextlib.suppress(OSError):  # a folder that can't be read never stops the caller
        names = os.listdir(vault / FOLDER)
    for name in filter(_TMP.fullmatch, names):
        rel = f"{FOLDER}{name}"
        with contextlib.suppress(OSError):
            data = da._read_plain(vault, rel, links=os.lstat(vault / rel).st_nlink)
            if data is None or _in_head(vault, rel) or da.git(vault, "ls-files", "--", rel).stdout:
                continue
            if not data or any(_starts(note, data) for note in _note_texts(vault)):
                os.unlink(vault / rel)


def repair(vault: Path) -> None:
    """What :func:`_remove_temporary` does, and :func:`_tidy` for every waiting note; one it would refuse stays as it
    is, for the owner. Nothing when the folder is a link to another place, or the notes can't be listed. The caller
    holds the session lock."""
    if not _real_folder(vault):
        return
    try:
        notes = _unaccepted(vault)
    except RepoSyncError:  # the owner's own commands say so; the clean-up never stops its caller
        return
    _remove_temporary(vault)
    for rel in notes:
        with contextlib.suppress(RepoSyncError):
            _tidy(vault, rel)


def _name_back(aside: Path, note: Path) -> None:
    """Give ``note`` a name back from ``aside``, never over a file saved there since: a second name, or ``aside``'s
    own on a filesystem without hard links."""
    try:
        os.link(aside, note, follow_symlinks=False)  # unlike a rename, it fails when the name is taken
    except FileExistsError:
        pass
    except OSError:
        if not os.path.lexists(note):
            os.rename(aside, note)


def _take_away(vault: Path, note: Path, data: bytes) -> None:
    """Remove ``note`` if it still holds ``data``; otherwise it stays as the owner saved it, and that is refused.

    It is moved aside first, so an edit can't be saved between the check and the removal. Beside itself and under a
    ``.md`` name, where a run can't read it either (``unaccepted_paths``), and no commit is given the name.
    """
    aside = note.with_name(f".{note.stem}.{secrets.token_hex(4)}.md")
    try:
        os.rename(note, aside)
        if da._read_plain(vault, _rel(vault, aside)) != data:
            raise RepoSyncError(
                "dirty", f"refused: {_rel(vault, note)} was edited just now; commit or discard the edit first"
            )
        aside.unlink()
    except BaseException:
        if os.path.lexists(aside):
            _move_back(vault, aside, note, data)
        raise


def _move_back(vault: Path, aside: Path, note: Path, data: bytes) -> None:
    """Give ``note`` its name back, never over a file saved there since. That one stays, and ``aside`` goes when it
    only holds ``data``, which git has; an edit in it is kept, and the refusal names it."""
    kept: bytes | None = None
    try:
        _name_back(aside, note)
        if not os.path.lexists(aside):
            return
        if os.path.samestat(os.lstat(aside), os.lstat(note)):
            aside.unlink()
            return
        kept = da._read_plain(vault, _rel(vault, aside))
        if kept == data:
            aside.unlink()
            return
    except BaseException as e:
        raise RepoSyncError(
            "commit_unclear",
            f"refused: this stopped while {_rel(vault, note)} was given its name back from {_rel(vault, aside)} "
            f"({str(e) or type(e).__name__}); check both files (git status, git diff). The next accept or reject "
            f"removes {_rel(vault, aside)} when it is only a second name of the note",
        ) from e
    if kept is None:
        raise RepoSyncError(
            "commit_unclear",
            f"refused: a file was saved as {_rel(vault, note)} while this ran, and the note before it, in "
            f"{_rel(vault, aside)}, isn't a plain file; check both files (git status, git diff)",
        )
    raise RepoSyncError(
        "commit_unclear",
        f"refused: {_rel(vault, note)} was edited while this ran, and an edit is kept in {_rel(vault, aside)}; check "
        "both files (git status, git diff)",
    )


def _create(vault: Path, path: Path, data: bytes) -> None:
    """Write ``path``, never over a file saved there since its name was chosen: that is refused."""
    tmp = path.with_name(f".{path.stem}.{secrets.token_hex(4)}.tmp")
    try:
        da._write_bytes(tmp, data)
        _name_back(tmp, path)
        if os.path.lexists(tmp) and not os.path.samestat(os.lstat(tmp), os.lstat(path)):
            raise RepoSyncError(
                "name_taken",
                f"refused: a file was saved as {_rel(vault, path)} just now, the name the accepted note would get; "
                "nothing was changed. Try again, and the note gets another name",
            )
    finally:
        with contextlib.suppress(FileNotFoundError):
            os.unlink(tmp)


def _drop_copies(vault: Path, left: Mapping[Path, bytes | None], head: str | None, stopped: BaseException) -> None:
    """Remove what this step wrote, once ``stopped`` has kept the note. A copy that was edited since, or whose commit
    may have landed (HEAD moved), stays, and the refusal names it."""
    kept = []
    for path, data in left.items():
        if data is None or not os.path.lexists(path):
            continue
        try:
            if da._head(vault) == head and _holds(vault, path, data):
                path.unlink()
                continue
        except OSError:
            pass
        kept.append(_rel(vault, path))
    if kept and isinstance(stopped, RepoSyncError):
        raise RepoSyncError(
            "commit_unclear",
            f"{stopped.message}. The accepted copy, {' and '.join(kept)}, changed too or couldn't be removed, and is "
            "kept; check it as well (git log -1, git status)",
        ) from stopped


def _carry_out(
    vault: Path,
    saved: Mapping[Path, bytes | None],
    left: Mapping[Path, bytes | None],
    what: str,
    subject: str,
    commit: da.Committer | None,
    *,
    written: bool = False,
) -> str | None:
    """Turn the files of ``saved`` into ``left`` and commit them; the new HEAD. The new file is written first, so the
    note's text is on disk under some name whenever this is killed; ``written``: it is there already."""
    head = da._head(vault)
    with _put_back_on_failure(vault, saved, left, what):
        for path, data in left.items():
            if data is not None and not written:
                _create(vault, path, data)
        for path, data in saved.items():
            if data is not None:
                try:
                    _take_away(vault, path, data)
                except BaseException as e:
                    if os.path.lexists(path) or _asides(path):
                        _drop_copies(vault, left, head, e)
                    raise
        if not all(_holds(vault, path, data) for path, data in left.items()):
            raise OSError("a file was saved again meanwhile")
        return da._commit_change(vault, subject, saved, commit or da._default_commit)


def accept(
    vault: Path,
    note_id: str,
    *,
    confirm: str | None,
    previewed: str | None,
    now: dt.datetime | None = None,
    env: Mapping[str, str] | None = None,
    commit: da.Committer | None = None,
) -> ResearchDecision:
    """Mark a research note accepted and name it after its title, after the owner typed its id again.

    ``previewed`` is the ``sha256`` of the :class:`ResearchItem` the owner read: the note must still be exactly that.
    The copy an earlier accept left when it was stopped (:func:`_copies`) is the one committed, under its name and
    with its time.
    """
    _checked_id(note_id, "research-accept")
    headless_gate(os.environ if env is None else env, "Accepting an agent's research note")
    if confirm is None or not hmac.compare_digest(confirm.strip().encode(), note_id.encode()):
        raise RepoSyncError(
            "not_confirmed",
            f"refused: to accept {note_id}, type its id again (or pass --confirm {note_id}); nothing was changed",
        )
    if previewed is None:
        raise RepoSyncError(
            "not_previewed",
            f"refused: to accept {note_id}, pass --previewed with the sha256 of the text you read; scoutctl inbox "
            "review research shows it with each note. Nothing was changed",
        )
    vault = vault.resolve()
    with da._session(vault, "inbox review research-accept"):
        _on_a_branch(vault)
        old, data = _find(vault, note_id)
        if not hmac.compare_digest(_sha(data).encode(), previewed.strip().encode()):
            raise RepoSyncError(
                "note_changed",
                f"refused: {old} isn't the text you were shown any more; read it again (scoutctl inbox review "
                "research), then accept it",
            )
        stamped, title = _stamped(old, data, now or dt.datetime.now(dt.UTC))
        copies = _copies(vault, old, data)
        named = [rel for rel in copies if not Path(rel).name.startswith(".")]
        if named:
            new = min(named, key=lambda rel: (len(rel), rel))  # the name without a number
            stamped = copies[new]
        else:
            new = _free_name(vault, old, _slug(title, note_id))
        _remove_copies(vault, {rel: copy for rel, copy in copies.items() if rel != new})
        sha = _carry_out(
            vault,
            {vault / old: data, vault / new: None},
            {vault / old: None, vault / new: stamped},
            f"{new} can't be written",
            f"inbox: research note {note_id} accepted by the owner",
            commit,
            written=bool(named),
        )
    return ResearchDecision("accepted", note_id, new, sha, ["Scheduled runs can read it from now on."])


def reject(
    vault: Path, note_id: str, *, env: Mapping[str, str] | None = None, commit: da.Committer | None = None
) -> ResearchDecision:
    """Remove a research note in a commit, and first the copies an accept left when it was stopped (:func:`_copies`).
    Git history keeps the note, so nothing is typed again."""
    _checked_id(note_id, "research-reject")
    headless_gate(os.environ if env is None else env, "Rejecting an agent's research note")
    vault = vault.resolve()
    with da._session(vault, "inbox review research-reject"):
        _on_a_branch(vault)
        rel, data = _find(vault, note_id)
        _remove_copies(vault, _copies(vault, rel, data, rejecting=True))
        sha = _carry_out(
            vault,
            {vault / rel: data},
            {vault / rel: None},
            f"{rel} can't be removed",
            f"inbox: research note {note_id} rejected by the owner",
            commit,
        )
    show = shlex.join(["git", "-C", str(vault), "show", f"{sha}^:./{rel}"])
    return ResearchDecision("rejected", note_id, rel, sha, [f"Git history keeps it: {show}"] if sha else [])
