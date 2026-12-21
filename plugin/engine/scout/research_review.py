"""The owner accepts or rejects the research notes an Agnes agent saved: ``scoutctl inbox review research``.

:mod:`scout.repo_research` brings each note home unaccepted, as ``<date>-<32 hex characters>.md`` in its ``FOLDER``,
where no scheduled run can read it. Here the owner decides:

- :func:`accept` adds ``accepted_at`` to the note's frontmatter and names the file after its title, in one commit.
  Nothing else in the file changes. From then on runs read it, so it is refused while it holds one of the owner's
  own markers (an instruction to runs, or ``scout: user:``): in a run's eyes the owner would have written it.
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
from collections.abc import Mapping
from dataclasses import asdict, dataclass, field
from pathlib import Path
from typing import Any

from scout import delegate_apply as da
from scout import delegate_inbox as di
from scout import delegate_markup as markup
from scout import repo_research as research
from scout.delegate_review import _split, shown
from scout.kb.privacy import decode_head, holds_unaccepted, note_facts
from scout.kb.unaccepted import unaccepted_paths
from scout.repo_sync import RepoSyncError, headless_gate

MAX_SLUG = 60
OWNER_MARKERS = frozenset({"directive_open", "directive_close", "owner_comment"})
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
    text: str = ""  # empty when the frontmatter doesn't parse: nothing tells it from the note's text then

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
    """A frontmatter value as one line of plain text, so a title can't pass for more of the list."""
    return "" if value is None else shown(str(value)).replace("\n", "\\u{000A}")


def _created(value: object) -> str:
    if isinstance(value, dt.datetime):
        when = value if value.tzinfo else value.replace(tzinfo=dt.UTC)
        return di._stamp(when.astimezone(dt.UTC))
    return _line(value)


def _item(rel: str, data: bytes) -> ResearchItem:
    try:
        fm, body = _split(data.decode("utf-8", errors="replace"))
    except RepoSyncError:
        return ResearchItem(_note_id(rel), rel, Path(rel).name)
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


def _stamped(rel: str, data: bytes, when: dt.datetime) -> tuple[bytes, dict[str, Any]]:
    """The note with ``accepted_at`` as its frontmatter's last line and no other change, and the frontmatter as it
    was. Refused when it doesn't read back as the same note, accepted."""
    unreadable = RepoSyncError(
        "note_unreadable",
        f"refused: the frontmatter of {rel} doesn't parse, so it can't be marked accepted; fix it by hand and commit, "
        "or reject it",
    )
    try:
        text = data.decode("utf-8")
        fm, body = _split(text)
    except (RepoSyncError, UnicodeDecodeError) as e:
        raise unreadable from e
    _refuse_markers(rel, text, fm)
    lines = text.removesuffix(body).splitlines(keepends=True)  # the opening fence, the frontmatter, the closing fence
    ending = "\r\n" if lines[0].endswith("\r\n") else "\n"
    kept = [line for line in lines[:-1] if not _STAMP_LINE.match(line)]  # a placeholder, or it would be accepted
    new = "".join([*kept, f"accepted_at: {di._stamp(when.astimezone(dt.UTC))}{ending}", lines[-1], body])
    out = new.encode("utf-8")
    try:
        after, new_body = _split(new)
    except RepoSyncError as e:
        raise unreadable from e
    same = {**after, "accepted_at": None} == {**fm, "accepted_at": None} and new_body == body
    if not same or holds_unaccepted(rel, note_facts(decode_head(out))):
        raise unreadable
    return out, fm


def _refuse_markers(rel: str, text: str, fm: Mapping[str, Any]) -> None:
    """In the file as written, and in the frontmatter's values as YAML reads them (an escape can spell a marker)."""
    values = "\n".join(str(value) for value in fm.values())
    found = [kind for kind in markup.tokens(f"{text}\n{values}") if kind in OWNER_MARKERS]
    if found:
        raise RepoSyncError(
            "owner_marker",
            f"refused: {rel} holds {markup.name(found[0])}, which a run would take for your own words; edit the note "
            "and commit it first, then accept it",
        )


def _slug(title: object, note_id: str) -> str:
    plain = unicodedata.normalize("NFKD", str(title or "")).encode("ascii", "ignore").decode("ascii").lower()
    return re.sub(r"[^a-z0-9]+", "-", plain).strip("-")[:MAX_SLUG].rstrip("-") or note_id[:8]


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
        stamped, fm = _stamped(old, data, now or dt.datetime.now(dt.UTC))
        new = _free_name(vault, old, _slug(fm.get("title"), note_id))
        saved = da._snapshot(vault, [old, new])
        try:
            da._write_bytes(vault / new, stamped)
            (vault / old).unlink()
        except OSError as e:
            with contextlib.suppress(OSError):
                (vault / new).unlink(missing_ok=True)
            raise RepoSyncError("write_failed", f"refused: {new} can't be written ({e}); nothing was changed") from e
        subject = f"inbox: research note {note_id} accepted by the owner"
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
        (vault / rel).unlink()
        subject = f"inbox: research note {note_id} rejected by the owner"
        sha = da._commit_change(vault, subject, saved, commit or da._default_commit)
    return ResearchDecision(
        "rejected", note_id, rel, sha, [f"Git history keeps it: git show {sha}^:{rel}"] if sha else []
    )
