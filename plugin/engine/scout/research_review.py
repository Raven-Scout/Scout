"""The owner accepts or rejects the research notes an Agnes agent saved: ``scoutctl inbox review research``.

:mod:`scout.repo_research` brings each note home unaccepted, as ``<date>-<32 hex characters>.md`` in its ``FOLDER``,
where no scheduled run can read it. Here the owner decides:

- :func:`accept` adds ``accepted_at`` to the note's frontmatter and names the file after its title, in one commit.
  Nothing else in the file changes. From then on runs read it, so it is refused while it holds one of the owner's
  own markers (an instruction to runs, or ``scout: user:``): in a run's eyes the owner would have written it. It is
  also refused while its frontmatter holds more than the fields Agnes writes (:func:`_header`), since the list doesn't
  show the owner the rest.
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
import os
import re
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
from scout.delegate_review import _split, shown
from scout.kb.privacy import classifier_block, decode_head, holds_unaccepted, note_facts
from scout.kb.unaccepted import unaccepted_paths
from scout.repo_sync import RepoSyncError, headless_gate

MAX_SLUG = 60
# The frontmatter Agnes writes: each field, and what it may hold. Any text where the review shows the owner the value.
_SHOWN = re.compile(r".*", re.DOTALL)
FIELDS = {
    "title": _SHOWN,
    "type": re.compile("agent-research"),
    "source": re.compile("delegate:agnes"),
    "visibility": re.compile("private|normal"),  # normal: the owner's own edit
    "agent_name": _SHOWN,
    "agnes_run": _SHOWN,
    "note_id": re.compile("[0-9a-f]{32}"),
    "created_at": _SHOWN,
    "accepted_at": re.compile("(?:null|~)?", re.IGNORECASE),  # empty: nobody has accepted it
}
_ID = re.compile(r"[0-9a-f]{32}")
_STAMP_LINE = re.compile(r"accepted_at\s*:")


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


def _unaccepted(vault: Path) -> list[str]:
    return sorted(rel for rel in unaccepted_paths(vault, "autonomous") if research._NAME.fullmatch(rel))


def waiting_paths(vault: Path) -> list[str]:
    """The research notes that wait for the owner, by path alone: what a run's count is made from."""
    vault = vault.resolve()
    return [rel for rel in _unaccepted(vault) if da._plain(vault, rel)]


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
        return ResearchItem(_note_id(rel), rel, Path(rel).name, text=shown(whole.strip("\n")))
    return ResearchItem(
        note_id=_note_id(rel),
        path=rel,
        title=_line(fm.get("title")) or Path(rel).name,
        agent_name=_line(fm.get("agent_name")),
        agnes_run=_line(fm.get("agnes_run")),
        created_at=_created(fm.get("created_at")),
        text=shown(body.strip("\n")),
    )


def waiting(vault: Path, *, env: Mapping[str, str] | None = None) -> list[ResearchItem]:
    """The research notes that wait for the owner, newest first. The owner only: the text is an agent's."""
    headless_gate(os.environ if env is None else env, "Reviewing the research an agent saved")
    vault = vault.resolve()
    read = ((rel, da._read_plain(vault, rel)) for rel in waiting_paths(vault))
    items = [_item(rel, data) for rel, data in read if data is not None]
    # By the date in the file name first: created_at is the agent's word.
    return sorted(items, key=lambda i: (Path(i.path).name[:10], i.created_at, i.path), reverse=True)


# ----- deciding --------------------------------------------------------------------------------


def _checked_id(note_id: str, what: str) -> None:
    if not _ID.fullmatch(note_id):
        raise RepoSyncError(
            "bad_arguments", f"refused: inbox review {what} takes a research note's id, 32 characters of 0-9 and a-f"
        )


def _find(vault: Path, note_id: str) -> str:
    """The path of the one waiting note with this id: a plain file, the same as HEAD has it."""
    found = [rel for rel in _unaccepted(vault) if _note_id(rel) == note_id]
    if not found:
        raise RepoSyncError("not_waiting", f"refused: no research note {note_id} waits for you")
    if len(found) > 1:
        raise RepoSyncError("ambiguous", f"refused: {len(found)} notes have the id {note_id}: {', '.join(found)}")
    rel = found[0]
    if not da._plain(vault, rel):
        raise RepoSyncError("note_unsafe", f"refused: {rel} isn't a plain file; left alone")
    if not da._clean(vault, rel):
        raise RepoSyncError("dirty", f"refused: {rel} has edits not committed yet; commit or discard them first")
    return rel


def _unreadable(rel: str) -> RepoSyncError:
    return RepoSyncError(
        "note_unreadable",
        f"refused: the frontmatter of {rel} doesn't parse, so it can't be marked accepted; fix it by hand and commit, "
        "or reject it",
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
    fields: dict[str, str] = {}
    odd = _beside_tokens(source, tokens) or _fill(fields, tokens)
    if odd:
        raise RepoSyncError(
            "odd_header",
            f"refused: the frontmatter of {rel} holds {odd}. Agnes doesn't write that, and the review doesn't show it; "
            "put it right and commit, then accept the note, or reject it",
        )
    return fields


def _beside_tokens(source: str, tokens: Sequence[yaml.Token]) -> str | None:
    """YAML gives a comment no token, so it is what stands between the tokens."""
    at = 0
    for token in tokens:
        if source[at : token.start_mark.index].strip():
            return "a comment"
        at = max(at, token.end_mark.index)
    return "a comment" if source[at:].strip() else None


def _fill(fields: dict[str, str], tokens: Sequence[yaml.Token]) -> str | None:
    """Put each ``field: value`` in ``fields``; what is wrong when ``tokens`` hold anything more."""
    key: str | None = None
    after: yaml.Token | None = None  # the "key" or "value" token the next scalar belongs to
    mappings = 0
    for token in tokens:
        if isinstance(token, yaml.AnchorToken | yaml.AliasToken | yaml.TagToken):
            return "a YAML anchor, alias or tag"
        if isinstance(token, yaml.BlockMappingStartToken) and not mappings:
            mappings = 1
        elif isinstance(token, yaml.KeyToken | yaml.ValueToken):
            after = token
        elif isinstance(token, yaml.ScalarToken):
            if token.style in ("|", ">"):  # its first line can hold a comment inside the token
                return "a value written as a block of lines"
            if isinstance(after, yaml.KeyToken):
                key = token.value
                if key not in FIELDS:
                    return f"a field named {_line(key)[:80]}"
                if key in fields:
                    return f"{key} twice"
                fields[key] = ""
            elif isinstance(after, yaml.ValueToken) and key is not None:
                fields[key], key = token.value, None
            else:
                return "text outside its fields"
            after = None
        elif not isinstance(token, yaml.StreamStartToken | yaml.StreamEndToken | yaml.BlockEndToken):
            return "more than one value in a field"
    wrong = next((name for name, value in fields.items() if not FIELDS[name].fullmatch(value)), None)
    return f"another value of {wrong} than Agnes gives it" if wrong else None


def _stamped(rel: str, data: bytes, when: dt.datetime) -> tuple[bytes, str]:
    """The note with ``accepted_at`` as its frontmatter's last line and no other change, and its title. Refused when
    it doesn't read back as the same note, accepted."""
    try:
        text = data.decode("utf-8")
        header = _header(rel, text)
        fm, body = _split(text)
    except UnicodeDecodeError as e:
        raise _unreadable(rel) from e
    except RepoSyncError as e:
        raise (_unreadable(rel) if e.code == "note_changed" else e) from e
    _refuse_markers(rel, [text, *header.values()])
    lines = text.removesuffix(body).splitlines(keepends=True)  # the opening fence, the frontmatter, the closing fence
    ending = "\r\n" if lines[0].endswith("\r\n") else "\n"
    kept = [line for line in lines[:-1] if not _STAMP_LINE.match(line)]  # an empty one, or the field would be twice
    new = "".join([*kept, f"accepted_at: {di._stamp(when.astimezone(dt.UTC))}{ending}", lines[-1], body])
    out = new.encode("utf-8")
    try:
        after, new_body = _split(new)
    except RepoSyncError as e:
        raise _unreadable(rel) from e
    same = {**after, "accepted_at": None} == {**fm, "accepted_at": None} and new_body == body
    if not same or holds_unaccepted(rel, note_facts(decode_head(out))):
        raise _unreadable(rel)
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
    """``rel``'s folder and date with ``slug``, and ``-2``, ``-3``… while a file there has the name in any case."""
    old = Path(rel)
    taken = {name.casefold() for name in os.listdir(vault / old.parent)}
    stem, n = f"{old.name[:10]}-{slug}", 1
    name = f"{stem}.md"
    while name.casefold() in taken:
        n += 1
        name = f"{stem}-{n}.md"
    return (old.parent / name).as_posix()


@contextlib.contextmanager
def _put_back_on_failure(vault: Path, saved: Mapping[Path, bytes | None], what: str) -> Iterator[None]:
    """Around a change to the files of ``saved`` and its commit: whatever stops it, Ctrl-C included, the files are as
    they were. Not after a refusal of ``_commit_change``, which has put them back or left them for the owner to check,
    nor once HEAD has moved."""
    head = da._head(vault)
    try:
        yield
    except RepoSyncError:
        raise
    except BaseException as e:
        if da._head(vault) == head:
            _put_back(vault, saved)
        if isinstance(e, OSError):
            raise RepoSyncError("write_failed", f"refused: {what} ({e}); nothing was changed") from e
        raise


def _put_back(vault: Path, saved: Mapping[Path, bytes | None]) -> None:
    for path, data in sorted(saved.items(), key=lambda kv: kv[1] is None):  # the note itself, then its copy
        if data is None:
            path.unlink(missing_ok=True)
        elif da._read_plain(vault, path.relative_to(vault).as_posix()) != data:
            da._write_bytes(path, data)


def accept(
    vault: Path,
    note_id: str,
    *,
    confirm: str | None,
    now: dt.datetime | None = None,
    env: Mapping[str, str] | None = None,
    commit: da.Committer | None = None,
) -> ResearchDecision:
    """Mark a research note accepted and name it after its title, after the owner typed its id again."""
    headless_gate(os.environ if env is None else env, "Accepting an agent's research note")
    _checked_id(note_id, "research-accept")
    if confirm is None or not hmac.compare_digest(confirm.strip().encode(), note_id.encode()):
        raise RepoSyncError(
            "not_confirmed",
            f"refused: to accept {note_id}, type its id again (or pass --confirm {note_id}); nothing was changed",
        )
    vault = vault.resolve()
    with da._session(vault, "inbox review research-accept"):
        old = _find(vault, note_id)
        data = (vault / old).read_bytes()
        stamped, title = _stamped(old, data, now or dt.datetime.now(dt.UTC))
        new = _free_name(vault, old, _slug(title, note_id))
        saved = da._snapshot(vault, [old, new])
        subject = f"inbox: research note {note_id} accepted by the owner"
        with _put_back_on_failure(vault, saved, f"{new} can't be written"):
            da._write_bytes(vault / new, stamped)
            (vault / old).unlink()
            sha = da._commit_change(vault, subject, saved, commit or da._default_commit)
    return ResearchDecision("accepted", note_id, new, sha, ["Scheduled runs can read it from now on."])


def reject(
    vault: Path, note_id: str, *, env: Mapping[str, str] | None = None, commit: da.Committer | None = None
) -> ResearchDecision:
    """Remove a research note in a commit. Git history keeps it, so nothing is typed again."""
    headless_gate(os.environ if env is None else env, "Rejecting an agent's research note")
    _checked_id(note_id, "research-reject")
    vault = vault.resolve()
    with da._session(vault, "inbox review research-reject"):
        rel = _find(vault, note_id)
        saved = da._snapshot(vault, [rel])
        subject = f"inbox: research note {note_id} rejected by the owner"
        with _put_back_on_failure(vault, saved, f"{rel} can't be removed"):
            (vault / rel).unlink()
            sha = da._commit_change(vault, subject, saved, commit or da._default_commit)
    return ResearchDecision(
        "rejected", note_id, rel, sha, [f"Git history keeps it: git show {sha}^:{rel}"] if sha else []
    )
